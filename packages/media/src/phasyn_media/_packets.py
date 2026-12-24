"""Packet clocks shared by bounded source windows and the final file scan."""

from __future__ import annotations

from collections.abc import Iterator
from fractions import Fraction
from typing import NamedTuple

from .errors import MediaError


_TAIL = ":packet_side_data=discard_padding"
WINDOW_ENTRIES = f"packet=stream_index,pts,duration{_TAIL}"
SCAN_ENTRIES = f"packet=stream_index,pts,dts,duration{_TAIL}"


class Packet(NamedTuple):
    """Container timestamps in stream ticks, trailing decoder padding in samples."""

    stream_index: int
    pts: int | None
    dts: int | None
    duration: int
    discard_padding: int

    def end_ticks(self, samples_per_tick: Fraction | None) -> int | Fraction:
        """Exclude only explicit trailing padding. Stream start already accounts for priming."""
        if self.pts is None:
            raise ValueError("a packet without a timestamp has no presentation end")
        duration = max(self.duration, 0)
        if not self.discard_padding or not samples_per_tick:
            return self.pts + duration
        audible = duration - self.discard_padding / samples_per_tick
        return self.pts + audible if audible > 0 else self.pts


def _integer(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def compact_packet(line: str) -> Packet | None:
    """Accept both bare and section-qualified keys from ffprobe's compact writer."""
    fields = {}
    for field in line.strip().split("|"):
        name, sep, value = field.partition("=")
        if sep:
            fields[name.rpartition(":")[2]] = value
    index = _integer(fields.get("stream_index"))
    if index is None:
        return None
    return Packet(
        index,
        _integer(fields.get("pts")),
        _integer(fields.get("dts")),
        _integer(fields.get("duration")) or 0,
        max(0, _integer(fields.get("discard_padding")) or 0),
    )


def window_packets(text: str, *, limit: int) -> Iterator[Packet]:
    """Yield packets from a source window under its independent packet limit."""
    count = 0
    for line in text.splitlines():
        packet = compact_packet(line)
        if packet is None:
            continue
        count += 1
        if count > limit:
            raise MediaError("RESOURCE_EXHAUSTED", "片段範圍的 packet 數量超過掃描上限")
        yield packet
