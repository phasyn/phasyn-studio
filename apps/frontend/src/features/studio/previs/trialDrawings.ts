import { indexCatalog } from "@/api/catalog";
import type { Asset, Catalog, FileRef, StudioProject, StudioTimelineCommand } from "@/api/generated/contracts";
import { asAsset, asTypedValue, type RunRequestBody, type WirePipeline, type WireRun } from "@/api/types";
import { t } from "@/i18n";
import { isRecord } from "@/lib/json";
import { H3_FPS } from "../model/frames";
import type { Beat } from "./cadence";
import { TRIAL_LENGTHS } from "./soundTrial";

export interface TrialClip {
  asset: Asset;
  project: string;
  shot: string;
  id: string;
  start: number;
  prompt: string;
  seed: number;
}

export function trialClip(run: WireRun, port: string, project: string, shot: string): TrialClip | null {
  const origin = run.request.origin;
  if (run.state !== "succeeded" || origin?.studio_work?.operation_kind !== "animatic" ||
    origin.studio_work.shot_id !== shot || origin.studio_work.project_id !== project) return null;
  let info: unknown;
  try { info = JSON.parse(origin.note ?? ""); } catch { return null; }
  if (!isRecord(info) || info["project_id"] !== project || info["shot_id"] !== shot || info["output"] !== port) return null;
  const start = info["start"], seed = info["seed"];
  const output = asTypedValue(run.outputs[port]);
  const asset = output && "value" in output && output.type_id === "media.asset.v1" ? asAsset(output.value) : null;
  const prompt = Object.values(run.request.inputs).find(value => value.type_id === "text.prompt.v1");
  if (asset?.complete !== true || !asset.fps || asset.fps.den <= 0 || asset.fps.num !== H3_FPS * asset.fps.den ||
    !TRIAL_LENGTHS.includes(asset.frame_count) || !asset.file.media_type.startsWith("video/") ||
    !prompt || !("value" in prompt) || typeof prompt.value !== "string" ||
    typeof seed !== "number" || !Number.isSafeInteger(seed) || seed < 0 ||
    typeof start !== "number" || !Number.isInteger(start) || start < 0 || info["end"] !== start + asset.frame_count) return null;
  return { project, shot, id: run.run_id, start, asset, seed, prompt: prompt.value };
}

export function sampleEvery(count: number, stride: number): number[] {
  if (!TRIAL_LENGTHS.includes(count) || !Number.isInteger(stride) || stride < 1) return [];
  return Array.from({ length: count }, (_, i) => i).filter(i => i % stride === 0 || i === count - 1);
}

interface Reader { node: string; component: string; batch: number }

export function frameReader(catalog: Catalog | undefined, source: FileRef): Reader | undefined {
  const options: Reader[] = [];
  for (const { node, descriptor } of indexCatalog(catalog).entries) {
    if (descriptor.provider_id !== "media.frame" || node.stale || !["ready", "busy"].includes(descriptor.state)) continue;
    const props = descriptor.settings.parameters_schema["properties"];
    const extra = isRecord(props) ? props["extra_indices"] : undefined;
    const images = descriptor.outputs.filter(p => p.type_id === "media.image.v1" && p.transport === "file").map(p => p.name);
    if (!images.includes("image")) continue;
    let batch = 1;
    if (isRecord(extra) && extra["type"] === "array" && typeof extra["maxItems"] === "number") {
      while (batch <= extra["maxItems"] && batch < 8 && images.includes(`image_${String(batch + 1)}`)) batch++;
    }
    options.push({ node: node.node_id, component: descriptor.component_id, batch });
  }
  return options.sort((a, b) => Number(b.node === source.node_id) - Number(a.node === source.node_id) || b.batch - a.batch)[0];
}

type Source = "clip" | "board";
function key(frame: number, source: Source) {
  return `${source === "clip" ? "pose" : "board"}_${String(frame)}`;
}

