"""Shared plumbing of the native attention session (torch; actor only, imported lazily by ``stages/denoise_av``).

``MiniMaxH3Attention.forward`` hands the post-QK-norm, post-RoPE q/k/v of the whole packed sequence (``[S, H, D]``,
SP = 1) to ``self._attention_impl.forward_varlen`` inside ``_minimax_h3_attention_core_impl`` for every dense backend
(``minimax_h3.py:927-934``), and ``out_proj`` follows. A sparse attention session swaps each DiT block's
``_attention_impl`` for an :class:`ImplProxy` for the duration of one denoise loop (:func:`installed`), always puts
the original back (also on failure), and sees every attention call of the loop as
``session.attend(layer, impl, q, k, v, cu_seqlens=..., max_seqlen=..., cu_seqlens_host=...)``. The token refiner
keeps its own impl. Only one session may override an implementation at a time.
"""

from __future__ import annotations

import contextlib
import importlib
import re
from collections.abc import Iterator, Sequence
from typing import Any, Protocol, TypedDict, Unpack

from ._arguments import validate_keywords
from .attn_rows import PackedRows
from .errors import UnsupportedCombination


_DIT_MODULE = "sglang.multimodal_gen.runtime.models.dits.minimax_h3"
_LAYER_RE = re.compile(r"blocks\.(\d+)\.attn")
# backends whose attention core does not hand the whole packed q/k/v to forward_varlen
_NOT_DENSE = ("SUBBLOCK_SPARSE_ATTN", "VIDEO_SPARSE_ATTN_H3", "HYBRID_WINDOW_ATTN_H3")


class _AttentionLengthsRequired(TypedDict):
    cu_seqlens: Any
    max_seqlen: int


class _AttentionLengths(_AttentionLengthsRequired, total=False):
    cu_seqlens_host: tuple[int, ...] | None


class AttentionSession(Protocol):
    """What :class:`ImplProxy` forwards every DiT attention call to."""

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
        """Return the attention output ``[S, H, D]`` of one DiT block."""


class ImplProxy:
    """Stands in for one DiT block's ``_attention_impl``: only ``forward_varlen`` goes through the session."""

    __slots__ = ("_phasyn_impl", "_phasyn_layer", "_phasyn_session")

    def __init__(self, session: AttentionSession, layer: int, impl: Any) -> None:
        """Stand in for ``impl`` of block ``layer``, forwarding its attention calls to ``session``."""
        self._phasyn_session = session
        self._phasyn_layer = layer
        self._phasyn_impl = impl

    def forward_varlen(
        self, query: Any, key: Any, value: Any, **arguments: Unpack[_AttentionLengths]
    ) -> Any:
        """Run the session's attention for this block."""
        validate_keywords(arguments, _AttentionLengths)
        return self._phasyn_session.attend(
            self._phasyn_layer,
            self._phasyn_impl,
            query,
            key,
            value,
            cu_seqlens=arguments["cu_seqlens"],
            max_seqlen=arguments["max_seqlen"],
            cu_seqlens_host=arguments.get("cu_seqlens_host"),
        )

    def __getattr__(self, name: str) -> Any:
        """Every other attribute is the real impl's."""
        if name.startswith("_phasyn_"):
            raise AttributeError(name)
        return getattr(self._phasyn_impl, name)


def _reject(reason: str, message: str, **kwargs: Any) -> UnsupportedCombination:
    return UnsupportedCombination(reason, message, **kwargs)


def backend_name(attention: Any) -> str:
    """The bound SGLang attention backend's enum name."""
    enum = getattr(attention, "_attention_backend_enum", None)
    return str(getattr(enum, "name", enum))


