"""Ref2VA reference image short edge: an explicit route choice that changes only the pixels of the reference images.

736 is recommended for new routes. The short edge may also be set to 768 or 1024.
Omitting the value or setting it to null or 2048 keeps the original dimensions policy.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from phasyn_components.errors import ComponentError

from .recipe.adapter.geometry import (
    EXPERIMENTAL_IMAGE_SHORT_EDGES,
    reference_image_short_edge,
)


PARAM = "reference_image_short_edge"
PARAMETER_SCHEMA: dict[str, Any] = {
    "type": ["integer", "null"],
    "enum": [None, *EXPERIMENTAL_IMAGE_SHORT_EDGES, 2048],
    "default": 2048,
    "description": "Ref2VA reference_image short edge. 736 is recommended for new routes. "
    "768 and 1024 are also supported. Omitted/null/2048 keeps the original policy. Requires a reference image.",
}


def requested(params: Mapping[str, Any]) -> int | None:
    """Check whether the job requests reference-image conditioning."""
    try:
        return reference_image_short_edge(params.get(PARAM))
    except ValueError as exc:
        raise ComponentError(
            "INVALID_ARGUMENT", str(exc), details={"field_path": PARAM}
        ) from exc


def of_job(job: Mapping[str, Any]) -> int | None:
    """Return the reference-image settings for this job."""
    edge = requested(job)
    if edge is not None and (
        job.get("task") != "ref2va"
        or not any(
            m.get("role") == "reference_image" for m in job.get("materials") or []
        )
    ):
        raise ComponentError(
            "INVALID_ARGUMENT",
            "reference_image_short_edge below 2048 requires Ref2VA reference_image",
        )
    return edge


def check(job: Mapping[str, Any], prepared: Mapping[str, Any]) -> None:
    """Reject cross-resolution prepared reuse; legacy omitted image shapes stay valid."""
    edge = of_job(job)
    if requested(prepared) != edge:
        raise ComponentError(
            "LATENT_SOURCE_MISMATCH", "job/prepared reference_image_short_edge differs"
        )
    for material in prepared.get("materials") or []:
        if material.get("role") != "reference_image":
            continue
        shape = material.get("resolved_shape") or {}
        if shape.get("base_short_edge", 2048) != (edge or 2048):
            raise ComponentError(
                "LATENT_SOURCE_MISMATCH",
                "prepared reference image shape differs from job",
            )
