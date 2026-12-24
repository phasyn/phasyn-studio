"""Retry segmentation at right angles on short, bounded gaps. Never rotate the artwork."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image

from ..isnet import predict


if TYPE_CHECKING:
    from phasyn_components.provider import RunContext


# Only an original detection on each side can confirm a retry.
MIN_NEIGHBOR_IOU = 0.38
MIN_VOTE_IOU = 0.72
MAX_COVERAGE = 0.85
MIN_COVERAGE = 0.025
FOREGROUND = 128


def predict_matte(session: Any, pixels: np.ndarray) -> np.ndarray:
    """Return the unpadded confidence map at the segmenter's working resolution."""
    probabilities, box = predict(session, pixels)
    field = probabilities[
        box.top : box.top + box.height, box.left : box.left + box.width
    ]
    return np.rint(field * 255).astype(np.uint8)


def _overlap(a: np.ndarray, b: np.ndarray) -> float:
    left, right = a >= FOREGROUND, b >= FOREGROUND
    return int(np.count_nonzero(left & right)) / max(
        1, int(np.count_nonzero(left | right))
    )


def retry_matte(
    ctx: RunContext,
    session: Any,
    image: Image.Image,
    original: np.ndarray,
    neighbors: tuple[np.ndarray, np.ndarray],
) -> tuple[Image.Image, list[int]] | None:
    """Choose a consistent silhouette using the same drawing and its two real neighbors."""
    votes: list[np.ndarray] = []
    angles: list[int] = []
    pixels = np.asarray(image)
    for turns in (1, 2, 3):
        ctx.check_cancelled()
        view = np.ascontiguousarray(np.rot90(pixels, turns))
        candidate = np.rot90(predict_matte(session, view), -turns)
        if candidate.shape != original.shape:
            return None
        if not MIN_COVERAGE <= float(np.mean(candidate >= FOREGROUND)) <= MAX_COVERAGE:
            continue
        if (
            min(_overlap(candidate, neighbor) for neighbor in neighbors)
            < MIN_NEIGHBOR_IOU
        ):
            continue
        if any(_overlap(candidate, vote) < MIN_VOTE_IOU for vote in votes):
            return None
        votes.append(candidate)
        angles.append(turns * 90)
    if not votes:
        return None
    # Protect faint edges and the part shared by both neighbors. No color is borrowed.
    guard = np.maximum(original, np.minimum(*neighbors))
    for vote in votes:
        np.maximum(guard, vote, out=guard)
    return Image.fromarray(guard), angles