def dit_attention(model: Any, *, prefix: str, what: str) -> list[Any]:
    """Every DiT block's ``MiniMaxH3Attention`` with a dense backend bound (refused otherwise)."""
    mh = importlib.import_module(_DIT_MODULE)
    if not isinstance(model, mh.MiniMaxH3DiTModel):
        raise _reject(
            f"{prefix}_MODEL_UNSUPPORTED",
            f"{what} 只支援 MiniMaxH3DiTModel，收到 {type(model).__name__}",
        )
    if hasattr(model, "_sglang_cache_dit_adapter"):
        raise _reject(
            f"{prefix}_MODEL_UNSUPPORTED",
            f"Cache-DiT 掛載中（block stack 被替換），{what} 不適用",
        )
    out = []
    for index, block in enumerate(model.blocks):
        attn = getattr(block, "attn", None)
        if not isinstance(block, mh.MiniMaxH3DiTBlock) or not isinstance(
            attn, mh.MiniMaxH3Attention
        ):
            raise _reject(
                f"{prefix}_MODEL_UNSUPPORTED",
                f"DiT blocks.{index} 不是 MiniMaxH3DiTBlock",
            )
        if (
            _LAYER_RE.fullmatch(str(attn.prefix)) is None
            or attn.prefix != f"blocks.{index}.attn"
        ):
            raise _reject(
                f"{prefix}_MODEL_UNSUPPORTED",
                f"blocks.{index} 的 attention prefix 是 {attn.prefix}",
            )
        name = backend_name(attn)
        if (
            attn.hybrid is not None
            or attn._attention_impl is None
            or name in _NOT_DENSE
        ):
            raise _reject(
                f"{prefix}_ATTENTION_UNSUPPORTED",
                f"blocks.{index} 綁定 {name}；{what} 只接手 dense attention（尚未綁定或 hybrid／稀疏後端不支援）",
                actual=name,
            )
        if hasattr(attn._attention_impl, "_phasyn_impl"):
            raise _reject(
                f"{prefix}_ATTENTION_UNSUPPORTED",
                f"blocks.{index} 的 attention 已被另一個 session 接手；{what} 不疊加",
            )
        out.append(attn)
    if not out:
        raise _reject(f"{prefix}_MODEL_UNSUPPORTED", "DiT 沒有 block")
    return out


def parallel_sizes() -> tuple[int, int, int]:
    """(TP, Ulysses, Ring) world sizes of this process."""
    from sglang.multimodal_gen.runtime.distributed import get_tp_world_size  # type: ignore[import-untyped]
    from sglang.multimodal_gen.runtime.distributed.parallel_state import (  # type: ignore[import-untyped]
        get_ring_ctx,
        get_ulysses_ctx,
    )

    return (int(get_tp_world_size()), int(get_ulysses_ctx()[0]), int(get_ring_ctx()[0]))


@contextlib.contextmanager
def installed(attention: Sequence[Any], session: AttentionSession) -> Iterator[None]:
    """Swap every given block's attention impl for a proxy of ``session`` (always restored)."""
    done: list[tuple[Any, Any]] = []
    try:
        for layer, attn in enumerate(attention):
            impl = attn._attention_impl
            attn._attention_impl = ImplProxy(session, layer, impl)
            done.append((attn, impl))
        yield
    finally:
        for attn, impl in done:
            attn._attention_impl = impl


def check_branch(rows: PackedRows, positive: Any, *, prefix: str) -> None:
    """The row spans must be the branch the loop runs (sizes, live rows, target video rows)."""
    import torch

    sk = positive.static_kwargs
    cu = tuple(int(x) for x in sk["packed_seq_params"]["cu_seqlens_q_host"])
    text_len = int(sk["text_pos_info"]["position_ids"].numel())
    target = positive.img_target_seq_idx.view(-1).long().cpu()
    span = rows.target_video
    expected = torch.arange(span.start, span.stop, dtype=torch.long)
    if (
        int(positive.seq_len) != rows.seq_len
        or cu != (0, rows.used, rows.seq_len)
        or text_len != rows.text_len
        or target.shape != expected.shape
        or not bool(torch.equal(target, expected))
    ):
        raise _reject(
            f"{prefix}_LAYOUT",
            f"packed 版面與 branch 不符（seq {int(positive.seq_len)}／{rows.seq_len}、cu {cu}、text {text_len}／"
            f"{rows.text_len}、目標影片列 {int(target.numel())}／{span.rows}）",
        )


def target_positions(positive: Any, rows: PackedRows, *, prefix: str) -> Any:
    """``[V, 3]`` (t, h, w) positions of the target video rows, checked frame-major raster."""
    import torch

    span = rows.target_video
    ids = positive.static_kwargs["img_position_ids"]
    pos = ids.view(-1, 3)[span.start : span.stop].to("cpu", torch.float64)
    t, h, w = rows.grid
    grid = pos.view(t, h * w, 3)
    if (
        not bool((grid[:, :, 0] == grid[:, :1, 0]).all())
        or not bool((grid[1:, 0, 0] > grid[:-1, 0, 0]).all())
        or not bool((grid[:, :, 1:] == grid[:1, :, 1:]).all())
    ):
        raise _reject(f"{prefix}_LAYOUT", "目標影片列不是逐格（frame-major）排列")
    return pos


__all__ = [
    "AttentionSession",
    "ImplProxy",
    "backend_name",
    "check_branch",
    "dit_attention",
    "installed",
    "parallel_sizes",
    "target_positions",
]
