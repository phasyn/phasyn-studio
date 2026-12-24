"""A prompt change may reuse the shot. A timing change must never do so."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from phasyn_h3.recipe.runtime.board_cache import BoardCache, BoardKey
from phasyn_h3.recipe.runtime.errors import InvalidStageInput
from phasyn_h3.recipe.runtime.stages import motion_guide, vae_frame_streaming


@pytest.fixture
def key() -> BoardKey:
    return BoardKey("actor", "model", "scale", 2, "fp16", (22, 32, 32, 3), b"a")


class _Wire:
    def __init__(self, value: int, device: str = "cpu") -> None:
        self.value = value
        self.device = SimpleNamespace(type=device)

    def detach(self) -> _Wire:
        return self

    def clone(self) -> _Wire:
        return _Wire(self.value)

    def numel(self) -> int:
        return 2

    def element_size(self) -> int:
        return 4


def test_isolated_storage_and_eviction(key: BoardKey) -> None:
    cache = BoardCache(16)
    b = replace(key, pixels=b"b")
    c = replace(key, pixels=b"c")
    wire = _Wire(1)
    cache.remember(key, wire)
    wire.value = 10
    cache.get(key).value = 20
    assert cache.get(key).value == 1
    cache.remember(key, _Wire(2))
    cache.remember(b, _Wire(3))
    assert cache.get(key).value == 2
    cache.remember(c, _Wire(4))
    assert cache.get(b) is None
    assert cache.get(key).value == 2
    assert cache.get(c).value == 4
    cache.clear()
    assert cache.get(c) is None
    cache.remember(key, _Wire(8, "cuda"))
    assert cache.get(key) is None
    tiny = BoardCache(7)
    tiny.remember(key, wire)
    assert tiny.get(key) is None


@patch.object(motion_guide, "normalization_digest", return_value="norm")
def test_only_identical_exposures_and_encoder_settings_match(
    _digest: MagicMock,
) -> None:
    run = MagicMock()
    run.provider.last_lease.return_value.component_key = "camera"
    identity = run.bundle_identity.return_value
    identity.model_digest = "model"
    identity.normalization_config_digest = "norm"
    frames = np.zeros((22, 32, 32, 3), dtype=np.uint8)
    frames[12:] = 255
    mode = vae_frame_streaming.FrameStreamingConfig(2, "fp16")
    key = motion_guide.cache_key(run, frames, mode)
    assert key is not None
    identity.plan_digest = "a different prompt"
    assert motion_guide.cache_key(run, frames.copy(), mode) == key
    shifted = frames.copy()
    shifted[12] = shifted[11]
    assert motion_guide.cache_key(run, shifted, mode) != key
    assert motion_guide.cache_key(run, frames.reshape(22, 64, 16, 3), mode) != key
    assert motion_guide.cache_key(run, frames, None) != key
    for other in (replace(mode, frames_per_pass=17), replace(mode, precision="fp32")):
        assert motion_guide.cache_key(run, frames, other) != key
    identity.model_digest = "other"
    assert motion_guide.cache_key(run, frames, mode) != key
    identity.model_digest = "model"
    identity.normalization_config_digest = "other"
    assert motion_guide.cache_key(run, frames, mode) != key
    identity.normalization_config_digest = "norm"
    run.provider.last_lease.return_value.component_key = "new"
    assert motion_guide.cache_key(run, frames, mode) != key
    run.provider.last_lease.return_value = None
    assert motion_guide.cache_key(run, frames, mode) is None


def test_bad_takes_preserve_valid_strip(key: BoardKey) -> None:
    torch = pytest.importorskip("torch")
    run = MagicMock()
    cache = run.provider.board_cache = BoardCache()
    wire = torch.ones((1, 24, 7, 2, 2), dtype=torch.float16)
    run.geometry = {"video_latent_shape": tuple(wire.shape)}
    motion_guide.remember_encoding(run, key, wire)
    wire.zero_()
    with pytest.raises(InvalidStageInput):
        motion_guide.remember_encoding(run, key, wire * torch.nan)
    with pytest.raises(InvalidStageInput):
        motion_guide.remember_encoding(run, key, wire[:, :, 1:])
    run.check_cancel.side_effect = InterruptedError
    with pytest.raises(InterruptedError):
        motion_guide.remember_encoding(run, key, wire)
    saved = cache.get(key)
    assert saved.dtype == torch.float32 and torch.all(saved == 1)
