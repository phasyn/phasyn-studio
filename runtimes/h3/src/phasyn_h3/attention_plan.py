"""Resolve the native H3 sparse attention schedule before loading the DiT."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .lora_facts import matches_pai8_contract
from .recipe.adapter import ref_kv_rules
from .recipe.runtime.nag_rules import ATTENTION_PROVIDERS


def _component_context(options: Mapping[str, Any]) -> dict[str, Any]:
    """Read effective attention and cache options for the component."""
    attention = str((options.get("attention") or {}).get("provider") or "auto_exact")
    return {
        "mode": str(options.get("mode") or "exact"),
        "attention": attention
        if attention != "auto_exact"
        else "pytorch_sdpa",  # policy._resolve_attention
        "ref_kv_cache": ref_kv_rules.parse_option(options.get(ref_kv_rules.OPTION))
        is not None,
    }


def use_native_attention(plan: Mapping[str, Any], options: Mapping[str, Any]) -> bool:
    """Bind the packaged kernel only to the supported FP8 PAI-8 recipe."""
    context = _component_context(options)
    profile = plan["effective_profile"]
    quant = profile["components"]["transformer"]["quantization"]
    return not (
        context["mode"] != "approximate"
        or profile.get("mode") != "approximate"
        or context["ref_kv_cache"]
        or context["attention"] not in ATTENTION_PROVIDERS
        or quant.get("scheme") != "fp8_e4m3"
        or not matches_pai8_contract(plan, str(options.get("variant") or "fl2va"))
    )
