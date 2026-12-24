"""Which H3 providers declare reusable outputs (facts.output_cache).

Only the seed-free encoders do: the conditioning (prepare and the Qwen3-VL tap) and the reference encoders (each
visual encode forks its own seed-42 RNG; the audio encode takes the posterior mean). The DiT samples from the seed
and the decoders consume its latents, so they never declare it. The declaration names the recipe identity, so a
numerical recipe change makes every earlier key unreachable.
"""

from __future__ import annotations

import pytest
from phasyn_components import output_cache

from phasyn_h3.providers import (
    AudioDecodeProvider,
    AudioEncodeProvider,
    ConditioningProvider,
    DitProvider,
    ReferenceProvider,
    VideoDecodeProvider,
    VideoEncodeProvider,
)
from phasyn_h3.recipe.runtime import PROVIDER_VERSION


@pytest.mark.static
def test_only_seed_free_encoders_declare_reusable_outputs() -> None:
    cacheable = (
        ConditioningProvider,
        ReferenceProvider,
        VideoEncodeProvider,
        AudioEncodeProvider,
    )
    for provider in cacheable:
        facts = provider.describe(None).facts
        assert output_cache.declared(facts) == output_cache.declaration(
            PROVIDER_VERSION
        ), provider.provider_id
    for provider in (DitProvider, VideoDecodeProvider, AudioDecodeProvider):
        assert "output_cache" not in provider.describe(None).facts, provider.provider_id
    params = {
        provider.provider_id: provider.describe(None).parameters_schema["properties"]
        for provider in cacheable
    }
    assert all("seed" not in props for props in params.values())
