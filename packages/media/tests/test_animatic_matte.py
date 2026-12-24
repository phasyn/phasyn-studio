"""Validate short missing silhouettes without changing the drawing or exposure clock."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from phasyn_media.providers.animatic_frames import Animation


pytest.importorskip("PIL")
from PIL import Image

from phasyn_media.providers import animatic_finish, animatic_matte


def _rig(
    folder: Path, sequence: list[int], weak: set[int], monkeypatch: pytest.MonkeyPatch
) -> tuple[Animation, list[bytes], Mock]:
    clip = Animation(
        {"start": 81, "depth": False}, Fraction(24), len(sequence), 6000, "b" * 64
    )
    originals = []
    for index, drawing in enumerate(sequence):
        rgb = np.full((96, 160, 3), drawing, dtype=np.uint8)
        rgb[:, 4::6] = 150
        # One distinctive corner lets the fake segmenter identify all four orientations.
        rgb[0, 0] = 255
        path = folder / f"{index:06d}.png"
        Image.fromarray(rgb).save(path)
        originals.append(path.read_bytes())

    def infer(_session: object, frame: np.ndarray) -> np.ndarray:
        corners = frame[[0, -1, -1, 0], [0, 0, -1, -1], 0]
        turns = int(corners.argmax())
        drawing_id = int(frame.min())
        mask = np.zeros((48, 80), dtype=np.uint8)
        if turns or drawing_id not in weak:
            mask[6:32, 31:61] = 255
        return np.rot90(mask, turns)

    predictor = Mock(side_effect=infer)
    monkeypatch.setattr(animatic_finish, "predict_matte", predictor)
    monkeypatch.setattr(animatic_matte, "predict_matte", predictor)
    return clip, originals, predictor


@pytest.mark.parametrize("smooth", [True, False])
def test_two_missing_drawings_share_original_anchors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, smooth: bool
) -> None:
    clip, saved, model = _rig(tmp_path, list(range(8)), {2, 3}, monkeypatch)
    ctx = Mock(cancel_token=None, parameters={"cel_smooth": smooth})
    result = animatic_finish.finish_board(ctx, clip, tmp_path, None)
    assert result["applied"] and result["evaluated"] == 8
    assert model.call_count == 8 + 2 * 3
    assert result["version"] == (3 if smooth else 2)
    assert ("smoothing" in result) is smooth
    assert result["recovered"] == [
        {
            "frame": f,
            "exposures": 1,
            "before": 82,
            "after": 85,
            "angles": [90, 180, 270],
        }
        for f in (83, 84)
    ]
    for i in (2, 3):
        original = tmp_path / f"{i:06d}.png"
        assert original.read_bytes() != saved[i]
        with Image.open(original) as image:
            assert image.size == (160, 96)
            assert image.getpixel((76, 20)) == (150, 150, 150)
            assert image.getpixel((4, 20))[0] < 150


def test_hold_uses_one_retry_and_one_identical_drawing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip, _, model = _rig(tmp_path, [0, 0, 1, 1, 2, 3, 4, 5], {1}, monkeypatch)
    report = animatic_finish.finish_board(Mock(cancel_token=None), clip, tmp_path, None)
    assert report["recovered"] == [
        {
            "frame": 83,
            "exposures": 2,
            "before": 82,
            "after": 85,
            "angles": [90, 180, 270],
        }
    ]
    assert model.call_count == 6 + 3
    assert (tmp_path / "000002.png").read_bytes() == (
        tmp_path / "000003.png"
    ).read_bytes()


@pytest.mark.parametrize(
    ("poses", "miss"),
    [
        (list(range(8)), {0}),
        (list(range(8)), {7}),
        (list(range(12)), {3, 4, 5}),
        (list(range(7)), {2, 3}),
        ([0, 1, 1, 1, 2, 3, 4, 5], {1}),
        ([0, 1, 2, 3, 1, 4], {1}),
    ],
)
def test_refuse_unreliable_neighbors(
    tmp_path: Path, poses: list[int], miss: set[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    clip, saved, model = _rig(tmp_path, poses, miss, monkeypatch)
    report = animatic_finish.finish_board(Mock(cancel_token=None), clip, tmp_path, None)
    assert not report["applied"]
    assert report["reason"] == "insufficient_foreground"
    assert model.call_count == report["evaluated"]
    assert [
        (tmp_path / f"{i:06d}.png").read_bytes() for i in range(clip.count)
    ] == saved


@pytest.mark.parametrize("issue", ["drift", "empty", "huge", "conflict"])
def test_require_agreement_with_both_neighbors_and_each_vote(
    monkeypatch: pytest.MonkeyPatch, issue: str
) -> None:
    frame = Image.new("RGB", (120, 80))
    previous = np.zeros((40, 60), dtype=np.uint8)
    previous[4:36, 5:25] = 255
    following = previous.copy()
    votes = [previous.copy() for _ in range(3)]
    if issue == "drift":
        following = np.fliplr(previous)
    elif issue == "conflict":
        # Both match the initial candidate but disagree with one another.
        votes[1][:, 5:10] = 0
        votes[2][:, 20:25] = 0
    else:
        for arr in votes:
            arr.fill(0 if issue == "empty" else 255)
    model = Mock(side_effect=[np.rot90(vote, n) for n, vote in enumerate(votes, 1)])
    monkeypatch.setattr(animatic_matte, "predict_matte", model)
    assert (
        animatic_matte.retry_matte(
            Mock(), None, frame, np.zeros_like(previous), (previous, following)
        )
        is None
    )


def test_cancel_on_retry_preserves_originals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip, saved, model = _rig(tmp_path, list(range(4)), {1}, monkeypatch)
    ctx = Mock(cancel_token=None)

    def check() -> None:
        if model.call_count == 4:
            raise RuntimeError("stop")

    ctx.check_cancelled.side_effect = check
    with pytest.raises(RuntimeError, match="stop"):
        animatic_finish.finish_board(ctx, clip, tmp_path, None)
    assert [
        (tmp_path / f"{i:06d}.png").read_bytes() for i in range(clip.count)
    ] == saved
