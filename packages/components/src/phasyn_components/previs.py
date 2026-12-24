"""Shared rules for the drawings and blocking of a schema-validated StudioPrevis."""

from __future__ import annotations

from collections.abc import Mapping
from itertools import pairwise
from typing import Any

from .errors import ComponentError


MAX_IMAGE_SOURCES = 256


def validate_blocking(scene: Mapping[str, Any], shot_id: str) -> None:
    """A key is a complete ground snapshot. It cannot blend two identities by list index."""
    plan = scene.get("blocking")
    if plan is None:
        return
    actors = {actor["id"] for actor in plan["actors"]}
    if len(actors) != len(plan["actors"]) or any(
        not actor["name"].strip() for actor in plan["actors"]
    ):
        raise ComponentError(
            "INVALID_ARGUMENT",
            "走位角色的識別不可重複，名稱不可空白。",
            details={"shot_id": shot_id},
        )
    last = -1
    for key in plan["keys"]:
        frame = key["frame"]
        if type(frame) is not int or frame <= last:
            raise ComponentError(
                "INVALID_ARGUMENT",
                "走位須依影格順序排列，同一格只能記錄一次。",
                details={"shot_id": shot_id},
            )
        last = frame
        marks = key["marks"]
        if len(marks) != len(actors) or {mark["id"] for mark in marks} != actors:
            raise ComponentError(
                "INVALID_ARGUMENT",
                "每個走位關鍵格都要包含每位角色，且每人只有一個位置。",
                details={"shot_id": shot_id, "frame": frame},
            )


def image_sources(scene: Mapping[str, Any], shot_id: str) -> set[str]:
    """Collect the first drawing and every replacement, including repeated exposures."""
    sources: set[str] = set()
    for layer in scene["layers"]:
        details = {"shot_id": shot_id, "layer_id": layer["id"]}
        item = layer["item_id"]
        is_image = layer["kind"] == "image"
        if is_image != (item is not None) or ("drawings" in layer and not is_image):
            raise ComponentError(
                "INVALID_ARGUMENT", "預演圖層的識別或素材設定無效。", details=details
            )
        if not is_image:
            continue
        changes = layer.get("drawings", [])
        if any(type(d["frame"]) is not int for d in changes) or any(
            a["frame"] >= b["frame"] for a, b in pairwise(changes)
        ):
            raise ComponentError(
                "INVALID_ARGUMENT",
                "原畫須依影格順序排列，同一格只能換一次圖。",
                details=details,
            )
        sources.add(item)
        sources.update(d["item_id"] for d in changes)
    if len(sources) > MAX_IMAGE_SOURCES:
        raise ComponentError(
            "INPUT_TOO_LARGE",
            f"每鏡預演最多使用 {MAX_IMAGE_SOURCES} 張不同圖片。",
            details={"shot_id": shot_id},
        )
    return sources
