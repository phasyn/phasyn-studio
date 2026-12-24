"""Turn a mirrored character into a Studio creative entry (fields, references, identifiers).

A creative entry's fields are compiled into the shot prompt as ``<name> / <field>: <value>``
lines (``phasyn_components.creative_library.compiler``), so only picture-relevant fields are
sent by default: the ``畫面生成描述`` text as ``visual_prompt``. The full profile (aliases,
age, open questions, provenance) stays in the mirror.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from .model import ExternalSourceError


Row = dict[str, Any]
# Studio field name -> profile attribute.
FIELD_SOURCES: dict[str, str] = {
    "visual_prompt": "visual_prompt",
    "appearance": "appearance",
    "race": "race",
    "age": "age",
    "height": "height",
    "summary": "summary",
}
DEFAULT_FIELDS: tuple[str, ...] = ("visual_prompt",)
MAX_REFERENCES = 9
_MAX_FIELD = 2000
_MAX_ID = 160
_UNSAFE = re.compile(r"[^A-Za-z0-9_.:-]+")


def _slug(text: str) -> str:
    slug = _UNSAFE.sub("-", text).strip("-.:_")
    return slug or "source"


def studio_entry_id(source_key: str, collection_id: str, entry_id: str) -> str:
    """A stable creative entry id such as ``ext.novel-studio.2.39``."""
    return f"ext.{_slug(source_key)}.{_slug(collection_id)}.{_slug(entry_id)}"[:_MAX_ID]


def library_item_id(source_key: str, sha256: str) -> str:
    """A content-derived library item id, so the same picture is uploaded once per project."""
    return f"ext.{_slug(source_key)}.{sha256[:32]}"[:_MAX_ID]


def creative_fields(
    entry: Row, fields: Sequence[str] = DEFAULT_FIELDS
) -> tuple[dict[str, str], list[str]]:
    """Pick the Studio fields of a mirrored character; returns the fields and warnings.

    Raises:
        ExternalSourceError: ``config`` for an unknown field name.
    """
    unknown = sorted(set(fields) - set(FIELD_SOURCES))
    if unknown:
        raise ExternalSourceError(
            "config",
            f"不支援的角色欄位：{', '.join(unknown)}",
            details={"known": sorted(FIELD_SOURCES)},
        )
    profile = entry.get("profile") or {}
    chosen: dict[str, str] = {}
    warnings: list[str] = []
    for name in fields:
        value = str(profile.get(FIELD_SOURCES[name]) or "").strip()
        if value:
            chosen[name] = value[:_MAX_FIELD]
        else:
            warnings.append(f"{entry['name']} 沒有 {name}")
    if "visual_prompt" in fields and "visual_prompt" not in chosen:
        fallback = str(profile.get("summary") or entry.get("summary") or "").strip()
        if fallback:
            chosen["summary"] = fallback[:_MAX_FIELD]
            warnings.append(f"{entry['name']} 缺畫面生成描述，暫用摘要")
    return chosen, warnings


def pick_references(
    references: Sequence[Row], *, max_refs: int, order: Sequence[str] | None = None
) -> list[Row]:
    """Choose stored pictures in reference order (or the explicit media-id ``order``).

    Raises:
        ExternalSourceError: ``config`` for a bad limit or an ``order`` id that is not attached.
    """
    if not 0 <= max_refs <= MAX_REFERENCES:
        raise ExternalSourceError("config", f"參考圖數量必須介於 0 與 {MAX_REFERENCES}")
    stored = [ref for ref in references if ref.get("path")]
    if order:
        by_id = {ref["media_id"]: ref for ref in stored}
        missing = [media_id for media_id in order if media_id not in by_id]
        if missing:
            raise ExternalSourceError(
                "config",
                "指定順序中有未同步或不屬於此角色的圖片",
                details={"media_ids": missing},
            )
        stored = [by_id[media_id] for media_id in order]
    return stored[:max_refs]
