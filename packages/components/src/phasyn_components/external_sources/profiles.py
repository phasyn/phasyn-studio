"""Character profiles read from an entry's Markdown body, independent of the adapter.

A character entry may carry a ``## 基本資料`` table (``| 項目 | 內容 |``), an ``## 外觀``
section, a ``## 畫面生成描述`` section written for picture prompts and a ``## ⚠待作者確認``
list. Missing parts stay empty; nothing is invented. The first section with a given heading
wins, so later verbatim archives of older notes do not override the curated panel.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_TABLE_ROW = re.compile(r"^\|(.+)\|\s*$")
_SEPARATOR_CELL = re.compile(r"^:?-{2,}:?$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*]|\d+[.)、])\s+(.*\S)\s*$")
_PARENTHETICAL = re.compile(r"[（(][^）)]*[）)]")
_NAME_SPLIT = re.compile("[\uff5c|]")
_MAX_FIELD = 2000

# Matching vocabulary (data, never shown): dictionary keys are exempt from the UI catalog.
# Table labels (prefix match) and the profile attribute each one fills.
_FACTS: dict[str, str] = {
    "全名": "full_name",
    "稱呼": "forms_of_address",
    "種族": "race",
    "年齡": "age",
    "身高": "height",
}
# Section heading prefixes and what each one holds.
_SECTIONS: dict[str, str] = {
    "基本資料": "facts",
    "外觀": "appearance",
    "畫面生成描述": "visual_prompt",
    "待作者確認": "open_questions",
    "待確認": "open_questions",
}


@dataclass(frozen=True)
class CharacterProfile:
    """The parts of a character entry that Studio uses for casting and prompts."""

    name: str
    aliases: tuple[str, ...] = ()
    full_name: str = ""
    forms_of_address: str = ""
    race: str = ""
    age: str = ""
    height: str = ""
    summary: str = ""
    appearance: str = ""
    visual_prompt: str = ""
    open_questions: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        """A JSON-ready copy (tuples become lists)."""
        return {
            "name": self.name,
            "aliases": list(self.aliases),
            "full_name": self.full_name,
            "forms_of_address": self.forms_of_address,
            "race": self.race,
            "age": self.age,
            "height": self.height,
            "summary": self.summary,
            "appearance": self.appearance,
            "visual_prompt": self.visual_prompt,
            "open_questions": list(self.open_questions),
        }


def sections(body: str) -> dict[str, str]:
    """Split Markdown into level-two sections; the first section of a heading wins."""
    found: dict[str, str] = {}
    title: str | None = None
    lines: list[str] = []

    def flush() -> None:
        while lines and (not lines[-1].strip() or _RULE.match(lines[-1])):
            lines.pop()
        if title is not None and title not in found:
            found[title] = "\n".join(lines).strip()

    for line in body.splitlines():
        match = _HEADING.match(line)
        if match is None:
            lines.append(line)
            continue
        flush()
        title, lines = match.group(1), []
    flush()
    return found


def table(text: str) -> dict[str, str]:
    """Read a two-column Markdown table as ``{label: value}``, skipping the header row."""
    rows: dict[str, str] = {}
    header_seen = False
    for line in text.splitlines():
        match = _TABLE_ROW.match(line.strip())
        if match is None:
            continue
        cells = [cell.strip() for cell in match.group(1).split("|")]
        if all(_SEPARATOR_CELL.match(cell) for cell in cells if cell):
            continue
        if not header_seen:
            header_seen = True
            continue
        if len(cells) >= 2 and cells[0]:  # noqa: PLR2004 - label and value
            rows.setdefault(cells[0], " | ".join(cells[1:]).strip())
    return rows


def list_items(text: str) -> tuple[str, ...]:
    """Top-level list items of a section, in order."""
    return tuple(
        match.group(1)
        for line in text.splitlines()
        if (match := _LIST_ITEM.match(line)) and not line.startswith("  ")
    )


def _section(found: dict[str, str], part: str) -> str:
    prefixes = [prefix for prefix, holds in _SECTIONS.items() if holds == part]
    for title, text in found.items():
        bare = title.lstrip("\u26a0 ").strip()
        if any(bare.startswith(prefix) for prefix in prefixes):
            return text
    return ""


def _clip(text: str) -> str:
    return text.strip()[:_MAX_FIELD]


def character_profile(name: str, summary: str, body: str) -> CharacterProfile:
    """Build a profile from an entry name such as ``暱稱 (U+FF5C) 全名`` and its Markdown body."""
    parts = [part.strip() for part in _NAME_SPLIT.split(name) if part.strip()]
    display = parts[0] if parts else name.strip()
    found = sections(body)
    facts = table(_section(found, "facts"))
    values = dict.fromkeys(_FACTS.values(), "")
    for label, value in facts.items():
        for prefix, attr in _FACTS.items():
            if label.startswith(prefix) and not values[attr]:
                values[attr] = _clip(value)
    aliases: list[str] = []
    for candidate in (*parts[1:], _PARENTHETICAL.sub("", values["full_name"]).strip()):
        if candidate and candidate != display and candidate not in aliases:
            aliases.append(candidate)
    return CharacterProfile(
        name=display[:200],
        aliases=tuple(aliases),
        summary=_clip(summary),
        appearance=_clip(_section(found, "appearance")),
        visual_prompt=_clip(_section(found, "visual_prompt")),
        open_questions=list_items(_section(found, "open_questions")),
        **values,
    )
