"""The contract every adapter must pass; subclass it once per adapter in your tests.

::

    from phasyn_components.external_sources.contract import (
        ContractSample,
        SourceContract,
    )


    class TestMyWikiContract(SourceContract):
        def make_source(self):
            return MyWikiSource(...)  # pointed at a fake or fixture

        def sample(self):
            return ContractSample(
                collection_id="demo", entry_id="hero", media_id="hero-1"
            )

pytest collects the inherited ``test_*`` methods. The suite never needs network access of its
own: point the adapter at a local fake. Override :meth:`SourceContract.make_unavailable_source`
to also check that an unreachable source raises ``unavailable``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass

from .base import ExternalSource
from .model import (
    ENTRY_KINDS,
    MEDIA_ROLES,
    Capabilities,
    ExternalSourceError,
    SourceInfo,
)


_MISSING = "phasyn-contract-missing-0"


@dataclass(frozen=True)
class ContractSample:
    """Identifiers that exist in the fixture behind the adapter under test."""

    collection_id: str
    entry_id: str
    media_id: str | None = None
    document_id: str | None = None


def _expect(condition: object, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _raises(
    kinds: set[str], call: Callable[..., object], *args: str
) -> ExternalSourceError:
    try:
        call(*args)
    except ExternalSourceError as exc:
        _expect(
            exc.kind in kinds,
            f"expected {sorted(kinds)}, got {exc.kind}: {exc.message}",
        )
        _expect(bool(exc.message), "errors must carry a message")
        return exc
    raise AssertionError(f"expected ExternalSourceError {sorted(kinds)}")


class SourceContract:
    """Behaviour shared by all adapters; subclasses supply the source and sample ids."""

    def make_source(self) -> ExternalSource:
        """Return the adapter under test, pointed at a fixture."""
        raise NotImplementedError

    def sample(self) -> ContractSample:
        """Return identifiers that exist in the fixture."""
        raise NotImplementedError

    def make_unavailable_source(self) -> ExternalSource | None:
        """Optionally return the adapter pointed at something unreachable."""
        return None

    def _info(self) -> tuple[ExternalSource, SourceInfo, Capabilities]:
        source = self.make_source()
        info = source.describe()
        return source, info, info.capabilities

    def test_describe(self) -> None:
        """The description names the adapter and declares entries."""
        source, info, caps = self._info()
        _expect(isinstance(source, ExternalSource), "adapters subclass ExternalSource")
        _expect(info.adapter and info.title, "adapter name and title are required")
        _expect(caps.entries, "every adapter serves entries")
        _expect(
            set(caps.entry_kinds) <= set(ENTRY_KINDS),
            "entry kinds use the shared vocabulary",
        )

    def test_collections_are_unique_and_stable(self) -> None:
        """Collections have unique ids and the same revision on repeated reads."""
        source = self.make_source()
        first = source.list_collections()
        ids = [c.collection_id for c in first]
        _expect(len(ids) == len(set(ids)), "collection ids are unique")
        _expect(self.sample().collection_id in ids, "the sample collection is listed")
        again = {c.collection_id: c.revision for c in source.list_collections()}
        _expect(
            all(again[c.collection_id] == c.revision for c in first),
            "revisions are stable",
        )

    def test_unknown_collection_is_not_found(self) -> None:
        """Unknown collections raise ``not_found``."""
        source = self.make_source()
        _raises({"not_found"}, source.list_entries, _MISSING)

    def test_entries_match_their_summaries(self) -> None:
        """Every listed entry reads back with the same id, kind, name and revision."""
        source = self.make_source()
        sample = self.sample()
        summaries = source.list_entries(sample.collection_id)
        ids = [s.entry_id for s in summaries]
        _expect(len(ids) == len(set(ids)), "entry ids are unique")
        _expect(sample.entry_id in ids, "the sample entry is listed")
        for summary in summaries:
            entry = source.read_entry(sample.collection_id, summary.entry_id)
            _expect(
                entry.entry_id == summary.entry_id, "read_entry returns the asked entry"
            )
            _expect(
                entry.kind == summary.kind and entry.kind in ENTRY_KINDS, "kinds agree"
            )
            _expect(entry.name == summary.name, "names agree")
            _expect(entry.revision == summary.revision, "revisions agree")
            media_ids = [m.media_id for m in entry.media]
            _expect(
                len(media_ids) == len(set(media_ids)), "an entry lists a picture once"
            )
            _expect(
                all(m.role in MEDIA_ROLES for m in entry.media),
                "roles use the shared vocabulary",
            )
        again = {
            s.entry_id: s.revision for s in source.list_entries(sample.collection_id)
        }
        _expect(
            all(again[s.entry_id] == s.revision for s in summaries),
            "revisions are stable",
        )

    def test_unknown_entry_is_not_found(self) -> None:
        """Unknown entries raise ``not_found``."""
        source = self.make_source()
        _raises({"not_found"}, source.read_entry, self.sample().collection_id, _MISSING)

    def test_media(self) -> None:
        """Declared media download with a matching hash; unknown media is ``media_missing``."""
        source, _, caps = self._info()
        sample = self.sample()
        if not caps.media:
            _raises({"unsupported"}, source.fetch_media, sample.collection_id, "x")
            return
        _expect(
            sample.media_id is not None,
            "a media sample is required when media is declared",
        )
        media_id = str(sample.media_id)
        blob = source.fetch_media(sample.collection_id, media_id)
        _expect(blob.media_id == media_id and blob.data, "the picture has bytes")
        _expect(
            blob.sha256 == hashlib.sha256(blob.data).hexdigest(),
            "hash covers the bytes",
        )
        _expect(
            blob.media_type.startswith("image/"), "pictures declare an image media type"
        )
        _raises(
            {"media_missing", "not_found"},
            source.fetch_media,
            sample.collection_id,
            _MISSING,
        )

    def test_documents(self) -> None:
        """Declared documents list in order and read back; others are ``unsupported``."""
        source, _, caps = self._info()
        sample = self.sample()
        if not caps.documents:
            _raises({"unsupported"}, source.list_documents, sample.collection_id)
            return
        refs = source.list_documents(sample.collection_id)
        ids = [r.document_id for r in refs]
        _expect(len(ids) == len(set(ids)), "document ids are unique")
        target = sample.document_id or (ids[0] if ids else None)
        _expect(
            target is not None,
            "a document sample is required when documents are declared",
        )
        document = source.read_document(sample.collection_id, str(target))
        _expect(
            document.ref.document_id == target,
            "read_document returns the asked document",
        )
        _expect(isinstance(document.text, str), "documents are text")
        _raises({"not_found"}, source.read_document, sample.collection_id, _MISSING)

    def test_unavailable(self) -> None:
        """An unreachable source raises ``unavailable`` (when the subclass can build one)."""
        source = self.make_unavailable_source()
        if source is not None:
            _raises({"unavailable"}, source.list_collections)
