"""Verified anime character segmentation, loaded from node-local weights."""

from __future__ import annotations

import hashlib
from importlib import import_module
from pathlib import Path
from typing import Any

import numpy as np
from phasyn_components.errors import ComponentError
from phasyn_components.provider import LoadContext, LoadResult

from .character_cutout import MODEL_SIZE, Letterbox, model_input


# skytnt/anime-seg revision 493cb60893f47441b26ec4fb9a306bce9e342982, Apache-2.0
MODEL_SHA256 = "f15622d853e8260172812b657053460e20806f04b9e05147d49af7bed31a6e99"
MODEL_BYTES = 176_069_933


def verified_weights(path: Path) -> bytes:
    """Load only the exact bytes we verified, without reopening the path."""
    try:
        if not path.is_file():
            raise ComponentError("INVALID_ARGUMENT", "無法讀取 ISNet 模型檔")
        with path.open("rb") as handle:
            data = handle.read(MODEL_BYTES + 1)
    except OSError as exc:
        raise ComponentError("INVALID_ARGUMENT", "無法讀取 ISNet 模型檔") from exc
    if len(data) != MODEL_BYTES or hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise ComponentError("INTEGRITY_MISMATCH", "ISNet 模型檔雜湊不符")
    return data


def load_model(ctx: LoadContext) -> tuple[Any, LoadResult]:
    """Load the assigned device once. No downloads or implicit GPU selection."""
    ort = import_module("onnxruntime")
    cuda = ctx.device.get("kind") == "cuda"
    providers: list[Any] = [("CUDAExecutionProvider", {"device_id": 0})] if cuda else []
    opts = ort.SessionOptions()
    if not cuda:
        opts.intra_op_num_threads = 4
        opts.inter_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
    with ctx.recorder.phase("load"):
        data = verified_weights(Path(str(ctx.load.get("model_path") or "")))
        session = ort.InferenceSession(
            data, sess_options=opts, providers=[*providers, "CPUExecutionProvider"]
        )
        active = list(session.get_providers())
        if cuda and "CUDAExecutionProvider" not in active:
            raise ComponentError("RUNTIME_UNAVAILABLE", "onnxruntime 無法使用 CUDA")
    return session, LoadResult(
        effective_load=ctx.load,
        expanded_parts=ctx.expanded_parts,
        model_identity={"model": "anime-seg isnetis", "sha256": MODEL_SHA256},
        runtime_identity={"onnxruntime": str(ort.__version__), "providers": active},
    )


def predict(session: Any, frame: np.ndarray) -> tuple[np.ndarray, Letterbox]:
    """Keep probabilities intact so callers can choose soft or hard edges."""
    tensor, box = model_input(frame)
    result = session.run(None, {session.get_inputs()[0].name: tensor})[0]
    if (
        result.shape != (1, 1, MODEL_SIZE, MODEL_SIZE)
        or not np.isfinite(result).all()
        or result.min() < 0
        or result.max() > 1
    ):
        raise ComponentError("RUNTIME_ERROR", "ISNet 遮罩無效")
    return result[0, 0], box
