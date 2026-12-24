"""Stream-copied audio is verified against its source: the muxer's last-packet duration rounding passes, data loss
(a truncated track, missing packets, a moved start, another codec) still fails."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import pytest
from phasyn_captioner.upscale.video import AudioTrack, audio_end_tolerance, copy_problems

FPS = Fraction(24)
# The restored take of a 107-frame 24 fps clip: 141 AAC packets at 48 kHz, last packet trimmed to 0.002 s
SOURCE = AudioTrack(
    codec="aac",
    packets=141,
    start_seconds=0.0,
    end_seconds=4.448 + 0.002,
    tick_seconds=1 / 48000,
    sample_rate=48000,
    channels=2,
)


def test_tolerance_is_one_video_frame_or_two_audio_frames() -> None:
    assert audio_end_tolerance(SOURCE, FPS) == pytest.approx(max(1 / 24, 2 * 1024 / 48000))
    low_rate = replace(SOURCE, sample_rate=8000)
    assert audio_end_tolerance(low_rate, FPS) == pytest.approx(2 * 1024 / 8000)
    unknown_rate = replace(SOURCE, sample_rate=None)
    assert audio_end_tolerance(unknown_rate, FPS) == pytest.approx(1 / 24)


def test_last_packet_duration_rounding_passes() -> None:
    # FFmpeg 9 gives the trimmed final packet its full 1024-sample duration again: 0.002 s -> 0.032 s
    copied = replace(SOURCE, end_seconds=4.448 + 0.032)
    assert copy_problems(copied, SOURCE, FPS) == []


@pytest.mark.parametrize(
    "change",
    [
        {"end_seconds": SOURCE.end_seconds - 0.2},
        {"end_seconds": SOURCE.end_seconds + 0.2},
        {"start_seconds": 0.01},
        {"packets": 140},
        {"codec": "opus"},
    ],
)
def test_data_loss_still_fails(change: dict[str, object]) -> None:
    copied = replace(SOURCE, **change)  # type: ignore[arg-type]
    assert copy_problems(copied, SOURCE, FPS) != []
