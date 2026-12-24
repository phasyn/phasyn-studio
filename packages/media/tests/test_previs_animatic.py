"""A frozen, editable drawing track and optional lossless endpoints for H3."""

from __future__ import annotations

import hashlib
import json
import struct
import threading
import time
import zlib
from pathlib import Path
from typing import Any

import pytest
from phasyn_components.errors import ComponentError
from phasyn_components.files import FileStore
from phasyn_components.provider import InputValue, ProviderHost, RunContext
from phasyn_components.recorder import Recorder
from phasyn_components.testing.ids import NODE_A_ID, uid

from phasyn_media.providers.animatic import PrevisAnimaticProvider
from phasyn_media.providers.animatic_frames import _header


def _header_data() -> dict[str, Any]:
    pose = {"frame": 0, "x": 50, "y": 50, "scale": 100}
    layer = {
        "id": "front",
        "kind": "image",
        "color": "#ffffff",
        "name": "timing",
        "item_id": "a",
        "keys": [pose],
        "drawings": [{"item_id": "b", "frame": 5}, {"item_id": "a", "frame": 10}],
    }
    return {
        "project_id": "project",
        "shot_id": "A",
        "revision": 3,
        "start": 4,
        "end": 7,
        "fps_num": 24,
        "fps_den": 1,
        "width": 64,
        "height": 32,
        "depth": False,
        "audio": None,
        "scene": {
            "version": 1,
            "projection": "orthographic",
            "background": "#000000",
            "camera": [pose],
            "layers": [layer],
        },
        "layer_sources": [{"item_id": i, "sha256": i * 64} for i in ("a", "b")],
    }


def test_freeze_floor_with_exact_screen_observations() -> None:
    data = _header_data()
    mark: dict[str, Any] = {
        "id": "p",
        "x": 0.4,
        "z": -0.2,
        "facing_deg": 90,
        "screen": {"x": 18.7, "y": 82},
    }
    floor = {
        "stage_id": "pier",
        "actors": [{"id": "p", "name": "A"}],
        "keys": [{"frame": 3, "view_deg": 180, "marks": [mark]}],
    }
    data["scene"]["blocking"] = floor
    saved = _header(json.dumps(data).encode())
    assert saved.header["scene"]["blocking"] == floor
    mark["id"] = "q"
    with pytest.raises(ComponentError, match="走位"):
        _header(json.dumps(data).encode())
    mark["id"] = "p"
    mark["screen"]["x"] = 103
    with pytest.raises(ComponentError):
        _header(json.dumps(data).encode())


def test_all_drawings_are_frozen_even_when_repeated() -> None:
    data = _header_data()
    assert _header(json.dumps(data).encode()).count == 3
    data["layer_sources"].pop()
    with pytest.raises(ComponentError, match="Layer references"):
        _header(json.dumps(data).encode())
    data["scene"]["layers"][0].pop("drawings")
    assert _header(json.dumps(data).encode()).count == 3


@pytest.mark.parametrize("frames", [[5, 5], [6, 3], [0], [2.0], [-2], [True]])
def test_drawing_clock_is_strict(frames: list[Any]) -> None:
    data = _header_data()
    data["scene"]["layers"][0]["drawings"] = [
        {"item_id": "b", "frame": f} for f in frames
    ]
    with pytest.raises(ComponentError):
        _header(json.dumps(data).encode())


def _png(red: int) -> bytes:
    def chunk(tag: bytes, content: bytes) -> bytes:
        return (
            struct.pack(">I", len(content))
            + tag
            + content
            + struct.pack(">I", zlib.crc32(tag + content))
        )

    header = chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 32, 8, 2, 0, 0, 0))
    data = chunk(b"IDAT", zlib.compress((b"\0" + bytes([red, 100, 60]) * 64) * 32))
    return b"\x89PNG\r\n\x1a\n" + header + data + chunk(b"IEND", b"")


@pytest.mark.parametrize("endpoints", [True, False])
def test_publish_exact_precompression_drawings(
    tmp_path: Path, *, endpoints: bool
) -> None:
    desc = PrevisAnimaticProvider.describe(None)
    if not desc.available:
        pytest.skip("requires ffmpeg and ffprobe")
    store = FileStore(tmp_path / "data", NODE_A_ID)
    raw = json.dumps(_header_data()).encode()
    first, last = _png(10), _png(215)
    writer = store.new_writer("application/octet-stream", {})
    writer.write(b"PHANIM01")
    for part in [raw, first, last, last]:
        writer.write(len(part).to_bytes(4, "big") + part)
    ref = writer.commit()
    host = ProviderHost(
        node_id=NODE_A_ID,
        component_id="animatic",
        data_dir=tmp_path,
        work_dir=tmp_path,
        device={},
        process_instance_id=uid(2),
    )
    rec = Recorder(
        recordings_root=tmp_path / "records",
        recording_id=uid(1),
        stream_id="runtime",
        node_id=NODE_A_ID,
        component_id="animatic",
        provider_id=desc.provider_id,
        process_instance_id=uid(2),
        operation="invoke",
    )
    ctx = RunContext(
        call_id=uid(3),
        run_id=uid(4),
        step_id=None,
        parameters={"export_endpoints": True} if endpoints else {},
        inputs={
            "frames": InputValue(
                type_id="media.previs-frames.v1",
                file=ref,
                path=store.local_path_for(ref),
            )
        },
        store=store,
        deadline_ns=time.monotonic_ns() + 120 * 10**9,
        cancel_event=threading.Event(),
        output_types={p.name: p.type_id for p in desc.outputs},
        recorder=rec,
        device={"kind": "cpu"},
        work_dir=tmp_path,
        settings={},
    )
    PrevisAnimaticProvider(host).invoke(ctx)
    asset = ctx.outputs["asset"]["value"]
    assert asset["frame_count"] == 3
    assert not asset["has_audio"]
    assert (
        asset["actual_settings"]["animatic"]["header_sha256"]
        == hashlib.sha256(raw).hexdigest()
    )
    if not endpoints:
        assert set(ctx.outputs) == {"asset", "video"}
        return
    for key, payload, index in [("first_frame", first, 4), ("last_frame", last, 6)]:
        pic = ctx.outputs[key]["pending_file"]
        assert pic["metadata"]["frame_index"] == index
        assert pic["metadata"]["header_sha256"] == hashlib.sha256(raw).hexdigest()
        assert pic["sha256"] == hashlib.sha256(payload).hexdigest()
