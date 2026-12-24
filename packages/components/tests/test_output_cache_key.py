"""步驟輸出快取的鍵：數值相關的任何輸入一變鍵就變；Node 本地路徑與檔案 ID 不進鍵。"""

from __future__ import annotations

from typing import Any

from phasyn_components import output_cache
from phasyn_components.testing import ids


SHA_A = "a" * 64
SHA_B = "b" * 64


def _ref(sha: str, *, node: str = ids.NODE_A_ID, file_id: int = 1) -> dict[str, Any]:
    return {
        "node_id": node,
        "file_id": ids.uid(file_id),
        "size_bytes": 10,
        "sha256": sha,
        "media_type": "image/png",
        "metadata": {},
    }


def _context(**load: Any) -> dict[str, Any]:
    base = {
        "model_path": "/models/a",
        "device": {"kind": "cuda", "id": "gpu-0", "resource_group": "gpu-0"},
        "precision": {"compute_dtype": "native"},
    }
    return {
        "effective": {"load": {**base, **load}},
        "model_identity": {"components": {"text_encoder": {"path": "te", "size": 1}}},
        "runtime_identity": {"torch": "2.9"},
    }


def _key(**change: Any) -> str:
    fields: dict[str, Any] = {
        "provider_id": "h3.conditioning",
        "runtime_id": "h3",
        "declaration": output_cache.declaration("recipe-1"),
        "identity": output_cache.loaded_identity(_context()),
        "parameters": {"task": "fl2va", "width": 768},
        "inputs": {
            "prompt": {"type_id": "text.prompt.v1", "value": "a lantern"},
            "first_frame": {"type_id": "media.image.v1", "file": _ref(SHA_A)},
        },
    }
    fields.update(change)
    return output_cache.step_key(**fields)


def test_key_changes_with_every_numerics_input() -> None:
    base = _key()
    assert _key() == base
    inputs = {
        "prompt": {"type_id": "text.prompt.v1", "value": "another"},
        "first_frame": {"type_id": "media.image.v1", "file": _ref(SHA_A)},
    }
    assert _key(inputs=inputs) != base  # prompt
    inputs = {
        "prompt": {"type_id": "text.prompt.v1", "value": "a lantern"},
        "first_frame": {"type_id": "media.image.v1", "file": _ref(SHA_B)},
    }
    assert _key(inputs=inputs) != base  # reference file content
    assert _key(parameters={"task": "fl2va", "width": 800}) != base  # parameter
    assert _key(declaration=output_cache.declaration("recipe-2")) != base  # recipe
    assert _key(provider_id="h3.reference") != base
    revised = _context()
    revised["model_identity"]["components"]["text_encoder"]["size"] = 2
    assert _key(identity=output_cache.loaded_identity(revised)) != base  # weights
    runtime = _context()
    runtime["runtime_identity"] = {"torch": "2.10"}
    assert _key(identity=output_cache.loaded_identity(runtime)) != base
    dtype = _context(precision={"compute_dtype": "fp8"})
    assert _key(identity=output_cache.loaded_identity(dtype)) != base
    device = _context(device={"kind": "cpu", "id": "cpu", "resource_group": "cpu"})
    assert _key(identity=output_cache.loaded_identity(device)) != base


def test_node_local_paths_and_file_ids_are_not_the_key() -> None:
    base = _key()
    moved = _context(model_path="/elsewhere/models")
    moved["effective"]["load"]["device"] = {
        "kind": "cuda",
        "id": "gpu-1",
        "resource_group": "gpu-1",
    }
    assert output_cache.loaded_identity(moved) == output_cache.loaded_identity(
        _context()
    )
    inputs = {
        "prompt": {"type_id": "text.prompt.v1", "value": "a lantern"},
        "first_frame": {
            "type_id": "media.image.v1",
            "file": _ref(SHA_A, node=ids.NODE_B_ID, file_id=2),
        },
    }
    assert _key(inputs=inputs) == base  # the same bytes on another Node


def test_no_identity_without_a_model_identity_and_only_known_declarations() -> None:
    empty = _context()
    empty["model_identity"] = {}
    assert output_cache.loaded_identity(empty) is None
    assert output_cache.loaded_identity(None) is None
    assert (
        output_cache.declared({"output_cache": {"version": 99, "recipe": "x"}}) is None
    )
    assert output_cache.declared({"output_cache": {"version": 1}}) is None
    assert output_cache.declared(None) is None
    decl = output_cache.declaration("r")
    assert output_cache.declared({"output_cache": decl}) == decl
