"""Studio's own copy of external material: SQLite records plus content-addressed pictures.

Sync is incremental and additive:

* an entry is read again only when its revision token changed, and rewritten only when its
  content digest changed;
* a picture is downloaded only when its revision changed or its bytes are not stored yet;
  bytes are stored once per SHA-256 (``blobs/<aa>/<sha256>``) whatever their source;
* nothing is deleted: an entry or picture that disappears upstream is marked
  ``missing_since`` / ``detached_since`` and stays usable;
* each picture keeps an approval state, ``trial`` or ``author``. The source's hint (for
  novel-studio a title containing ``作者原稿``) sets it until someone changes it in Studio;
  from then on sync never overrides the Studio decision.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from phasyn_components.canonical import canonical_json, digest, sha256_hex
from phasyn_components.fs import atomic_write_bytes
from phasyn_components.timeutil import utc_now

from .base import ExternalSource
from .imagesize import image_size
from .model import (
    Document,
    Entry,
    EntryKind,
    EntrySummary,
    ExternalSourceError,
    MediaRef,
)
from .profiles import character_profile


Approval = Literal["trial", "author"]
APPROVALS: tuple[Approval, ...] = ("trial", "author")
SCHEMA_VERSION = 1
_FATAL = frozenset({"unavailable", "timeout", "config"})
_SCHEMA = (
    """CREATE TABLE collections (
        source_key TEXT NOT NULL, collection_id TEXT NOT NULL, adapter TEXT NOT NULL,
        location TEXT NOT NULL, title TEXT NOT NULL, revision TEXT NOT NULL, synced_at TEXT NOT NULL,
        PRIMARY KEY (source_key, collection_id))""",
    """CREATE TABLE entries (
        source_key TEXT NOT NULL, collection_id TEXT NOT NULL, entry_id TEXT NOT NULL,
        kind TEXT NOT NULL, name TEXT NOT NULL, revision TEXT NOT NULL, digest TEXT NOT NULL,
        document TEXT NOT NULL, first_seen TEXT NOT NULL, updated_at TEXT NOT NULL,
        missing_since TEXT, PRIMARY KEY (source_key, collection_id, entry_id))""",
    """CREATE TABLE entry_media (
        source_key TEXT NOT NULL, collection_id TEXT NOT NULL, entry_id TEXT NOT NULL,
        media_id TEXT NOT NULL, position INTEGER NOT NULL, detached_since TEXT,
        PRIMARY KEY (source_key, collection_id, entry_id, media_id))""",
    """CREATE TABLE media (
        source_key TEXT NOT NULL, collection_id TEXT NOT NULL, media_id TEXT NOT NULL,
        title TEXT NOT NULL, role TEXT NOT NULL, media_type TEXT NOT NULL, revision TEXT NOT NULL,
        sha256 TEXT, size_bytes INTEGER, width INTEGER, height INTEGER,
        approval TEXT NOT NULL, approval_origin TEXT NOT NULL, error TEXT,
        fetched_at TEXT, updated_at TEXT NOT NULL,
        PRIMARY KEY (source_key, collection_id, media_id))""",
    """CREATE TABLE blobs (
        sha256 TEXT PRIMARY KEY, size_bytes INTEGER NOT NULL, media_type TEXT NOT NULL,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE documents (
        source_key TEXT NOT NULL, collection_id TEXT NOT NULL, document_id TEXT NOT NULL,
        title TEXT NOT NULL, grp TEXT NOT NULL, revision TEXT NOT NULL, sha256 TEXT NOT NULL,
        text TEXT NOT NULL, read_at TEXT NOT NULL,
        PRIMARY KEY (source_key, collection_id, document_id))""",
    """CREATE TABLE pushes (
        source_key TEXT NOT NULL, collection_id TEXT NOT NULL, entry_id TEXT NOT NULL,
        project_id TEXT NOT NULL, studio_entry_id TEXT NOT NULL, studio_revision INTEGER NOT NULL,
        digest TEXT NOT NULL, pushed_at TEXT NOT NULL,
        PRIMARY KEY (source_key, collection_id, entry_id, project_id))""",
)
Row = dict[str, Any]
# Bump when the way entries are turned into mirror documents (profiles, roles) changes, so the
# next sync reads every entry again even though the source's own revisions did not move.
MAPPING_VERSION = 2


def _stored(revision: str) -> str:
    return f"{revision}#m{MAPPING_VERSION}"


@dataclass
class SyncReport:
    """What one sync changed; lists hold entry or media identifiers."""

    source_key: str
    collection_id: str
    collection_title: str = ""
    entries_added: list[str] = field(default_factory=list)
    entries_updated: list[str] = field(default_factory=list)
    entries_unchanged: int = 0
    entries_missing: list[str] = field(default_factory=list)
    media_downloaded: list[str] = field(default_factory=list)
    media_reused: list[str] = field(default_factory=list)
    media_unchanged: int = 0
    failures: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> Row:
        """A JSON-ready summary."""
        return {
            "source_key": self.source_key,
            "collection_id": self.collection_id,
            "collection_title": self.collection_title,
            "entries_added": self.entries_added,
            "entries_updated": self.entries_updated,
            "entries_unchanged": self.entries_unchanged,
            "entries_missing": self.entries_missing,
            "media_downloaded": self.media_downloaded,
            "media_reused": self.media_reused,
            "media_unchanged": self.media_unchanged,
            "failures": self.failures,
        }


def _entry_document(entry: Entry) -> Row:
    doc: Row = {
        "entry_id": entry.entry_id,
        "kind": entry.kind,
        "name": entry.name,
        "summary": entry.summary,
        "body": entry.body,
        "attributes": dict(entry.attributes),
        "media": [[m.media_id, m.role, m.title] for m in entry.media],
    }
    if entry.kind == "character":
        doc["profile"] = character_profile(
            entry.name, entry.summary, entry.body
        ).as_dict()
    return doc


class SourceMirror:
    """One local store for every source; ``source_key`` names the configured source."""

    def __init__(self, root: Path, *, clock: Callable[[], str] = utc_now) -> None:
        """Open (and on first use create) the store below ``root``."""
        self.root = root
        self.blob_root = root / "blobs"
        self._clock = clock
        self.blob_root.mkdir(parents=True, exist_ok=True)
        self.path = root / "mirror.sqlite"
        with self.connection() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            elif version != SCHEMA_VERSION:
                raise ExternalSourceError(
                    "config",
                    "無法讀取這個版本的外部來源資料庫",
                    details={"version": version},
                )

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """One transaction; rows come back as dictionaries."""
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def blob_path(self, sha256: str) -> Path:
        """Where the bytes with this hash are (or would be) stored."""
        return self.blob_root / sha256[:2] / sha256

    # ------------------------------------------------------------------ sync
    def sync(
        self,
        source: ExternalSource,
        source_key: str,
        collection_id: str,
        *,
        kinds: Iterable[EntryKind] | None = None,
    ) -> SyncReport:
        """Bring one collection up to date; see the module docstring for the rules.

        Raises:
            ExternalSourceError: when the collection is missing or the source is unreachable.
        """
        info = source.describe()
        collection = next(
            (c for c in source.list_collections() if c.collection_id == collection_id),
            None,
        )
        if collection is None:
            raise ExternalSourceError(
                "not_found",
                "外部來源沒有這個集合",
                details={"collection_id": collection_id},
            )
        wanted = set(kinds) if kinds is not None else None
        summaries = [
            s
            for s in source.list_entries(collection_id)
            if wanted is None or s.kind in wanted
        ]
        report = SyncReport(source_key, collection_id, collection.title)
        now = self._clock()
        with self.connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO collections VALUES (?,?,?,?,?,?,?)",
                (source_key, collection_id, info.adapter, info.location, collection.title,
                 collection.revision, now),
            )  # fmt: skip
        for summary in summaries:
            self._sync_entry(source, source_key, collection_id, summary, report)
        self._mark_missing(source_key, collection_id, summaries, wanted, report)
        return report

    def _sync_entry(
        self,
        source: ExternalSource,
        key: str,
        cid: str,
        summary: EntrySummary,
        report: SyncReport,
    ) -> None:
        with self.connection() as db:
            old = db.execute(
                "SELECT revision, digest, missing_since FROM entries"
                " WHERE source_key=? AND collection_id=? AND entry_id=?",
                (key, cid, summary.entry_id),
            ).fetchone()
        if (
            old is None
            or old["revision"] != _stored(summary.revision)
            or old["missing_since"]
        ):
            try:
                entry = source.read_entry(cid, summary.entry_id)
            except ExternalSourceError as exc:
                if exc.kind in _FATAL:
                    raise
                report.failures.append(
                    {
                        "entry_id": summary.entry_id,
                        "kind": exc.kind,
                        "message": exc.message,
                    }
                )
                return
            self._store_entry(key, cid, entry, old, report)
        else:
            report.entries_unchanged += 1
        self._fetch_media(source, key, cid, summary.entry_id, report)

    def _store_entry(
        self,
        key: str,
        cid: str,
        entry: Entry,
        old: sqlite3.Row | None,
        report: SyncReport,
    ) -> None:
        document = _entry_document(entry)
        content = digest(document)
        now = self._clock()
        with self.connection() as db:
            if old is not None and old["digest"] == content:
                db.execute(
                    "UPDATE entries SET revision=?, missing_since=NULL"
                    " WHERE source_key=? AND collection_id=? AND entry_id=?",
                    (_stored(entry.revision), key, cid, entry.entry_id),
                )
                report.entries_unchanged += 1
            else:
                db.execute(
                    """INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?,?,NULL)
                       ON CONFLICT (source_key, collection_id, entry_id) DO UPDATE SET
                       kind=excluded.kind, name=excluded.name, revision=excluded.revision,
                       digest=excluded.digest, document=excluded.document,
                       updated_at=excluded.updated_at, missing_since=NULL""",
                    (key, cid, entry.entry_id, entry.kind, entry.name, _stored(entry.revision), content,
                     canonical_json(document).decode(), now, now),
                )  # fmt: skip
                (report.entries_updated if old else report.entries_added).append(
                    entry.entry_id
                )
            self._link_media(db, key, cid, entry, now)

    def _link_media(
        self, db: sqlite3.Connection, key: str, cid: str, entry: Entry, now: str
    ) -> None:
        current = {m.media_id for m in entry.media}
        db.execute(
            "UPDATE entry_media SET detached_since=coalesce(detached_since, ?)"  # noqa: S608
            f" WHERE source_key=? AND collection_id=? AND entry_id=?"
            f" AND media_id NOT IN ({','.join('?' * len(current))})",
            (now, key, cid, entry.entry_id, *current),
        )
        for position, ref in enumerate(entry.media):
            db.execute(
                """INSERT INTO entry_media VALUES (?,?,?,?,?,NULL)
                   ON CONFLICT (source_key, collection_id, entry_id, media_id) DO UPDATE SET
                   position=excluded.position, detached_since=NULL""",
                (key, cid, entry.entry_id, ref.media_id, position),
            )
            self._upsert_media(db, key, cid, ref, now)

    @staticmethod
    def _upsert_media(
        db: sqlite3.Connection, key: str, cid: str, ref: MediaRef, now: str
    ) -> None:
        hint: Approval = "author" if ref.author_approved else "trial"
        old = db.execute(
            "SELECT revision, approval_origin FROM media"
            " WHERE source_key=? AND collection_id=? AND media_id=?",
            (key, cid, ref.media_id),
        ).fetchone()
        if old is None:
            db.execute(
                "INSERT INTO media VALUES (?,?,?,?,?,?,?,NULL,?,NULL,NULL,?,'source',NULL,NULL,?)",
                (key, cid, ref.media_id, ref.title, ref.role, ref.media_type, ref.revision,
                 ref.size_bytes, hint, now),
            )  # fmt: skip
            return
        stale = old["revision"] != ref.revision
        db.execute(
            """UPDATE media SET title=?, role=?, media_type=?, revision=?, updated_at=?,
               sha256=CASE WHEN ? THEN NULL ELSE sha256 END,
               approval=CASE WHEN approval_origin='source' THEN ? ELSE approval END
               WHERE source_key=? AND collection_id=? AND media_id=?""",
            (ref.title, ref.role, ref.media_type, ref.revision, now, stale, hint,
             key, cid, ref.media_id),
        )  # fmt: skip

    def _fetch_media(
        self,
        source: ExternalSource,
        key: str,
        cid: str,
        entry_id: str,
        report: SyncReport,
    ) -> None:
        with self.connection() as db:
            rows = db.execute(
                """SELECT m.media_id, m.sha256 FROM entry_media l JOIN media m
                   USING (source_key, collection_id, media_id)
                   WHERE l.source_key=? AND l.collection_id=? AND l.entry_id=?
                   AND l.detached_since IS NULL ORDER BY l.position""",
                (key, cid, entry_id),
            ).fetchall()
        for row in rows:
            if row["sha256"] and self.blob_path(row["sha256"]).is_file():
                report.media_unchanged += 1
                continue
            self._download(source, key, cid, row["media_id"], report)

    def _download(
        self,
        source: ExternalSource,
        key: str,
        cid: str,
        media_id: str,
        report: SyncReport,
    ) -> None:
        now = self._clock()
        try:
            blob = source.fetch_media(cid, media_id)
        except ExternalSourceError as exc:
            if exc.kind in _FATAL:
                raise
            with self.connection() as db:
                db.execute(
                    "UPDATE media SET error=? WHERE source_key=? AND collection_id=? AND media_id=?",
                    (f"{exc.kind}: {exc.message}"[:500], key, cid, media_id),
                )
            report.failures.append(
                {"media_id": media_id, "kind": exc.kind, "message": exc.message}
            )
            return
        sha = blob.sha256
        path = self.blob_path(sha)
        with self.connection() as db:
            known = db.execute("SELECT 1 FROM blobs WHERE sha256=?", (sha,)).fetchone()
            if known is None or not path.is_file():
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(path, blob.data)
                db.execute(
                    "INSERT OR IGNORE INTO blobs VALUES (?,?,?,?)",
                    (sha, len(blob.data), blob.media_type, now),
                )
                report.media_downloaded.append(media_id)
            else:
                report.media_reused.append(media_id)
            size = image_size(blob.data)
            db.execute(
                """UPDATE media SET sha256=?, size_bytes=?, media_type=?, width=?, height=?,
                   error=NULL, fetched_at=? WHERE source_key=? AND collection_id=? AND media_id=?""",
                (sha, len(blob.data), blob.media_type, size[0] if size else None,
                 size[1] if size else None, now, key, cid, media_id),
            )  # fmt: skip

    def _mark_missing(
        self,
        key: str,
        cid: str,
        summaries: list[EntrySummary],
        wanted: set[EntryKind] | None,
        report: SyncReport,
    ) -> None:
        seen = {s.entry_id for s in summaries}
        now = self._clock()
        with self.connection() as db:
            rows = db.execute(
                "SELECT entry_id, kind FROM entries WHERE source_key=? AND collection_id=?"
                " AND missing_since IS NULL",
                (key, cid),
            ).fetchall()
            for row in rows:
                if row["entry_id"] in seen or (
                    wanted is not None and row["kind"] not in wanted
                ):
                    continue
                db.execute(
                    "UPDATE entries SET missing_since=?"
                    " WHERE source_key=? AND collection_id=? AND entry_id=?",
                    (now, key, cid, row["entry_id"]),
                )
                report.entries_missing.append(row["entry_id"])

    # ------------------------------------------------------------------ queries
    def collections(self) -> list[Row]:
        """Every synced collection."""
        with self.connection() as db:
            return [
                dict(r) for r in db.execute("SELECT * FROM collections ORDER BY 1, 2")
            ]

    def entries(
        self, key: str, cid: str, *, kind: EntryKind | None = None
    ) -> list[Row]:
        """Mirrored entries with their profile (characters) and picture counts."""
        with self.connection() as db:
            rows = db.execute(
                """SELECT e.*, (SELECT count(*) FROM entry_media l WHERE l.source_key=e.source_key
                   AND l.collection_id=e.collection_id AND l.entry_id=e.entry_id
                   AND l.detached_since IS NULL) AS media_count
                   FROM entries e WHERE source_key=? AND collection_id=?
                   AND (? IS NULL OR kind=?) ORDER BY CAST(entry_id AS INTEGER), entry_id""",
                (key, cid, kind, kind),
            ).fetchall()
        return [_entry_row(r) for r in rows]

    def entry(self, key: str, cid: str, entry_id: str) -> Row:
        """One mirrored entry with its document and ordered references.

        Raises:
            ExternalSourceError: ``not_found`` when it was never synced.
        """
        with self.connection() as db:
            row = db.execute(
                "SELECT *, 0 AS media_count FROM entries"
                " WHERE source_key=? AND collection_id=? AND entry_id=?",
                (key, cid, entry_id),
            ).fetchone()
        if row is None:
            raise ExternalSourceError(
                "not_found",
                "尚未同步這個條目，請先執行同步",
                details={"entry_id": entry_id},
            )
        result = _entry_row(row)
        result["references"] = self.references(key, cid, entry_id)
        result["media_count"] = len(result["references"])
        return result

    def find(self, key: str, cid: str, query: str) -> list[Row]:
        """Entries whose id equals ``query`` or whose name or alias contains it."""
        hits = []
        for row in self.entries(key, cid):
            profile = row.get("profile") or {}
            names = [row["name"], profile.get("name", ""), *profile.get("aliases", [])]
            if row["entry_id"] == query or any(query and query in n for n in names):
                hits.append(row)
        return hits

    def references(self, key: str, cid: str, entry_id: str) -> list[Row]:
        """Attached pictures in reference order: author-approved first, then source order."""
        with self.connection() as db:
            rows = db.execute(
                """SELECT m.*, l.position FROM entry_media l JOIN media m
                   USING (source_key, collection_id, media_id)
                   WHERE l.source_key=? AND l.collection_id=? AND l.entry_id=?
                   AND l.detached_since IS NULL
                   ORDER BY m.approval='author' DESC, l.position""",
                (key, cid, entry_id),
            ).fetchall()
        refs = []
        for row in rows:
            ref = dict(row)
            ref.pop("source_key")
            ref.pop("collection_id")
            path = self.blob_path(row["sha256"]) if row["sha256"] else None
            ref["path"] = str(path) if path and path.is_file() else None
            refs.append(ref)
        return refs

    def set_approval(
        self, key: str, cid: str, media_id: str, approval: Approval
    ) -> None:
        """Record a Studio decision; later syncs keep it.

        Raises:
            ExternalSourceError: ``config`` for an unknown state, ``not_found`` for an unknown picture.
        """
        if approval not in APPROVALS:
            raise ExternalSourceError("config", "核准狀態必須是 trial 或 author")
        with self.connection() as db:
            changed = db.execute(
                "UPDATE media SET approval=?, approval_origin='studio', updated_at=?"
                " WHERE source_key=? AND collection_id=? AND media_id=?",
                (approval, self._clock(), key, cid, media_id),
            ).rowcount
        if not changed:
            raise ExternalSourceError(
                "not_found", "尚未同步這張圖片", details={"media_id": media_id}
            )

    def save_document(self, key: str, cid: str, document: Document) -> str:
        """Keep the text a scene was taken from; returns its SHA-256."""
        text_sha = sha256_hex(document.text.encode())
        with self.connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO documents VALUES (?,?,?,?,?,?,?,?,?)",
                (key, cid, document.ref.document_id, document.ref.title, document.ref.group,
                 document.ref.revision, text_sha, document.text, self._clock()),
            )  # fmt: skip
        return text_sha

    def last_push(
        self, key: str, cid: str, entry_id: str, project_id: str
    ) -> Row | None:
        """The last revision written to a Studio project for this entry, if any."""
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM pushes WHERE source_key=? AND collection_id=? AND entry_id=?"
                " AND project_id=?",
                (key, cid, entry_id, project_id),
            ).fetchone()
        return dict(row) if row else None

    def record_push(  # noqa: PLR0913 - one row of provenance
        self,
        key: str,
        cid: str,
        entry_id: str,
        project_id: str,
        *,
        studio_entry_id: str,
        studio_revision: int,
        content_digest: str,
    ) -> None:
        """Remember what was written so a later push can tell Studio edits apart."""
        with self.connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO pushes VALUES (?,?,?,?,?,?,?,?)",
                (key, cid, entry_id, project_id, studio_entry_id, studio_revision,
                 content_digest, self._clock()),
            )  # fmt: skip


def _entry_row(row: sqlite3.Row) -> Row:
    document = json.loads(row["document"])
    return {
        "entry_id": row["entry_id"],
        "kind": row["kind"],
        "name": row["name"],
        "revision": row["revision"],
        "digest": row["digest"],
        "updated_at": row["updated_at"],
        "missing_since": row["missing_since"],
        "media_count": row["media_count"],
        "summary": document.get("summary", ""),
        "profile": document.get("profile"),
    }
