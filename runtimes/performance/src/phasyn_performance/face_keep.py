"""Face-keep restore: put the original take's face back onto a restored take, on CPU.

A whole-frame restorer (SeedVR2) makes the line work crisper but redraws faces and mouths. This step finds the
heads of the ORIGINAL take with an anime head detector, segments each face's skin region inside its head box (the
eyes, brows and mouth inside it are kept, the hair above it is not), and pastes that region back over the restored
frame, feathered and colour-matched to the restored output: ``out = m * S' + (1 - m) * R``.

It only works on single-character shots with a large enough face. In shots with several characters or small faces
the restorer also redraws costumes, ornaments and effects, which no face paste repairs, so :func:`assess` refuses
them (``FACE_KEEP_UNSUITABLE``) before anything is written.
"""

from __future__ import annotations

import math
import shutil
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import numpy as np
from numpy.lib.format import open_memmap
from numpy.typing import NDArray
from phasyn_captioner.upscale.video import (
    FrameReader,
    SourceVideo,
    attach_audio,
    inspect_source,
)
from phasyn_components import contracts
from phasyn_components.errors import ComponentError
from phasyn_components.ids import new_id
from phasyn_components.outputs import OutputFile
from phasyn_components.provider import RunContext
from phasyn_media.encode import StreamingVideoEncoder
from phasyn_media.files import file_sha256

from .capture import WEIGHTS
from .mesh import Frame
from .render import LIMITS


# Detector input (YOLOv8 letterbox) and its post-processing.
IMGSZ = 640
NMS_IOU = 0.7
CONFIDENCE = 0.5
# Face mask and temporal smoothing.
MIN_HEAD_PX = 24
SKIN_DELTA_E = 18.0
HEAD_KEEP = 0.78
DILATE_PX = 3
FEATHER_SIGMA = 2.5
MASK_WINDOW = 1
COLOR_WINDOW = 3
CORE_MIN_PIXELS = 50
ENCODE_CRF = 12
# Require one consistently visible face large enough for compositing.
MIN_FACE_SHARE = 0.13
FACE_SHARE_PERCENTILE = 10
SECOND_HEAD_RATIO = 0.5
MAX_MULTI_SHARE = 0.5
MAX_MISSING_SHARE = 0.05

Box = tuple[float, float, float, float, float]
Mask = NDArray[np.uint8]


class HeadDetector:
    """One-class YOLOv8 anime head detector (ONNX) run by OpenCV DNN on the CPU."""

    def __init__(self, weights: bytes) -> None:
        """Load the verified model bytes into a CPU inference engine."""
        self.cv = import_module("cv2")
        self.library = "opencv-" + self.cv.__version__
        self.net = self.cv.dnn.readNetFromONNX(np.frombuffer(weights, np.uint8))

    def detect(self, frame: Frame) -> list[Box]:
        """Head boxes ``(x0, y0, x1, y1, score)`` in frame pixels, largest first."""
        cv = self.cv
        h, w = frame.shape[:2]
        scale = IMGSZ / max(h, w)
        nw, nh = round(w * scale), round(h * scale)
        pw, ph = math.ceil(nw / 32) * 32, math.ceil(nh / 32) * 32
        left, top = (pw - nw) // 2, (ph - nh) // 2
        canvas = np.full((ph, pw, 3), 114, np.uint8)
        canvas[top : top + nh, left : left + nw] = cv.resize(
            frame, (nw, nh), interpolation=cv.INTER_LINEAR
        )
        blob = (canvas.astype(np.float32) / 255.0).transpose(2, 0, 1)[None]
        self.net.setInput(np.ascontiguousarray(blob))
        out = np.asarray(self.net.forward(), np.float32)[0].T
        out = out[out[:, 4] >= CONFIDENCE]
        if len(out) == 0:
            return []
        boxes = np.stack(
            [
                out[:, 0] - out[:, 2] / 2,
                out[:, 1] - out[:, 3] / 2,
                out[:, 0] + out[:, 2] / 2,
                out[:, 1] + out[:, 3] / 2,
            ],
            1,
        )
        boxes[:, [0, 2]] = ((boxes[:, [0, 2]] - left) / scale).clip(0, w)
        boxes[:, [1, 3]] = ((boxes[:, [1, 3]] - top) / scale).clip(0, h)
        rects = [
            [float(x0), float(y0), float(x1 - x0), float(y1 - y0)]
            for x0, y0, x1, y1 in boxes
        ]
        keep = np.asarray(
            cv.dnn.NMSBoxes(rects, out[:, 4].tolist(), CONFIDENCE, NMS_IOU)
        ).reshape(-1)
        found = [
            (
                float(boxes[k, 0]),
                float(boxes[k, 1]),
                float(boxes[k, 2]),
                float(boxes[k, 3]),
                float(out[k, 4]),
            )
            for k in keep
        ]
        return sorted(found, key=lambda box: box[1] - box[3])

    def close(self) -> None:
        """Release the network owned by this component."""
        self.net = None


