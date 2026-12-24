"""A timed 2D board for short FL2VA shots. Only the target video rows are steered."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from importlib import import_module
from itertools import pairwise
from typing import Any

import numpy as np

from phasyn_h3.recipe.abi.canonical import is_sha256_hex
from phasyn_h3.recipe.abi.tensors import file_sha256
from phasyn_h3.recipe.adapter import constants

from ..board_cache import BoardKey
from ..bundles import (
    TensorDecl,
    finalize_tensor_bundle,
    load_bundle_manifest,
    payload_metadata,
    read_bundle_metadata,
    write_payload,
)
from ..errors import InvalidStageInput
from .common import StageRun, task_of
from .normalization import normalization_digest
from .tensor_io import load_tensors, tensor_bytes, verified_payload


# The last updates give the model room to draw fine detail between the exposures.
WEIGHTS = (1.0, 1.0, 1.0, 1.0, 1.0, 0.85, 0.60, 0.18)
SCHEMA = "h3.motion-guide.v1"
BOARD_FRAMES = "motion_guide_frames"
_PTS_TOLERANCE = 0.001


def check_clock(times: Sequence[float], count: int) -> None:
    """Validate the display timestamps relative to the first frame."""
    if (
        count not in constants.INSERT_FRAMES
        or len(times) != count
        or not all(
            abs(t - i / constants.FPS) <= _PTS_TOLERANCE for i, t in enumerate(times)
        )
    ):
        raise InvalidStageInput(
            "BOARD_CLOCK",
            "分鏡需逐格對齊 24 fps，且長度須等於 22、39 或 56 格的目標短鏡",
        )


def _clock(run: StageRun) -> dict[str, int]:
    return {
        key: int(run.geometry[key])
        for key in (
            "width",
            "height",
            "generated_frames",
            "fps_numerator",
            "fps_denominator",
        )
    }


def append_board(
    run: StageRun,
    visual: list[Mapping[str, Any]],
    tensors: dict[str, Any],
    scope: str,
) -> str | None:
    """Pass one additional exposure strip through the existing, seeded video encoder."""
    if run.find_input("storyboard") is None:
        return None
    if (
        scope != "visual"
        or task_of(run.plan) != "fl2va"
        or [m["role"] for m in visual] != ["first_frame", "last_frame"]
    ):
        raise InvalidStageInput("BOARD_TASK", "分鏡引導要同時提供首尾原畫")
    media = import_module("phasyn_media.frames")
    path = run.require_input("storyboard").path
    clock = _clock(run)
    if clock["generated_frames"] not in constants.INSERT_FRAMES:
        raise InvalidStageInput("BOARD_CLOCK", "分鏡只適用於 22、39 或 56 格短鏡")
    frames, stream = media.frame_times(path, cancel=run.ctx.cancel)
    check_clock([frame.seconds for frame in frames], clock["generated_frames"])
    width, height = clock["width"], clock["height"]
    if (stream["width"], stream["height"]) != (width, height):
        raise InvalidStageInput("BOARD_CANVAS", "分鏡需與目標畫布同寬高")
    decoded = media.extract_frames(
        path, frames, max_side=max(width, height), cancel=run.ctx.cancel
    )
    if len(decoded) != len(frames) or any(
        f.shape != (height, width, 3) for f in decoded
    ):
        raise InvalidStageInput("BOARD_FRAMES", "分鏡解碼後的格數或畫布不符")
    import torch

    tensors[BOARD_FRAMES] = torch.from_numpy(np.stack(decoded))
    visual.append(
        {
            "material_index": len(visual),
            "material_chain": "video",
            "tensor": BOARD_FRAMES,
        }
    )
    return file_sha256(path)[0]


def cache_key(run: StageRun, frames: np.ndarray, streaming: Any) -> BoardKey | None:
    """Use the ordered decoded pixels after all clock and canvas checks."""
    lease = run.provider.last_lease("video_vae")
    if lease is None or frames.dtype != np.uint8 or not frames.flags.c_contiguous:
        return None
    identity = run.bundle_identity(normalization_digest(run.plan))
    return BoardKey(
        component=lease.component_key,
        model=identity.model_digest,
        normalization=identity.normalization_config_digest,
        frames_per_pass=streaming.frames_per_pass if streaming else None,
        precision=streaming.precision if streaming else "fp32",
        shape=frames.shape,
        pixels=hashlib.sha256(memoryview(frames)).digest(),
    )


def _validate_tensor(wire: Any, shape: Sequence[int]) -> None:
    import torch

    if (
        tuple(wire.shape) != tuple(shape)
        or wire.dtype != torch.float32
        or not torch.isfinite(wire).all()
    ):
        raise InvalidStageInput("BOARD_LATENT", "分鏡編碼的尺寸、精度或數值不符")


def remember_encoding(run: StageRun, key: BoardKey, wire: Any) -> None:
    """Reject invalid VAE output before it can affect another take."""
    value = wire.float().contiguous()
    _validate_tensor(value, run.geometry["video_latent_shape"])
    run.check_cancel()
    run.provider.board_cache.remember(key, value)


def publish(
    run: StageRun,
    wire: Any,
    source: str,
    prepared_sha: str,
) -> None:
    """Keep the board out of the endpoint reference bundle and Qwen prompt."""
    _validate_tensor(wire, run.geometry["video_latent_shape"])
    decl = TensorDecl("guide", "F32", tuple(wire.shape), "B,C,T,H,W")
    meta = {
        "schema": SCHEMA,
        "source_sha256": source,
        "prepared_payload_sha256": prepared_sha,
        "clock": _clock(run),
    }
    path = write_payload(
        run.output_dir / "motion_guide.payload.safetensors",
        [(decl, tensor_bytes(wire))],
        metadata=payload_metadata(meta),
    )
    outputs, _ = finalize_tensor_bundle(
        run.output_dir,
        "motion_guide",
        path,
        [decl],
        kind="reference_latents",
        identity=run.bundle_identity(normalization_digest(run.plan)),
        metadata=meta,
    )
    run.outputs.extend(outputs)
    run.fact("BOARD_ENCODE", meta)


def _read(run: StageRun, options: Mapping[str, Any]) -> Any:
    manifest = load_bundle_manifest(run.require_input("motion_guide").path)
    expected = run.bundle_identity(normalization_digest(run.plan))
    if (
        manifest["kind"] != "reference_latents"
        or manifest["is_fixture"]
        or manifest["adapter_digest"] != expected.adapter_digest
        or manifest["normalization_config_digest"]
        != expected.normalization_config_digest
        or manifest["payload"]["sha256"] != options["payload_sha256"]
    ):
        raise InvalidStageInput("BOARD_IDENTITY", "分鏡的編碼版本或內容不符")
    path = verified_payload(manifest, run.ctx.attachments)
    metadata = read_bundle_metadata(path, manifest)
    if (
        metadata.get("schema") != SCHEMA
        or metadata.get("clock") != _clock(run)
        or metadata.get("prepared_payload_sha256") != options["prepared_payload_sha256"]
    ):
        raise InvalidStageInput("BOARD_SOURCE", "分鏡與這次的首尾原畫或時序不符")
    if not is_sha256_hex(metadata.get("source_sha256")):
        raise InvalidStageInput("BOARD_SOURCE", "分鏡缺少原始影片的識別資料")
    wire = load_tensors(path, ["guide"])["guide"]
    _validate_tensor(wire, run.geometry["video_latent_shape"])
    run.fact(
        "BOARD_GUIDE",
        {**metadata, "strength": options["strength"], "schedule": list(WEIGHTS)},
    )
    return wire


type Step = Callable[[int, Any, Any], None]


def guided_step(
    callback: Step,
    target: slice,
    inputs: tuple[Any, Any],
    sigmas: Sequence[float],
    strength: float,
) -> Step:
    """Move toward the board at the *next* noise level, preserving the live audio update."""
    import torch

    guide, noise = inputs
    if (
        len(sigmas) != len(WEIGHTS) + 1
        or isinstance(strength, bool)
        or not 0 < strength <= 1
        or not all(0 <= s <= 1 for s in sigmas)
        or any(a < b for a, b in pairwise(sigmas))
        or sigmas[-1] != 0
        or guide.shape != noise.shape
    ):
        raise InvalidStageInput("BOARD_SCHEDULE", "分鏡引導需完整 8 步與相符的影像格數")

    def step(index: int, video: Any, audio: Any) -> None:
        if not 0 <= index < len(WEIGHTS):
            raise InvalidStageInput("BOARD_STEP", "引導步數超出排程")
        rows = video[target]
        if rows.shape != guide.shape:
            raise InvalidStageInput("BOARD_TARGET", "引導不能改到首尾條件列")
        with torch.inference_mode():
            expected = torch.lerp(guide, noise, float(sigmas[index + 1]))
            rows.lerp_(expected, strength * WEIGHTS[index])
        callback(index, video, audio)

    return step


def wrap(
    run: StageRun,
    callback: Step,
    target: slice,
    initial_noise: Any,
    sigmas: Sequence[float],
) -> Step:
    """Bind a verified guide once before the loop. The regular path never reads one."""
    options = run.stage.get("motion_guide")
    if options is None:
        return callback
    from sglang.multimodal_gen.runtime.pipelines_core.stages.model_specific_stages.minimax_h3.packed_tokens import (  # type: ignore[import-untyped]
        minimax_h3_patchify_video_latent,
    )

    guide = minimax_h3_patchify_video_latent(_read(run, options), patch_size=[1, 2, 2])
    return guided_step(
        callback,
        target,
        (guide.to(initial_noise.device), initial_noise),
        sigmas,
        float(options["strength"]),
    )
