"""``phasyn-studio sources``: read-only external sources, the mirror and casting into a Controller project."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from phasyn_cli import main as cli
from phasyn_cli.common import EXIT_FAILED
from phasyn_cli.source_cast import cast_characters
from phasyn_components import contracts
from phasyn_components.external_sources import SourceMirror
from phasyn_components.external_sources.novel_studio import NovelStudioSource
from phasyn_components.settings import normalize_recording
from phasyn_components.testing import ids
from phasyn_components.testing.novel_studio_fake import FakeNovelStudio, tiny_png
from phasyn_controller import ControllerConfig, create_app

HOST = "http://controller.test"


@pytest.fixture
def fake() -> Iterator[FakeNovelStudio]:
    with FakeNovelStudio() as server:
        yield server


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, Any, str]:
    code = cli.main(["sources", *argv])
    out, err = capsys.readouterr()
    return code, (json.loads(out) if "--json" in argv and code == 0 else out), err


def test_cli_lists_syncs_and_reads_chapters(
    fake: FakeNovelStudio, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    common = ("--url", fake.url, "--store", str(tmp_path / "m"), "--json")
    code, works, _ = _run(capsys, "collections", *common)
    assert code == 0 and [w["collection_id"] for w in works] == ["7", "8"]
    code, report, _ = _run(capsys, "sync", *common, "--collection", "7", "--kind", "character")
    assert code == 0 and sorted(report["entries_added"]) == ["31", "32", "33"]
    code, chars, _ = _run(capsys, "characters", *common, "--collection", "7")
    assert [c["profile"]["name"] for c in chars] == ["甲", "乙", "丙"]
    code, entry, _ = _run(capsys, "refs", *common, "--collection", "7", "--entry", "甲")
    assert [(r["media_id"], r["approval"]) for r in entry["references"]] == [("2", "author"), ("1", "trial")]
    code, _, _ = _run(capsys, "approve", *common, "--collection", "7", "--media", "1", "--status", "author")
    assert code == 0
    code, scene, _ = _run(
        capsys, "chapter", *common, "--collection", "7", "--volume", "第一卷", "--chapter", "3", "--paragraphs", "2-3"
    )
    assert code == 0 and scene["title"] == "第三話 - 晨間散步"
    assert scene["paragraphs"] == [{"n": 2, "text": "花開了。"}, {"n": 3, "text": "鳥叫了。"}]
    code, text, _ = _run(
        capsys, "refs", "--url", fake.url, "--store", str(tmp_path / "m"), "--collection", "7", "--entry", "31"
    )
    assert code == 0 and "畫面生成描述：藍色短髮" in text


def test_cli_reports_classified_errors(
    fake: FakeNovelStudio, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{sock.getsockname()[1]}"
    code, _, err = _run(capsys, "collections", "--url", closed, "--store", str(tmp_path))
    assert code == EXIT_FAILED and "unavailable" in err
    code, _, err = _run(capsys, "entries", "--url", fake.url, "--store", str(tmp_path), "--collection", "999")
    assert code == EXIT_FAILED and "not_found" in err and "作品" in err
    code, _, err = _run(
        capsys, "refs", "--url", fake.url, "--store", str(tmp_path), "--collection", "7", "--entry", "甲"
    )
    assert code == EXIT_FAILED and "not_found" in err  # not synced yet


def _project() -> dict[str, Any]:
    shot = {
        "shot_id": "s1", "title": "晨間散步", "prompt": "Two children in a field", "frames": 124, "seed": 42,
        "seed_locked": False, "route": "route-a", "steps": None, "video_shift": None, "audio_shift": None,
        "enabled": True, "in_frame": 0, "out_frame": None, "takes": [], "active_take_id": None, "note": "",
    }  # fmt: skip
    return {
        "project_id": "p1", "title": "測試專案", "revision": 0, "created_at": "2026-10-17T00:00:00.000Z",
        "updated_at": "2026-10-17T00:00:00.000Z", "format": {"width": 768, "height": 448, "fps": {"num": 24, "den": 1}},
        "defaults": {"frames": 124, "route": "route-a", "steps": None}, "shots": [shot], "exports": [],
    }  # fmt: skip


class _Bridge(httpx.BaseTransport):
    """Synchronous transport into the ASGI app running on a background event loop."""

    def __init__(self, app: Any, loop: asyncio.AbstractEventLoop) -> None:
        self.inner = httpx.ASGITransport(app=app)
        self.loop = loop

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read()

        async def call() -> httpx.Response:
            forwarded = httpx.Request(request.method, request.url, headers=request.headers, content=body)
            response = await self.inner.handle_async_request(forwarded)
            content = await response.aread()
            return httpx.Response(response.status_code, headers=response.headers, content=content)

        return asyncio.run_coroutine_threadsafe(call(), self.loop).result(timeout=30)


@pytest.fixture
def controller(tmp_path: Path) -> Iterator[httpx.Client]:
    doc = {
        "instance_id": ids.CONTROLLER_ID,
        "label": "測試主控",
        "bind_host": "127.0.0.1",
        "port": 8080,
        "advertise_url": "http://controller.test:8080",
        "data_dir": str(tmp_path / "ctl"),
        "static_dir": "",
        "max_active_runs": 1,
        "node_stale_seconds": 15,
        "recording": normalize_recording({"mode": "detailed"}),
    }
    contracts.validate("ControllerConfig", doc)
    app = create_app(ControllerConfig.from_dict(doc))
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    asyncio.run_coroutine_threadsafe(app.state.controller.startup(), loop).result(timeout=30)
    try:
        with httpx.Client(transport=_Bridge(app, loop), base_url=HOST) as client:
            yield client
    finally:
        asyncio.run_coroutine_threadsafe(app.state.controller.shutdown(), loop).result(timeout=30)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


def test_cast_writes_library_items_and_character_entries_once(
    fake: FakeNovelStudio, tmp_path: Path, controller: httpx.Client
) -> None:
    project = _project()
    keep = controller.post("/api/files", params={"media_type": "image/png"}, content=tiny_png(77)).json()
    project["library"] = [
        {"item_id": "mine", "kind": "image", "name": "原有素材", "file": keep, "created_at": project["created_at"],
         "duration_seconds": None, "width": 3, "height": 2, "has_audio": False}
    ]  # fmt: skip
    assert controller.put("/api/studio/projects/p1", json=project).status_code == 200
    mirror = SourceMirror(tmp_path / "m")
    mirror.sync(NovelStudioSource(fake.url), "novel-studio", "7")

    def cast(**kw: Any) -> dict[str, Any]:
        return cast_characters(controller, mirror, source_key="novel-studio", collection_id="7", project_id="p1", **kw)

    first = cast(entry_ids=["31", "32"])
    assert len(first["library_added"]) == 3  # picture 4 shares picture 1's bytes
    assert [e["status"] for e in first["entries"]] == ["created", "created"]
    saved = controller.get("/api/studio/projects/p1").json()
    assert saved["library"][0]["item_id"] == "mine"  # existing material untouched
    assert {i["item_id"] for i in saved["library"]} >= set(first["library_added"])
    hero = controller.get("/api/studio/projects/p1/creative/entries/ext.novel-studio.7.31").json()["version"]
    assert hero["name"] == "甲" and hero["kind"] == "character"
    assert hero["fields"] == {"visual_prompt": "藍色短髮、灰色眼睛、白色上衣。"}
    shas = [r["file"]["sha256"] for r in hero["references"]]
    expected = [r["sha256"] for r in mirror.references("novel-studio", "7", "31")]
    assert shas == expected  # author-approved sheet first, then the trial portrait
    assert "作者核准" in next(i for i in saved["library"] if i["item_id"] == hero["references"][0]["item_id"])["note"]

    again = cast(entry_ids=["31", "32"])
    assert again["library_added"] == [] and [e["status"] for e in again["entries"]] == ["unchanged", "unchanged"]

    binding = controller.put(
        "/api/studio/projects/p1/creative/shots/video/s1",
        json={
            "project_revision": saved["revision"],
            "expected_revision": 0,
            "model": "h3.ref2va",
            "entries": [{"entry_id": "ext.novel-studio.7.31", "revision": 1}],
        },
    )
    assert binding.status_code == 200, binding.text
    prompt = binding.json()["inputs"]["prompt"]["value"]
    assert "甲 / visual_prompt: 藍色短髮、灰色眼睛、白色上衣。" in prompt and "甲: <Picture 1>" in prompt

    edited = controller.put(
        "/api/studio/projects/p1/creative/entries/ext.novel-studio.7.31",
        json={"project_revision": saved["revision"], "expected_revision": 1, "kind": "character", "name": "甲",
              "fields": {"visual_prompt": "作者在 Studio 改過"}, "reference_items": [hero["references"][0]["item_id"]]},
    )  # fmt: skip
    assert edited.status_code == 200, edited.text
    kept = cast(entry_ids=["31"], max_refs=1)
    assert kept["entries"][0]["status"] == "kept_studio_edit"
    forced = cast(entry_ids=["31"], max_refs=1, force=True)
    assert forced["entries"][0]["status"] == "updated" and forced["entries"][0]["revision"] == 3
    history = controller.get("/api/studio/projects/p1/creative/entries/ext.novel-studio.7.31?revision=2").json()
    assert history["version"]["fields"]["visual_prompt"] == "作者在 Studio 改過"  # earlier revision kept
    assert fake.library.requests and all(not p.startswith("/api/studio") for p in fake.library.requests)
    assert uuid.UUID(keep["file_id"])
