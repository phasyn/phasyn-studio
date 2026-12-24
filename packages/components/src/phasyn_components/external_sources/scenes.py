"""Locate a chapter (``第一卷`` + ``3`` → ``第三話``) and cut numbered paragraphs for a scene."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .model import DocumentRef, ExternalSourceError


_RANGE = re.compile(r"^\s*(\d{1,5})\s*(?:-\s*(\d{1,5}))?\s*$")
_MAX_NUMERAL = 999


def _digit(value: int) -> str:
    return "零一二三四五六七八九"[value]


def chinese_numeral(number: int) -> str:
    """Write 1 至 999 the way chapter titles do (``十六``, ``二十``, ``一百零五``).

    Raises:
        ExternalSourceError: ``config`` outside 1 至 999.
    """
    if not 1 <= number <= _MAX_NUMERAL:
        raise ExternalSourceError("config", "章節或卷號必須介於 1 與 999")
    hundreds, rest = divmod(number, 100)
    tens, ones = divmod(rest, 10)
    text = f"{_digit(hundreds)}百" if hundreds else ""
    if tens:
        text += ("" if tens == 1 and not hundreds else _digit(tens)) + "十"
    elif hundreds and ones:
        text += "零"
    if ones:
        text += _digit(ones)
    return text


def _one(
    candidates: list[DocumentRef], query: str, *, what: str, label: str
) -> DocumentRef:
    if len(candidates) == 1:
        return candidates[0]
    names = sorted({getattr(c, label) for c in candidates})[:12]
    if not candidates:
        raise ExternalSourceError(
            "not_found", f"找不到{what}「{query}」", details={"query": query}
        )
    raise ExternalSourceError(
        "config",
        f"{what}「{query}」不只一個，請寫得更完整",
        details={"candidates": names},
    )


def _group_matches(refs: Sequence[DocumentRef], query: str) -> list[DocumentRef]:
    query = query.strip()
    if query.isdecimal():
        numbered = [r for r in refs if f"第{chinese_numeral(int(query))}卷" in r.group]
        if numbered:
            return numbered
        groups = sorted(
            {
                (r.group_position, r.group)
                for r in refs
                if r.group_kind in {"manuscript", ""}
            }
        )
        index = int(query) - 1
        return [
            r for r in refs if 0 <= index < len(groups) and r.group == groups[index][1]
        ]
    exact = [r for r in refs if r.group == query]
    return exact or [r for r in refs if query in r.group]


def find_document(refs: Sequence[DocumentRef], group: str, chapter: str) -> DocumentRef:
    """Find one chapter by volume (title text or number) and chapter (title text or number).

    Raises:
        ExternalSourceError: ``not_found`` or, when ambiguous, ``config`` with candidates.
    """
    in_group = _group_matches(refs, group) if group else list(refs)
    if group and not in_group:
        raise ExternalSourceError(
            "not_found", f"找不到卷「{group}」", details={"query": group}
        )
    if group and len({r.group for r in in_group}) > 1:
        manuscript = [r for r in in_group if r.group_kind == "manuscript"]
        if len({r.group for r in manuscript}) != 1:
            raise ExternalSourceError(
                "config",
                f"卷「{group}」不只一個，請寫得更完整",
                details={"candidates": sorted({r.group for r in in_group})[:12]},
            )
        in_group = manuscript
    query = chapter.strip()
    if query.isdecimal():
        if int(query) == 0:
            hits = [r for r in in_group if "序章" in r.title]
        else:
            numeral = chinese_numeral(int(query))
            hits = [
                r
                for r in in_group
                if any(
                    f"第{numeral}{unit}" in r.title for unit in ("話", "章", "回", "節")
                )
            ]
    else:
        hits = [r for r in in_group if r.title == query] or [
            r for r in in_group if query in r.title
        ]
    return _one(hits, chapter, what="章節", label="title")


def paragraphs(text: str) -> list[str]:
    """Non-empty lines of a chapter, each one paragraph, numbered from 1 by position."""
    return [line.strip() for line in text.splitlines() if line.strip()]


def select_paragraphs(items: Sequence[str], spec: str | None) -> list[tuple[int, str]]:
    """Pick ``(number, text)`` pairs for a spec such as ``3-10,12`` (all when empty).

    Raises:
        ExternalSourceError: ``config`` for a malformed or out-of-range spec.
    """
    numbered = list(enumerate(items, 1))
    if not spec:
        return numbered
    chosen: dict[int, str] = {}
    for part in spec.split(","):
        match = _RANGE.match(part)
        if match is None:
            raise ExternalSourceError(
                "config", "段落範圍格式為 3-10,12", details={"spec": spec}
            )
        first = int(match.group(1))
        last = int(match.group(2) or first)
        if not 1 <= first <= last <= len(items):
            raise ExternalSourceError(
                "config", f"段落範圍超出 1 至 {len(items)}", details={"spec": spec}
            )
        chosen.update((n, items[n - 1]) for n in range(first, last + 1))
    return sorted(chosen.items())
