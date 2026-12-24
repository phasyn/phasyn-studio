"""External data sources: one read-only adapter interface, a registry and Studio's local mirror.

Studio reads material it does not own (a novel workbench's characters, pictures and chapters, a
folder of reference art) through :class:`ExternalSource` adapters. Built-in adapters are
``novel-studio`` and ``folder``; other packages add adapters through the
``phasyn_studio.external_sources`` entry point group without changing Studio.
:class:`SourceMirror` copies entries and pictures into
Studio's own store with provenance, content-hash deduplication and additive, incremental sync.
"""

from __future__ import annotations

from .base import ExternalSource
from .mirror import SourceMirror, SyncReport
from .model import (
    Capabilities,
    Collection,
    Document,
    DocumentRef,
    Entry,
    EntrySummary,
    ExternalSourceError,
    MediaBlob,
    MediaRef,
    SourceInfo,
)
from .profiles import CharacterProfile, character_profile
from .registry import (
    ENTRY_POINT_GROUP,
    AdapterSpec,
    OptionSpec,
    create_source,
    discover,
)


__all__ = [
    "ENTRY_POINT_GROUP",
    "AdapterSpec",
    "Capabilities",
    "CharacterProfile",
    "Collection",
    "Document",
    "DocumentRef",
    "Entry",
    "EntrySummary",
    "ExternalSource",
    "ExternalSourceError",
    "MediaBlob",
    "MediaRef",
    "OptionSpec",
    "SourceInfo",
    "SourceMirror",
    "SyncReport",
    "character_profile",
    "create_source",
    "discover",
]
