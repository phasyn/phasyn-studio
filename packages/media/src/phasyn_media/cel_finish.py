"""A local, frame independent finish for painted boards and video.

A confidence matte keeps foreground linework intact. Normalize the defocused
background by its coverage so dark silhouettes do not bleed into the scenery.
No temporal averaging, no automatic exposure changes, and no external service.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter, ImageOps


MAX_RADIUS = 16
OPAQUE = 255


@dataclass(frozen=True, slots=True)
class ColorSmoothing:
    """Preserve sharp ink and let low-contrast color fields settle within one frame."""

    radius: float = 1.45
    strength: float = 0.72
    edge: int = 16
    falloff: int = 10
    texture: int = 8

    def _opacity(self, residual: int) -> int:
        t = min(1.0, max(0.0, (self.edge - residual) / self.falloff))
        return round(OPAQUE * self.strength * t * t * (3 - 2 * t))

    def apply(self, frame: Image.Image) -> Image.Image:
        """Reduce flat-area noise after compositing, without blending adjacent frames."""
        if frame.mode != "RGB":
            raise ValueError("Expected an RGB frame")
        blur = ImageFilter.GaussianBlur(max(0.66, self.radius * max(frame.size) / 1280))
        soft = frame.filter(blur)
        # A colored hairline can have the same luma as its surroundings.
        red, green, blue = ImageChops.difference(frame, soft).split()
        fine = ImageChops.lighter(red, ImageChops.lighter(green, blue))
        line = fine.point([self._opacity(n) for n in range(256)])
        # Limit smoothing next to a line, even on its quiet side.
        area = fine.filter(blur).point(
            [round(OPAQUE / (1 + (n / self.texture) ** 2)) for n in range(256)]
        )
        return Image.composite(soft, frame, ImageChops.multiply(line, area))


def matte_supported(matte: Image.Image) -> bool:
    """Reject empty or tiny detections before deciding on one finish for the entire shot."""
    if matte.mode != "L":
        raise ValueError("Expected an L confidence matte")
    return sum(matte.histogram()[128:]) * 40 >= matte.width * matte.height


def _quiet_color(frame: Image.Image, grain: float, scale: float) -> Image.Image:
    """Remove weak color variation only. Strong lines get the original pixel."""
    if not grain:
        return frame
    soft = frame.filter(ImageFilter.GaussianBlur(0.76 * scale))
    red, green, blue = ImageChops.difference(frame, soft).split()
    residual = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    strength = residual.point(
        [round(255 * grain * min(1.0, max(0.0, (12 - x) / 6))) for x in range(256)]
    )
    return Image.composite(soft, frame, strength)


def finish_cel(
    frame: Image.Image,
    foreground: Image.Image,
    *,
    amount: float,
    radius: float,
    grain: float = 0.0,
) -> Image.Image:
    """Attenuate busy scenery. Radius is measured in pixels at 1280 px long edge."""
    if frame.mode != "RGB" or foreground.mode != "L":
        raise ValueError("Expected an RGB frame and an L confidence matte")
    if not math.isfinite(amount) or not 0 <= amount <= 1:
        raise ValueError("Amount must be between zero and one")
    if not math.isfinite(radius) or not 0 <= radius <= MAX_RADIUS:
        raise ValueError("Radius must be between zero and sixteen")
    if not math.isfinite(grain) or not 0 <= grain <= 1:
        raise ValueError("Grain reduction must be between zero and one")
    if not matte_supported(foreground):
        return frame.copy()

    scale = max(frame.size) / 1280
    original = _quiet_color(frame, grain, scale)
    if not amount or not radius:
        return original.copy()
    confidence = foreground.resize(frame.size, Image.Resampling.BILINEAR)
    # Protect fine outlines. Ambiguous matte values deliberately favor the original.
    coverage = confidence.point([min(255, max(0, 3 * (x - 14))) for x in range(256)])
    guard = coverage.filter(ImageFilter.GaussianBlur(1.3 * scale))
    guard = ImageChops.lighter(
        coverage, guard.point([min(255, x * 2) for x in range(256)])
    )
    if guard.getextrema()[0] == OPAQUE:
        return original.copy()
    layer = frame.copy()
    layer.putalpha(ImageOps.invert(coverage))
    premul = layer.convert("RGBa")
    softened = premul.filter(ImageFilter.GaussianBlur(radius * scale)).convert("RGBA")
    # Reject the normalized color where very little background was sampled.
    usable = softened.getchannel("A").point(
        [min(255, max(0, 3 * (x - 32))) for x in range(256)]
    )
    blend = ImageChops.multiply(usable, ImageOps.invert(guard)).point(
        [round(amount * x) for x in range(256)]
    )
    return Image.composite(softened.convert("RGB"), original, blend)
