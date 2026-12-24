"""``h3.lora_target``: one LoRA training clip's target latents, outside the training call.

The training target of a clip is its video encoded by the reference-video recipe of the H3 video VAE (FP32, frame
streaming, pinned scoped seed; :mod:`.recipe.runtime.training.target`). The encode phase can run on any device
with this runtime. The trainer loads the result by its cache key, so later jobs can reuse the same clip.
When the encoder runs on the trainer's Node, it also checks and populates that cache directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, override

from phasyn_components.errors import ComponentError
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

from .lora_train import (
    _decode_clip,
    _missing_runtime,
    _store_target,
    _under,
    target_cache,
    target_key,
)


TARGET_FILE = "h3.lora.target.v1"
PARAMS: dict[str, dict[str, Any]] = {
    "width": {"type": "integer", "minimum": 64, "maximum": 4096, "multipleOf": 16},
    "height": {"type": "integer", "minimum": 64, "maximum": 4096, "multipleOf": 16},
}
OPTIONS: dict[str, Any] = {
    "vae_dir": {"type": "string", "default": "MiniMax-H3/Ref2VA/video_vae"},
}


def _vae_problem(load: Mapping[str, Any]) -> str | None:
    root = load.get("model_path")
    if not root:
        return "需要 model_path"
    vae = Path(str(root)) / str(
        (load.get("provider_options") or {}).get("vae_dir")
        or OPTIONS["vae_dir"]["default"]
    )
    if (
        not (vae / "config.json").is_file()
        or not (vae / "source" / "model.safetensors").is_file()
    ):
        return f"找不到影片 VAE：{vae}"
    return None


class LoraTargetProvider(BaseProvider):
    """Training-clip video -> normalised target latents (the encoder half of the H3 video VAE, FP32)."""

    provider_id = "h3.lora_target"

    @classmethod
    def describe(cls, settings: Mapping[str, Any] | None) -> Description:
        """Ports and settings; the VAE files are checked without loading anything."""
        reason = _missing_runtime()
        code = "PROVIDER_NOT_INSTALLED" if reason else None
        if reason is None and settings is not None:
            reason = _vae_problem(settings.get("load") or {})
            code = "COMPONENT_NOT_CONFIGURED" if reason else None
        return Description(
            provider_id=cls.provider_id,
            kind="lora.target",
            label="H3 LoRA 訓練目標編碼（影片 VAE 編碼器，FP32）",
            inputs=[
                Port(
                    "video",
                    "media.video.v1",
                    required=True,
                    transport="file",
                    description="一段訓練片段（22 格）",
                )
            ],
            outputs=[
                Port(
                    "target",
                    TARGET_FILE,
                    required=True,
                    transport="file",
                    description="訓練目標 latent（safetensors，latents [1, C, T, H/16, W/16]）",
                )
            ],
            settings_schema=settings_schema(
                invoke_properties=PARAMS,
                provider_options=OPTIONS,
                require_model_path=True,
                device_kinds=("cuda",),
            ),
            parameters_schema={
                "type": "object",
                "properties": PARAMS,
                "required": ["width", "height"],
                "additionalProperties": False,
            },
            default_settings={
                "load": {
                    "model_path": "<models-dir>",
                    "device": {
                        "kind": "cuda",
                        "id": "GPU-REPLACE",
                        "resource_group": "gpu",
                    },
                    "provider_options": {},
                },
                "invoke": {},
                "recording": normalize_recording({"mode": "summary"}),
            },
            available=reason is None
            or (settings is None and code != "PROVIDER_NOT_INSTALLED"),
            unavailable_code=code,
            unavailable_reason=reason,
        )

    @override
    def load(self, ctx: LoadContext) -> LoadResult:
        """Build the FP32 encoder half of the video VAE on the component's device."""
        from .recipe.runtime.training import model as m, target  # noqa: PLC0415 - Keep runtime initialization on the operation that needs it.

        problem = _vae_problem(ctx.load)
        if problem:
            raise ComponentError("COMPONENT_NOT_CONFIGURED", problem)
        options = {
            **{k: v["default"] for k, v in OPTIONS.items()},
            **(ctx.load.get("provider_options") or {}),
        }
        self.vae_dir = _under(
            Path(str(ctx.load["model_path"])), str(options["vae_dir"])
        )
        with ctx.recorder.phase("load"):
            self.rt = m.init_runtime(Path(self.host.work_dir) / "rt")
            self.encoder = target.TargetEncoder(self.vae_dir, self.rt.device)
        return LoadResult(
            effective_load=ctx.load,
            observed={"vae_dir": str(self.vae_dir)},
            expanded_parts=ctx.expanded_parts,
        )

    @override
    def unload(self, ctx: UnloadContext) -> None:
        """Release the encoder."""
        del ctx
        encoder = getattr(self, "encoder", None)
        if encoder is not None:
            encoder.close()
            del self.encoder

    def invoke(self, ctx: RunContext) -> None:
        """Publish one clip's target latents with the key the trainer's cache uses: from the Node's cache, else encoded."""
        from safetensors import safe_open
        from safetensors.torch import save as save_bytes

        width, height = int(ctx.parameters["width"]), int(ctx.parameters["height"])
        video = ctx.input("video")
        frames = _decode_clip(video.require_path("video"), width, height)
        key = target_key(self.vae_dir, frames)
        cached = target_cache(self.host.data_dir) / f"{key}.safetensors"
        hit = cached.is_file()
        if hit:
            with safe_open(str(cached), framework="pt") as f:
                shape = [int(v) for v in f.get_slice("latents").get_shape()]
            data = cached.read_bytes()
        else:
            with ctx.recorder.span("encode", part="video_vae"):
                latents = self.encoder.encode(frames)
            shape = [int(v) for v in latents.shape]
            data = save_bytes({"latents": latents.contiguous()})
            _store_target(cached, latents)
        out = ctx.new_file(
            "target",
            "application/octet-stream",
            {"key": key, "shape": shape, "cached": hit},
        )
        out.write(data)
        ctx.set_file_output("target", out)


__all__ = ["TARGET_FILE", "LoraTargetProvider"]
