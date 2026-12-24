import { describe, expect, it } from "vitest";
import type { Asset, StudioPrevis, StudioProject } from "@/api/generated/contracts";
import type { WireRun } from "@/api/types";
import { catalog, descriptor, fileRef, pipeline, run, studioProject, studioShot } from "@/test/fixtures";
import { NODE_A_ID } from "@/test/ids";
import { drawingAt } from "../model/drawings";
import { DEFAULT_SCENE } from "./composition";
import { drawingDraft, replaceMiddle } from "./drawingTake";
import {
  collectDrawings, drawingRequest, frameReader, readDrawings, sampleEvery, savedDrawings, trialClip, type TrialClip,
} from "./trialDrawings";

const source = fileRef("clip", { media_type: "video/mp4" });
const asset: Asset = {
  asset_id: "final", kind: "final", file: source, complete: true, width: 1280, height: 736,
  source_latent: null, frame_count: 39, fps: { num: 24, den: 1 }, actual_settings: {},
};
const incoming = (start = 5): WireRun => {
  const result = run(pipeline("sound", []), {
    inputs: { prompt: { type_id: "text.prompt.v1", value: "stop" } },
    outputs: { final: { type_id: "media.asset.v1", value: asset } },
  });
  const work = { project_id: "p", shot_id: "s", operation_kind: "animatic" as const };
  result.request.origin = { studio_work: work, note: JSON.stringify({ ...work, seed: 74, start, end: start + 39, output: "final" }) };
  return result;
};

function sourceClip() {
  const clip = trialClip(incoming(), "final", "p", "s");
  if (!clip) throw new Error("no trial");
  return clip;
}

function extraction(clip: TrialClip, frames: number[]) {
  const request = drawingRequest(clip, { node: NODE_A_ID, component: "frame", batch: 8 }, frames);
  const result = run(request.pipeline, { inputs: request.inputs });
  frames.forEach(frame => {
    result.outputs[`pose_${String(frame)}`] = { type_id: "media.image.v1", file: fileRef(String(frame), {
      media_type: "image/png",
      metadata: { source_sha256: source.sha256, frame_index: frame, source_frame_count: 39, width: 1280, height: 736 },
    }) };
  });
  return result;
}

const track = [0, 5, 12, 38].map(frame => ({ frame, item_id: String(frame) }));
const base: StudioPrevis = {
  ...DEFAULT_SCENE, layers: [{
    id: "fore", kind: "image", item_id: "first", keys: DEFAULT_SCENE.camera, name: "test", color: "#ffffff",
    drawings: [{ frame: 13, item_id: "late" }, { frame: 46, item_id: "after" }],
  }],
};
const shot = studioShot({ shot_id: "s", frames: 56, previs: base });
const project = studioProject({ project_id: "p", format: { width: 1280, height: 736, fps: { num: 24, den: 1 } }, shots: [shot] });

