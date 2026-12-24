"""Adapter for a novel-studio workbench (works, story-bible entries, gallery, chapters).

Reads only: ``GET /api/works``, ``/api/works/{id}`` (volume and chapter outline),
``/api/works/{id}/codex``, ``/api/works/{id}/images``, ``/api/chapters/{id}`` and
``/api/assets/{asset_id}`` (picture bytes). A work is a collection, a codex entry an entry,
a gallery image a medium and a chapter a document. Picture roles come from the entry's
``imageRoles`` when the service sends a specific one; a missing role or ``other`` (the
service's default) is inferred from the picture title; a title containing ``作者原稿`` marks a picture the author supplied.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, cast

from .base import ExternalSource
from .http import DEFAULT_TIMEOUT_S, ReadOnlyHttp
from .model import (
    ENTRY_KINDS,
    MEDIA_ROLES,
    Capabilities,
    Collection,
    Document,
    DocumentRef,
    Entry,
    EntryKind,
    EntrySummary,
    ExternalSourceError,
    MediaBlob,
    MediaRef,
    MediaRole,
    SourceInfo,
)


ADAPTER = "novel-studio"
DEFAULT_URL = "http://127.0.0.1:4790"
URL_ENV = "PHASYN_NOVEL_STUDIO_URL"
# Matching vocabulary (data, never shown): dictionary keys are exempt from the UI catalog.
# A picture title containing a mark below was supplied by the author.
AUTHOR_MARKS: dict[str, str] = {"作者原稿": "author"}
# Title keywords (checked in order) for services that do not send ``imageRoles`` yet.
_ROLE_WORDS: dict[str, MediaRole] = {
    "表情": "expression",
    "立繪": "portrait",
    "參考圖": "reference",
    "人設": "reference",
    "三面": "reference",
}
Doc = dict[str, Any]


def _id(value: str, *, what: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 18:  # noqa: PLR2004
        raise ExternalSourceError("not_found", f"{what}編號無效", details={"id": value})
    return int(value)


def _token(*parts: object) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def infer_role(title: str) -> MediaRole:
    """Guess a picture's role from its title when the service gives none."""
    for word, role in _ROLE_WORDS.items():
        if word in title:
            return role
    return "other"


def _items(doc: Any, *, what: str) -> list[Doc]:
    if not isinstance(doc, list) or not all(isinstance(item, dict) for item in doc):
        raise ExternalSourceError(
            "invalid_response", f"外部來源的{what}格式不符", details={"what": what}
        )
    return cast("list[Doc]", doc)


