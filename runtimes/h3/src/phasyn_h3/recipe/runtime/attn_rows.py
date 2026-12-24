"""Where each kind of row sits in an H3 packed sequence (torch-free).

Both pinned layout builders (``S/packed_sequence.py`` ``minimax_h3_packed_sequence`` and
``minimax_h3_packed_sequence_ref2va_blocks``) pack one denoise branch as::

    text | condition blocks (packing order) | target audio | target video (frame-major) | padding

and describe the condition blocks in ``stream_layout``: ``cond_event_orders`` lists them in packing order
(``("imgvid", j)`` → ``cond_image_shapes[j]`` = (T, H/2, W/2) with role ``cond_image_roles[j]``; ``("audio", i)``
→ ``cond_audio_stream_lens[i]`` rows), ``target_shape`` is the target video's (T, H/2, W/2). The roles are
``joint_cube`` (an FL2VA keyframe on the target timeline), ``dense_prefix`` (a Ref2VA reference image) and
``independent_cube`` (a Ref2VA reference video). The target video rows are ``T * (H/2) * (W/2)`` rows in
frame-major raster order (``video_g = g[video_sl].view(latent_t, frame_rows, 3)``), the target audio rows are
the live rows left between the last condition block and the target video.

The sparse attention backend uses the target video grid and the live row count.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .errors import UnsupportedCombination


KINDS = (
    "text",
    "keyframe",
    "ref_image",
    "ref_video",
    "ref_audio",
    "target_audio",
    "target_video",
    "padding",
)
_ROLE_KIND = {
    "joint_cube": "keyframe",
    "dense_prefix": "ref_image",
    "independent_cube": "ref_video",
}
_GRID_RANK = 3


def _reject(message: str) -> UnsupportedCombination:
    return UnsupportedCombination("PACKED_ROWS_LAYOUT", message)


@dataclass(frozen=True)
class RowSpan:
    """One contiguous run of packed rows of one kind; ``grid`` is (T, H, W) patches for visual spans."""

    kind: str
    start: int
    stop: int
    grid: tuple[int, int, int] | None = None

    @property
    def rows(self) -> int:
        """Return the number of rows in the span."""
        return self.stop - self.start

    def as_dict(self) -> dict[str, Any]:
        """Serialize the span."""
        return {
            "kind": self.kind,
            "rows": [self.start, self.stop],
            **({} if self.grid is None else {"grid": list(self.grid)}),
        }


@dataclass(frozen=True)
class PackedRows:
    """The row spans of one packed branch (padding included, in row order)."""

    seq_len: int
    used: int
    text_len: int
    spans: tuple[RowSpan, ...]

    def of(self, *kinds: str) -> tuple[RowSpan, ...]:
        """The spans of the given kinds, in row order."""
        unknown = sorted(set(kinds) - set(KINDS))
        if unknown:
            raise ValueError(f"unknown row kinds {unknown}")
        return tuple(span for span in self.spans if span.kind in kinds)

    def count(self, *kinds: str) -> int:
        """Rows of the given kinds."""
        return sum(span.rows for span in self.of(*kinds))

    @property
    def target_video(self) -> RowSpan:
        """The target video span (always present, the last live span)."""
        return self.of("target_video")[0]

    @property
    def grid(self) -> tuple[int, int, int]:
        """(latent frames, patch rows, patch columns) of the target video."""
        grid = self.target_video.grid
        if grid is None:  # pragma: no cover - packed_rows always sets it
            raise _reject("target video span has no grid")
        return grid

    @property
    def frame_rows(self) -> int:
        """Rows (patches) per latent frame of the target video."""
        _t, h, w = self.grid
        return h * w

    def as_dict(self) -> dict[str, Any]:
        """Serialize the layout (counts per kind and the target grid)."""
        return {
            "seq_len": self.seq_len,
            "used": self.used,
            "text": self.text_len,
            "rows": {kind: self.count(kind) for kind in KINDS if self.count(kind)},
            "target_grid": list(self.grid),
        }


def _shape(raw: Any, path: str) -> tuple[int, int, int]:
    if (
        not isinstance(raw, Sequence)
        or isinstance(raw, str | bytes)
        or len(raw) != _GRID_RANK
        or any(isinstance(d, bool) or not isinstance(d, int) or d < 1 for d in raw)
    ):
        raise _reject(f"{path} 必須是三個正整數 (T, H, W)，收到 {raw!r}")
    return (int(raw[0]), int(raw[1]), int(raw[2]))


def _event(raw: Any, seen: set[tuple[str, int]]) -> tuple[str, int]:
    """One ``cond_event_orders`` entry: ``("imgvid" | "audio", index)``, each block once."""
    if (
        not isinstance(raw, Sequence)
        or isinstance(raw, str | bytes)
        or len(raw) != 2  # noqa: PLR2004 - (stream, index) pairs
        or raw[0] not in ("imgvid", "audio")
    ):
        raise _reject(f"cond_event_orders 有不認得的項目 {raw!r}")
    event = (str(raw[0]), int(raw[1]))
    if event in seen:
        raise _reject(f"cond_event_orders 重複 {raw!r}")
    seen.add(event)
    return event


def _condition_spans(
    start: int, stream_layout: Mapping[str, Any]
) -> tuple[list[RowSpan], int]:
    """The condition block spans from row ``start`` on, in ``cond_event_orders``; and the row after them."""
    shapes = list(stream_layout.get("cond_image_shapes") or ())
    roles = list(stream_layout.get("cond_image_roles") or ())
    audio = list(stream_layout.get("cond_audio_stream_lens") or ())
    if len(roles) != len(shapes):
        raise _reject(
            f"cond_image_roles {len(roles)} 與 cond_image_shapes {len(shapes)} 數量不同"
        )
    spans: list[RowSpan] = []
    cursor = int(start)
    seen: set[tuple[str, int]] = set()
    for raw in stream_layout.get("cond_event_orders") or ():
        stream, index = _event(raw, seen)
        sizes = shapes if stream == "imgvid" else audio
        if not 0 <= index < len(sizes):
            raise _reject(f"{stream} 事件 {index} 超出條件區塊表")
        if stream == "imgvid":
            grid = _shape(shapes[index], f"cond_image_shapes[{index}]")
            kind = _ROLE_KIND.get(str(roles[index]))
            if kind is None:
                raise _reject(f"不認得的條件影像角色 {roles[index]!r}")
            rows = math.prod(grid)
            spans.append(RowSpan(kind, cursor, cursor + rows, grid))
        else:
            rows = int(audio[index])
            if rows < 0:
                raise _reject(f"cond_audio_stream_lens[{index}] 不可為負")
            if rows:
                spans.append(RowSpan("ref_audio", cursor, cursor + rows))
        cursor += rows
    if len(seen) != len(shapes) + len(audio):
        raise _reject("cond_event_orders 沒有涵蓋每個條件區塊")
    return spans, cursor


def packed_rows(
    *, seq_len: int, used: int, text_len: int, stream_layout: Mapping[str, Any]
) -> PackedRows:
    """The spans of a packed branch from its builder's ``stream_layout`` (refused when they do not add up)."""
    if not 0 < int(text_len) <= int(used) <= int(seq_len):
        raise _reject(f"text {text_len} ≤ used {used} ≤ seq_len {seq_len} 不成立")
    condition, cursor = _condition_spans(int(text_len), stream_layout)
    spans = [RowSpan("text", 0, int(text_len)), *condition]
    target = _shape(stream_layout.get("target_shape"), "target_shape")
    video_rows = math.prod(target)
    audio_rows = int(used) - cursor - video_rows
    if audio_rows < 0 or audio_rows % 2:
        raise _reject(
            f"目標聲音列數 {audio_rows} 不合理（used {used}、條件到 {cursor}、目標影片 {video_rows}）"
        )
    if audio_rows:
        spans.append(RowSpan("target_audio", cursor, cursor + audio_rows))
    spans.append(RowSpan("target_video", int(used) - video_rows, int(used), target))
    if int(seq_len) > int(used):
        spans.append(RowSpan("padding", int(used), int(seq_len)))
    return PackedRows(int(seq_len), int(used), int(text_len), tuple(spans))


__all__ = ["KINDS", "PackedRows", "RowSpan", "packed_rows"]