describe("editing a sound trial as drawings", () => {
  it("uses a finished trial from this exact shot and its saved half-open range", () => {
    expect(sourceClip()).toMatchObject({ seed: 74, start: 5, prompt: "stop" });
    expect(trialClip(incoming(), "final", "p", "elsewhere")).toBeNull();
    expect(trialClip(incoming(-1), "final", "p", "s")).toBeNull();
    const partial = incoming();
    partial.outputs["final"] = { type_id: "media.asset.v1", value: { ...asset, frame_count: 22 } };
    expect(trialClip(partial, "final", "p", "s")).toBeNull();
  });
  it("publishes each chosen index in a single run and still supports older extractors", () => {
    const single = descriptor(NODE_A_ID, "frame", "media.frame", { outputs: [
      { name: "image", type_id: "media.image.v1", transport: "file", required: true, description: "" },
    ] });
    const reader = frameReader(catalog([single]), source);
    if (!reader) throw new Error("missing reader");
    expect(reader.batch).toBe(1);
    const clip = sourceClip();
    const indices = sampleEvery(39, 2);
    expect(indices).toHaveLength(20);
    expect(sampleEvery(22, 4).at(-1)).toBe(21);
    const old = drawingRequest(clip, reader, indices);
    expect(old.pipeline.steps).toHaveLength(20);
    expect(old.pipeline.steps[1]?.parameters).toEqual({ position: "index", frame_index: 2 });
    const batch = drawingRequest(clip, { ...reader, batch: 8 }, indices);
    expect(batch.pipeline.steps).toHaveLength(3);
    expect(batch.pipeline.steps[0]?.parameters).toEqual({ position: "index", frame_index: 0, extra_indices: [2,4,6,8,10,12,14] });
    expect(batch.pipeline.outputs["pose_38"]).toEqual({ from_step: "extract_16", output: "image_4" });
    expect(Object.keys(batch.inputs)).toEqual(["clip"]);
    expect(() => drawingRequest(clip, reader, [0, 8, 8, 38])).toThrow();
  });
  it("requires the full set of exact PNGs and confirms library provenance before placing", () => {
    const clip = sourceClip();
    const indices = track.map(p => p.frame);
    const result = extraction(clip, indices);
    const set = readDrawings(result, clip, indices);
    if (!set) throw new Error("no drawings");
    expect(collectDrawings(set)).toHaveLength(4);
    const saved: StudioProject = { ...project, library: set.poses.map(({ file, port, frame }) => ({
      item_id: String(frame), name: port, kind: "image", file, width: 1280, height: 736, created_at: result.created_at,
      duration_seconds: null, has_audio: false,
      source: { kind: "run_output", run_id: result.run_id, output_key: port },
    })) };
    expect(savedDrawings(saved, set)).toEqual(track);
    expect(savedDrawings(project, set)).toBeNull();
    expect(savedDrawings(saved, { ...set, run: "different" })).toBeNull();
    result.outputs["pose_5"] = result.outputs["pose_12"];
    expect(readDrawings(result, clip, indices)).toBeNull();
  });
  it("restores the original final drawing, including a hold across the end of the trial", () => {
    const next = replaceMiddle(shot, sourceClip(), track);
    const previous = base.layers[0], layer = next?.layers[0];
    if (!layer || !previous) throw new Error("no track");
    for (let i = 0; i < shot.frames; i++) {
      if (i <= 5 || i >= 43) expect(drawingAt(layer, i)).toBe(drawingAt(previous, i));
    }
    expect(drawingAt(layer, 10)).toBe("5");
    expect(drawingAt(layer, 42)).toBe("12");
    expect(drawingAt(previous, 42)).toBe("late");
    expect(replaceMiddle(shot, sourceClip(), [track[0], track[3]].filter(p => p !== undefined))).toBeNull();
  });
  it("keeps source frame numbers and edit pins while shortening only an independent draft", () => {
    const clip = sourceClip();
    const poses = [0, 4, 8, 12, 16, 20, 24, 28, 32, 36, 38].map(frame => ({ frame, item_id: String(frame) }));
    const draft = drawingDraft(project, shot, clip, poses, [{ source: 12, target: 3 }]);
    expect(draft.enabled).toBe(false);
    expect(draft.frames).toBe(11);
    expect(draft.previs?.layers[0]?.drawings?.map(key => key.frame)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
    expect(draft.note).toContain("5 9 13 ★17 21 25 29 33 37 41 43");
    expect(poses[3]?.frame).toBe(12);
    expect(clip.asset.frame_count).toBe(39);
    expect(() => drawingDraft(project, shot, clip, poses, [{ source: 9, target: 2 }])).toThrow();
    expect(() => drawingDraft(project, shot, clip, poses, [{ source: 12, target: 3 }, { source: 8, target: 2 }])).toThrow();
    expect(() => drawingDraft(project, shot, clip, track, [])).toThrow();
    const gap = poses.filter(p => p.frame !== 8);
    expect(() => drawingDraft(project, shot, clip, gap, [])).toThrow();
  });
  it("does not bake a camera twice and leaves the draft outside the film", () => {
    const clip = sourceClip();
    const moving = { ...shot, previs: { ...base, camera: [{ frame: 0, x: 50, y: 50, scale: 108 }] } };
    expect(replaceMiddle(moving, clip, track)).toBeNull();
    const draft = drawingDraft(project, moving, clip, track);
    expect(draft.enabled).toBe(false);
    expect(draft.frames).toBe(39);
    expect(draft.prompt).toBe("stop");
    expect(draft.previs?.layers[0]?.drawings).toEqual(track.slice(1));
    expect(draft.previs?.camera).toEqual(DEFAULT_SCENE.camera);
    expect(project.shots).toHaveLength(1);
  });
});