@dataclass
class Suitability:
    """Per-frame head measurements of one clip and the gate's verdict."""

    frames: int = 0
    missing: int = 0
    multi: int = 0
    shares: list[float] = field(default_factory=list)

    def add(self, boxes: list[Box], short_side: int) -> None:
        """Count one frame's heads (largest first)."""
        self.frames += 1
        if not boxes:
            self.missing += 1
            return
        heights = [box[3] - box[1] for box in boxes]
        self.shares.append(heights[0] / short_side)
        if len(heights) > 1 and heights[1] >= SECOND_HEAD_RATIO * heights[0]:
            self.multi += 1

    def report(self) -> dict[str, Any]:
        """The measured values and the thresholds they were compared with."""
        share = (
            float(np.percentile(self.shares, FACE_SHARE_PERCENTILE))
            if self.shares
            else 0.0
        )
        total = max(self.frames, 1)
        return {
            "frames": self.frames,
            "frames_without_face": self.missing,
            "frames_with_second_character": self.multi,
            "face_share_p10": round(share, 4),
            "thresholds": {
                "min_face_share": MIN_FACE_SHARE,
                "second_head_ratio": SECOND_HEAD_RATIO,
                "max_multi_share": MAX_MULTI_SHARE,
                "max_missing_share": MAX_MISSING_SHARE,
            },
            "reason": (
                "multiple_characters"
                if self.multi / total > MAX_MULTI_SHARE
                else "face_missing"
                if self.missing / total > MAX_MISSING_SHARE
                else "face_too_small"
                if share < MIN_FACE_SHARE
                else None
            ),
        }


_REFUSALS = {
    "multiple_characters": "保留原臉只適用於單人鏡頭：這個鏡頭有一個以上的角色，修復會重畫服裝、飾品與特效，貼回原臉也救不回來。請改用一般畫質修復，或不修復。",
    "face_missing": "保留原臉只適用於單人鏡頭：這個鏡頭有太多影格找不到臉，無法保護臉部。請改用一般畫質修復，或不修復。",
    "face_too_small": "保留原臉只適用於單人鏡頭：這個鏡頭的臉太小（遠景或打鬥），修復會重畫臉以外的細節。請改用一般畫質修復，或不修復。",
}


def assess(report: dict[str, Any]) -> None:
    """Refuse a clip the face-keep composite cannot protect."""
    reason = report["reason"]
    if reason is not None:
        raise ComponentError("FACE_KEEP_UNSUITABLE", _REFUSALS[reason], details=report)


def face_mask(rgb: Frame, boxes: list[Box]) -> Mask:
    """Skin region of every head box (holes filled, outline kept), 0/1 ``uint8``."""
    cv = import_module("cv2")
    h, w = rgb.shape[:2]
    lab = cv.cvtColor(rgb, cv.COLOR_RGB2LAB).astype(np.float32)
    mask = np.zeros((h, w), np.uint8)
    for box in boxes:
        x0, y0 = max(0, round(box[0])), max(0, round(box[1]))
        x1, y1 = min(w, round(box[2])), min(h, round(box[3]))
        bh, bw = y1 - y0, x1 - x0
        if bh < MIN_HEAD_PX or bw < 8:  # noqa: PLR2004 - minimum box width in pixels
            continue
        sample = lab[
            y0 + int(0.55 * bh) : y0 + int(0.85 * bh),
            x0 + int(0.30 * bw) : x0 + int(0.70 * bw),
        ].reshape(-1, 3)
        if len(sample) < 16:  # noqa: PLR2004 - too few skin samples
            continue
        skin = np.median(sample, 0)
        top = y0 + int((1 - HEAD_KEEP) * bh)
        region = (
            np.linalg.norm(lab[top:y1, x0:x1] - skin, axis=2) < SKIN_DELTA_E
        ).astype(np.uint8)
        region = cv.morphologyEx(
            region,
            cv.MORPH_CLOSE,
            cv.getStructuringElement(cv.MORPH_ELLIPSE, (7, 7)),
        )
        count, labels, stats, _ = cv.connectedComponentsWithStats(region, 8)
        if count <= 1:
            continue
        largest = 1 + int(np.argmax(stats[1:, cv.CC_STAT_AREA]))
        region = (labels == largest).astype(np.uint8)
        # Fill the holes (eyes, mouth, brows inside the face); the crop corner lies outside the face
        flood = region.copy()
        border = np.zeros((region.shape[0] + 2, region.shape[1] + 2), np.uint8)
        cv.floodFill(flood, border, (0, 0), 1)
        mask[top:y1, x0:x1] |= region | (1 - flood)
    if DILATE_PX:
        size = 2 * DILATE_PX + 1
        mask = cv.dilate(mask, cv.getStructuringElement(cv.MORPH_ELLIPSE, (size, size)))
    return mask


