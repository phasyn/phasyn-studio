"""CPU checks for the H3 attention schedule and video permutation."""

from __future__ import annotations

import json
import math
import sys
from typing import Any
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest
from h3_examples import component

from phasyn_h3 import config
from phasyn_h3.attention_plan import use_native_attention
from phasyn_h3.plan import BUNDLED_LORA_DIR, build_plan, make_job
from phasyn_h3.providers import LOAD_PLAN_PLACEHOLDER
from phasyn_h3.recipe.adapter import local_manifest
from phasyn_h3.recipe.runtime import attn_hooks, attn_rows, sparse_attention
from phasyn_h3.recipe.runtime.fast_attention import _hilbert, _schedule


pytestmark = pytest.mark.static


@pytest.mark.parametrize(
    ("grid", "checksum"),
    [((7, 23, 40), 173362), ((3, 40, 23), 66699), ((32, 23, 40), 442899)],
)
def test_alternating_rectangular_order(
    grid: tuple[int, int, int], checksum: int
) -> None:
    order = _hilbert(grid)
    assert sorted(order) == list(range(math.prod(grid)))
    assert sum((i + 1) * row for i, row in enumerate(order)) % 1_000_003 == checksum


def test_calibrated_routes_and_density_floors() -> None:
    plan = _schedule(40, slice(None))
    assert len(plan) == 50
    for kinds, counts in plan:
        assert len(kinds) == len(counts) == 56
        assert set(kinds) <= {0, 1, 2}
        assert all(1 <= k <= 40 for k in counts)
    assert min(plan[35][1]) == 10
    assert min(plan[40][1]) == 10
    assert min(plan[44][1]) == 8
    assert min(plan[11][1]) < 8
    # In particular, a 17.5% route on 460 tiles keeps 81, rounding 80.5 up.
    assert _schedule(460, slice(24, 32))[11] == (
        [1, 0, 0, 0, 0, 1, 2, 0],
        [138, 92, 69, 92, 161, 46, 81, 58],
    )


def _pai_plan(variant: str) -> dict[str, Any]:
    """Resolve the shipping PAI template with a synthetic job and no GPU or model files."""
    name = f"pai-h3-{variant}-acc8"
    manifest = json.loads(
        (BUNDLED_LORA_DIR / f"{name}.json").read_text(encoding="utf-8")
    )
    manifest["status"] = "verified"
    binding = {
        "lora_id": name,
        "revision": manifest["source_revision"],
        "scale": 1.0,
        "manifest": manifest,
    }
    settings = component(f"dit-{variant}-fp8-pai8")["settings"]
    profile = config.build_profile(
        "dit", settings, profile_id="phasyn-test", revision=1, lora_manifest=manifest
    )
    job = make_job(
        task="ref2va" if variant == "ref2va" else "t2va",
        prompt="test",
        width=768,
        height=448,
        frames=124,
        variant=variant,
        materials=[LOAD_PLAN_PLACEHOLDER] if variant == "ref2va" else [],
    )
    plan, _ = build_plan(
        job,
        profile,
        model=local_manifest(variant),
        sampling=settings["invoke"],
        lora_bindings=[binding],
    )
    return plan


@pytest.mark.parametrize("variant", ["ref2va", "fl2va"])
def test_pai8_native_identity_and_schedule(variant: str) -> None:
    plan = _pai_plan(variant)
    settings = component(f"dit-{variant}-fp8-pai8")["settings"]
    options = settings["load"]["provider_options"]
    assert use_native_attention(plan, options)
    plan["loras"].insert(0, {"manifest": {"role": "style"}})
    assert use_native_attention(plan, options)


def test_native_attention_requires_the_bound_accelerator() -> None:
    options = component("dit-ref2va-fp8-pai8")["settings"]["load"]["provider_options"]
    plan = _pai_plan("ref2va")
    assert not use_native_attention(plan, {**options, "mode": "exact"})
    for change in (
        {"attention": {"provider": "subblock_sparse_attn"}},
        {"ref_kv_cache": {"mode": "skip"}},
    ):
        assert not use_native_attention(plan, {**options, **change})
    assert not use_native_attention(plan, {**options, "variant": "fl2va"})
    assert not use_native_attention({**plan, "loras": []}, options)
    for key in ("planned_updates", "video_shift", "audio_shift"):
        changed = {**plan, "schedule": {**plan["schedule"], key: 6}}
        assert not use_native_attention(changed, options)
    binding = plan["loras"][0]
    binding["scale"] = 0.5
    assert not use_native_attention(plan, options)
    binding["scale"] = 1.0
    binding["manifest"]["file"]["sha256"] = "0" * 64
    assert not use_native_attention(plan, options)
    plan = _pai_plan("ref2va")
    transformer = plan["effective_profile"]["components"]["transformer"]
    transformer["quantization"] = {"scheme": "none"}
    assert not use_native_attention(plan, options)


@pytest.mark.parametrize("width", [16, 32])
def test_native_dispatch_and_padding(
    monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    """Exercise packed routing with a stub. This does not measure GPU numerics."""
    used = 4 + 32 * width
    rows = attn_rows.packed_rows(
        seq_len=used + 1,
        used=used,
        text_len=2,
        stream_layout={"target_shape": (1, 32, width)},
    )
    torch = Mock()
    torch.empty_like.return_value = np.zeros((used + 1, 1, 1))
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setattr(sparse_attention.pins, "check", Mock(return_value={}))
    monkeypatch.setattr(attn_hooks, "parallel_sizes", Mock(return_value=(1, 1, 1)))
    layer = Mock(num_heads=56, head_dim=128, softmax_scale=128**-0.5)
    monkeypatch.setattr(attn_hooks, "dit_attention", Mock(return_value=[layer] * 50))
    monkeypatch.setattr(attn_hooks, "check_branch", Mock())
    monkeypatch.setattr(attn_hooks, "target_positions", Mock())
    factory = Mock()
    monkeypatch.setattr(sparse_attention, "FastAttention", factory)
    session = sparse_attention.SparseAttention(
        Mock(), Mock(), rows=rows, steps=8, device="cuda"
    )
    dense = Mock()
    dense.forward_varlen.return_value = 7
    tensor = MagicMock(shape=(used + 1, 1, 1))

    def run(block: int) -> Any:
        return session.attend(
            block,
            dense,
            tensor,
            tensor,
            tensor,
            cu_seqlens=None,
            max_seqlen=used,
            cu_seqlens_host=(0, used, used + 1),
        )

    session._step = 2
    assert run(0) == 7
    if width == 16:
        assert run(1) == 7
        assert session.report()["fallback"]["reason"] == "target_too_small"
        factory.assert_not_called()
        return
    assert factory.call_args.kwargs["order"] == [*range(4, used), *range(4)]
    backend = factory.return_value
    backend.attend.return_value = np.ones((used, 1, 1))
    backend.summary.return_value = {"calls": 1}
    output = run(1)
    assert np.all(output[:used] == 1) and output[used, 0, 0] == 7
    assert session.report()["backend"] == {"calls": 1}
    assert session.report()["calls"]["padding"] == 1
    torch.OutOfMemoryError = MemoryError
    backend.attend.side_effect = MemoryError
    with pytest.raises(MemoryError):
        run(1)
    assert session.fallback is None
