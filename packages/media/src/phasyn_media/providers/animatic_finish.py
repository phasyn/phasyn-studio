"""Optional soft backgrounds on a frozen, color animatic, before deriving H3 endpoints."""

from __future__ import annotations

import json
import shutil
from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass
from itertools import pairwise
from threading import Lock
from typing import TYPE_CHECKING, Any

import numpy as np
from phasyn_components.errors import ComponentError
from PIL import Image

from ..cel_finish import ColorSmoothing, finish_cel, matte_supported
from ..files import file_sha256
from ..isnet import MODEL_SHA256
from .animatic_frames import FRAME_BYTES, MAX_BYTES
from .animatic_matte import predict_matte, retry_matte


if TYPE_CHECKING:
    from pathlib import Path

    from phasyn_components.provider import RunContext

    from .animatic_frames import Animation


# Radius is in pixels at a long edge of 1280. Keep this recipe in exported evidence.
RECIPE = {"amount": 0.86, "radius": 2.5, "grain": 0.70}
MAX_GAP = 2
MAX_CACHED_DRAWINGS = 256


@dataclass(frozen=True, slots=True)
class _Drawing:
    png: bytes
    raw: np.ndarray

    @property
    def size(self) -> int:
        return len(self.png) + self.raw.nbytes


class DrawingCache:
    """Share only independent drawings for the lifetime of one loaded segmenter."""

    def __init__(self, limit: int = 32 * 1024 * 1024) -> None:
        """Limit the combined size of finished images and raw mattes in bytes."""
        self._lock = Lock()
        self._items: OrderedDict[tuple[str, str], _Drawing] = OrderedDict()
        self._limit = limit
        self._used = 0

    def get(self, key: tuple[str, str]) -> _Drawing | None:
        """Return the drawing for this source digest and finish recipe, if present."""
        with self._lock:
            hit = self._items.get(key)
            if hit is not None:
                self._items.move_to_end(key)
            return hit

    def put(self, key: tuple[str, str], drawing: _Drawing, requested: set[str]) -> None:
        """Cache an independent drawing without evicting others needed in this pass."""
        if drawing.size > self._limit:
            return
        with self._lock:
            if key in self._items:
                return
            while (
                self._used + drawing.size > self._limit
                or len(self._items) >= MAX_CACHED_DRAWINGS
            ):
                # A sequential scan of a slightly oversized shot can evict every
                # upcoming hit. Keep the drawings requested by this pass.
                victim = next(
                    (
                        old
                        for old in self._items
                        if old[1] != key[1] or old[0] not in requested
                    ),
                    None,
                )
                if victim is None:
                    return
                self._used -= self._items.pop(victim).size
            self._items[key] = drawing
            self._used += drawing.size


def _opaque(src: Path) -> Image.Image | None:
    try:
        with Image.open(src, formats=["PNG"]) as original:
            if original.mode == "RGBA" and original.getchannel("A").getextrema() != (
                255,
                255,
            ):
                return None
            return original.convert("RGB")
    except (OSError, ValueError) as exc:
        raise ComponentError("MEDIA_INCOMPLETE", "預演畫格無法解碼。") from exc


@dataclass(slots=True)
class _DrawingWriter:
    smoothing: ColorSmoothing | None
    cache: DrawingCache | None
    requested: set[str]
    budget: int = MAX_BYTES

    def prepare(
        self,
        session: Any,
        original: Path,
        target: Path,
        count: int,
        key: tuple[str, str],
    ) -> tuple[np.ndarray, bool] | None:
        cached = self.cache.get(key) if self.cache is not None else None
        if cached is not None:
            self.reserve(len(cached.png), count)
            target.write_bytes(cached.png)
            return cached.raw, True
        image = _opaque(original)
        if image is None:
            return None
        raw = predict_matte(session, np.asarray(image))
        matte = Image.fromarray(raw)
        if not matte_supported(matte):
            return raw, False
        self.save(image, matte, target, count)
        if self.cache is not None:
            # A retry depends on the neighboring exposures and must never enter here.
            self.cache.put(key, _Drawing(target.read_bytes(), raw), self.requested)
        return raw, True

    def save(
        self, image: Image.Image, matte: Image.Image, dst: Path, count: int
    ) -> None:
        result = finish_cel(image, matte, **RECIPE)
        if self.smoothing:
            result = self.smoothing.apply(result)
        result.save(dst, format="PNG", compress_level=2)
        self.reserve(dst.stat().st_size, count)

    def reserve(self, size: int, count: int) -> None:
        if size > FRAME_BYTES or size * count > self.budget:
            raise ComponentError("INPUT_TOO_LARGE", "柔化後的預演超出畫格容量。")
        self.budget -= size * count

    def settings(self) -> dict[str, Any]:
        evidence = {"model_sha256": MODEL_SHA256, **RECIPE}
        if self.smoothing:
            return {**evidence, "version": 3, "smoothing": asdict(self.smoothing)}
        return {**evidence, "version": 1}


