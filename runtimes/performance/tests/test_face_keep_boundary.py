"""Face-keep restore refuses what it cannot protect: a wrong detector file and unsuitable shots."""

from pathlib import Path

import pytest
from phasyn_components.errors import ComponentError

from phasyn_performance.capture import model_bytes
from phasyn_performance.face_keep import Box, Suitability, assess


SHORT = 736


def _gate(frames: list[list[float]]) -> dict[str, object]:
    """Heights of the heads per frame (largest first) → the gate's report."""
    gate = Suitability()
    for heights in frames:
        boxes: list[Box] = [(0.0, 0.0, h, h, 0.9) for h in heights]
        gate.add(boxes, SHORT)
    return gate.report()


def test_wrong_head_model(tmp_path: Path) -> None:
    target = tmp_path / "head.onnx"
    target.write_bytes(b"not a detector")
    with pytest.raises(ComponentError, match="size"):
        model_bytes(target, "head")


def test_single_character_passes() -> None:
    report = _gate([[200.0, 40.0]] * 20)
    assert report["reason"] is None
    assess(report)


@pytest.mark.parametrize(
    ("frames", "reason"),
    [
        ([[150.0, 120.0]] * 20, "multiple_characters"),
        ([[200.0]] * 18 + [[]] * 2, "face_missing"),
        ([[60.0]] * 20, "face_too_small"),
    ],
)
def test_unsuitable_shot_refused(frames: list[list[float]], reason: str) -> None:
    report = _gate(frames)
    with pytest.raises(ComponentError) as caught:
        assess(report)
    assert caught.value.code == "FACE_KEEP_UNSUITABLE"
    assert caught.value.details["reason"] == reason
