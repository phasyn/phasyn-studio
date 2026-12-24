"""``media.frame`` 從影片取出實際解碼的影格存成 PNG（Studio 鏡頭連續性與分鏡）.

- ``position``：first=第 0 幀；last=最後一個「可解碼」的影格；index=``frame_index``（0 起，呈現順序）。
- 先以 ffprobe ``-count_frames`` 實際解碼計數（不採用容器標頭的 nb_frames，也不用時長×fps 估算），再以
  select filter（``n`` 同為解碼器輸出的呈現順序）取出該序號；取不到影格直接失敗，不以相鄰影格代替。
- 輸出原始解析度的 PNG（無損壓縮、RGB 8-bit）。YUV→RGB 依來源標記的 color matrix／range（FFmpeg 預設），
  不縮放、不裁切、不改 fps；旋轉標記依 FFmpeg 預設自動套用（與播放器看到的方向一致）並記錄在 metadata。
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from phasyn_components.errors import ComponentError
from phasyn_components.provider import (
    BaseProvider,
    Description,
    Port,
    RunContext,
    settings_schema,
)
from phasyn_components.settings import normalize_recording

from ..errors import MediaError
from ..limits import DEFAULT_LIMITS
from ..probe import probe, run_ffprobe_json
from ..tools import (
    ToolResult,
    find_ffmpeg,
    input_url,
    redact,
    run_tool,
    summarize_stderr,
)
from ._analysis_video import read_clock
from ._failure import media_failure


POSITIONS = ("first", "last", "index", "time_us")
FRAME_BATCH = 8
PARAMS: dict[str, dict[str, Any]] = {
    "position": {
        "enum": list(POSITIONS),
        "default": "last",
        "description": "first\uff1d第 0 幀；last\uff1d最後一個可解碼的影格；index\uff1dframe_index",
    },
    "frame_index": {
        "type": ["integer", "null"],
        "minimum": 0,
        "maximum": 100000,
        "default": None,
        "description": "position=index 時要取的影格序號（0 起，呈現順序）；其他 position 必須留空",
    },
    "extra_indices": {
        "type": "array",
        "items": {"type": "integer", "minimum": 0, "maximum": 100000},
        "maxItems": FRAME_BATCH - 1,
        "default": [],
        "description": "依序取出同片後續指定格，僅用於 index 模式，從 image_2 開始輸出",
    },
    "time_us": {
        "type": ["integer", "null"],
        "minimum": 0,
        "default": None,
        "description": "position=time_us 的來源時間；採用與遮罩標記相同的實測影格時鐘",
    },
    "frame_clock": {
        "type": "boolean",
        "default": False,
        "description": "量測影格時鐘並回報該幀對應的標記微秒範圍",
    },
}
OUTPUT_PIX_FMT = "rgb24"


def resolve_index(position: Any, frame_index: Any, decoded_frames: int) -> int:
    """依 position 與實際可解碼的影格數決定要取的序號（純函式）；不合法的組合回 INVALID_ARGUMENT."""
    if position not in ("first", "last", "index"):
        raise ComponentError(
            "INVALID_ARGUMENT",
            f"需要序號或端點以定位影格；position 支援 {'、'.join(POSITIONS)}",
        )
    if decoded_frames <= 0:
        raise ComponentError("MEDIA_INCOMPLETE", "影片沒有任何可解碼的影格")
    if position != "index":
        if frame_index is not None:
            raise ComponentError(
                "INVALID_ARGUMENT",
                "frame_index 只在 position=index 時使用（不默默忽略）",
            )
        return 0 if position == "first" else decoded_frames - 1
    if isinstance(frame_index, bool) or not isinstance(frame_index, int):
        raise ComponentError(
            "INVALID_ARGUMENT", "position=index 需要 frame_index（整數，0 起）"
        )
    if not 0 <= frame_index < decoded_frames:
        raise ComponentError(
            "INVALID_ARGUMENT",
            f"frame_index {frame_index} 超出範圍：影片共有 {decoded_frames} 個可解碼影格（0\u2013{decoded_frames - 1}）",
            details={"frame_index": frame_index, "decoded_frames": decoded_frames},
        )
    return frame_index


def _source(ctx: RunContext) -> tuple[dict[str, Any], Path, str | None]:
    """恰好一個來源：``video``（media.asset.v1）或 ``video_file``（media.video.v1）。回傳 (FileRef, 本機路徑, asset_id)."""
    asset_item = ctx.optional_input("video")
    file_item = ctx.optional_input("video_file")
    if (asset_item is None) == (file_item is None):
        raise ComponentError(
            "INVALID_ARGUMENT",
            "video（media.asset.v1）與 video_file（media.video.v1）需要恰好接一個",
        )
    if asset_item is not None:
        asset = asset_item.value
        if not isinstance(asset, Mapping) or not isinstance(asset.get("file"), Mapping):
            raise ComponentError(
                "INVALID_ARGUMENT", "video 需要 media.asset.v1（含 file）"
            )
        if not asset.get("complete"):
            raise ComponentError(
                "MEDIA_INCOMPLETE",
                "影片 Asset 尚未完整（complete=false），不從半成品取影格",
            )
        ref = dict(asset["file"])
        asset_id = asset.get("asset_id")
        return ref, ctx.resolve_file(ref), str(asset_id) if asset_id else None
    if file_item is None:
        raise RuntimeError("file_item is unavailable in this media operation")
    if file_item.file is None:
        raise ComponentError("INVALID_ARGUMENT", "video_file 需要 FileRef")
    return dict(file_item.file), file_item.require_path("video_file"), None


def _selection(
    ctx: RunContext, path: Path, params: Mapping[str, Any]
) -> tuple[int, int, dict[str, int]]:
    position, timestamp = params["position"], params.get("time_us")
    if position == "time_us":
        if (
            type(timestamp) is not int
            or timestamp < 0
            or params.get("frame_index") is not None
        ):
            raise ComponentError(
                "INVALID_ARGUMENT", "指定時間時需要非負整數 time_us 並留空 frame_index"
            )
    elif timestamp is not None:
        raise ComponentError("INVALID_ARGUMENT", "time_us 只在 position=time_us 時使用")

    if position == "time_us" or params.get("frame_clock") is True:
        clock = read_clock(path, ctx)
        if timestamp is not None:
            try:
                index = clock.frame_at_us(timestamp)
            except ValueError as error:
                raise ComponentError("INVALID_ARGUMENT", str(error)) from error
        else:
            index = resolve_index(position, params.get("frame_index"), clock.count)
        metadata = {
            "mark_start_us": clock.mark_boundary_us(index),
            "mark_end_us": clock.mark_boundary_us(index + 1),
        }
        if timestamp is not None:
            metadata["requested_time_us"] = timestamp
        return index, clock.count, metadata

    limits = DEFAULT_LIMITS
    doc = run_ffprobe_json(
        path,
        [
            "-count_frames",
            "-select_streams",
            "V:0",
            "-show_entries",
            "stream=nb_read_frames",
        ],
        limits=limits,
        cancel=ctx.cancel_token,
        timeout=max(1.0, min(ctx.remaining_seconds(), limits.process_timeout_seconds)),
    )
    streams = doc.get("streams") or []
    raw = (
        streams[0].get("nb_read_frames")
        if streams and isinstance(streams[0], Mapping)
        else None
    )
    decoded = int(raw) if isinstance(raw, str | int) and str(raw).isdigit() else 0
    return resolve_index(position, params.get("frame_index"), decoded), decoded, {}


def _selected_indices(params: Mapping[str, Any], first: int, decoded: int) -> list[int]:
    extra = params.get("extra_indices", [])
    if not isinstance(extra, list) or len(extra) >= FRAME_BATCH:
        raise ComponentError("INVALID_ARGUMENT", "一次最多取 8 格")
    if extra and (params.get("position") != "index" or params.get("frame_clock")):
        raise ComponentError("INVALID_ARGUMENT", "多格取樣需指定影格序號並關閉影格時鐘")
    indices = [first]
    for value in extra:
        index = resolve_index("index", value, decoded)
        if index <= indices[-1]:
            raise ComponentError("INVALID_ARGUMENT", "取樣格需依序排列且不得重複")
        indices.append(index)
    return indices


def _port(slot: int) -> str:
    return "image" if slot == 0 else f"image_{slot + 1}"


class FrameProvider(BaseProvider):
    """Extract a timestamped frame from a published media input."""

    provider_id = "media.frame"

    @classmethod
    def describe(cls, settings: Mapping[str, Any] | None) -> Description:
        """Return the input, output, and settings contract for this provider."""
        del settings  # The static port contract is independent of settings.
        return Description(
            provider_id=cls.provider_id,
            kind="media.frame",
            label="取出影格（first／last／index／time_us；原解析度 PNG）",
            inputs=[
                Port(
                    "video",
                    "media.asset.v1",
                    required=False,
                    transport="inline",
                    description="完整影片 Asset（例如上一個鏡頭的 take）；與 video_file 二擇一",
                ),
                Port(
                    "video_file",
                    "media.video.v1",
                    required=False,
                    transport="file",
                    description="影片檔；與 video 二擇一",
                ),
            ],
            outputs=[
                Port(
                    _port(slot),
                    "media.image.v1",
                    required=slot == 0,
                    transport="file",
                    description="PNG（RGB 8-bit、原解析度）；metadata 記錄來源檔、frame_index 與尺寸",
                )
                for slot in range(FRAME_BATCH)
            ],
            settings_schema=settings_schema(
                invoke_properties=PARAMS, device_kinds=("cpu",)
            ),
            parameters_schema={
                "type": "object",
                "properties": PARAMS,
                "additionalProperties": False,
            },
            default_settings={
                "load": {
                    "device": {
                        "kind": "cpu",
                        "id": "cpu",
                        "resource_group": "cpu-frame",
                    }
                },
                "invoke": {},
                "recording": normalize_recording({"mode": "detailed"}),
            },
        )

    def invoke(self, ctx: RunContext) -> None:
        """Process the submitted inputs and publish the resulting media."""
        params: dict[str, Any] = {
            k: v.get("default") for k, v in PARAMS.items()
        } | dict(ctx.parameters)
        position = params.get("position")
        if position not in POSITIONS:
            raise ComponentError(
                "INVALID_ARGUMENT", f"position 必須是 {'、'.join(POSITIONS)}"
            )
        rec = ctx.recorder
        with rec.phase("input"):
            ref, path, asset_id = _source(ctx)
            try:
                info = probe(path, count_frames=False, cancel=ctx.cancel_token)
            except MediaError as exc:
                raise media_failure(ctx, exc, what="影片探測失敗") from exc
            if info.kind != "video":
                raise ComponentError("INVALID_ARGUMENT", f"來源不是影片（{info.kind}）")
        with rec.phase("count"):
            try:
                index, decoded, mark_clock = _selection(ctx, path, params)
                indices = _selected_indices(params, index, decoded)
            except MediaError as exc:
                raise media_failure(ctx, exc, what="解碼計數失敗") from exc
        rec.set_metric(
            "input_frame_count",
            decoded,
            unit="count",
            scope="component_call",
            method="ffprobe_show_frames" if mark_clock else "ffprobe_count_frames",
        )
        Path(ctx.work_dir).mkdir(parents=True, exist_ok=True)
        source_pix_fmt = info.pixel_format
        _note_bit_depth(ctx, source_pix_fmt)
        with tempfile.TemporaryDirectory(dir=ctx.work_dir) as tmp:
            try:
                checked = _extract_selected(ctx, path, Path(tmp), indices, decoded)
            except MediaError as exc:
                raise media_failure(ctx, exc, what="取影格失敗") from exc
            for slot, (number, image) in enumerate(zip(indices, checked, strict=True)):
                file, image_width, image_height = image
                port = _port(slot)
                out = ctx.new_file(port, "image/png", {"role": "extracted_frame"})
                shutil.move(file, out.path)
                out.adopt_written()
                out.metadata.update(
                    {
                        **mark_clock,
                        "source_node_id": ref.get("node_id"),
                        "source_file_id": ref.get("file_id"),
                        "source_sha256": ref.get("sha256"),
                        "source_asset_id": asset_id,
                        "position": position,
                        "frame_index": number,
                        "source_frame_count": decoded,
                        "width": image_width,
                        "height": image_height,
                        "pixel_format": OUTPUT_PIX_FMT,
                        "source_pixel_format": source_pix_fmt,
                        "source_color": {
                            "primaries": info.color_primaries,
                            "transfer": info.color_transfer,
                            "space": info.color_space,
                            "range": info.color_range,
                        },
                        "source_rotation_degrees": info.rotation_degrees,
                    }
                )
                ctx.set_file_output(port, out)
        rec.set_metric(
            "output_frame_count",
            len(indices),
            unit="count",
            scope="component_call",
            method="ffprobe_image",
        )
        rec.log(
            "info",
            "已取出影格",
            position=position,
            frame_index=index,
            decoded_frames=decoded,
            width=checked[0][1],
            height=checked[0][2],
        )


def _extract_selected(
    ctx: RunContext, path: Path, folder: Path, indices: list[int], decoded: int
) -> list[tuple[Path, int, int]]:
    """Decode in presentation order. Verify the entire set before exposing any PNG."""
    limits = DEFAULT_LIMITS
    pattern = input_url(folder).replace("%", "%%") + "/%d.png"
    selection = "+".join(f"eq(n\\,{i})" for i in indices)
    argv = [
        find_ffmpeg(), "-hide_banner", "-nostdin", "-nostats", "-loglevel", "error",
        "-protocol_whitelist", "file", "-format_whitelist", limits.format_whitelist, *limits.decoder_flags,
        "-i", input_url(path),
        "-map", "0:V:0", "-vf", f"select={selection}", "-fps_mode", "passthrough",
        "-frames:v", str(len(indices)), "-start_number", "1", "-c:v", "png", "-pix_fmt", OUTPUT_PIX_FMT,
        "-f", "image2", "-n", pattern,
    ]  # fmt: skip
    marks = {
        str(path): "<video>",
        input_url(path): "<video>",
        str(folder): "<output>",
        pattern: "<output>",
    }
    with ctx.recorder.phase("extract"):
        result = run_tool(
            argv,
            timeout=max(
                1.0, min(ctx.remaining_seconds(), limits.process_timeout_seconds)
            ),
            cancel=ctx.cancel_token,
            max_stdout_bytes=1 << 20,
            max_stderr_bytes=limits.max_stderr_bytes,
            what="FFmpeg 取影格",
        )
    checked = []
    for slot, index in enumerate(indices, start=1):
        png = folder / f"{slot}.png"
        _check_extraction(result, marks, png, index, decoded)
        width, height = _check_extracted_image(ctx, png)
        checked.append((png, width, height))
    return checked


def _check_extraction(
    result: ToolResult, marks: dict[str, str], tmp: Path, index: int, decoded: int
) -> None:
    if result.returncode != 0:
        detail = summarize_stderr(redact(result.stderr, marks), 800)
        raise ComponentError(
            "MEDIA_TOOL_FAILED",
            "FFmpeg 取影格失敗" + (f"：{detail}" if detail else ""),
        )
    if not tmp.is_file() or tmp.stat().st_size == 0:
        raise ComponentError(
            "MEDIA_INCOMPLETE",
            f"解碼時沒有取到第 {index} 幀（計數 {decoded} 幀）；不以相鄰影格代替",
            details={"frame_index": index, "decoded_frames": decoded},
        )


def _check_extracted_image(ctx: RunContext, tmp: Path) -> tuple[int, int]:
    rec = ctx.recorder
    with rec.phase("verify"):
        image = probe(tmp, cancel=ctx.cancel_token)
    if image.kind != "image" or not image.width or not image.height:
        raise ComponentError(
            "MEDIA_TOOL_FAILED", f"輸出不是可辨識的影像（{image.kind}）"
        )
    return image.width, image.height


def _note_bit_depth(ctx: RunContext, source_pix_fmt: str | None) -> None:
    if source_pix_fmt and any(
        depth in source_pix_fmt for depth in ("10", "12", "14", "16")
    ):
        ctx.recorder.note(
            f"來源像素格式 {source_pix_fmt} 超過 8-bit；PNG 以 {OUTPUT_PIX_FMT}（8-bit）輸出"
        )
