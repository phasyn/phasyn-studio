import type { Asset } from "@/api/generated/contracts";
import { asAsset, asTypedValue, type WireRun, type WireStep } from "@/api/types";
import { isRecord } from "@/lib/json";
import { H3_FPS } from "../model/frames";
import { readDrawings, sampleEvery, type TrialClip } from "./trialDrawings";

// Follow the frozen request backwards. A renamed output or an edited project must not
// silently swap in a different drawing. Endpoint-only trials still have this path.
export function boardForTrial(run: WireRun, clip: TrialClip): Asset | null {
  if (run.state !== "succeeded" || run.run_id !== clip.id) return null;
  const { steps, outputs } = run.request.pipeline;
  const byId = new Map(steps.map(step => [step.step_id, step]));
  if (byId.size !== steps.length) return null;
  const upstream = (step: WireStep | undefined, port: string, name: string) => {
    const link = step?.inputs[port];
    return link && "from_step" in link && link.output === name ? byId.get(link.from_step) : undefined;
  };
  let info: unknown;
  try { info = JSON.parse(run.request.origin?.note ?? ""); } catch { return null; }
  if (!isRecord(info) || typeof info["output"] !== "string" || !Number.isSafeInteger(info["revision"])) return null;
  const final = outputs[info["output"]];
  const published = asTypedValue(run.outputs[info["output"]]);
  if (final?.output !== "asset" || published?.type_id !== "media.asset.v1" || !("value" in published) ||
    asAsset(published.value)?.file.sha256 !== clip.asset.file.sha256) return null;
  const decoder = upstream(byId.get(final.from_step), "video", "asset");
  const denoiser = upstream(decoder, "latent", "video_latent");
  const prepare = upstream(denoiser, "prepared", "prepared");
  const encoder = upstream(prepare, "first_frame", "first_frame");
  const input = encoder?.inputs["frames"];
  const frozen = input && "from_input" in input ? run.request.inputs[input.from_input] : undefined;
  if (!encoder || upstream(prepare, "last_frame", "last_frame") !== encoder ||
    encoder.parameters["export_endpoints"] !== true || frozen?.type_id !== "media.previs-frames.v1" || !("file" in frozen)) return null;
  if (denoiser?.inputs["motion_guide"]) {
    const guide = upstream(denoiser, "motion_guide", "motion_guide");
    if (upstream(guide, "storyboard", "video") !== encoder ||
      upstream(denoiser, "video_references", "video_references") !== guide || upstream(guide, "prepared", "prepared") !== prepare) return null;
  }
  const sources = Object.entries(outputs).filter(([, link]) => link.from_step === encoder.step_id && link.output === "asset");
  if (sources.length !== 1 || !sources[0]) return null;
  const ref = asTypedValue(run.outputs[sources[0][0]]);
  const board = ref && "value" in ref && ref.type_id === "media.asset.v1" ? asAsset(ref.value) : null;
  const meta = board?.actual_settings["animatic"];
  if (board?.complete !== true || !board.file.media_type.startsWith("video/") || !board.fps ||
    board.fps.den <= 0 || board.fps.num !== H3_FPS * board.fps.den ||
    board.frame_count !== clip.asset.frame_count || board.width !== clip.asset.width || board.height !== clip.asset.height ||
    [board.width, board.height].some(n => !Number.isInteger(n) || n < 32 || n > 4096) ||
    !isRecord(meta) || meta["project_id"] !== clip.project || meta["shot_id"] !== clip.shot || meta["revision"] !== info["revision"] ||
    meta["start"] !== clip.start || meta["end"] !== clip.start + board.frame_count) return null;
  return board;
}

export function comparisonFrames(run: WireRun, clip: TrialClip, source: Asset) {
  const indices = sampleEvery(clip.asset.frame_count, 1);
  if (!indices.length || source.frame_count !== indices.length) return null;
  const board = readDrawings(run, { ...clip, asset: source }, indices, "board");
  const trial = readDrawings(run, clip, indices);
  return board && trial ? { board, trial } : null;
}
