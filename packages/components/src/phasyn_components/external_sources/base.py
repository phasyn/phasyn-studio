"""The adapter interface: implement it once per external application.

Every method is a read. An adapter never writes to the source and raises only
:class:`~phasyn_components.external_sources.model.ExternalSourceError` for I/O and data
problems, so sync, the CLI and the contract suite can tell "the service is down" from "the
work does not exist" from "a picture is gone" without knowing the adapter.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from .model import (
        Collection,
        Document,
        DocumentRef,
        Entry,
        EntrySummary,
        MediaBlob,
        SourceInfo,
    )

from .model import ExternalSourceError


class ExternalSource(ABC):
    """A read-only view of one external database.

    Required: :meth:`describe`, :meth:`list_collections`, :meth:`list_entries` and
    :meth:`read_entry`. Documents and media are optional; an adapter that serves them sets
    the matching :class:`~phasyn_components.external_sources.model.Capabilities` flag and
    overrides the methods. Identifiers are opaque strings chosen by the adapter and must stay
    stable across calls, because Studio keeps them as provenance.
    """

    @abstractmethod
    def describe(self) -> SourceInfo:
        """Return the adapter name, title, location and capabilities (no I/O needed)."""

    @abstractmethod
    def list_collections(self) -> list[Collection]:
        """List the collections (for example the works of a novel workbench)."""

    @abstractmethod
    def list_entries(self, collection_id: str) -> list[EntrySummary]:
        """List every entry of a collection with a revision token for change detection.

        Raises:
            ExternalSourceError: ``not_found`` when the collection does not exist.
        """

    @abstractmethod
    def read_entry(self, collection_id: str, entry_id: str) -> Entry:
        """Read one entry with its body and ordered pictures.

        Raises:
            ExternalSourceError: ``not_found`` when the collection or entry does not exist.
        """

    def list_documents(self, collection_id: str) -> list[DocumentRef]:
        """List the readable text units of a collection in reading order.

        Raises:
            ExternalSourceError: ``unsupported`` unless the adapter serves documents.
        """
        raise _unsupported(self, "documents", collection_id)

    def read_document(self, collection_id: str, document_id: str) -> Document:
        """Read one text unit.

        Raises:
            ExternalSourceError: ``unsupported`` unless the adapter serves documents.
        """
        raise _unsupported(self, "documents", f"{collection_id}/{document_id}")

    def fetch_media(self, collection_id: str, media_id: str) -> MediaBlob:
        """Download the bytes of one picture.

        Raises:
            ExternalSourceError: ``unsupported`` unless the adapter serves media;
                ``media_missing`` when the picture is gone.
        """
        raise _unsupported(self, "media", f"{collection_id}/{media_id}")


def _unsupported(source: ExternalSource, what: str, target: str) -> ExternalSourceError:
    return ExternalSourceError(
        "unsupported",
        f"此外部來源不提供 {what}",
        details={"adapter": type(source).__name__, "target": target},
    )