def _timeline(
    ctx: RunContext, folder: Path, clip: Animation
) -> tuple[list[int], dict[int, str]]:
    """Map each exposure to the first occurrence of the exact drawing."""
    if clip.header["depth"]:
        raise ComponentError("INVALID_ARGUMENT", "深度圖不能套用原畫柔化。")
    seen: dict[str, int] = {}
    frames = []
    for index in range(clip.count):
        ctx.check_cancelled()
        digest, _ = file_sha256(folder / f"{index:06d}.png", cancel=ctx.cancel_token)
        frames.append(seen.setdefault(digest, index))
    return frames, {index: digest for digest, index in seen.items()}


def finish_board(
    ctx: RunContext,
    clip: Animation,
    folder: Path,
    session: Any,
    cache: DrawingCache | None = None,
) -> dict[str, Any]:
    """Prepare distinct drawings. Publish the same finish for the whole shot or none."""
    frames, digests = _timeline(ctx, folder, clip)
    stage = folder / "finish"
    stage.mkdir()
    counts = Counter(frames)
    # A repeated pose after a cut can have two different sets of neighbors.
    # Normal segmentation still happens once, but don't infer across such a loop.
    linear = all(a <= b for a, b in pairwise(frames))
    writer = _DrawingWriter(
        ColorSmoothing() if ctx.parameters.get("cel_smooth") is True else None,
        cache,
        set(digests.values()),
    )
    start = clip.header["start"]
    evidence = writer.settings()
    recipe = json.dumps(evidence, sort_keys=True)
    previous: tuple[int, np.ndarray] | None = None
    pending: dict[int, np.ndarray] = {}
    recovered: list[dict[str, Any]] = []
    missing = 0
    for evaluated, (index, count) in enumerate(counts.items(), 1):
        ctx.check_cancelled()
        original = folder / f"{index:06d}.png"
        skip = dict(
            evidence,
            applied=False,
            reason="insufficient_foreground",
            frame=start + index,
            evaluated=evaluated,
        )
        detection = writer.prepare(
            session, original, stage / original.name, count, (digests[index], recipe)
        )
        if detection is None:
            return {**skip, "reason": "transparent"}
        raw, supported = detection
        if not supported:
            missing += count
            if (
                not linear
                or previous is None
                or evaluated == len(counts)
                or len(pending) >= MAX_GAP
                or 4 * missing > clip.count
                or 4 * (len(recovered) + len(pending) + 1) > len(counts)
            ):
                return skip
            pending[index] = raw
            continue
        if previous is not None and pending:
            left, before = previous
            for frame, weak in pending.items():
                name = f"{frame:06d}.png"
                source = _opaque(folder / name)
                if source is None:
                    return {**skip, "reason": "transparent", "frame": start + frame}
                result = retry_matte(ctx, session, source, weak, (before, raw))
                if result is None:
                    return {**skip, "frame": start + frame}
                guard, angles = result
                writer.save(source, guard, stage / name, counts[frame])
                recovered.append(
                    {
                        "frame": start + frame,
                        "exposures": counts[frame],
                        "before": start + left + counts[left] - 1,
                        "after": start + index,
                        "angles": angles,
                    }
                )
            pending.clear()
        previous = index, raw
    if recovered:
        evidence.update(version=max(evidence["version"], 2), recovered=recovered)
    _publish(ctx, folder, frames)
    return {**evidence, "applied": True, "evaluated": len(counts)}


def _publish(ctx: RunContext, folder: Path, frames: list[int]) -> None:
    # Only replace temporary files derived from the verified bundle.
    for index, source_frame in enumerate(frames):
        ctx.check_cancelled()
        shutil.copyfile(
            folder / "finish" / f"{source_frame:06d}.png",
            folder / f"{index:06d}.png",
        )
