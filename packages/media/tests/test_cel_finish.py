"""Keep held drawings cheap and prevent a finish that flickers on and off."""

from __future__ import annotations

import hashlib
from fractions import Fraction
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from phasyn_components.errors import ComponentError

from phasyn_media.providers.animatic import PrevisAnimaticProvider
from phasyn_media.providers.animatic_frames import Animation


pytest.importorskip("PIL")
from PIL import Image

from phasyn_media.cel_finish import ColorSmoothing, finish_cel, matte_supported
from phasyn_media.isnet import predict, verified_weights
from phasyn_media.providers.animatic_finish import finish_board


def _matte() -> Image.Image:
    out = Image.new("L", (80, 40), 0)
    out.paste(255, (20, 0, 60, 40))
    return out


def test_preserve_silhouette_and_quiet_background() -> None:
    frame = np.full((40, 80, 3), 205, dtype=np.uint8)
    frame[:, 20:60] = [7, 38, 70]
    frame[:, 6] = 250
    frame[:, 38] = 255
    pic = Image.fromarray(frame)
    out = np.asarray(finish_cel(pic, _matte(), amount=0.9, radius=16))
    assert np.array_equal(out[:, 20:60], frame[:, 20:60])
    assert out[:, 6].mean() < 245
    # Premultiplication and normalization can round by one code at the edge.
    assert np.max(np.abs(out[:, 60:].astype(np.int16) - 205)) <= 1
    assert np.array_equal(frame, np.asarray(pic))


def test_reject_tiny_matte_and_noop_settings() -> None:
    pic = Image.new("RGB", (80, 40), (45, 82, 132))
    zero = Image.new("L", (80, 40), 0)
    zero.paste(255, (0, 0, 1, 40))
    assert not matte_supported(zero)
    assert finish_cel(pic, zero, amount=1, radius=3).tobytes() == pic.tobytes()
    assert finish_cel(pic, _matte(), amount=0, radius=3).tobytes() == pic.tobytes()
    with pytest.raises(ValueError):
        finish_cel(pic, _matte(), amount=float("nan"), radius=3)
    with pytest.raises(ValueError):
        finish_cel(pic, _matte(), amount=0.5, radius=17)
    with pytest.raises(ValueError):
        finish_cel(pic, _matte(), amount=0.5, radius=3, grain=-0.2)


def _write(folder: Path) -> tuple[Animation, list[bytes]]:
    clip = Animation({"start": 13, "depth": False}, Fraction(24), 3, 6000, "a" * 64)
    source = []
    for i, value in enumerate([163, 163, 209]):
        data = np.full((96, 160, 3), value, dtype=np.uint8)
        data[:, 4::6] = 217
        f = folder / f"{i:06d}.png"
        Image.fromarray(data).save(f)
        source.append(f.read_bytes())
    return clip, source


def _outputs(*, detected: bool = True) -> list[np.ndarray]:
    mask = np.zeros((1, 1, 1024, 1024), dtype=np.float32)
    if detected:
        mask[:, :, :, 420:604] = 1.0
    return [mask]


def _session() -> Mock:
    session = Mock()
    session.get_inputs.return_value = [Mock()]
    session.run.side_effect = [_outputs(), _outputs()]
    return session


@pytest.mark.parametrize("apply", [True, False])
def test_shot_decision_for_two_drawings(tmp_path: Path, *, apply: bool) -> None:
    clip, saved = _write(tmp_path)
    session = _session()
    session.run.side_effect = [_outputs(), _outputs(detected=apply)]
    ctx = Mock(cancel_token=None)
    report = finish_board(ctx, clip, tmp_path, session)
    assert report["applied"] is apply
    assert session.run.call_count == report["evaluated"] == 2
    data = [(tmp_path / f"{i:06d}.png").read_bytes() for i in range(3)]
    if not apply:
        assert data == saved
        assert report["frame"] == 15
        return
    assert data[0] == data[1]
    with Image.open(tmp_path / "000000.png") as out:
        changed = np.asarray(out)
    assert changed[0, 4, 0] < 217
    assert changed[0, 76, 0] == 217


