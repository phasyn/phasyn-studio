"""Reusable step outputs: the provider declaration, the loaded identity and the content key.

A provider whose outputs depend only on its inputs, its invoke parameters and what it loaded (for example a text
encoder: no seed, no clock) declares ``facts.output_cache`` in ``describe()``. The Controller then keys a finished
step by the content of what the call read and reuses the outputs of an earlier call with the same key instead of
sending another one.

* :func:`declaration` is what such a provider puts into ``facts.output_cache``; ``recipe`` names its numerical
  recipe, so a recipe change makes every earlier key unreachable.
* :func:`loaded_identity` digests an ``EffectiveContext`` (the one a load reports and the one every call reports):
  the effective load settings without node-local paths or device placement, the path-free model identity and the
  runtime identity. A Node advertises it as ``ComponentDescriptor.loaded_identity``; a call's result carries the same
  fields, so the Controller can check that a call ran with the identity its key was computed from.
* :func:`step_key` digests the declaration, the loaded identity, the provider, the invoke parameters and the inputs by
  content: a FileRef counts by its SHA-256, size, media type and metadata (its attachments by their content too), never
  by ``node_id``/``file_id``; an inline value counts as itself.

Standard library only: the Controller and the Node import this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .canonical import digest
from .typed import is_fileref


DECLARATION_VERSION = 1
IDENTITY_VERSION = 1
KEY_VERSION = 1
# load fields that name where a model lives or which device runs it, never what it computes
_PLACEMENT_FIELDS = ("model_path",)


def declaration(recipe: str) -> dict[str, Any]:
    """``facts.output_cache`` of a provider whose outputs are a function of inputs, parameters and the loaded model."""
    return {
        "version": DECLARATION_VERSION,
        "depends_on": ["inputs", "parameters", "loaded_identity"],
        "recipe": recipe,
    }


def declared(facts: Any) -> dict[str, Any] | None:
    """The provider's ``facts.output_cache`` when it is a declaration this version understands, else None."""
    if not isinstance(facts, Mapping):
        return None
    decl = facts.get("output_cache")
    if (
        isinstance(decl, Mapping)
        and decl.get("version") == DECLARATION_VERSION
        and isinstance(decl.get("recipe"), str)
        and decl["recipe"]
    ):
        return dict(decl)
    return None


def _path_free_load(load: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in load.items() if k not in _PLACEMENT_FIELDS}
    device = load.get("device")
    if isinstance(device, Mapping):
        out["device"] = {"kind": device.get("kind")}
    return out


def loaded_identity(context: Any) -> str | None:
    """SHA-256 of what decides a loaded component's numbers (None when the context does not say).

    ``context`` is an ``EffectiveContext``: ``effective.load`` without ``model_path`` and with only the device kind,
    ``model_identity`` (path-free: paths relative to ``load.model_path``, sizes and mtimes) and ``runtime_identity``.
    An empty model identity says nothing about the weights, so it gives no identity.
    """
    if not isinstance(context, Mapping):
        return None
    effective = context.get("effective")
    load = effective.get("load") if isinstance(effective, Mapping) else None
    model = context.get("model_identity")
    runtime = context.get("runtime_identity")
    if not (isinstance(load, Mapping) and isinstance(model, Mapping) and model):
        return None
    return digest(
        {
            "version": IDENTITY_VERSION,
            "load": _path_free_load(load),
            "model_identity": dict(model),
            "runtime_identity": dict(runtime) if isinstance(runtime, Mapping) else {},
        }
    )


def content(value: Any) -> Any:
    """A JSON value with every FileRef replaced by its content identity (recursively, attachments included)."""
    if is_fileref(value):
        return {
            "sha256": value.get("sha256"),
            "size_bytes": value.get("size_bytes"),
            "media_type": value.get("media_type"),
            "metadata": content(value.get("metadata") or {}),
        }
    if isinstance(value, Mapping):
        return {str(k): content(v) for k, v in value.items()}
    if isinstance(value, list):
        return [content(item) for item in value]
    return value


def step_key(  # noqa: PLR0913 - every argument is one field of the key.
    *,
    provider_id: str,
    runtime_id: str,
    declaration: Mapping[str, Any],
    identity: str,
    parameters: Mapping[str, Any],
    inputs: Mapping[str, Any],
) -> str:
    """The content key of one step call (see the module docstring)."""
    return digest(
        {
            "version": KEY_VERSION,
            "provider_id": provider_id,
            "runtime_id": runtime_id,
            "declaration": dict(declaration),
            "loaded_identity": identity,
            "parameters": dict(parameters),
            "inputs": {str(k): content(v) for k, v in inputs.items()},
        }
    )


__all__ = [
    "DECLARATION_VERSION",
    "IDENTITY_VERSION",
    "KEY_VERSION",
    "content",
    "declaration",
    "declared",
    "loaded_identity",
    "step_key",
]
