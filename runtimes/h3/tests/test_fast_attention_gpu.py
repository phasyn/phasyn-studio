"""Numerical checks of the packaged CUDA attention with synthetic inputs."""

from __future__ import annotations

import math
from typing import Any

import pytest

from phasyn_h3.recipe.runtime.errors import UnsupportedCombination
from phasyn_h3.recipe.runtime.fast_attention import FastAttention


pytestmark = pytest.mark.gpu
_GRID = (5, 13, 17)
_VIDEO = math.prod(_GRID)
_CONTEXT = 77
_LIVE = _VIDEO + _CONTEXT
_HEADS = 56
_DIM = 128
_LAYER = 11


def _dense(torch: Any, q: Any, k: Any, v: Any) -> Any:
    # PyTorch's independent reference evaluates the actual packed order.
    inputs = [x[:_LIVE].transpose(0, 1).unsqueeze(0) for x in (q, k, v)]
    y = torch.nn.functional.scaled_dot_product_attention(*inputs)
    return y.squeeze(0).transpose(0, 1)


def _relative(torch: Any, actual: Any, expected: Any) -> float:
    norm = torch.linalg.vector_norm
    return float(norm(actual.float() - expected.float()) / norm(expected.float()))


def test_mapped_sparse_and_dense_tail_tiles() -> None:
    """Check summaries, row scattering and exact top-k on a non-aligned sequence."""
    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available() or torch.cuda.get_device_capability()[0] < 8:
        pytest.skip("需要支援 BF16 的 CUDA 裝置")
    device = torch.device("cuda", torch.cuda.current_device())
    rng = torch.Generator(device=device).manual_seed(1213)
    packed = torch.randn(
        (_LIVE + 7, 3, _HEADS, _DIM),
        device=device,
        dtype=torch.bfloat16,
        generator=rng,
    )
    packed[_LIVE:].fill_(float("nan"))
    q, k, v = packed.unbind(1)
    order = [*range(_CONTEXT, _LIVE), *range(_CONTEXT)]
    backend = FastAttention(
        grid=_GRID,
        order=order,
        device=device,
        heads=_HEADS,
        head_dim=_DIM,
        layers=50,
        softmax_scale=1 / math.sqrt(_DIM),
    )
    kernel = backend._kernel
    workspace = kernel.workspace.data_ptr()
    assert kernel.plan[_LAYER, :, 24:32].tolist() == [
        [1, 0, 0, 0, 0, 1, 2, 0],
        [5, 4, 3, 4, 6, 2, 3, 2],
    ]

    # At the head anchor, a tile summary should reproduce the probability
    # mass and output of its individual keys, even with distinct KV rows.
    anchor_q = q.clone()
    anchor_q[_CONTEXT:_LIVE].copy_(q[_CONTEXT])
    anchored = backend.attend(anchor_q, k, v, layer=_LAYER)
    assert anchored.shape == (_LIVE, _HEADS, _DIM)
    assert torch.isfinite(anchored).all()
    assert _relative(torch, anchored, _dense(torch, anchor_q, k, v)) < 0.01

    # Random queries expose the approximation in video rows only. Context
    # remains dense, and the NaNs in the padding must never contribute.
    sparse = backend.attend(q, k, v, layer=_LAYER)
    reference = _dense(torch, q, k, v)
    assert torch.isfinite(sparse).all()
    assert _relative(torch, sparse[:_CONTEXT], reference[:_CONTEXT]) < 0.01
    assert _relative(torch, sparse[_CONTEXT:], reference[_CONTEXT:]) > 0.01

    # Force all video tiles exact only in this test. Reuse the same workspace
    # from a different stream, including both incomplete final tiles.
    kernel.plan[_LAYER, 1].fill_(math.ceil(_VIDEO / 64))
    worker = torch.cuda.Stream(device=device)
    with torch.cuda.stream(worker):
        exact = backend.attend(q, k, v, layer=_LAYER)
    worker.synchronize()
    assert _relative(torch, exact, reference) < 0.01
    assert kernel.workspace.data_ptr() == workspace
    with pytest.raises(UnsupportedCombination, match="BF16"):
        backend.attend(q.float(), k, v, layer=_LAYER)
    assert backend.summary()["calls"] == 3