ColorStats = tuple[NDArray[np.float32], ...]


def _stats(source: Frame, restored: Frame, mask: Mask) -> ColorStats | None:
    cv = import_module("cv2")
    core = cv.erode(mask, np.ones((5, 5), np.uint8)) > 0
    pixels = int(core.sum())
    if pixels < CORE_MIN_PIXELS:
        return None
    s, r = source[core].astype(np.float32), restored[core].astype(np.float32)
    return (
        s.mean(0),
        s.std(0) + 1,
        r.mean(0),
        r.std(0) + 1,
        np.full(3, pixels, np.float32),
    )


def _blend(
    source: Frame,
    restored: Frame,
    soft: NDArray[np.float32],
    window: list[ColorStats],
) -> Frame:
    face = source.astype(np.float32)
    if window:
        weights = np.array([item[4][0] for item in window], np.float32)[:, None]
        ms, ss, mr, sr = (
            (np.stack([item[k] for item in window]) * weights).sum(0) / weights.sum()
            for k in range(4)
        )
        face = (face - ms) / ss * sr + mr
    m = soft[..., None]
    out = m * face + (1 - m) * restored.astype(np.float32)
    return np.asarray(out.round().clip(0, 255), np.uint8)


def _resized(frames: Any, size: tuple[int, int]) -> Any:
    cv = import_module("cv2")
    for frame in frames:
        yield (
            frame
            if (frame.shape[1], frame.shape[0]) == size
            else cv.resize(frame, size, interpolation=cv.INTER_LANCZOS4)
        )


@dataclass(frozen=True)
class _Pair:
    original: SourceVideo
    restored: SourceVideo

    @property
    def size(self) -> tuple[int, int]:
        return self.restored.width, self.restored.height


def _measure(
    ctx: RunContext, detector: HeadDetector, pair: _Pair, masks_path: Path
) -> tuple[dict[str, Any], list[ColorStats | None]]:
    width, height = pair.size
    needed = pair.restored.frames * width * height
    if shutil.disk_usage(masks_path.parent).free <= needed + 4096:
        raise ComponentError(
            "DISK_FULL",
            "Insufficient workspace for the face masks.",
            details={"mask_bytes": needed},
        )
    masks = open_memmap(
        masks_path,
        mode="w+",
        version=(1, 0),
        dtype="u1",
        shape=(pair.restored.frames, height, width),
    )
    gate = Suitability()
    stats: list[ColorStats | None] = []
    with (
        FrameReader(pair.original, cancel=ctx.cancel_token, limits=LIMITS) as src,
        FrameReader(pair.restored, cancel=ctx.cancel_token, limits=LIMITS) as rst,
    ):
        for index, (source, restored) in enumerate(
            zip(_resized(src.frames(), pair.size), rst.frames(), strict=True)
        ):
            ctx.check_cancelled()
            boxes = detector.detect(source)
            gate.add(boxes, min(width, height))
            masks[index] = face_mask(source, boxes)
            stats.append(_stats(source, restored, masks[index]))
    masks.flush()
    return gate.report(), stats


def _composite(
    ctx: RunContext,
    pair: _Pair,
    masks_path: Path,
    stats: list[ColorStats | None],
    track: Path,
) -> None:
    cv = import_module("cv2")
    masks = np.load(masks_path, mmap_mode="r", allow_pickle=False)
    count = len(stats)
    width, height = pair.size
    with (
        StreamingVideoEncoder(
            track,
            width=width,
            height=height,
            fps_num=pair.restored.fps.numerator,
            fps_den=pair.restored.fps.denominator,
            quality=ENCODE_CRF,
            expected_frames=count,
            max_queue_chunks=2,
            cancel=ctx.cancel_token,
            limits=LIMITS,
        ) as encoder,
        FrameReader(pair.original, cancel=ctx.cancel_token, limits=LIMITS) as src,
        FrameReader(pair.restored, cancel=ctx.cancel_token, limits=LIMITS) as rst,
    ):
        for i, (source, restored) in enumerate(
            zip(_resized(src.frames(), pair.size), rst.frames(), strict=True)
        ):
            ctx.check_cancelled()
            near = masks[max(0, i - MASK_WINDOW) : i + MASK_WINDOW + 1]
            soft = cv.GaussianBlur(
                near.astype(np.float32).mean(0), (0, 0), FEATHER_SIGMA
            ).clip(0, 1)
            window = [
                item
                for item in stats[
                    max(0, i - COLOR_WINDOW) : min(count, i + COLOR_WINDOW + 1)
                ]
                if item is not None
            ]
            encoder.write_chunk(_blend(source, restored, soft, window)[None])
        encoder.finish()


