r"""Minimal example adapter: a local folder described by one ``source.json`` manifest.

It exists so adapter authors have a short, complete reference and so Studio can import
material that lives on disk. Layout::

    <root>/source.json
    <root>/images/hero.png
    <root>/text/chapter-1.md

``source.json``::

    {
        "title": "Example",
        "collections": [
            {
                "id": "demo",
                "title": "Demo story",
                "entries": [
                    {
                        "id": "hero",
                        "kind": "character",
                        "name": "Hero",
                        "summary": "",
                        "body": "## 畫面生成描述（人設用）\nred coat",
                        "media": [
                            {
                                "id": "hero-1",
                                "file": "images/hero.png",
                                "title": "Hero portrait",
                                "role": "portrait",
                                "author_approved": true,
                            }
                        ],
                    }
                ],
                "documents": [
                    {
                        "id": "ch1",
                        "title": "Chapter 1",
                        "group": "Volume 1",
                        "file": "text/chapter-1.md",
                    }
                ],
            }
        ],
    }

Every path stays inside the root (no ``..``, no absolute paths, no symbolic links).
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from .base import ExternalSource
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


ADAPTER = "folder"
MANIFEST = "source.json"
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
Doc = dict[str, Any]


def _digest(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


class FolderSource(ExternalSource):
    """Serve the collections of one manifest folder."""

    def __init__(self, root: str | Path) -> None:
        """Use ``root`` as the folder that holds ``source.json``."""
        self.root = Path(root).expanduser()

    def describe(self) -> SourceInfo:
        """Describe the folder source."""
        return SourceInfo(
            adapter=ADAPTER,
            title="本機資料夾",
            location=self.root.name or str(self.root),
            capabilities=Capabilities(entries=True, documents=True, media=True),
        )

    def _manifest(self) -> Doc:
        path = self.root / MANIFEST
        if not self.root.is_dir() or not path.is_file():
            raise ExternalSourceError(
                "unavailable",
                "找不到外部來源資料夾或 source.json",
                details={"file": MANIFEST},
            )
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ExternalSourceError("too_large", "source.json 超過容量上限")
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ExternalSourceError(
                "invalid_response", "source.json 不是有效的 JSON"
            ) from exc
        if not isinstance(doc, dict) or not isinstance(doc.get("collections"), list):
            raise ExternalSourceError(
                "invalid_response", "source.json 缺少 collections 清單"
            )
        return doc

    def _collection(self, collection_id: str) -> Doc:
        for item in self._manifest()["collections"]:
            if isinstance(item, dict) and str(item.get("id")) == collection_id:
                return item
        raise ExternalSourceError(
            "not_found",
            "資料夾中沒有這個集合",
            details={"collection_id": collection_id},
        )

    def _file(self, relative: object) -> Path:
        text = str(relative or "")
        parts = Path(text).parts
        if not text or Path(text).is_absolute() or ".." in parts:
            raise ExternalSourceError(
                "invalid_response", "檔案路徑必須位於資料夾內", details={"file": text}
            )
        path = self.root
        for part in parts:
            path /= part
            if path.is_symlink():
                raise ExternalSourceError(
                    "invalid_response", "不接受符號連結", details={"file": text}
                )
        return path

    def list_collections(self) -> list[Collection]:
        """List the manifest's collections."""
        return [
            Collection(
                collection_id=str(item["id"]),
                title=str(item.get("title", "")),
                summary=str(item.get("summary", "")),
                revision=_digest(item),
            )
            for item in self._manifest()["collections"]
            if isinstance(item, dict) and "id" in item
        ]

    def _entries(self, collection_id: str) -> list[Doc]:
        entries = self._collection(collection_id).get("entries", [])
        return [e for e in entries if isinstance(e, dict) and "id" in e]

    def list_entries(self, collection_id: str) -> list[EntrySummary]:
        """List entries; the revision covers the entry and its files' sizes and times."""
        return [
            EntrySummary(
                entry_id=str(raw["id"]),
                kind=_kind(raw),
                name=str(raw.get("name", "")),
                revision=self._revision(raw),
            )
            for raw in self._entries(collection_id)
        ]

    def _revision(self, raw: Doc) -> str:
        stats = []
        for media in raw.get("media", []):
            path = self._file(media.get("file"))
            stat = path.stat() if path.is_file() else None
            stats.append((stat.st_size, stat.st_mtime_ns) if stat else None)
        return _digest([raw, stats])

    def read_entry(self, collection_id: str, entry_id: str) -> Entry:
        """Read one entry."""
        for raw in self._entries(collection_id):
            if str(raw["id"]) == entry_id:
                return Entry(
                    entry_id=entry_id,
                    kind=_kind(raw),
                    name=str(raw.get("name", "")),
                    revision=self._revision(raw),
                    summary=str(raw.get("summary", "")),
                    body=str(raw.get("body", "")),
                    media=tuple(self._media_ref(m) for m in raw.get("media", [])),
                )
        raise ExternalSourceError(
            "not_found", "集合中沒有這個條目", details={"entry_id": entry_id}
        )

    def _media_ref(self, media: Doc) -> MediaRef:
        path = self._file(media.get("file"))
        stat = path.stat() if path.is_file() else None
        role = str(media.get("role", "other"))
        return MediaRef(
            media_id=str(media["id"]),
            title=str(media.get("title", "")),
            media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            role=cast("MediaRole", role) if role in MEDIA_ROLES else "other",
            revision=_digest(
                [media, stat.st_size, stat.st_mtime_ns] if stat else [media]
            ),
            author_approved=bool(media.get("author_approved", False)),
            size_bytes=stat.st_size if stat else None,
        )

    def fetch_media(self, collection_id: str, media_id: str) -> MediaBlob:
        """Read a picture file from the folder."""
        for raw in self._entries(collection_id):
            for media in raw.get("media", []):
                if str(media.get("id")) == media_id:
                    path = self._file(media.get("file"))
                    if not path.is_file():
                        break
                    if path.stat().st_size > MAX_FILE_BYTES:
                        raise ExternalSourceError("too_large", "圖片超過容量上限")
                    ref = self._media_ref(media)
                    return MediaBlob(media_id, ref.media_type, path.read_bytes())
        raise ExternalSourceError(
            "media_missing", "找不到這張圖片的檔案", details={"media_id": media_id}
        )

    def _documents(self, collection_id: str) -> list[Doc]:
        docs = self._collection(collection_id).get("documents", [])
        return [d for d in docs if isinstance(d, dict) and "id" in d]

    def list_documents(self, collection_id: str) -> list[DocumentRef]:
        """List documents in manifest order."""
        groups: dict[str, int] = {}
        refs = []
        for position, raw in enumerate(self._documents(collection_id)):
            group = str(raw.get("group", ""))
            groups.setdefault(group, len(groups))
            path = self._file(raw.get("file"))
            stat = path.stat() if path.is_file() else None
            refs.append(
                DocumentRef(
                    document_id=str(raw["id"]),
                    title=str(raw.get("title", "")),
                    group=group,
                    group_kind=str(raw.get("group_kind", "manuscript")),
                    group_position=groups[group],
                    position=position,
                    revision=_digest(
                        [raw, stat.st_size, stat.st_mtime_ns] if stat else [raw]
                    ),
                )
            )
        return refs

    def read_document(self, collection_id: str, document_id: str) -> Document:
        """Read a UTF-8 text document."""
        for ref, raw in zip(
            self.list_documents(collection_id),
            self._documents(collection_id),
            strict=True,
        ):
            if ref.document_id == document_id:
                path = self._file(raw.get("file"))
                if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                    break
                return Document(ref=ref, text=path.read_text(encoding="utf-8"))
        raise ExternalSourceError(
            "not_found", "找不到這份文件", details={"document_id": document_id}
        )


def _kind(raw: Doc) -> EntryKind:
    kind = str(raw.get("kind", "other"))
    return cast("EntryKind", kind) if kind in ENTRY_KINDS else "other"


def create(options: Mapping[str, str]) -> FolderSource:
    """Registry factory: the ``root`` option names the folder."""
    root = options.get("root", "")
    if not root:
        raise ExternalSourceError("config", "folder 來源需要 root（資料夾路徑）")
    return FolderSource(root)
