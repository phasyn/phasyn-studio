"""Read-only records shared by every external source adapter.

An adapter turns another application's data (a novel workbench, a folder, a wiki) into these
records. They carry only what Studio needs to pick characters, reference pictures and story text,
plus the provenance (``revision`` tokens, media identities) that incremental sync relies on.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Literal

from phasyn_components.errors import ComponentError


EntryKind = Literal["character", "place", "organization", "item", "concept", "other"]
MediaRole = Literal["portrait", "reference", "expression", "other"]
ErrorKind = Literal[
    "unavailable",
    "timeout",
    "not_found",
    "media_missing",
    "invalid_response",
    "too_large",
    "unsupported",
    "config",
]

ENTRY_KINDS: tuple[EntryKind, ...] = (
    "character",
    "place",
    "organization",
    "item",
    "concept",
    "other",
)
MEDIA_ROLES: tuple[MediaRole, ...] = ("portrait", "reference", "expression", "other")

# Stable Studio error codes (``phasyn_components.errors``) for each source error kind.
_CODES: dict[str, str] = {
    "unavailable": "RUNTIME_UNAVAILABLE",
    "timeout": "CALL_TIMEOUT",
    "not_found": "NOT_FOUND",
    "media_missing": "FILE_NOT_FOUND",
    "invalid_response": "PROTOCOL_ERROR",
    "too_large": "INPUT_TOO_LARGE",
    "unsupported": "UNSUPPORTED_SETTING",
    "config": "INVALID_ARGUMENT",
}


class ExternalSourceError(Exception):
    """A classified failure of an external source; adapters raise nothing else for I/O."""

    def __init__(
        self, kind: ErrorKind, message: str, *, details: dict[str, Any] | None = None
    ) -> None:
        """Keep the error kind, a Traditional Chinese message and safe details."""
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.message = message
        self.details = dict(details or {})

    @property
    def code(self) -> str:
        """The Studio error code used when the failure crosses an API boundary."""
        return _CODES[self.kind]

    def to_component_error(self) -> ComponentError:
        """Convert to the structured error every Studio surface already renders."""
        return ComponentError(
            self.code, self.message, details={"source_error": self.kind, **self.details}
        )


@dataclass(frozen=True)
class Capabilities:
    """What an adapter can serve; sync and the CLI skip what is not declared."""

    entries: bool = True
    documents: bool = False
    media: bool = False
    incremental: bool = True
    entry_kinds: tuple[EntryKind, ...] = ENTRY_KINDS


@dataclass(frozen=True)
class SourceInfo:
    """The adapter name, a display title, where it reads from and its capabilities."""

    adapter: str
    title: str
    location: str
    capabilities: Capabilities


@dataclass(frozen=True)
class Collection:
    """A top-level set of entries and documents, such as one novel."""

    collection_id: str
    title: str
    revision: str
    summary: str = ""


@dataclass(frozen=True)
class MediaRef:
    """A picture attached to an entry, in the source's order (the first is the main one).

    ``revision`` changes whenever the bytes may have changed. ``author_approved`` is the
    source's own hint that the author supplied or approved the picture; Studio keeps its
    own approval state on top of it.
    """

    media_id: str
    title: str
    media_type: str
    role: MediaRole
    revision: str
    author_approved: bool = False
    size_bytes: int | None = None


@dataclass(frozen=True)
class EntrySummary:
    """An entry as listed; ``revision`` decides whether the full entry is read again."""

    entry_id: str
    kind: EntryKind
    name: str
    revision: str


@dataclass(frozen=True)
class Entry:
    """A full entry: display name, short summary, Markdown body and pictures."""

    entry_id: str
    kind: EntryKind
    name: str
    revision: str
    summary: str = ""
    body: str = ""
    media: tuple[MediaRef, ...] = ()
    attributes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class DocumentRef:
    """A readable text unit (a chapter), placed in a group (a volume) by position."""

    document_id: str
    title: str
    group: str
    group_kind: str
    group_position: int
    position: int
    revision: str


@dataclass(frozen=True)
class Document:
    """A text unit with its full text."""

    ref: DocumentRef
    text: str


@dataclass(frozen=True)
class MediaBlob:
    """The bytes of one picture together with their declared media type."""

    media_id: str
    media_type: str
    data: bytes

    @property
    def sha256(self) -> str:
        """The content hash used for deduplication and provenance."""
        return hashlib.sha256(self.data).hexdigest()