def test_clean_color_fields_and_keep_colored_lines() -> None:
    finish = ColorSmoothing()
    drawing = Image.new("RGB", (1280, 100), (155, 90, 112))
    assert finish.apply(drawing).tobytes() == drawing.tobytes()
    drawing.paste((25, 156, 102), (77, 0, 79, 100))
    for x in range(100, 200, 2):
        drawing.paste((150, 95, 108), (x, 0, x + 1, 100))
    before = np.array(drawing)
    after = np.asarray(finish.apply(drawing))
    assert np.array_equal(before, np.asarray(drawing))
    assert np.array_equal(before[:, 77:79], after[:, 77:79])
    assert after[:, 110:190, 1].std() < before[:, 110:190, 1].std()
    with pytest.raises(ValueError, match="RGB"):
        finish.apply(drawing.convert("L"))


@pytest.mark.parametrize("apply", [True, False])
def test_color_smoothing_preserves_holds_and_whole_shot_fallback(
    tmp_path: Path, *, apply: bool
) -> None:
    clip, saved = _write(tmp_path)
    ctx = Mock(cancel_token=None, parameters={"cel_smooth": True})
    session = _session()
    session.run.side_effect = [_outputs(), _outputs(detected=apply)]
    report = finish_board(ctx, clip, tmp_path, session)
    assert report["version"] == 3
    assert report["smoothing"]["strength"] == 0.72
    assert report["applied"] is apply
    assert session.run.call_count == 2
    images = [(tmp_path / f"{i:06d}.png").read_bytes() for i in range(3)]
    assert images[0] == images[1]
    assert (images != saved) is apply


def test_partial_alpha_and_depth_stay_out(tmp_path: Path) -> None:
    clip, _ = _write(tmp_path)
    ctx = Mock(cancel_token=None)
    session = _session()
    clip.header["depth"] = True
    with pytest.raises(ComponentError, match="深度圖"):
        finish_board(ctx, clip, tmp_path, session)
    clip.header["depth"] = False
    Image.new("RGBA", (160, 96), (100, 0, 50, 1)).save(tmp_path / "000000.png")
    assert finish_board(ctx, clip, tmp_path, session)["reason"] == "transparent"
    session.run.assert_not_called()


def test_rollback_before_first_transfer(tmp_path: Path) -> None:
    clip, saved = _write(tmp_path)
    ctx = Mock(cancel_token=None)
    ctx.check_cancelled.side_effect = [None, None, None, RuntimeError("stop")]
    with pytest.raises(RuntimeError, match="stop"):
        finish_board(ctx, clip, tmp_path, _session())
    assert all(
        (tmp_path / f"{i:06d}.png").read_bytes() == buf for i, buf in enumerate(saved)
    )


def test_weights_and_output_integrity(tmp_path: Path) -> None:
    f = tmp_path / "unexpected"
    with pytest.raises(ComponentError, match="無法讀取"):
        verified_weights(f)
    f.write_bytes(hashlib.sha256(b"bad").digest())
    with pytest.raises(ComponentError, match="雜湊不符"):
        verified_weights(f)
    session = _session()
    bad = _outputs()
    bad[0][0, 0, 4, 5] = np.nan
    session.run.side_effect = [bad]
    with pytest.raises(ComponentError, match="遮罩無效"):
        predict(session, np.zeros((40, 80, 3), dtype=np.uint8))


def test_unconfigured_provider_stays_model_free() -> None:
    assert not PrevisAnimaticProvider.describe(None).facts["studio_animatic"][
        "cel_finish"
    ]
    facts = PrevisAnimaticProvider.describe({"invoke": {"cel_finish": True}}).facts
    assert facts["studio_animatic"]["cel_finish_default"]
    assert facts["studio_animatic"]["cel_smooth"]
    assert not facts["studio_animatic"]["cel_smooth_default"]
    custom = PrevisAnimaticProvider.describe({"invoke": {"cel_smooth": True}})
    assert custom.facts["studio_animatic"]["cel_smooth_default"]
    assert not custom.parameters_schema["properties"]["cel_smooth"]["default"]
    defaults = custom.settings_schema["properties"]["invoke"]["properties"]
    assert not defaults["cel_smooth"]["default"]
    assert not facts["studio_animatic"]["cel_finish"]
