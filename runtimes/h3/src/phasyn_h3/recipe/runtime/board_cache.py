"""Keep a small set of encoded exposure strips inside the running video encoder."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BoardKey:
    """Inputs to the visual encoder only. A new plan still publishes its own bundle."""

    component: str
    model: str
    normalization: str
    frames_per_pass: int | None
    precision: str
    shape: tuple[int, ...]
    pixels: bytes


class BoardCache:
    """Bounded CPU tensors, owned by one provider. Never retain source images or a GPU view."""

    def __init__(self, budget: int = 32 * 1024 * 1024) -> None:
        """Limit the combined size of stored tensors, in bytes."""
        self.budget = budget
        self._entries: OrderedDict[BoardKey, tuple[Any, int]] = OrderedDict()
        self._bytes = 0

    def get(self, key: BoardKey) -> Any | None:
        """Copy a matching strip without sharing storage with its next user."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        self._entries.move_to_end(key)
        return entry[0].clone()

    def remember(self, key: BoardKey, wire: Any) -> None:
        """Keep a private CPU copy and discard the least recently used strips first."""
        size = int(wire.numel() * wire.element_size())
        if wire.device.type != "cpu" or size <= 0 or size > self.budget:
            return
        copy = wire.detach().clone()
        previous = self._entries.pop(key, None)
        if previous is not None:
            self._bytes -= previous[1]
        while self._bytes + size > self.budget:
            self._bytes -= self._entries.popitem(last=False)[1][1]
        self._entries[key] = (copy, size)
        self._bytes += size

    def clear(self) -> None:
        """Release strips on component eviction and shutdown."""
        self._entries.clear()
        self._bytes = 0
