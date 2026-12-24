import { describe, expect, it } from "vitest";
import type { Asset } from "@/api/generated/contracts";
import { fileRef, fromInput, fromStep, pipeline, run, step } from "@/test/fixtures";
import { NODE_A_ID } from "@/test/ids";
import { boardForTrial, comparisonFrames } from "./trialSources";
import { drawingRequest, sampleEvery, trialClip } from "./trialDrawings";

function fixture() {
  const take = { project_id: "p", shot_id: "s", revision: 5, start: 2, end: 41 };
  const asset: Asset = {
    asset_id: "render", complete: true, kind: "final", actual_settings: {}, source_latent: null,
    file: fileRef("final", { media_type: "video/mp4" }), width: 1280, height: 736, fps: { num: 24, den: 1 }, frame_count: 39,
  };
  const board: Asset = { ...asset, asset_id: "board", actual_settings: { animatic: take },
    file: fileRef("movie", { media_type: "video/mp4", sha256: "1".repeat(64) }) };
  const prepare = step("prepare", NODE_A_ID, "prepare", {
    first_frame: fromStep("sketch", "first_frame"), last_frame: fromStep("sketch", "last_frame"),
  });
  const graph = pipeline("example", [
    step("sketch", NODE_A_ID, "paint", { frames: fromInput("layers") }, { export_endpoints: true }),
    prepare, step("model", NODE_A_ID, "gen", { prepared: fromStep("prepare", "prepared") }),
    step("decode", NODE_A_ID, "decode", { latent: fromStep("model", "video_latent") }),
    step("output", NODE_A_ID, "mix", { video: fromStep("decode", "asset") }),
  ], { outputs: { first: { from_step: "sketch", output: "asset" }, sound: { from_step: "output", output: "asset" } } });
  const parent = run(graph, {
    inputs: { layers: { type_id: "media.previs-frames.v1", file: fileRef("shot") }, prompt: { type_id: "text.prompt.v1", value: "stop" } },
    outputs: { first: { type_id: "media.asset.v1", value: board }, sound: { type_id: "media.asset.v1", value: asset } },
  });
  parent.request.origin = {
    studio_work: { project_id: "p", shot_id: "s", operation_kind: "animatic" },
    note: JSON.stringify({ ...take, output: "sound", seed: 3 }),
  };
  const clip = trialClip(parent, "sound", "p", "s");
  if (!clip) throw new Error("missing trial");
  return { parent, prepare, clip, board, graph, take };
}

describe("frozen storyboard", () => {
  it("follows a renamed publication connected to both endpoints of the trial", () => {
    const { parent, clip, board, prepare } = fixture();
    expect(boardForTrial(parent, clip)?.file).toEqual(board.file);
    expect(boardForTrial(parent, { ...clip, id: "other" })).toBeNull();
    prepare.inputs["last_frame"] = fromStep("second", "last_frame");
    expect(boardForTrial(parent, clip)).toBeNull();
  });

  it.each([
    { project_id: "x" }, { shot_id: "next" }, { revision: 6 }, { start: 1 }, { end: 40 },
  ])("rejects footage from another selection %j", change => {
    const { parent, clip, take } = fixture();
    Object.assign(take, change);
    expect(boardForTrial(parent, clip)).toBeNull();
  });

  it("refuses a second board used for motion between matching endpoints", () => {
    const { parent, clip, graph } = fixture();
    const model = graph.steps.find(s => s.step_id === "model");
    if (!model) throw new Error("missing denoiser");
    const guide = step("guide", NODE_A_ID, "encoder", {
      storyboard: fromStep("sketch", "video"), prepared: fromStep("prepare", "prepared"),
    });
    graph.steps.push(guide);
    model.inputs["motion_guide"] = fromStep("guide", "motion_guide");
    model.inputs["video_references"] = fromStep("guide", "video_references");
    expect(boardForTrial(parent, clip)?.asset_id).toBe("board");
    guide.inputs["storyboard"] = fromStep("different", "video");
    expect(boardForTrial(parent, clip)).toBeNull();
  });

  it("ignores ambiguous sources, a stale run and different canvas sizes", () => {
    const { parent, clip, board, graph } = fixture();
    graph.outputs["same"] = { from_step: "sketch", output: "asset" };
    expect(boardForTrial(parent, clip)).toBeNull();
    delete graph.outputs["same"];
    board.width--;
    expect(boardForTrial(parent, clip)).toBeNull();
    board.width++;
    parent.state = "failed";
    expect(boardForTrial(parent, clip)).toBeNull();
  });

  it("checks the source, index and dimensions of every pose in both batches", () => {
    const { clip, board } = fixture();
    const indices = sampleEvery(39, 1);
    const reader = { node: NODE_A_ID, component: "reader", batch: 8 };
    const request = drawingRequest(clip, reader, indices, { asset: board, reader });
    const extraction = run(request.pipeline, { inputs: request.inputs });
    expect(request.pipeline.steps).toHaveLength(10);
    expect(new Set(request.pipeline.steps.map(s => s.step_id)).size).toBe(10);
    expect(Object.keys(request.pipeline.outputs)).toHaveLength(78);
    for (const source of [board, clip.asset]) {
      for (const frame of indices) {
        const port = (source === board ? "board_" : "pose_") + String(frame);
        const metadata = { source_sha256: source.file.sha256, frame_index: frame, source_frame_count: 39, width: 1280, height: 736 };
        extraction.outputs[port] = { type_id: "media.image.v1", file: fileRef(port, { media_type: "image/png", metadata }) };
      }
    }
    const result = comparisonFrames(extraction, clip, board);
    expect(result?.board.poses[38]?.file.file_id).toBe("board_38");
    expect(result?.trial.poses[38]?.file.file_id).toBe("pose_38");
    extraction.outputs["board_31"] = extraction.outputs["pose_31"];
    expect(comparisonFrames(extraction, clip, board)).toBeNull();
  });
});
