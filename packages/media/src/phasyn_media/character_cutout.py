"""Character masks and white-background cutouts for LoRA reference stills (numpy and Pillow; the model runs elsewhere).

The mask model is ISNet for anime characters (``isnetis.onnx``): a 1024x1024 RGB input in [0, 1], the picture's long
side scaled to 1024 and centred on black, one probability map out. :func:`model_input` and :func:`mask_from_output`
are that geometry; :func:`keep_components` drops specks; :func:`cutout_problem` says why a mask makes no reference
(no character, or one cut by the frame) and :func:`cutout_on_white` lays the character out like a reference sheet.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


MODEL_SIZE = 1024
THRESHOLD = 0.5
# connected regions under this share of the picture are specks (found on a quarter-size grid)
MIN_COMPONENT = 0.005
COMPONENT_STRIDE = 4
# a usable mask covers at least this share of the picture, and at most this share of its outline lies on the
# left, right or bottom border (a body cut by the frame; the top is allowed for hair and heads in tall shots)
CUTOUT_MIN_SHARE = 0.02
CUTOUT_EDGE_SHARE = 0.25
CUTOUT_MARGIN = 0.06
CUTOUT_WIDTH, CUTOUT_HEIGHT = 768, 1024


@dataclass(frozen=True)
class Letterbox:
    """Where the scaled picture sits in the square model input."""

    height: int
    width: int
    top: int
    left: int


def model_input(image: np.ndarray) -> tuple[np.ndarray, Letterbox]:
    """``image`` [H, W, 3] uint8 -> the model's [1, 3, 1024, 1024] float32 input and its placement."""
    from PIL import Image  # noqa: PLC0415 - optional image runtime

    h0, w0 = image.shape[:2]
    scale = MODEL_SIZE / max(h0, w0)
    h, w = round(h0 * scale), round(w0 * scale)
    box = Letterbox(h, w, (MODEL_SIZE - h) // 2, (MODEL_SIZE - w) // 2)
    x = np.zeros((MODEL_SIZE, MODEL_SIZE, 3), dtype=np.float32)
    scaled = Image.fromarray(image).resize((w, h), Image.Resampling.BILINEAR)
    x[box.top : box.top + h, box.left : box.left + w] = (
        np.asarray(scaled, dtype=np.float32) / 255.0
    )
    return x.transpose(2, 0, 1)[None], box


def mask_from_output(
    prob: np.ndarray, box: Letterbox, shape: tuple[int, int]
) -> np.ndarray:
    """The model's [1024, 1024] probabilities -> a boolean mask of the picture's ``shape`` (H, W)."""
    from PIL import Image  # noqa: PLC0415 - optional image runtime

    crop = prob[box.top : box.top + box.height, box.left : box.left + box.width]
    grey = Image.fromarray((np.clip(crop, 0.0, 1.0) * 255).astype(np.uint8))
    full = np.asarray(grey.resize((shape[1], shape[0]), Image.Resampling.BILINEAR))
    return np.asarray(full >= THRESHOLD * 255)


def keep_components(mask: np.ndarray) -> np.ndarray:
    """The mask without specks: 4-connected regions of at least :data:`MIN_COMPONENT` of the picture are kept.

    The regions are found on a grid of every :data:`COMPONENT_STRIDE`-th pixel and mapped back to the full mask.
    """
    small = mask[::COMPONENT_STRIDE, ::COMPONENT_STRIDE]
    h, w = small.shape
    labels = np.zeros((h, w), dtype=np.int32)
    keep = np.zeros((h, w), dtype=bool)
    floor = MIN_COMPONENT * h * w
    n = 0
    for y, x in zip(*np.nonzero(small), strict=True):
        if labels[y, x]:
            continue
        n += 1
        labels[y, x] = n
        stack, pix = [(int(y), int(x))], []
        while stack:
            cy, cx = stack.pop()
            pix.append((cy, cx))
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < h and 0 <= nx < w and small[ny, nx] and not labels[ny, nx]:
                    labels[ny, nx] = n
                    stack.append((ny, nx))
        if len(pix) >= floor:
            ys, xs = zip(*pix, strict=True)
            keep[list(ys), list(xs)] = True
    grid = np.repeat(
        np.repeat(keep, COMPONENT_STRIDE, axis=0), COMPONENT_STRIDE, axis=1
    )
    return np.asarray(grid[: mask.shape[0], : mask.shape[1]] & mask)


def cutout_problem(mask: np.ndarray) -> str | None:
    """Why a character mask makes no reference (None = usable).

    ``cutout_empty``: under :data:`CUTOUT_MIN_SHARE` of the picture; ``cutout_cropped``: more than
    :data:`CUTOUT_EDGE_SHARE` of the mask's outline lies on the left, right or bottom border.
    """
    m = mask.astype(bool)
    if int(m.sum()) < CUTOUT_MIN_SHARE * m.size:
        return "cutout_empty"
    border = int(m[:, 0].sum() + m[:, -1].sum() + m[-1, :].sum())
    rows = np.flatnonzero(m.any(axis=1))
    cols = np.flatnonzero(m.any(axis=0))
    extent = 2 * (rows[-1] - rows[0] + 1) + (cols[-1] - cols[0] + 1)
    if border > CUTOUT_EDGE_SHARE * extent:
        return "cutout_cropped"
    return None


def cutout_on_white(
    frame: np.ndarray,
    mask: np.ndarray,
    *,
    width: int = CUTOUT_WIDTH,
    height: int = CUTOUT_HEIGHT,
) -> np.ndarray:
    """The masked characters of ``frame`` [H, W, 3] pasted on white, centred and scaled into ``width`` x ``height``.

    Like a reference sheet: the mask's bounding box plus a :data:`CUTOUT_MARGIN` margin, scaled to fit (aspect kept)
    and centred; everything outside the mask is white. Nearest-neighbour resampling keeps the mask edge hard (no
    background halo is blended in).
    """
    m = mask.astype(bool)
    rows = np.flatnonzero(m.any(axis=1))
    cols = np.flatnonzero(m.any(axis=0))
    if rows.size == 0:
        raise ValueError("empty mask")
    y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    crop = np.where(m[y0:y1, x0:x1, None], frame[y0:y1, x0:x1], 255).astype(np.uint8)
    ch, cw = crop.shape[:2]
    scale = min(
        width * (1 - 2 * CUTOUT_MARGIN) / cw, height * (1 - 2 * CUTOUT_MARGIN) / ch
    )
    nw, nh = max(1, round(cw * scale)), max(1, round(ch * scale))
    ys = np.minimum((np.arange(nh) / scale).astype(np.int64), ch - 1)
    xs = np.minimum((np.arange(nw) / scale).astype(np.int64), cw - 1)
    out = np.full((height, width, 3), 255, dtype=np.uint8)
    top, left = (height - nh) // 2, (width - nw) // 2
    out[top : top + nh, left : left + nw] = crop[ys][:, xs]
    return out


__all__ = [
    "CUTOUT_HEIGHT",
    "CUTOUT_WIDTH",
    "Letterbox",
    "cutout_on_white",
    "cutout_problem",
    "keep_components",
    "mask_from_output",
    "model_input",
]
