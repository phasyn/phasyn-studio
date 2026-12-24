"""Controller validation of timed image references."""

from typing import Any

import pytest
from phasyn_components.errors import ComponentError

from phasyn_controller.studio_previs import validate_previs


def _project() -> dict[str, Any]:
    layer = {
        "id": "a",
        "kind": "image",
        "item_id": "draw1",
        "keys": [{"frame": 0}],
        "drawings": [{"frame": 5, "item_id": "draw2"}],
    }
    return {
        "shots": [{"shot_id": "s", "previs": {"layers": [layer], "camera": []}}],
        "library": [{"item_id": k, "kind": "image"} for k in ("draw1", "draw2")],
    }


@pytest.mark.parametrize(
    "fault", ["missing", "duplicate", "unknown", "order", "collision", "name", "float"]
)
def test_blocking_keeps_ground_positions_on_stable_ids(fault: str) -> None:
    data = _project()
    actors = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    marks = [{"id": "a"}, {"id": "b"}]
    keys: list[dict[str, Any]] = [
        {"frame": 0, "marks": list(reversed(marks))},
        {"frame": 7, "marks": marks},
    ]
    data["shots"][0]["previs"]["blocking"] = {"actors": actors, "keys": keys}
    validate_previs(data)
    if fault == "missing":
        marks.pop()
    elif fault == "duplicate":
        marks[1] = marks[0]
    elif fault == "unknown":
        marks[1] = {"id": "other"}
    elif fault == "order":
        keys.reverse()
    elif fault == "collision":
        actors[0]["id"] = "b"
    elif fault == "name":
        actors[1]["name"] = "  "
    else:
        keys[1]["frame"] = 7.0
    with pytest.raises(ComponentError, match="走位"):
        validate_previs(data)


def test_references_include_drawing_changes() -> None:
    data = _project()
    validate_previs(data)
    data["library"][1]["kind"] = "audio"
    with pytest.raises(ComponentError, match="素材圖"):
        validate_previs(data)


def test_figure_may_not_have_image_substitutions() -> None:
    data = _project()
    data["shots"][0]["previs"]["layers"][0].update(kind="figure", item_id=None)
    with pytest.raises(ComponentError):
        validate_previs(data)


def test_too_many_unique_drawings_are_rejected() -> None:
    data = _project()
    base = data["shots"][0]["previs"]["layers"][0]
    data["shots"][0]["previs"]["layers"] = [
        {
            **base,
            "id": str(n),
            "drawings": [
                {"frame": i + 1, "item_id": f"source-{n}-{i}"} for i in range(55)
            ],
        }
        for n in range(5)
    ]
    with pytest.raises(ComponentError, match="256"):
        validate_previs(data)
