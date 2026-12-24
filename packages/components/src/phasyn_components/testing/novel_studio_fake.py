"""A synthetic, in-process stand-in for a novel-studio service (test fixture only).

It serves the read routes the ``novel-studio`` adapter uses from a mutable :class:`FakeLibrary`
on ``127.0.0.1`` with an ephemeral port, so adapter, mirror and CLI tests never depend on a real
service. All names, texts and pictures are synthetic.
"""

from __future__ import annotations

import json
import re
import struct
import threading
import time
import zlib
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, Self


Doc = dict[str, Any]
BAR = chr(
    0xFF5C
)  # the full-width bar novel-studio names use between nickname and full name
_ROUTES = (
    (re.compile(r"^/api/works$"), "works"),
    (re.compile(r"^/api/works/(\d+)$"), "work"),
    (re.compile(r"^/api/works/(\d+)/codex$"), "codex"),
    (re.compile(r"^/api/works/(\d+)/images$"), "images"),
    (re.compile(r"^/api/chapters/(\d+)$"), "chapter"),
    (re.compile(r"^/api/assets/(\d+)$"), "asset"),
)


def tiny_png(seed: int, width: int = 3, height: int = 2) -> bytes:
    """A valid RGB PNG whose pixels depend on ``seed`` (distinct bytes per seed)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + bytes((seed + i) % 256 for i in range(width * 3))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


_SAMPLE = json.loads(
    resources.files(__package__)
    .joinpath("novel_studio_sample.json")
    .read_text(encoding="utf-8")
)
CHARACTER_BODY: str = _SAMPLE["codex"]["7"][0]["body"]
_MESSAGES: dict[str, str] = _SAMPLE["errors"]


@dataclass
class FakeLibrary:
    """The synthetic data the fake serves; tests may edit it between requests."""

    works: list[Doc] = field(default_factory=list)
    codex: dict[int, list[Doc]] = field(default_factory=dict)
    images: dict[int, list[Doc]] = field(default_factory=dict)
    assets: dict[int, bytes] = field(default_factory=dict)
    volumes: dict[int, list[Doc]] = field(default_factory=dict)
    chapters: dict[int, Doc] = field(default_factory=dict)
    send_roles: bool = True
    delay_s: float = 0.0
    requests: list[str] = field(default_factory=list)

    @classmethod
    def sample(cls) -> Self:
        """Work 7 with three characters, one place, four pictures and two chapters."""
        lib = cls()
        lib.works = [dict(work) for work in _SAMPLE["works"]]
        lib.assets = {
            int(k): tiny_png(seed) for k, seed in _SAMPLE["asset_seeds"].items()
        }
        for key, rows in _SAMPLE["images"].items():
            lib.images[int(key)] = [lib.image(*row) for row in rows]
        for key, rows in _SAMPLE["codex"].items():
            lib.codex[int(key)] = [
                lib.entry(
                    row["id"],
                    row["category"],
                    row["name"],
                    images=row["images"],
                    roles=row["roles"],
                    body=row["body"],
                )
                for row in rows
            ]
        lib.volumes = {
            int(k): json.loads(json.dumps(v)) for k, v in _SAMPLE["volumes"].items()
        }
        lib.chapters = {int(k): dict(v) for k, v in _SAMPLE["chapters"].items()}
        return lib

    def image(self, image_id: int, asset_id: int, title: str) -> Doc:
        """A gallery image row pointing at ``asset_id``."""
        return {
            "id": image_id,
            "workId": 7,
            "assetId": asset_id,
            "title": title,
            "note": "",
            "mediaType": "image/png",
            "byteSize": len(self.assets.get(asset_id, b"")),
            "usageCount": 0,
            "createdAt": 1,
            "updatedAt": 1,
        }

    @staticmethod
    def entry(  # noqa: PLR0913 - one synthetic row
        entry_id: int,
        category: str,
        name: str,
        *,
        images: list[int],
        roles: list[str],
        body: str,
    ) -> Doc:
        """A codex entry row."""
        return {
            "id": entry_id,
            "workId": 7,
            "category": category,
            "name": name,
            "summary": f"{name} 的摘要",
            "body": body,
            "position": entry_id,
            "imageIds": images,
            "imageRoles": roles,
            "createdAt": 1,
            "updatedAt": 1,
        }

    def respond(self, path: str) -> tuple[int, bytes, str]:
        """Answer one GET like the real service (JSON errors with ``code`` and ``message``)."""
        self.requests.append(path)
        for pattern, name in _ROUTES:
            match = pattern.match(path)
            if match:
                return self._route(name, int(match.group(1)) if match.groups() else 0)
        return _error(404, "not_found", _MESSAGES["route"])

    def _route(self, name: str, key: int) -> tuple[int, bytes, str]:  # noqa: PLR0911
        if name == "works":
            return _json(self.works)
        if name == "asset":
            data = self.assets.get(key)
            return (
                (200, data, "application/octet-stream")
                if data
                else _error(404, "not_found", _MESSAGES["asset"])
            )
        if name == "chapter":
            chapter = self.chapters.get(key)
            return (
                _json(chapter)
                if chapter
                else _error(404, "not_found", _MESSAGES["chapter"])
            )
        if key not in {work["id"] for work in self.works}:
            return _error(404, "not_found", _MESSAGES["work"])
        if name == "codex":
            rows = self.codex.get(key, [])
            if not self.send_roles:
                rows = [
                    {k: v for k, v in row.items() if k != "imageRoles"} for row in rows
                ]
            return _json(rows)
        if name == "images":
            return _json(self.images.get(key, []))
        work = next(w for w in self.works if w["id"] == key)
        return _json({"work": work, "volumes": self.volumes.get(key, [])})


def _json(doc: object) -> tuple[int, bytes, str]:
    return 200, json.dumps(doc, ensure_ascii=False).encode(), "application/json"


def _error(status: int, code: str, message: str) -> tuple[int, bytes, str]:
    body = {
        "code": code,
        "message": message,
        "retryable": False,
        "currentVersion": None,
    }
    return status, json.dumps(body, ensure_ascii=False).encode(), "application/json"


class FakeNovelStudio:
    """Run :class:`FakeLibrary` on ``127.0.0.1:<ephemeral>`` for the life of a ``with`` block."""

    def __init__(self, library: FakeLibrary | None = None) -> None:
        """Serve ``library`` (the synthetic sample by default)."""
        self.library = library or FakeLibrary.sample()
        lib = self.library

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if lib.delay_s:
                    time.sleep(lib.delay_s)
                status, body, media_type = lib.respond(self.path)
                self.send_response(status)
                self.send_header("Content-Type", media_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        """The base address, ``http://127.0.0.1:<port>``."""
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}"

    def __enter__(self) -> Self:
        """Start serving in a daemon thread."""
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        """Stop the server and wait for its thread."""
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