class NovelStudioSource(ExternalSource):
    """Read one novel-studio service; responses are cached for the life of the object."""

    def __init__(
        self, base_url: str = DEFAULT_URL, *, timeout_s: float = DEFAULT_TIMEOUT_S
    ) -> None:
        """Point at a service, for example ``http://127.0.0.1:4790``."""
        self.http = ReadOnlyHttp(base_url, timeout_s=timeout_s)
        self._codex: dict[int, list[Doc]] = {}
        self._images: dict[int, dict[str, Doc]] = {}

    def describe(self) -> SourceInfo:
        """Describe the service (no request is made)."""
        return SourceInfo(
            adapter=ADAPTER,
            title="星墨 novel-studio",
            location=self.http.base_url,
            capabilities=Capabilities(
                entries=True, documents=True, media=True, incremental=True
            ),
        )

    def list_collections(self) -> list[Collection]:
        """List the works of the library."""
        works = _items(self.http.get_json("/api/works"), what="作品清單")
        return [
            Collection(
                collection_id=str(work["id"]),
                title=str(work.get("title", "")),
                summary=str(work.get("synopsis", ""))[:2000],
                revision=_token(work.get("updatedAt"), work.get("lastEditedAt")),
            )
            for work in works
            if "id" in work
        ]

    def _work_codex(self, collection_id: str) -> list[Doc]:
        work = _id(collection_id, what="作品")
        if work not in self._codex:
            try:
                doc = self.http.get_json(f"/api/works/{work}/codex")
            except ExternalSourceError as exc:
                raise _missing_work(exc, collection_id) from exc
            self._codex[work] = _items(doc, what="設定集")
        return self._codex[work]

    def _work_images(self, collection_id: str) -> dict[str, Doc]:
        work = _id(collection_id, what="作品")
        if work not in self._images:
            try:
                doc = self.http.get_json(f"/api/works/{work}/images")
            except ExternalSourceError as exc:
                raise _missing_work(exc, collection_id) from exc
            self._images[work] = {
                str(item["id"]): item
                for item in _items(doc, what="圖集")
                if "id" in item
            }
        return self._images[work]

    def refresh(self) -> None:
        """Forget cached responses so the next call reads the service again."""
        self._codex.clear()
        self._images.clear()

    def list_entries(self, collection_id: str) -> list[EntrySummary]:
        """List the story-bible entries of a work with content-derived revisions."""
        self.refresh()
        images = self._work_images(collection_id)
        return [
            EntrySummary(
                entry_id=str(raw["id"]),
                kind=_kind(raw),
                name=str(raw.get("name", "")),
                revision=self._revision(raw, images),
            )
            for raw in self._work_codex(collection_id)
        ]

    @staticmethod
    def _revision(raw: Doc, images: Mapping[str, Doc]) -> str:
        pictures = [
            (
                str(i),
                images.get(str(i), {}).get("updatedAt"),
                images.get(str(i), {}).get("title"),
            )
            for i in raw.get("imageIds") or []
        ]
        return _token(
            raw.get("updatedAt"), raw.get("imageIds"), raw.get("imageRoles"), pictures
        )

    def read_entry(self, collection_id: str, entry_id: str) -> Entry:
        """Read one story-bible entry with its ordered pictures."""
        images = self._work_images(collection_id)
        for raw in self._work_codex(collection_id):
            if str(raw.get("id")) == entry_id:
                return Entry(
                    entry_id=entry_id,
                    kind=_kind(raw),
                    name=str(raw.get("name", "")),
                    revision=self._revision(raw, images),
                    summary=str(raw.get("summary", "")),
                    body=str(raw.get("body", "")),
                    media=_media(raw, images),
                    attributes={"category": str(raw.get("category", ""))},
                )
        raise ExternalSourceError(
            "not_found",
            "作品中沒有這個設定條目",
            details={"collection_id": collection_id, "entry_id": entry_id},
        )

    def list_documents(self, collection_id: str) -> list[DocumentRef]:
        """List chapters in reading order, volume by volume."""
        work = _id(collection_id, what="作品")
        try:
            detail = self.http.get_json(f"/api/works/{work}")
        except ExternalSourceError as exc:
            raise _missing_work(exc, collection_id) from exc
        if not isinstance(detail, dict):
            raise ExternalSourceError("invalid_response", "作品目錄格式不符")
        refs: list[DocumentRef] = []
        for volume in _items(detail.get("volumes", []), what="卷目錄"):
            refs.extend(
                DocumentRef(
                    document_id=str(chapter["id"]),
                    title=str(chapter.get("title", "")),
                    group=str(volume.get("title", "")),
                    group_kind=str(volume.get("kind", "")),
                    group_position=int(volume.get("position", 0)),
                    position=int(chapter.get("position", 0)),
                    revision=_token(chapter.get("updatedAt")),
                )
                for chapter in _items(volume.get("chapters", []), what="章節目錄")
            )
        return refs

    def read_document(self, collection_id: str, document_id: str) -> Document:
        """Read one chapter of the work."""
        work = _id(collection_id, what="作品")
        chapter = self.http.get_json(f"/api/chapters/{_id(document_id, what='章節')}")
        if not isinstance(chapter, dict) or chapter.get("workId") != work:
            raise ExternalSourceError(
                "not_found",
                "這個作品沒有此章節",
                details={"collection_id": collection_id, "document_id": document_id},
            )
        refs = {ref.document_id: ref for ref in self.list_documents(collection_id)}
        ref = refs.get(document_id) or DocumentRef(
            document_id=document_id,
            title=str(chapter.get("title", "")),
            group="",
            group_kind="",
            group_position=0,
            position=0,
            revision=_token(chapter.get("updatedAt")),
        )
        return Document(ref=ref, text=str(chapter.get("body", "")))

    def fetch_media(self, collection_id: str, media_id: str) -> MediaBlob:
        """Download a gallery picture through its asset route."""
        image = self._work_images(collection_id).get(media_id)
        if image is None or "assetId" not in image:
            raise ExternalSourceError(
                "media_missing",
                "圖集中沒有這張圖片或已移到回收桶",
                details={"collection_id": collection_id, "media_id": media_id},
            )
        try:
            data, served = self.http.get_bytes(f"/api/assets/{int(image['assetId'])}")
        except ExternalSourceError as exc:
            if exc.kind == "not_found":
                raise ExternalSourceError(
                    "media_missing", "圖片原檔不存在或已在回收桶", details=exc.details
                ) from exc
            raise
        expected = image.get("byteSize")
        if isinstance(expected, int) and expected != len(data):
            raise ExternalSourceError(
                "invalid_response",
                "圖片大小與圖集紀錄不符",
                details={
                    "media_id": media_id,
                    "expected": expected,
                    "actual": len(data),
                },
            )
        declared = str(image.get("mediaType") or "")
        media_type = declared if declared.startswith("image/") else served
        return MediaBlob(media_id=media_id, media_type=media_type, data=data)


def _kind(raw: Doc) -> EntryKind:
    category = str(raw.get("category", "other"))
    return cast("EntryKind", category) if category in ENTRY_KINDS else "other"


def _media(raw: Doc, images: Mapping[str, Doc]) -> tuple[MediaRef, ...]:
    ids = [str(i) for i in raw.get("imageIds") or []]
    roles = raw.get("imageRoles")
    sent = roles if isinstance(roles, list) and len(roles) == len(ids) else None
    refs = []
    for index, media_id in enumerate(ids):
        image = images.get(media_id, {})
        title = str(image.get("title", ""))
        role = (
            sent[index]
            if sent is not None
            and sent[index] in MEDIA_ROLES
            and sent[index] != "other"
            else infer_role(title)
        )
        refs.append(
            MediaRef(
                media_id=media_id,
                title=title,
                media_type=str(image.get("mediaType", "")),
                role=cast("MediaRole", role),
                revision=_token(
                    image.get("assetId"), image.get("updatedAt"), image.get("byteSize")
                ),
                author_approved=any(mark in title for mark in AUTHOR_MARKS),
                size_bytes=image.get("byteSize")
                if isinstance(image.get("byteSize"), int)
                else None,
            )
        )
    return tuple(refs)


def _missing_work(exc: ExternalSourceError, collection_id: str) -> ExternalSourceError:
    if exc.kind != "not_found":
        return exc
    return ExternalSourceError(
        "not_found",
        "作品不存在或已在回收桶",
        details={"collection_id": collection_id, **exc.details},
    )


def create(options: Mapping[str, str]) -> NovelStudioSource:
    """Registry factory: ``base_url`` and ``timeout_s`` options."""
    try:
        timeout = float(options.get("timeout_s", DEFAULT_TIMEOUT_S))
    except ValueError as exc:
        raise ExternalSourceError("config", "timeout_s 必須是秒數") from exc
    return NovelStudioSource(options.get("base_url", DEFAULT_URL), timeout_s=timeout)
