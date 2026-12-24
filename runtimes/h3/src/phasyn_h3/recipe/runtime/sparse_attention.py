"""Run the native H3 sparse kernel after dense warm-up and restore the model on exit."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from typing import Any

from . import attn_hooks, pins
from .attn_rows import PackedRows
from .errors import UnsupportedCombination
from .fast_attention import FastAttention


PATCH_ID = "phasyn_sparse_v1"
_WHAT = "H3 內建稀疏注意力"
_MIN_NATIVE_ROWS = 1024
_PREFIX = "SPARSE_ATTN"
_DENSE_STEPS = 2
_PAI_STEPS = 8


class SparseAttention:
    """Keep early updates, the first block and trailing padding dense."""

    def __init__(
        self,
        model: Any,
        positive: Any,
        *,
        rows: PackedRows,
        steps: int,
        device: Any,
    ) -> None:
        """Validate the model layout before constructing the native backend."""
        import torch

        if steps != _PAI_STEPS or attn_hooks.parallel_sizes() != (1, 1, 1):
            raise UnsupportedCombination(
                "SPARSE_ATTN_LAYOUT", "內建稀疏注意力需要單卡 PAI 8 步"
            )
        self.steps = steps
        self.digests = pins.check("sparse_attention", what=_WHAT)
        self.attention = attn_hooks.dit_attention(model, prefix=_PREFIX, what=_WHAT)
        attn_hooks.check_branch(rows, positive, prefix=_PREFIX)
        attn_hooks.target_positions(positive, rows, prefix=_PREFIX)
        self.rows = rows
        self._step: int | None = None
        self._active = False
        self.counts = {"dense": 0, "native": 0, "padding": 0}
        self.fallback: dict[str, Any] | None = None
        self.backend: FastAttention | None = None
        target = rows.target_video
        if target.rows < _MIN_NATIVE_ROWS:
            self.fallback = {
                "reason": "target_too_small",
                "minimum_rows": _MIN_NATIVE_ROWS,
                "effective": "dense",
            }
            return
        first = self.attention[0]
        self.backend = FastAttention(
            grid=rows.grid,
            order=[*range(target.start, target.stop), *range(target.start)],
            device=torch.device(device),
            heads=int(first.num_heads),
            head_dim=int(first.head_dim),
            layers=len(self.attention),
            softmax_scale=float(first.softmax_scale),
        )

    def attend(  # noqa: PLR0913 - the attention core's own call signature
        self,
        layer: int,
        impl: Any,
        query: Any,
        key: Any,
        value: Any,
        *,
        cu_seqlens: Any,
        max_seqlen: int,
        cu_seqlens_host: tuple[int, ...] | None,
    ) -> Any:
        """Apply the selected schedule. Native CUDA errors always propagate to the actor."""
        step = self._step
        if step is None or step < _DENSE_STEPS or layer == 0 or self.backend is None:
            self.counts["dense"] += 1
            return impl.forward_varlen(
                query,
                key,
                value,
                cu_seqlens=cu_seqlens,
                max_seqlen=max_seqlen,
                cu_seqlens_host=cu_seqlens_host,
            )
        if int(query.shape[0]) != self.rows.seq_len:
            raise UnsupportedCombination(
                "SPARSE_ATTN_ROWS",
                f"blocks.{layer} 的 attention 有 {int(query.shape[0])} 列，預期 {self.rows.seq_len}",
            )
        out = self.backend.attend(query, key, value, layer=layer)
        if tuple(out.shape) != (self.rows.used, *query.shape[1:]):
            raise UnsupportedCombination(
                "SPARSE_ATTN_OUTPUT", "內建注意力後端回傳的形狀錯誤"
            )
        self.counts["native"] += 1
        return self._with_padding(impl, (query, key, value), out)

    def _with_padding(self, impl: Any, qkv: tuple[Any, Any, Any], out: Any) -> Any:
        """Keep padding in its own dense segment."""
        rows = self.rows
        if rows.seq_len == rows.used:
            return out
        import torch

        query, key, value = qkv
        if out.shape[0] == rows.used:
            packed = torch.empty_like(query)
            packed[: rows.used] = out
            out = packed
        pad = rows.seq_len - rows.used
        out[rows.used :] = impl.forward_varlen(
            query[rows.used :],
            key[rows.used :],
            value[rows.used :],
            cu_seqlens=torch.tensor([0, pad], dtype=torch.int32, device=query.device),
            max_seqlen=pad,
            cu_seqlens_host=(0, pad),
        )
        self.counts["padding"] += 1
        return out

    # ------------------------------------------------------------------ loop plumbing
    def wrap_forward(
        self, forward: Callable[[Any, dict[str, Any], int], Any]
    ) -> Callable[[Any, dict[str, Any], int], Any]:
        """The loop's ``model_forward`` with the update index the dense schedule reads."""

        def model_forward(model: Any, kwargs: dict[str, Any], step: int) -> Any:
            if not self._active:
                raise RuntimeError(
                    "SparseAttention.wrap_forward used outside SparseAttention.active()"
                )
            self._step = int(step)
            try:
                return forward(model, kwargs, step)
            finally:
                self._step = None

        return model_forward

    @contextlib.contextmanager
    def active(self) -> Iterator[SparseAttention]:
        """Swap every DiT block's attention impl for the session's proxy for one loop (always restored)."""
        with attn_hooks.installed(self.attention, self):
            try:
                self._active = True
                yield self
            finally:
                self._active = False
                self._step = None

    def report(self) -> dict[str, Any]:
        """Return deterministic activation and backend details for this invocation."""
        return {
            "patch": PATCH_ID,
            "dense_steps": _DENSE_STEPS,
            "dense_layers": [0],
            "rows": self.rows.as_dict(),
            "sparse_rows": self.rows.target_video.rows,
            "calls": dict(self.counts),
            "fallback": self.fallback,
            "backend": self.backend.summary() if self.backend else None,
            "dit_layers": len(self.attention),
            "loop_steps": self.steps,
            "source_sha256": dict(self.digests),
        }
