"""``media.lora_cutout``: reference stills of whole characters on white for LoRA training clips.

Input: a ``lora.dataset.v1`` document from ``media.lora_clips`` cut with ``reference_candidates``, whose clips list
candidate shots before and after their own (nearest first, each with its middle frame). For every candidate shot
ISNet (``isnetis.onnx``, onnxruntime) draws a character mask (:mod:`phasyn_media.character_cutout`); a shot whose
mask shows a whole character, not cut by the frame, gives a cutout on white (768x1024, like a character sheet).
A clip's two references are the cutouts of the nearest such shot before and after its own (two of one side when
the other has none, one twice when it is the only one); with none, the clip keeps the stills the cutter chose
(other scenes, its ``reference_max_scene_overlap`` rule), and a clip with neither is rejected (``no_other_scene``).
Each shot is masked once; its cutout is published once and shared by every clip that uses it.
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping
from importlib.util import find_spec
from typing import Any, ClassVar, override

import numpy as np
from phasyn_components.errors import ComponentError
from phasyn_components.lora_training import constants as c
from phasyn_components.provider import (
    BaseProvider,
    Description,
    LoadContext,
    LoadResult,
    Port,
    RunContext,
    UnloadContext,
    settings_schema,
)
from phasyn_components.settings import normalize_recording

from .. import character_cutout as cut
from ..isnet import MODEL_SHA256, load_model, predict
from ..lora_dataset import pick_pair


MAX_DATASET_BYTES = 256 * 1024 * 1024


class LoraCutoutProvider(BaseProvider):
    """Choose LoRA reference shots that show a whole character and cut the character out onto white."""

    provider_id: ClassVar[str] = c.PROVIDER_CUTOUT
    session: Any = None

    @classmethod
    def describe(cls, settings: Mapping[str, Any] | None) -> Description:
        """Declare the ports; onnxruntime is only looked up, never imported here."""
        del settings
        available = all(find_spec(name) is not None for name in ("onnxruntime", "PIL"))
        return Description(
            provider_id=cls.provider_id,
            kind="lora.dataset",
            label="LoRA 參考圖角色去背（ISNet，選有完整角色的鏡頭）",
            inputs=[
                Port(
                    "dataset",
                    c.DATASET_TYPE,
                    transport="file",
                    description="lora.dataset.v1（切割時帶 reference_candidates）",
                )
            ],
            outputs=[
                Port(
                    "dataset",
                    c.DATASET_TYPE,
                    required=True,
                    transport="file",
                    description="lora.dataset.v1：參考圖換成角色去背白底（沒有可用鏡頭的片段保留原參考圖）",
                )
            ],
            parameters_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            settings_schema=settings_schema(
                require_model_path=True, device_kinds=("cuda", "cpu")
            ),
            default_settings={
                "load": {
                    "device": {
                        "kind": "cuda",
                        "id": "GPU-REPLACE",
                        "resource_group": "gpu",
                    },
                    "model_path": "/path/to/models/anime-seg/isnetis.onnx",
                },
                "invoke": {},
                "recording": normalize_recording({"mode": "summary"}),
            },
            available=available,
            unavailable_code=None if available else "PROVIDER_NOT_INSTALLED",
            unavailable_reason=None
            if available
            else "角色去背需要 Pillow 和 ONNX Runtime。",
            facts={"model": "anime-seg isnetis", "weights_sha256": MODEL_SHA256},
        )

    @override
    def load(self, ctx: LoadContext) -> LoadResult:
        """Verify the model file and open an onnxruntime session on the assigned device."""
        self.session = None
        self.session, result = load_model(ctx)
        return result

    @override
    def unload(self, ctx: UnloadContext) -> None:
        """Release the session."""
        with ctx.recorder.phase("unload"):
            self.session = None

    def invoke(self, ctx: RunContext) -> None:
        """Mask every candidate shot once, then give each clip its cutout references."""
        if self.session is None:
            raise ComponentError("COMPONENT_NOT_READY", "請先載入 ISNet 模型")
        path = ctx.input("dataset").require_path("dataset")
        if path.stat().st_size > MAX_DATASET_BYTES:
            raise ComponentError("INVALID_ARGUMENT", "dataset 文件過大")
        doc = json.loads(path.read_bytes())
        shots: dict[tuple[str, int], dict[str, Any]] = {}
        counts = {"cutout": 0, "scene": 0, "rejected": 0}
        with ctx.recorder.phase("cutout"):
            for clip in doc.get("clips") or []:
                ctx.check_cancelled()
                if clip.get("rejected") or "reference_candidates" not in clip:
                    continue
                counts[self._choose(ctx, clip, shots)] += 1
        doc["counts"] = {
            "clips": len(doc.get("clips") or []),
            "kept": sum(1 for cl in doc.get("clips") or [] if not cl.get("rejected")),
        }
        doc["cutout"] = {
            "model_sha256": MODEL_SHA256,
            "clips": counts,
            "shots_masked": len(shots),
            "shots_usable": sum(1 for v in shots.values() if v.get("cutout")),
        }
        ctx.recorder.log("info", "角色去背完成", **counts, shots=len(shots))
        out = ctx.new_file(
            "dataset", "application/json", {"clips": doc["counts"]["clips"]}
        )
        out.write(json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        ctx.set_file_output("dataset", out)

    def _choose(
        self,
        ctx: RunContext,
        clip: dict[str, Any],
        shots: dict[tuple[str, int], dict[str, Any]],
    ) -> str:
        """Set one clip's references from its candidates; returns ``cutout``, ``scene`` or ``rejected``."""
        sides: list[list[dict[str, Any]]] = []
        for side in ("before", "after"):
            ok = []
            for cand in clip["reference_candidates"].get(side) or []:
                key = (str(clip["source_id"]), int(cand["shot"]))
                if key not in shots:
                    shots[key] = self._shot(ctx, key, cand["image"])
                cand.update({k: v for k, v in shots[key].items() if k != "cutout"})
                if shots[key].get("cutout"):
                    ok.append(shots[key]["cutout"])
            sides.append(ok)
        refs = pick_pair(sides[0], sides[1])
        if refs:
            clip["references"] = refs
            clip["reference_kind"] = "cutout"
        elif clip.get("references"):
            clip["reference_kind"] = "scene"
        else:
            clip["rejected"] = "no_other_scene"
            return "rejected"
        return str(clip["reference_kind"])

    def _shot(
        self, ctx: RunContext, key: tuple[str, int], image: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Mask one candidate shot's still; a usable one is cut out and published."""
        from PIL import Image  # noqa: PLC0415 - optional image runtime

        with Image.open(ctx.resolve_file(image)) as im:
            frame = np.asarray(im.convert("RGB"))
        prob, box = predict(self.session, frame)
        mask = cut.keep_components(cut.mask_from_output(prob, box, frame.shape[:2]))
        problem = cut.cutout_problem(mask)
        row: dict[str, Any] = {
            "cutout_problem": problem,
            "coverage": round(float(mask.mean()), 4),
        }
        if problem is None:
            png = ctx.new_file(
                None,
                "image/png",
                {
                    "role": "lora_reference",
                    "kind": "cutout",
                    "source_id": key[0],
                    "shot": key[1],
                    "from_file_id": image.get("file_id"),
                },
                type_id="media.image.v1",
            )
            buf = io.BytesIO()
            Image.fromarray(cut.cutout_on_white(frame, mask)).save(buf, format="PNG")
            png.write(buf.getvalue())
            png.finish()
            row["cutout"] = ctx.file_ref(png)
        return row


__all__ = ["LoraCutoutProvider"]
