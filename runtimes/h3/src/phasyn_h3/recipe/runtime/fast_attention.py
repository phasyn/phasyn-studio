"""Native BF16 block-sparse forward attention for the H3 DiT loop.

The loop owns the dense warm-up steps and layers. This module handles one
live sequence per call and leaves any trailing padding to the caller.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import subprocess
import tempfile
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any

from .errors import UnsupportedCombination
from .toolchain import resolve_jit_toolchain, untrusted_directory


_NATIVE = Path(__file__).with_name("native_sparse")
_SOURCES = ("attention.cu", "ordering.cuh", "routing.cuh", "tiles.cuh")
# Minimum density is 25% in layers 35 and 40 and 20% in layer 44.
_TABLE_SHA256 = "b2bd169caa7bb5012f5c2471d551e80eb6cb90acbc6fd0cbdc3c639c13f6ae9f"
_LAYERS = 50
_HEADS = 56
_DIM = 128
_GRID_AXES = 3
_QKV_AXES = 3
_TILE = 64
_MIN_ROWS = 1024
_MAX_ROWS = 4096 * _TILE
_MIN_SM = 80
_ALIGNMENT = 16
_MAX_STRIDE = (1 << 31) - 1


def _reject(message: str) -> UnsupportedCombination:
    return UnsupportedCombination("FAST_ATTN_UNSUPPORTED", message)


def _gilbert(
    x: int, y: int, a: tuple[int, int], b: tuple[int, int]
) -> Iterator[tuple[int, int]]:
    """Traverse a rectangle along signed axes, preferring even subdivisions."""
    ax, ay = a
    bx, by = b
    w, h = abs(ax + ay), abs(bx + by)
    dax, day = (ax > 0) - (ax < 0), (ay > 0) - (ay < 0)
    dbx, dby = (bx > 0) - (bx < 0), (by > 0) - (by < 0)
    if h == 1:
        yield from ((x + i * dax, y + i * day) for i in range(w))
        return
    if w == 1:
        yield from ((x + i * dbx, y + i * dby) for i in range(h))
        return
    ax2, ay2 = ax // 2, ay // 2
    bx2, by2 = bx // 2, by // 2
    if 2 * w > 3 * h:
        if (ax2 + ay2) % 2 and w > 2:  # noqa: PLR2004 - avoid an empty second half
            ax2 += dax
            ay2 += day
        yield from _gilbert(x, y, (ax2, ay2), b)
        yield from _gilbert(x + ax2, y + ay2, (ax - ax2, ay - ay2), b)
    else:
        if (bx2 + by2) % 2 and h > 2:  # noqa: PLR2004 - avoid an empty second half
            bx2 += dbx
            by2 += dby
        yield from _gilbert(x, y, (bx2, by2), (ax2, ay2))
        yield from _gilbert(x + bx2, y + by2, a, (bx - bx2, by - by2))
        yield from _gilbert(
            x + ax - dax + bx2 - dbx,
            y + ay - day + by2 - dby,
            (-bx2, -by2),
            (ax2 - ax, ay2 - ay),
        )


def _hilbert(grid: tuple[int, int, int]) -> list[int]:
    """Map the alternating per-frame traversal back to raster rows."""
    frames, h, w = grid
    a, b = (w, 0), (0, h)
    if h > w:
        a, b = b, a
    frame = [y * w + x for x, y in _gilbert(0, 0, a, b)]
    if sorted(frame) != list(range(w * h)):
        raise _reject("影像格點排序不完整")
    return [
        t * w * h + i
        for t in range(frames)
        for i in (frame if t % 2 == 0 else reversed(frame))
    ]


def _schedule(tiles: int, heads: slice) -> list[tuple[list[int], list[int]]]:
    """Decode the pinned [layer, head, (order, density)] table with half-up rounding."""
    try:
        data = (_NATIVE / "heads.json").read_bytes()
    except OSError:
        raise _reject("找不到 H3 注意力分組表") from None
    if hashlib.sha256(data).hexdigest() != _TABLE_SHA256:
        raise _reject("H3 注意力分組表與此版本不符")
    plan = []
    for layer in json.loads(data):
        group = layer[heads]
        kind = [int(k) for k, _ in group]
        topk = [min(tiles, max(1, math.floor(d * tiles + 0.5))) for _, d in group]
        plan.append((kind, topk))
    return plan


def _build(sm: int, folder: Path) -> tuple[ctypes.CDLL, str]:
    compiler = resolve_jit_toolchain().nvcc
    if not compiler or untrusted_directory(folder):
        raise _reject("H3 快速注意力需要本機 nvcc 與私有編譯目錄")
    digest = hashlib.sha256()
    for name in _SOURCES:
        source = (_NATIVE / name).read_bytes()
        digest.update(name.encode())
        digest.update(hashlib.sha256(source).digest())
        (folder / name).write_bytes(source)
    output = folder / "attention.so"
    subprocess.run(  # noqa: S603 - local runtime toolchain and fixed package sources
        [
            compiler,
            "-std=c++17",
            "-O3",
            "-shared",
            "-Xcompiler=-fPIC",
            f"-arch=sm_{sm}",
            "attention.cu",
            "-o",
            str(output),
        ],
        cwd=folder,
        check=True,
        timeout=180,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    lib = ctypes.CDLL(str(output))
    ptr, integer = ctypes.c_void_p, ctypes.c_int
    lib.phasyn_workspace.argtypes = [integer] * 3
    lib.phasyn_workspace.restype = ctypes.c_size_t
    lib.phasyn_sparse_mapped.argtypes = (
        *((ptr,) * 5),  # stream, Q, K, V, output
        *((integer,) * 3),  # live rows, target rows, heads
        *((ptr,) * 4),  # kind, topk, Hilbert order, workspace
        ctypes.c_size_t,
        ptr,  # packed row order
        *((integer,) * 3),  # row strides of Q, K and V
    )
    lib.phasyn_sparse_mapped.restype = integer
    return lib, digest.hexdigest()


@cache
def _library(sm: int) -> tuple[ctypes.CDLL, str]:
    """Keep one loaded library per architecture, with no on-disk binary cache."""
    if sm < _MIN_SM:
        raise _reject("H3 快速注意力需要 SM 80 以上的 CUDA 裝置")
    try:
        with tempfile.TemporaryDirectory(prefix="h3-attention-") as temp:
            return _build(sm, Path(temp))
    except (OSError, AttributeError, subprocess.SubprocessError):
        raise _reject(
            "無法編譯或載入 H3 快速注意力，請檢查 CUDA 工具鏈與 GPU 架構"
        ) from None


class _Kernel:
    """A sequence's immutable GPU indices and one reusable scratch allocation."""

    def __init__(
        self, grid: tuple[int, int, int], order: list[int], device: Any, heads: slice
    ) -> None:
        import torch

        self.sparse = math.prod(grid)
        self.rows = len(order)
        if (
            len(grid) != _GRID_AXES
            or min(grid) < 1
            or not _MIN_ROWS <= self.sparse <= _MAX_ROWS
        ):
            raise _reject("H3 快速注意力的目標影像列數需介於 1024 與 262144")
        if self.sparse > self.rows or sorted(order) != list(range(self.rows)):
            raise _reject("H3 注意力需要涵蓋所有有效列的不重複排序")
        plan = _schedule((self.sparse + _TILE - 1) // _TILE, heads)
        self.heads = len(plan[0][0])
        dev = torch.device(device)
        if dev.type != "cuda" or not torch.cuda.is_available():
            raise _reject("H3 快速注意力需要可用的 CUDA 裝置")
        with torch.cuda.device(dev):
            self.stream = torch.cuda.current_stream(dev)
            self.device = self.stream.device
            major, minor = torch.cuda.get_device_capability(dev)
            self.sm = 10 * major + minor
            self.lib, self.source_digest = _library(self.sm)
            self.size = int(
                self.lib.phasyn_workspace(self.rows, self.sparse, self.heads)
            )
            if not self.size:
                raise _reject("H3 快速注意力不支援此序列形狀")
            self.plan = torch.tensor(plan, device=dev, dtype=torch.int32)
            self.order = torch.tensor(order, device=dev, dtype=torch.int32)
            self.hilbert = torch.tensor(_hilbert(grid), device=dev, dtype=torch.int32)
            self.workspace = torch.empty(self.size, device=dev, dtype=torch.uint8)
        self.calls = 0

    def _validate(self, tensor: Any) -> None:
        import torch

        if (
            tensor.device != self.device
            or tensor.dtype != torch.bfloat16
            or tensor.layout != torch.strided
            or tensor.ndim != _QKV_AXES
            or tensor.shape[0] < self.rows
            or tensor.shape[1:] != (self.heads, _DIM)
            or tensor.stride()[1:] != (_DIM, 1)
            or not self.heads * _DIM <= tensor.stride(0) <= _MAX_STRIDE
            or tensor.stride(0) % (_ALIGNMENT // 2)
            or tensor.data_ptr() % _ALIGNMENT
        ):
            raise _reject("H3 快速注意力需要同卡、頭內連續且對齊的 BF16 Q/K/V")

    def launch(self, query: Any, key: Any, value: Any, layer: int) -> Any:
        """Enqueue the segment on the producing PyTorch stream."""
        import torch

        if not 0 <= layer < _LAYERS:
            raise _reject("H3 注意力層超出分組表範圍")
        for tensor in (query, key, value):
            self._validate(tensor)
        with torch.cuda.device(self.device):
            stream = torch.cuda.current_stream(self.device)
            if stream != self.stream:
                stream.wait_stream(self.stream)
                for tensor in (self.workspace, self.plan, self.order, self.hilbert):
                    tensor.record_stream(stream)
                self.stream = stream
            for tensor in (query, key, value):
                tensor.record_stream(stream)
            out = query.new_empty((self.rows, self.heads, _DIM))
            kind, topk = self.plan[layer].unbind()
            status = self.lib.phasyn_sparse_mapped(
                stream.cuda_stream,
                query.data_ptr(),
                key.data_ptr(),
                value.data_ptr(),
                out.data_ptr(),
                self.rows,
                self.sparse,
                self.heads,
                kind.data_ptr(),
                topk.data_ptr(),
                self.hilbert.data_ptr(),
                self.workspace.data_ptr(),
                self.size,
                self.order.data_ptr(),
                query.stride(0),
                key.stride(0),
                value.stride(0),
            )
            if status:
                raise _reject(f"H3 快速注意力啟動失敗，CUDA 錯誤碼 {status}")
        self.calls += 1
        return out


class FastAttention:
    """One H3 job's native sparse backend, without loading external modules."""

    def __init__(  # noqa: PLR0913 - the model and sequence layout contract
        self,
        *,
        grid: tuple[int, int, int],
        order: list[int],
        device: Any,
        heads: int,
        head_dim: int,
        layers: int,
        softmax_scale: float,
    ) -> None:
        """Verify model geometry before allocating the job's GPU workspace."""
        if (layers, heads, head_dim) != (_LAYERS, _HEADS, _DIM) or not math.isclose(
            softmax_scale, 1 / math.sqrt(_DIM), rel_tol=1e-6
        ):
            raise _reject("H3 注意力層數、頭數、維度或縮放與分組表不符")
        self._kernel = _Kernel(grid, order, device, slice(_HEADS))

    def attend(self, query: Any, key: Any, value: Any, *, layer: int) -> Any:
        """Return only live rows in the original packed order."""
        return self._kernel.launch(query, key, value, layer)

    def summary(self) -> dict[str, Any]:
        """Expose submitted work and the identities of the kernel and head plan."""
        kernel = self._kernel
        return {
            "backend": "native_sparse_bf16",
            "sm": kernel.sm,
            "source_sha256": kernel.source_digest,
            "table_sha256": _TABLE_SHA256,
            "route": "mean",
            "summary": True,
            "tile_size": _TILE,
            "sparse_rows": kernel.sparse,
            "live_rows": kernel.rows,
            "workspace_bytes": kernel.size,
            "calls": kernel.calls,
        }
