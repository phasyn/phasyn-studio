"""The step output cache: reuse the outputs of an earlier identical call.

A step is cacheable when its provider declares ``facts.output_cache`` (its outputs depend only on inputs, parameters
and what it loaded) and its Node reports the component's ``loaded_identity``. The key
(:func:`phasyn_components.output_cache.step_key`) covers the declaration, the loaded identity, the provider, the
frozen invoke parameters and the inputs by content, never node-local paths or file ids alone.

- Hit: the step succeeds without a call; its outputs are the earlier call's very FileRefs (nothing is copied), and
  ``steps[sid].output_cache`` names the call that made them. Every file of the entry is checked first on the Node that
  owns it: a missing file forgets the entry and the step calls its component as usual; an unreachable Node only
  makes this step miss.
- Miss: the call goes out as usual; when it succeeds and the identity its result reports is the one the key was
  computed from, its outputs are stored.
- The entries live in ``config/output-cache.json``. Everything under ``config/`` is a root of the storage cleanup's
  reference graph and the run purge keeps the files an entry names, so a cached file stays while the cache names it.
  Over ``max_entries`` or ``max_bytes`` the least recently used entries are forgotten (forgetting deletes no file:
  the files stay with the run that made them). ``DELETE /api/output-cache`` forgets all entries or one.
- ``RunRequest.no_cache`` = true: no step of that run reads or writes the cache.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
from collections import OrderedDict
from collections.abc import Iterator, Mapping
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import APIRouter, Request
from phasyn_components import contracts, output_cache
from phasyn_components.canonical import read_json
from phasyn_components.errors import ComponentError, exception_message
from phasyn_components.fs import atomic_write_json
from phasyn_components.timeutil import utc_now
from phasyn_components.typed import file_links, is_fileref
from phasyn_server.http import json_response
from starlette.responses import JSONResponse

from ..nodeclient import CONNECT_TIMEOUT_S


if TYPE_CHECKING:
    from ..state import Controller

log = logging.getLogger("phasyn_controller.output_cache")

CACHE_FILE = "output-cache.json"
FORMAT_VERSION = 1
KEY_RE = re.compile(r"[0-9a-f]{64}")
CHECK_TIMEOUT = httpx.Timeout(
    connect=CONNECT_TIMEOUT_S, read=10.0, write=10.0, pool=CONNECT_TIMEOUT_S
)
FileKey = tuple[str, str]


def _files(value: Any) -> Iterator[Mapping[str, Any]]:
    """Every FileRef in a JSON value, with its ``metadata.links`` attachments (attachments of attachments too)."""
    stack = [value]
    while stack:
        current = stack.pop()
        if is_fileref(current):
            yield current
            stack.extend(file_links(current).values())
        elif isinstance(current, Mapping):
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def file_keys(value: Any) -> dict[FileKey, Mapping[str, Any]]:
    """(node_id, file_id) → FileRef of every file a JSON value names (deduplicated)."""
    return {
        (str(ref["node_id"]).lower(), str(ref["file_id"]).lower()): ref
        for ref in _files(value)
    }


def _duration_ms(started: Any, finished: Any) -> int | None:
    try:
        delta = datetime.fromisoformat(str(finished)) - datetime.fromisoformat(
            str(started)
        )
    except ValueError:
        return None
    ms = round(delta.total_seconds() * 1000)
    return ms if ms >= 0 else None


class OutputCache:
    """The Controller's step output cache: entries in LRU order (oldest first), persisted after every change."""

    def __init__(self, ctl: Controller) -> None:
        """Read the limits; the entries are read by :meth:`open`."""
        self.ctl = ctl
        self.max_entries = ctl.config.output_cache.max_entries
        self.max_bytes = ctl.config.output_cache.max_bytes
        self.path: Path = ctl.data_dir / "config" / CACHE_FILE
        self.entries: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        """Whether the cache may be read or written at all."""
        return self.max_entries > 0

    # ------------------------------------------------------------------ persistence
    def open(self) -> None:
        """Read ``config/output-cache.json`` (blocking). An unreadable file starts an empty cache and is kept aside."""
        if not self.path.exists():
            return
        try:
            doc = read_json(self.path)
            items = doc["entries"] if doc.get("version") == FORMAT_VERSION else []
            entries = OrderedDict(
                (str(item["key"]), dict(item))
                for item in items
                if isinstance(item, dict) and isinstance(item.get("key"), str)
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning(
                "步驟輸出快取無法讀取，改用空的快取：%s", exception_message(exc)
            )
            return
        self.entries = entries
        self._evict()

    def _write(self, entries: list[dict[str, Any]]) -> None:
        atomic_write_json(
            self.path, {"version": FORMAT_VERSION, "entries": entries}, indent=None
        )

    async def _save(self) -> None:
        """Persist the entries (caller holds the lock); a failed write only logs: memory stays authoritative."""
        snapshot = [copy.deepcopy(item) for item in self.entries.values()]
        try:
            await asyncio.to_thread(self._write, snapshot)
        except (OSError, ValueError) as exc:
            log.error(  # noqa: TRY400 — keep external failures out of tracebacks.
                "步驟輸出快取寫入失敗：%s", exception_message(exc)
            )

    def _evict(self) -> int:
        removed = 0
        total = sum(int(item.get("size_bytes") or 0) for item in self.entries.values())
        while self.entries and (
            len(self.entries) > self.max_entries or total > self.max_bytes
        ):
            _, item = self.entries.popitem(last=False)
            total -= int(item.get("size_bytes") or 0)
            removed += 1
        return removed

    # ------------------------------------------------------------------ key
    def key_for(
        self,
        request: Mapping[str, Any],
        descriptor: Mapping[str, Any] | None,
        entry: Mapping[str, Any],
        inputs: Mapping[str, Any],
    ) -> tuple[str, str] | None:
        """(key, loaded identity) of a step about to be called, or None when it may not use the cache."""
        if not self.enabled or request.get("no_cache") is True or descriptor is None:
            return None
        decl = output_cache.declared(descriptor.get("facts"))
        identity = descriptor.get("loaded_identity")
        if decl is None or not isinstance(identity, str) or not identity:
            return None
        settings = descriptor.get("settings") or {}
        frozen = entry.get("load_revision")
        if frozen is not None and settings.get("loaded_revision") != frozen:
            return None  # the call itself would be refused: the component no longer has the frozen revision
        key = output_cache.step_key(
            provider_id=str(descriptor["provider_id"]),
            runtime_id=str(descriptor["runtime_id"]),
            declaration=decl,
            identity=identity,
            parameters=entry.get("invoke_snapshot") or {},
            inputs=inputs,
        )
        return key, identity

    # ------------------------------------------------------------------ lookup
    async def _exists(self, ref: Mapping[str, Any]) -> bool | None:
        """True = the file is published on its owner; False = it is gone; None = its owner cannot answer now."""
        ctl = self.ctl
        node_id = str(ref["node_id"]).lower()
        file_id = str(ref["file_id"]).lower()
        if node_id == ctl.instance_id:
            # the Controller's own uploads (reference images an output names): meta.json keeps the FileRef under
            # "fileref", so the published hash is meta["fileref"]["sha256"]
            meta = await asyncio.to_thread(ctl.files.meta, file_id)
            published = (meta or {}).get("fileref") or {}
            return published.get("sha256") == ref.get("sha256")
        try:
            endpoint = ctl.catalog.endpoint_for_read(node_id)
            resp = await ctl.http.get(
                f"{endpoint}/api/files/{file_id}",
                headers={"Range": "bytes=0-0"},
                timeout=CHECK_TIMEOUT,
            )
        except (ComponentError, httpx.HTTPError):
            return None
        if resp.status_code in (HTTPStatus.OK, HTTPStatus.PARTIAL_CONTENT):
            return True
        if resp.status_code == HTTPStatus.NOT_FOUND:
            return False
        return None

    async def lookup(self, key: str) -> tuple[dict[str, Any] | None, str | None]:
        """(entry, None) on a verified hit; (None, why) when the step must call its component."""
        item = self.entries.get(key)
        if item is None:
            return None, None
        checks = await asyncio.gather(
            *(self._exists(ref) for ref in file_keys(item["outputs"]).values())
        )
        if any(found is False for found in checks):
            async with self._lock:
                if self.entries.pop(key, None) is not None:
                    await self._save()
            return None, "missing_file"
        if any(found is None for found in checks):
            return None, "file_unreachable"
        async with self._lock:
            current = self.entries.get(key)
            if current is None:
                return None, None
            current["hits"] = int(current.get("hits") or 0) + 1
            current["last_used_at"] = utc_now()
            self.entries.move_to_end(key)
            await self._save()
            return copy.deepcopy(current), None

    # ------------------------------------------------------------------ store
    async def store(  # noqa: PLR0913 - one field each of the stored entry.
        self,
        key: str,
        identity: str,
        *,
        provider_id: str,
        entry: Mapping[str, Any],
        outputs: Mapping[str, Any],
        settings: Any,
    ) -> str | None:
        """Store a succeeded call's outputs under ``key``; the reason when they are not stored."""
        reported = output_cache.loaded_identity(settings)
        if reported != identity:
            return "identity_changed"  # the call ran with another loaded identity than the key names
        refs = file_keys(outputs)
        size = sum(int(ref.get("size_bytes") or 0) for ref in refs.values())
        if size > self.max_bytes:
            return "too_large"
        now = utc_now()
        item = {
            "key": key,
            "provider_id": provider_id,
            "node_id": str(entry["node_id"]),
            "component_id": str(entry["component_id"]),
            "outputs": copy.deepcopy(dict(outputs)),
            "settings": copy.deepcopy(settings),
            "source": {
                "call_id": entry.get("call_id"),
                "recording_id": entry.get("recording_id"),
                "node_id": str(entry["node_id"]),
                "component_id": str(entry["component_id"]),
                "finished_at": entry.get("finished_at"),
                "duration_ms": _duration_ms(
                    entry.get("started_at"), entry.get("finished_at")
                ),
            },
            "created_at": now,
            "last_used_at": now,
            "hits": 0,
            "size_bytes": size,
            "files": len(refs),
        }
        async with self._lock:
            self.entries[key] = item
            self.entries.move_to_end(key)
            self._evict()
            await self._save()
        return None if key in self.entries else "evicted"

    # ------------------------------------------------------------------ retention and management
    def file_keys(self) -> set[FileKey]:
        """Every file an entry names (the run purge keeps them; called from worker threads too)."""
        out: set[FileKey] = set()
        for item in list(self.entries.values()):  # the purge plans in a worker thread
            out |= set(file_keys(item.get("outputs")))
        return out

    async def clear(self, key: str | None = None) -> int:
        """Forget every entry, or only ``key``; files are never deleted here."""
        async with self._lock:
            if key is None:
                removed = len(self.entries)
                self.entries.clear()
            else:
                removed = 1 if self.entries.pop(key, None) is not None else 0
            if removed:
                await self._save()
            return removed

    def report(self) -> dict[str, Any]:
        """The OutputCacheReport (most recently used first)."""
        items = [
            {
                k: item.get(k)
                for k in (
                    "key",
                    "provider_id",
                    "node_id",
                    "component_id",
                    "created_at",
                    "last_used_at",
                    "hits",
                    "size_bytes",
                    "files",
                )
            }
            for item in reversed(self.entries.values())
        ]
        return {
            "enabled": self.enabled,
            "max_entries": self.max_entries,
            "max_bytes": self.max_bytes,
            "entries": len(items),
            "total_bytes": sum(int(item["size_bytes"] or 0) for item in items),
            "items": items,
        }


def routes(ctl: Controller) -> APIRouter:
    """``GET /api/output-cache`` and ``DELETE /api/output-cache[?key=]``."""
    router = APIRouter()

    @router.get("/api/output-cache")
    async def report() -> JSONResponse:
        doc = ctl.runner.output_cache.report()
        contracts.validate("OutputCacheReport", doc, what="步驟輸出快取報告")
        return json_response(doc)

    @router.delete("/api/output-cache")
    async def clear(request: Request) -> JSONResponse:
        key = request.query_params.get("key")
        if key is not None and KEY_RE.fullmatch(key) is None:
            raise ComponentError(
                "INVALID_ARGUMENT",
                "key 必須是 64 個小寫十六進位字元",
                details={"field_paths": ["key"]},
            )
        cache = ctl.runner.output_cache
        removed = await cache.clear(key)
        return json_response({"removed": removed, "entries": len(cache.entries)})

    return router


__all__ = ["CACHE_FILE", "OutputCache", "file_keys", "routes"]
