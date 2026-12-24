"""Cast mirrored external characters into a Studio project over the Controller's public API.

Direction: external mirror → Studio only. Nothing here talks to the external source; the
adapters are read-only and Studio never writes back to them.

For each character the pictures chosen by reference order are uploaded once (``POST
/api/files``) and added to the project library under content-derived item ids, then a
``character`` creative entry is written (``PUT .../creative/entries/{id}``) with the
picture-relevant fields and the ordered reference items. The existing shot binding compiler then
puts ``<name> / visual_prompt: …`` and the references into the prompt when the entry is bound
to a shot.

Nothing is deleted. A creative entry that changed in Studio since the last push is left alone
unless ``force`` is given; the earlier revisions stay in the creative library either way.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import quote

import httpx
from phasyn_components import contracts
from phasyn_components.canonical import digest
from phasyn_components.errors import ComponentError
from phasyn_components.external_sources import SourceMirror
from phasyn_components.external_sources.casting import (
    DEFAULT_FIELDS,
    creative_fields,
    library_item_id,
    pick_references,
    studio_entry_id,
)
from phasyn_components.timeutil import utc_now

Doc = dict[str, Any]
_NOTE_LIMIT = 2000


def _ok(resp: httpx.Response) -> Doc:
    if resp.status_code < 400:
        return dict(resp.json())
    try:
        doc = resp.json()
    except ValueError:
        doc = None
    if isinstance(doc, dict) and contracts.is_valid("Error", doc):
        raise ComponentError.from_dict(doc, status=resp.status_code)
    raise ComponentError("RUNTIME_ERROR", f"HTTP {resp.status_code}：{resp.text[:300]}", status=resp.status_code)


def _note(source_key: str, collection_id: str, entry_id: str, ref: Doc) -> str:
    state = "作者核准" if ref["approval"] == "author" else "試作"
    return (
        f"外部來源 {source_key}｜集合 {collection_id}｜條目 {entry_id}｜圖片 {ref['media_id']}"
        f"｜{ref['role']}｜{state}｜sha256 {ref['sha256']}｜{ref['title']}"
    )[:_NOTE_LIMIT]


class _Project:
    """The project document and the library items added during this push."""

    def __init__(self, client: httpx.Client, project_id: str) -> None:
        self.client = client
        self.base = f"/api/studio/projects/{quote(project_id, safe='')}"
        self.doc = _ok(client.get(self.base))
        self.items = {item["item_id"]: item for item in self.doc.get("library", [])}
        self.added: list[Doc] = []

    def ensure_item(self, item_id: str, name: str, ref: Doc, note: str, blob: bytes, now: str) -> bool:
        """Queue the picture as a library item unless the project already has it; True if new."""
        existing = self.items.get(item_id)
        if existing is not None:
            if existing["file"]["sha256"] != ref["sha256"]:
                raise ComponentError("STATE_CONFLICT", "專案素材庫中同名項目的內容不同", details={"item_id": item_id})
            return False
        file_ref = _ok(
            self.client.post(
                "/api/files",
                params={"media_type": ref["media_type"]},
                content=blob,
                headers={"Content-Type": "application/octet-stream"},
            )
        )
        if file_ref["sha256"] != ref["sha256"]:
            raise ComponentError("FILE_HASH_MISMATCH", "上傳後的雜湊與外部來源鏡像不符", details={"item_id": item_id})
        item = {
            "item_id": item_id,
            "kind": "image",
            "name": name[:200],
            "file": file_ref,
            "created_at": now,
            "duration_seconds": None,
            "width": ref["width"],
            "height": ref["height"],
            "has_audio": False,
            "note": note,
            "source": {"kind": "upload"},
        }
        self.items[item_id] = item
        self.added.append(item)
        return True

    def save_library(self) -> None:
        """Append the queued items with one optimistic project save."""
        if not self.added:
            return
        body = copy.deepcopy(self.doc)
        body["library"] = [*body.get("library", []), *self.added]
        self.doc = _ok(self.client.put(self.base, json=body))

    def read_entry(self, entry_id: str) -> Doc | None:
        resp = self.client.get(f"{self.base}/creative/entries/{quote(entry_id, safe='')}")
        if resp.status_code == 404:
            return None
        return _ok(resp)

    def write_entry(self, entry_id: str, body: Doc) -> Doc:
        body = {**body, "project_revision": self.doc["revision"]}
        return _ok(self.client.put(f"{self.base}/creative/entries/{quote(entry_id, safe='')}", json=body))


def cast_characters(
    client: httpx.Client,
    mirror: SourceMirror,
    *,
    source_key: str,
    collection_id: str,
    entry_ids: Sequence[str],
    project_id: str,
    max_refs: int = 2,
    fields: Sequence[str] = DEFAULT_FIELDS,
    order: Sequence[str] | None = None,
    force: bool = False,
    clock: Callable[[], str] = utc_now,
) -> Doc:
    """Upload references and write one creative entry per mirrored character; returns a report."""
    if order and len(entry_ids) != 1:
        raise ComponentError("INVALID_ARGUMENT", "指定參考圖順序時一次只能推送一個角色")
    project = _Project(client, project_id)
    now = clock()
    plans: list[Doc] = []
    for entry_id in entry_ids:
        entry = mirror.entry(source_key, collection_id, entry_id)
        if entry["kind"] != "character":
            raise ComponentError("INVALID_ARGUMENT", "只能把角色條目推送為角色設定", details={"entry_id": entry_id})
        values, warnings = creative_fields(entry, fields)
        refs = pick_references(entry["references"], max_refs=max_refs, order=order)
        name = (entry.get("profile") or {}).get("name") or entry["name"]
        items = []
        for ref in refs:
            item_id = library_item_id(source_key, ref["sha256"])
            blob = mirror.blob_path(ref["sha256"]).read_bytes()
            label = f"{name}｜{ref['title'] or ref['media_id']}"
            project.ensure_item(item_id, label, ref, _note(source_key, collection_id, entry_id, ref), blob, now)
            items.append(item_id)
        plans.append({"entry_id": entry_id, "name": name[:200], "fields": values, "items": items, "warnings": warnings})
    added = [item["item_id"] for item in project.added]
    project.save_library()
    results = [_write(project, mirror, source_key, collection_id, project_id, plan, force=force) for plan in plans]
    return {"project_id": project_id, "library_added": added, "entries": results}


def _write(
    project: _Project,
    mirror: SourceMirror,
    source_key: str,
    collection_id: str,
    project_id: str,
    plan: Doc,
    *,
    force: bool,
) -> Doc:
    entry_id = plan["entry_id"]
    target = studio_entry_id(source_key, collection_id, entry_id)
    desired = {"name": plan["name"], "fields": plan["fields"], "items": plan["items"]}
    content = digest(desired)
    current = project.read_entry(target)
    result = {
        "entry_id": entry_id,
        "studio_entry_id": target,
        "references": plan["items"],
        "warnings": plan["warnings"],
    }
    expected = 0
    if current is not None:
        version = current["version"]
        expected = int(current["latest_revision"])
        now = {
            "name": version["name"],
            "fields": version["fields"],
            "items": [r["item_id"] for r in version["references"]],
        }
        last = mirror.last_push(source_key, collection_id, entry_id, project_id)
        if now == desired:
            mirror.record_push(
                source_key, collection_id, entry_id, project_id,
                studio_entry_id=target, studio_revision=expected, content_digest=content,
            )  # fmt: skip
            return {**result, "status": "unchanged", "revision": expected}
        if not force and (last is None or int(last["studio_revision"]) != expected):
            return {**result, "status": "kept_studio_edit", "revision": expected}
    written = project.write_entry(
        target,
        {
            "expected_revision": expected,
            "kind": "character",
            "name": plan["name"],
            "fields": plan["fields"],
            "reference_items": plan["items"],
        },
    )
    mirror.record_push(
        source_key, collection_id, entry_id, project_id,
        studio_entry_id=target, studio_revision=int(written["revision"]), content_digest=content,
    )  # fmt: skip
    return {**result, "status": "created" if expected == 0 else "updated", "revision": written["revision"]}


__all__ = ["cast_characters"]
