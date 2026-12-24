"""Regression coverage for timed inserts, diagnostics, and audio-preserving row updates."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import jsonschema
import pytest
from phasyn_components.errors import ComponentError

from phasyn_h3 import bundles, config, providers
from phasyn_h3.recipe.adapter import constants, geometry
from phasyn_h3.recipe.runtime.errors import InvalidStageInput
from phasyn_h3.recipe.runtime.stages import motion_guide


def _geometry(frames: int, **kwargs: Any) -> dict[str, Any] | None:
    options: dict[str, Any] = {
        "requested_seconds": frames / 24,
        "width": 1280,
        "height": 736,
        "keyframe_pair": True,
        "duration_policy": "preserve_generated",
        "runtime_provider": constants.RUNTIME_SGLANG,
    }
    doc, _ = geometry.build_geometry(**(options | kwargs))
    return doc


@pytest.mark.parametrize("count", [22, 39, 56])
def test_exact_inserts_only_with_two_drawings(count: int) -> None:
    doc = _geometry(count)
    assert doc is not None
    assert doc["generated_frames"] == doc["delivered_frames"] == count
    assert _geometry(count, keyframe_pair=False) is None
    assert _geometry(count, duration_policy="trim_to_requested") is None
    assert _geometry(count, runtime_provider=None) is None
    assert _geometry(count, fps=30) is None
    assert _geometry(count, requested_seconds=(count - 0.01) / 24) is None
    assert _geometry(107, keyframe_pair=False) is not None
    jsonschema.validate({"frames": count}, config.parameters_schema("conditioning"))
    motion_guide.check_clock([i / 24 for i in range(count)], count)


@pytest.mark.parametrize("count", [0, 21, 23, 38, 40, 55, 57, 73, 90, 95, 361])
def test_reject_off_grid_inserts(count: int) -> None:
    assert _geometry(count) is None
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"frames": count}, config.parameters_schema("conditioning"))


def test_keyframe_pair_requires_ordered_roles() -> None:
    first = {"role": "first_frame"}
    last = {"role": "last_frame"}
    pair = [first, last]
    valid = {"task": "fl2va", "materials": pair}
    assert geometry.has_keyframe_pair(valid)
    for roles in (
        [first],
        [last],
        [first, first],
        [last, first],
        [first, None],
        [first, {}],
        "fl2va",
    ):
        assert not geometry.has_keyframe_pair({**valid, "materials": roles})
    assert not geometry.has_keyframe_pair({**valid, "task": "ref2va"})


@pytest.mark.parametrize("bad", [-1.0, 9 / 25, 10 / 24, float("nan"), float("inf")])
def test_clock_rejects_displaced_or_missing_frames(bad: float) -> None:
    pts = [i / 24 for i in range(22)]
    pts[9] = bad
    for times in [pts, pts[:8], [*pts, 1.0]]:
        with pytest.raises(InvalidStageInput) as error:
            motion_guide.check_clock(times, 22)
        assert error.value.reason_code == "BOARD_CLOCK"


def test_no_guide_does_not_decode_or_touch_original_callback() -> None:
    run = MagicMock(stage={})
    run.find_input.return_value = None
    assert motion_guide.append_board(run, [], {}, "visual") is None
    run.require_input.assert_not_called()
    callback = MagicMock()
    assert motion_guide.wrap(run, callback, slice(None), None, []) is callback
    ctx = MagicMock()
    ctx.optional_input.return_value = None
    assert providers._stage_board(ctx, {}, None, ({}, {}), compatible=False) is None
    assert providers._denoise_options(None, None) is None


@pytest.mark.parametrize("value", [True, 0, -0.1, 1.1, "1", None, float("nan")])
def test_board_does_not_activate_with_bad_strength(value: Any) -> None:
    with pytest.raises(ComponentError):
        providers._stage_board(
            MagicMock(), {"board_strength": value}, "a", ({}, {}), compatible=True
        )


def test_board_requires_port_and_compatible_recipe() -> None:
    cfg = {"board_strength": 0.85}
    jsonschema.validate(cfg, config.parameters_schema("dit"))
    ctx = MagicMock()
    with pytest.raises(ComponentError):
        providers._stage_board(ctx, cfg, "prepared", ({}, {}), compatible=False)
    with pytest.raises(ComponentError):
        providers._stage_board(ctx, cfg, None, ({}, {}), compatible=True)
    ctx.optional_input.return_value = None
    with pytest.raises(ComponentError):
        providers._stage_board(ctx, cfg, "prepared", ({}, {}), compatible=True)


def test_guide_never_replaces_an_attachment(tmp_path: Path) -> None:
    cfg = {"board_strength": 0.85}
    files = {"motion": tmp_path / "guide.bin"}
    staged: dict[str, Path] = {}
    linked: dict[str, Path] = {}
    doc = {"payload": {"sha256": "a" * 64}}
    path = tmp_path / "guide.json"
    with patch.object(bundles, "materialize_bundle", return_value=(path, files, doc)):
        opts = providers._stage_board(
            MagicMock(), cfg, "prepared", (staged, linked), compatible=True
        )
        assert opts == {
            "strength": 0.85,
            "prepared_payload_sha256": "prepared",
            "payload_sha256": "a" * 64,
        }
        assert linked == files
        assert staged == {"motion_guide": path}
        with pytest.raises(ComponentError):
            providers._stage_board(
                MagicMock(), cfg, "prepared", ({}, linked), compatible=True
            )


def test_defer_unused_conditioning_only() -> None:
    ctx = MagicMock()
    encoder = providers.ConditioningProvider(MagicMock())
    with patch.object(providers.H3Provider, "warm") as warm:
        encoder.offload = {"after_use": "device"}
        ctx.settings = {"invoke": {"phase": "prepare"}}
        encoder.warm(ctx)
        ctx.settings = {"invoke": {"phase": "encode"}}
        encoder.offload = {"after_use": "drop"}
        encoder.warm(ctx)
        warm.assert_not_called()
        assert ctx.recorder.note.call_count == 2
        encoder.offload = {"after_use": "device"}
        encoder.warm(ctx)
        warm.assert_called_once_with(ctx)


def test_mix_exact_rows_at_next_sigma_preserves_audio_and_reports_every_step() -> None:
    torch = pytest.importorskip("torch")
    video = torch.zeros((7, 4))
    audio = torch.arange(6)
    held = audio.clone()
    guide = torch.full((3, 4), 2.0)
    noise = torch.full((3, 4), -2.0)
    sigmas = [1 - i / 8 for i in range(9)]
    callback = MagicMock()
    mix = motion_guide.guided_step(callback, slice(1, 4), (guide, noise), sigmas, 0.85)
    for index, weight in enumerate(motion_guide.WEIGHTS):
        video.zero_()
        mix(index, video, audio)
        target = (2 - 4 * sigmas[index + 1]) * 0.85 * weight
        assert torch.allclose(video[1:4], torch.full((3, 4), target))
        assert torch.count_nonzero(video[:1]) == 0
        assert torch.count_nonzero(video[4:]) == 0
        assert torch.equal(audio, held)
        assert callback.call_args.args[0] == index
    assert callback.call_count == 8
    with pytest.raises(InvalidStageInput):
        mix(8, video, audio)
    with pytest.raises(InvalidStageInput):
        mix(1, video[:2], audio)
    callback.side_effect = InterruptedError
    with pytest.raises(InterruptedError):
        mix(0, video, audio)


def test_reject_bad_latents_and_schedule() -> None:
    torch = pytest.importorskip("torch")
    good = torch.ones((2, 2))
    for wrong in (torch.ones(1), good.double(), good * torch.nan):
        with pytest.raises(InvalidStageInput):
            motion_guide._validate_tensor(wrong, good.shape)
    for sigmas in [[1.0, 0.0], [1.0] * 9, [1.0, 0.0] * 4 + [0.0]]:
        with pytest.raises(InvalidStageInput):
            motion_guide.guided_step(
                MagicMock(), slice(None), (good, good), sigmas, 1.0
            )
