"""Public H3 templates (``examples/``, ``deploy/config``) and the DiT generator, validated offline (CPU only).

* every H3 definition passes the InstanceDefinition contract, its provider settings schema, part expansion,
  ``check_supported`` and ``build_profile``;
* every DiT definition (templates and the generator's whole grid) builds a plan through the real H3 adapter
  (LoRA sampling contracts included) and resolves the runtime stage policies (attention gates, AdaLN x
  quantization, LoRA policy) for a compute capability 12.0 device;
* combinations the grid does not offer are rejected by the rules, not missing by accident;
* the pipelines validate against the provider ports (``validate_pipeline(require_descriptors=True)``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from h3_examples import (
    COMPONENTS,
    component,
    generator,
    h3_components,
    pipeline,
)

from phasyn_h3 import config


pytestmark = pytest.mark.static


# ---------------------------------------------------------------------------- definitions


def test_new_dit_uses_pai8_without_reinterpreting_saved_settings() -> None:
    expected = component("dit-fl2va-fp8-pai8")["settings"]
    settings = config.default_settings("dit")
    assert settings["invoke"] == expected["invoke"]
    for field in ("precision", "offload", "provider_options"):
        assert settings["load"][field] == expected["load"][field]
    assert config.check_supported("dit", settings, {}) == []
    precision, _, options = config.merged_options("dit", {})
    assert precision["quantization"]["scheme"] == "none"
    assert options["mode"] == "exact"
    assert options["lora"] is None
    assert options["adaln"]["mode"] == "online"


def test_packaged_dit_defaults_and_attention_match_provider() -> None:
    root = Path(config.__file__).with_name("native_capabilities")
    manifest = json.loads((root / "h3.dit.json").read_text(encoding="utf-8"))
    index = json.loads((root / "legacy-index.json").read_text(encoding="utf-8"))
    for doc in (manifest, index["providers"]["h3.dit"]):
        assert doc["default_settings"] == config.default_settings("dit")
    schema = manifest["settings_schema"]["properties"]
    for params in (schema["invoke"], manifest["parameters_schema"]):
        assert (
            params["properties"]["ext_attn"] == config.INVOKE_PROPS["dit"]["ext_attn"]
        )


# ---------------------------------------------------------------------------- DiT grid


def test_storyboard_batch_is_a_paired_opt_in_without_sampler_changes(
    tmp_path: Path,
) -> None:
    gen = generator()
    assert gen.main(["--storyboard-batch", "--out", str(tmp_path)]) == 0
    files = sorted(tmp_path.rglob("*.json"))
    assert [f.stem for f in files] == ["dit-fl2va-fp8-pai8-board", "previs-fl2va-batch"]
    dit, pipe = (json.loads(f.read_bytes()) for f in files)
    original = component("dit-fl2va-fp8-pai8")
    assert dit["component_id"] != original["component_id"]
    assert dit["exclusive_group"] == original["exclusive_group"]
    baseline = original["settings"]
    baseline["load"]["offload"].update(
        resident_layers=21, max_pinned_bytes=10 * 1024**3, after_use="device"
    )
    assert dit["settings"] == baseline
    assert config.check_supported("dit", dit["settings"], {}) == []
    trial = pipeline("previs-fl2va-local")
    trial.update(pipeline_id="previs-fl2va-batch", label=pipe["label"])
    for step in trial["steps"]:
        if step["step_id"] == "dit":
            step["component_id"] = dit["component_id"]
    assert pipe == trial


@pytest.mark.parametrize(
    "flags",
    [
        ["--variant", "ref2va"],
        ["--precision", "bf16"],
        ["--acceleration", "base"],
        ["--attention", "pytorch_sdpa"],
        ["--adaln-cache-ref", "other"],
    ],
)
def test_storyboard_batch_refuses_incompatible_options(
    tmp_path: Path, flags: list[str]
) -> None:
    with pytest.raises(SystemExit, match="2"):
        generator().main(["--storyboard-batch", "--out", str(tmp_path), *flags])
    assert not list(tmp_path.iterdir())


def test_committed_templates_are_the_generator_output() -> None:
    gen = generator()
    for cid, doc in h3_components().items():
        if doc["provider_id"] != "h3.dit":
            continue
        _dit, variant, precision, accel = cid.split("-")
        expected = gen.definition(variant, precision, accel)
        assert doc == expected, cid
        assert (COMPONENTS / f"{cid}.json").read_text(encoding="utf-8") == gen.dumps(
            expected
        ), cid


# ---------------------------------------------------------------------------- pipelines
