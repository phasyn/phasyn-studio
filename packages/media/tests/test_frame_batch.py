"""Ordered drawings from a single clip, with all-or-nothing validation."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from phasyn_components.errors import ComponentError
from phasyn_components.files import FileStore
from phasyn_components.provider import InputValue, ProviderHost, RunContext
from phasyn_components.recorder import Recorder
from phasyn_components.testing.ids import NODE_A_ID, uid

from phasyn_media.providers.frame import FrameProvider, _selected_indices
from phasyn_media.testing import ffmpeg_unavailable, synthetic_clip


@pytest.mark.parametrize(
    "extra",
    [None, [True], [1.5], [0], [2, 2], [3, 2], [9], "1", list(range(1, 9))],
)
def test_reject_invalid_drawings(extra: object) -> None:
    with pytest.raises(ComponentError):
        _selected_indices({"position": "index", "extra_indices": extra}, 0, 9)


def test_only_integer_frame_addresses_can_be_batched() -> None:
    for position in ("time_us", "first", "last"):
        with pytest.raises(ComponentError):
            _selected_indices({"position": position, "extra_indices": [1]}, 0, 3)
    with pytest.raises(ComponentError):
        _selected_indices(
            {"position": "index", "frame_clock": True, "extra_indices": [1]}, 0, 3
        )
    assert _selected_indices({"position": "last"}, 2, 3) == [2]


def test_outputs_are_native_drawings_in_presentation_order(tmp_path: Path) -> None:
    reason = ffmpeg_unavailable("libx264", "png")
    if reason:
        pytest.skip(reason)
    path = synthetic_clip(tmp_path / "input.mp4", seconds=1, width=64, height=32)
    store = FileStore(tmp_path / "data", NODE_A_ID)
    writer = store.new_writer("video/mp4", {})
    writer.write(path.read_bytes())
    ref = writer.commit()
    work = tmp_path / "100% complete"
    host = ProviderHost(
        node_id=NODE_A_ID,
        component_id="frame",
        data_dir=tmp_path,
        work_dir=work,
        device={},
        process_instance_id=uid(2),
    )
    provider = FrameProvider(host)
    ports = provider.describe(None).outputs
    assert [p.name for p in ports if p.required] == ["image"]
    recorder = Recorder(
        recordings_root=tmp_path / "records",
        recording_id=uid(1),
        stream_id="runtime",
        node_id=NODE_A_ID,
        component_id="frame",
        provider_id="media.frame",
        process_instance_id=uid(2),
        operation="invoke",
    )
    indices = [0, 2, 5, 7, 8, 10, 15, 21]
    ctx = RunContext(
        call_id=uid(3),
        run_id=uid(4),
        step_id=None,
        parameters={
            "position": "index",
            "frame_index": 0,
            "extra_indices": indices[1:],
        },
        inputs={"video_file": InputValue("media.video.v1", file=ref, path=path)},
        store=store,
        deadline_ns=time.monotonic_ns() + 120 * 10**9,
        cancel_event=threading.Event(),
        output_types={p.name: p.type_id for p in ports},
        recorder=recorder,
        device={"kind": "cpu"},
        work_dir=work,
        settings={},
    )
    provider.invoke(ctx)
    assert list(ctx.outputs) == ["image", *(f"image_{i}" for i in range(2, 9))]
    for port, index in zip(ports, indices, strict=True):
        pending = ctx.outputs[port.name]["pending_file"]
        assert pending["media_type"] == "image/png"
        meta = pending["metadata"]
        assert (meta["width"], meta["height"]) == (64, 32)
        assert meta["source_sha256"] == ref["sha256"]
        assert meta["frame_index"] == index
    assert not list(work.rglob("*.png"))
