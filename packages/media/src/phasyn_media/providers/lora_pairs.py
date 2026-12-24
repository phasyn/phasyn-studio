"""Preference-pair clips for ``media.lora_clips``: the same windows cut from a preferred and a rejected render.

A pair is two renders of one prompt and one set of references (different seeds), one preferred over the other.
Both are cut at the same evenly spaced 22-frame windows, so a training step compares the two on the same span of
the same prompt; the pair's own references are the clips' references (the ones the renders were made with), not
stills of the clip. Both renders must have the clip frame rate and the same frame count.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from phasyn_components.errors import ComponentError
from phasyn_components.lora_training import constants as c
from phasyn_components.provider import RunContext

from ..files import check_local_file
from ..probe import probe


MAX_PAIRS = 2000
FPS_TOLERANCE = 0.01
SIDES = ("win", "lose")
END_MARGIN = 2


def pairs_input(ctx: RunContext) -> list[dict[str, Any]]:
    """The ``pairs`` input: [{pair_id, preferred: FileRef, rejected: FileRef, references: [FileRef]}]."""
    value = ctx.input("pairs").value
    if not isinstance(value, list) or not 0 < len(value) <= MAX_PAIRS:
        raise ComponentError("INVALID_ARGUMENT", f"pairs 需要 1 到 {MAX_PAIRS} 組")
    out, seen = [], set()
    for i, item in enumerate(value):
        ok = isinstance(item, Mapping) and all(
            isinstance(item.get(k), Mapping) for k in ("preferred", "rejected")
        )
        refs = item.get("references") if isinstance(item, Mapping) else None
        pid = str(item.get("pair_id") or f"p{i + 1:04d}") if ok else ""
        if (
            not ok
            or not isinstance(refs, list)
            or not 0 < len(refs) <= 4  # noqa: PLR2004 - the reference images a Ref2VA call takes
            or not all(isinstance(r, Mapping) for r in refs)
            or pid in seen
        ):
            raise ComponentError(
                "INVALID_ARGUMENT",
                f"pairs[{i}] 需要 preferred、rejected（FileRef）與 1 到 4 張 references，pair_id 不可重複",
            )
        seen.add(pid)
        out.append(
            {
                "pair_id": pid,
                "preferred": dict(item["preferred"]),
                "rejected": dict(item["rejected"]),
                "references": [dict(r) for r in refs],
            }
        )
    return out


def window_starts(frames: int, count: int) -> list[int]:
    """``count`` evenly spaced 22-frame window starts over ``frames`` frames, the last :data:`END_MARGIN` frames left out.

    A seeked decode can lose a render's last frame, so the last window ends a little before it.
    """
    span = frames - c.CLIP_FRAMES - END_MARGIN
    if span < 0:
        return []
    if count == 1:
        return [span // 2]
    return sorted({round(i * span / (count - 1)) for i in range(count)})


def _frames(
    ctx: RunContext, ref: Mapping[str, Any], limits: Any
) -> tuple[Any, int, float]:
    local = check_local_file(ctx.resolve_file(ref), limits=limits)
    info = probe(local.path, limits=limits, count_frames=True, cancel=ctx.cancel_token)
    if info.kind != "video" or not (info.fps_num and info.fps_den):
        raise ComponentError("INVALID_ARGUMENT", "配對裡有不是影片的檔案")
    fps = info.fps_num / info.fps_den
    count = int(info.frame_count or round(float(info.duration_seconds or 0) * fps))
    return local.path, count, fps


def cut_pair(  # noqa: PLR0913 - one pair and the clip helpers of the provider
    ctx: RunContext,
    pair: Mapping[str, Any],
    windows: int,
    *,
    decoder: Any,
    encode_clip: Any,
    limits: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(source info, clips) of one pair: both renders cut at the same windows, every clip marked with its side.

    ``decoder(path)`` gives an object with ``rgb(start, frames, decimate=False)``; ``encode_clip(frames, meta)``
    publishes one clip and returns its video and sheet FileRefs.
    """
    pid = str(pair["pair_id"])
    paths, counts = {}, {}
    for side, key in zip(SIDES, ("preferred", "rejected"), strict=True):
        path, count, fps = _frames(ctx, pair[key], limits)
        if abs(fps - c.CLIP_FPS) > FPS_TOLERANCE:
            raise ComponentError(
                "INVALID_ARGUMENT",
                f"配對 {pid} 的影片必須是 {c.CLIP_FPS} fps（{fps:.3f}）",
            )
        paths[side], counts[side] = path, count
    info: dict[str, Any] = {
        "source_id": pid,
        "label": pid,
        "role": "train",
        "frames": counts,
    }
    if counts["win"] != counts["lose"]:
        info["rejected"] = "frame_count_mismatch"
        return info, []
    starts = window_starts(counts["win"], windows)
    info["windows"] = len(starts)
    decoders = {side: decoder(paths[side]) for side in SIDES}
    clips: list[dict[str, Any]] = []
    for k, frame in enumerate(starts):
        ctx.check_cancelled()
        start = frame / c.CLIP_FPS
        cut = {
            side: decoders[side].rgb(start, c.CLIP_FRAMES, decimate=False)
            for side in SIDES
        }
        short = any(f.shape[0] != c.CLIP_FRAMES for f in cut.values())
        for side in SIDES:
            clip_id = f"{pid}-w{k + 1}-{side}"
            entry: dict[str, Any] = {
                "clip_id": clip_id,
                "source_id": pid,
                "role": "train",
                "start_seconds": round(start, 3),
                "preference": {"pair": f"{pid}-w{k + 1}", "side": side},
                "loss_masks": [],
            }
            if short:
                clips.append({**entry, "rejected": "too_few_frames"})
                continue
            meta = {"role": "lora_clip", "clip_id": clip_id, "source_id": pid}
            entry.update(encode_clip(cut[side], meta))
            entry["references"] = [dict(r) for r in pair["references"]]
            clips.append(entry)
    return info, clips


def kept_pairs(clips: Sequence[Mapping[str, Any]]) -> int:
    """Pairs whose two clips are both usable."""
    sides: dict[str, set[str]] = {}
    for clip in clips:
        if not clip.get("rejected") and clip.get("preference"):
            sides.setdefault(str(clip["preference"]["pair"]), set()).add(
                str(clip["preference"]["side"])
            )
    return sum(1 for s in sides.values() if s == set(SIDES))


__all__ = ["MAX_PAIRS", "cut_pair", "kept_pairs", "pairs_input", "window_starts"]