def _publish(ctx: RunContext, path: Path) -> OutputFile:
    written = ctx.new_file(
        None,
        "video/mp4",
        {"model_sha256": WEIGHTS["head"][2], "method": "face_keep"},
        type_id="media.video.v1",
    )
    digest, size = file_sha256(path, cancel=ctx.cancel_token)
    written.adopt_file(path, sha256=digest, size=size)
    return written


def _inspect(ctx: RunContext, port: str) -> tuple[SourceVideo, dict[str, Any] | None]:
    value = ctx.input(port)
    source = inspect_source(
        value.require_path(port), cancel=ctx.cancel_token, limits=LIMITS
    )
    if not 0 < source.frames <= LIMITS.max_frames:
        raise ComponentError(
            "INPUT_TOO_LARGE",
            "The video exceeds the frame limit.",
            details={"port": port, "frames": source.frames},
        )
    return source, value.file


def check(ctx: RunContext, detector: HeadDetector) -> None:
    """Measure the take's heads, refuse an unsuitable shot and pass the take on unchanged."""
    source, file = _inspect(ctx, "video_file")
    gate = Suitability()
    with FrameReader(source, cancel=ctx.cancel_token, limits=LIMITS) as reader:
        for frame in reader.frames():
            ctx.check_cancelled()
            gate.add(detector.detect(frame), min(source.width, source.height))
    report = gate.report()
    ctx.recorder.log("info", "face-keep suitability", report=report)
    assess(report)
    ctx.work_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=ctx.work_dir) as tmp:
        copy = Path(tmp) / "take.mp4"
        shutil.copyfile(source.path, copy)
        ctx.check_cancelled()
        passed = _publish(ctx, copy)
    ctx.set_file_output("video_file", passed)
    ctx.set_output(
        "report",
        {"source": file, "suitability": report, "model_sha256": WEIGHTS["head"][2]},
    )


def composite(ctx: RunContext, detector: HeadDetector) -> None:
    """Paste the original take's faces onto its restored version and publish the result as a take."""
    original, original_file = _inspect(ctx, "source_file")
    restored, restored_file = _inspect(ctx, "video_file")
    if original.frames != restored.frames or original.fps != restored.fps:
        raise ComponentError(
            "UNSUPPORTED_COMBINATION",
            "The restored video must keep the original take's frame count and frame rate.",
            details={
                "source_frames": original.frames,
                "restored_frames": restored.frames,
            },
        )
    pair = _Pair(original, restored)
    ctx.work_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=ctx.work_dir) as tmp:
        folder = Path(tmp)
        with ctx.recorder.phase("measure"):
            report, stats = _measure(ctx, detector, pair, folder / "masks.npy")
        ctx.recorder.log("info", "face-keep suitability", report=report)
        assess(report)
        track = folder / "face-keep.mp4"
        with ctx.recorder.phase("composite"):
            _composite(ctx, pair, folder / "masks.npy", stats, track)
        video = track
        if restored.audio is not None:
            video = folder / "with-audio.mp4"
            attach_audio(
                track,
                restored,
                video,
                frames=restored.frames,
                cancel=ctx.cancel_token,
                limits=LIMITS,
            )
        ctx.check_cancelled()
        result = _publish(ctx, video)
    fps = {"num": restored.fps.numerator, "den": restored.fps.denominator}
    asset = {
        "asset_id": new_id(),
        "kind": "final",
        "file": ctx.file_ref(result),
        "source_latent": None,
        "complete": True,
        "frame_count": restored.frames,
        "fps": fps,
        "width": restored.width,
        "height": restored.height,
        "actual_settings": {
            "face_keep": {
                "source": original_file,
                "restored": restored_file,
                "model_sha256": WEIGHTS["head"][2],
                "inference_engine": detector.library,
                "suitability": report,
                "frames_with_face_colour": sum(item is not None for item in stats),
                "mask": {
                    "confidence": CONFIDENCE,
                    "skin_delta_e": SKIN_DELTA_E,
                    "head_keep": HEAD_KEEP,
                    "dilate_px": DILATE_PX,
                    "feather_sigma": FEATHER_SIGMA,
                    "mask_window": MASK_WINDOW,
                    "colour_window": COLOR_WINDOW,
                },
                "crf": ENCODE_CRF,
                "audio": "restored" if restored.audio is not None else None,
            }
        },
    }
    contracts.validate("Asset", asset, code="RUNTIME_ERROR", what="Face-keep asset")
    ctx.set_output("asset", asset)
    ctx.set_file_output("video_file", result)