function addFrames(pipeline: WirePipeline, source: Source, reader: Reader, indices: number[], count: number) {
  if (!Number.isInteger(reader.batch) || reader.batch < 1 || reader.batch > 8 ||
    indices[0] !== 0 || indices.at(-1) !== count - 1 ||
    !indices.every((v, i) => Number.isInteger(v) && v > (indices[i - 1] ?? -1))) throw new Error(t("請重新選取原畫。"));
  pipeline.inputs.push({ name: source, transport: "file", type_id: "media.video.v1", required: true, description: pipeline.label });
  for (let i = 0; i < indices.length; i += reader.batch) {
    const group = indices.slice(i, i + reader.batch);
    const id = `${source === "clip" ? "extract" : "board"}_${String(i)}`;
    pipeline.steps.push({
      step_id: id, node_id: reader.node, component_id: reader.component, inputs: { video_file: { from_input: source } },
      parameters: { position: "index", frame_index: group[0], ...(group.length > 1 ? { extra_indices: group.slice(1) } : {}) },
    });
    group.forEach((n, j) => {
      pipeline.outputs[key(n, source)] = { from_step: id, output: j === 0 ? "image" : `image_${String(j + 1)}` };
    });
  }
}

export function drawingRequest(clip: TrialClip, reader: Reader, indices: number[], board?: { asset: Asset; reader: Reader }): RunRequestBody {
  const label = board ? t("逐格對照分鏡與試拍") : t("從試拍取回 {count} 張原畫", { count: indices.length });
  const pipeline: WirePipeline = {
    pipeline_id: board ? "studio-trial-compare" : "studio-trial-drawings", label, inputs: [], steps: [], outputs: {},
  };
  const inputs: RunRequestBody["inputs"] = { clip: { type_id: "media.video.v1", file: clip.asset.file } };
  addFrames(pipeline, "clip", reader, indices, clip.asset.frame_count);
  if (board) {
    addFrames(pipeline, "board", board.reader, indices, board.asset.frame_count);
    inputs["board"] = { type_id: "media.video.v1", file: board.asset.file };
  }
  return {
    pipeline, inputs, label,
    origin: { studio_work: { project_id: clip.project, operation_kind: "reference", shot_id: clip.shot, source_digest: clip.asset.file.sha256 },
      note: JSON.stringify({ trial: clip.id, start: clip.start, indices, board: board?.asset.file.sha256 }) },
  };
}

interface Drawing { frame: number; port: string; file: FileRef }
export interface DrawingSet { run: string; clip: TrialClip; poses: Drawing[]; beats?: Beat[] }

/** A missing, rescaled or foreign picture invalidates the selection as a whole. */
export function readDrawings(run: WireRun, clip: TrialClip, indices: number[], source: Source = "clip"): DrawingSet | null {
  const input = run.request.inputs[source];
  if (run.state !== "succeeded" || !input || !("file" in input) || input.file.sha256 !== clip.asset.file.sha256) return null;
  const poses: Drawing[] = [];
  for (const frame of indices) {
    const port = key(frame, source);
    const output = asTypedValue(run.outputs[port]);
    if (output?.type_id !== "media.image.v1" || !("file" in output) || output.file.media_type !== "image/png") return null;
    const meta = output.file.metadata;
    if (meta["frame_index"] !== frame || meta["source_frame_count"] !== clip.asset.frame_count ||
      meta["width"] !== clip.asset.width || meta["height"] !== clip.asset.height || meta["source_sha256"] !== clip.asset.file.sha256) return null;
    poses.push({ frame, port, file: output.file });
  }
  return { run: run.run_id, clip, poses };
}

export function collectDrawings(set: DrawingSet): StudioTimelineCommand[] {
  return set.poses.map(({ file, frame, port }) => ({
    op: "collect_output", output_key: port, run_id: set.run, expected_source_sha256: file.sha256,
    name: t("試拍 {take} · 第 {frame} 格", { take: set.run.slice(0, 12), frame: frame + set.clip.start }),
  }));
}

export function savedDrawings(project: StudioProject, set: DrawingSet) {
  if (project.project_id !== set.clip.project) return null;
  const track = [];
  for (const { file, frame, port } of set.poses) {
    const item = project.library?.find(entry => entry.kind === "image" && entry.source?.kind === "run_output" &&
      entry.source.run_id === set.run && entry.source.output_key === port && entry.file.sha256 === file.sha256);
    if (!item) return null;
    track.push({ frame, item_id: item.item_id });
  }
  return track;
}
