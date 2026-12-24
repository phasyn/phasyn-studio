import { describe, expect, it } from "vitest";
import type { WireStep } from "@/api/types";
import { fromInput, fromStep, pipeline, step, studioProject, studioShot } from "@/test/fixtures";
import { NODE_A_ID } from "@/test/ids";
import { finishOption, withFinish } from "./animaticRoutes";
import { recognizeTrial, sameTrialShot, trialIssue, trialPipeline } from "./soundTrial";

function fixture() {
  const board = step("paint", NODE_A_ID, "media.previs_animatic", { frames: fromInput("frames") }, { export_endpoints: true });
  const prompt = fromInput("text");
  const prep = step("prep", NODE_A_ID, "h3.conditioning", {
    prompt, first_frame: fromStep("paint", "first_frame"), last_frame: fromStep("paint", "last_frame"),
  }, { task: "fl2va", phase: "prepare" });
  const base = { prepared: fromStep("prep", "prepared"), job: fromStep("prep", "job") };
  const enc = step("enc", NODE_A_ID, "h3.conditioning", { prompt, ...base }, { task: "fl2va", phase: "encode" });
  const guide = step("guide", NODE_A_ID, "h3.video_encode", { ...base, storyboard: fromStep("paint", "video") });
  const dit = step("gen", NODE_A_ID, "h3.dit", { ...base, conditioning: fromStep("enc", "conditioning"),
    video_references: fromStep("guide", "video_references"), motion_guide: fromStep("guide", "motion_guide") },
  { steps: 8, board_strength: 0.65, seed: 5 });
  const video = step("v", NODE_A_ID, "h3.video_decode", { latent: fromStep("gen", "video_latent") });
  const audio = step("a", NODE_A_ID, "h3.audio_decode", { latent: fromStep("gen", "audio_latent") });
  const mux = step("combine", NODE_A_ID, "media.mux", { video: fromStep("v", "asset"), audio: fromStep("a", "audio") }, { audio_fit: "conform" });
  const graph = pipeline("test", [board, prep, enc, guide, dit, video, audio, mux], {
    inputs: [
      { name: "frames", type_id: "media.previs-frames.v1", transport: "file", required: true, description: "" },
      { name: "text", type_id: "text.prompt.v1", transport: "inline", required: true, description: "" },
    ], outputs: { final: { from_step: "combine", output: "asset" } },
  });
  const read = () => recognizeTrial(graph, board, (s: WireStep) => s.component_id);
  return { read, graph, board, prep, dit, audio, mux, guide };
}

const format = { ...studioProject().format, fps: { num: 24, den: 1 }, width: 1280, height: 736 };

describe("native board trials", () => {
  it("keeps smoothing local to a supported board and honors per-pipeline choices", () => {
    const { read, graph, board } = fixture();
    const trial = read();
    if (!trial) throw new Error("route missing");
    const facts = { cel_finish: true, cel_smooth: true, cel_smooth_default: true };
    const option = finishOption(board, facts);
    expect(option?.smooth).toBe(true);
    const off = { ...board, parameters: { ...board.parameters, cel_smooth: false } };
    expect(finishOption(off, facts)?.smooth).toBe(false);
    const styled = withFinish(graph, option, true);
    const plan = trialPipeline(styled, trial, format, 39, 42, "endpoints");
    expect(plan.steps[0]?.parameters).toMatchObject({ cel_finish: true, cel_smooth: true });
    expect(plan.steps.filter(s => "cel_smooth" in s.parameters)).toHaveLength(1);
    expect(board.parameters).not.toHaveProperty("cel_smooth");
    expect(withFinish(graph, option, false, true).steps[0]?.parameters["cel_smooth"]).toBe(false);
    expect(withFinish(graph, option, true, false).steps[0]?.parameters["cel_smooth"]).toBe(false);
    const old = finishOption(board, { cel_finish: true });
    expect(withFinish(styled, old, true, true).steps[0]?.parameters).not.toHaveProperty("cel_smooth");
  });

  it("finishes only the selected board before both the guide and the endpoints", () => {
    const { read, graph, board } = fixture();
    const trial = read();
    if (!trial) throw new Error("route missing");
    const finish = finishOption(board, { cel_finish: true });
    expect(finish).toEqual({ step: "paint", available: true, enabled: false });
    const plan = trialPipeline(withFinish(graph, finish, true), trial, format, 22, 42, 0.65);
    expect(plan.steps.find(s => s.step_id === "paint")?.parameters).toEqual({ export_endpoints: true, cel_finish: true });
    expect(plan.steps.filter(s => "cel_finish" in s.parameters)).toHaveLength(1);
    expect(board.parameters).toEqual({ export_endpoints: true });
  });

  it("uses node defaults only when unset and leaves legacy graphs untouched", () => {
    const { graph, board } = fixture();
    const facts = { cel_finish: true, cel_finish_default: true };
    expect(finishOption(board, facts)?.enabled).toBe(true);
    expect(finishOption({ ...board, parameters: { cel_finish: false } }, facts)?.enabled).toBe(false);
    expect(withFinish(graph, finishOption(board, {}), true)).toBe(graph);
    expect(finishOption(board, { cel_finish: false })).toBeNull();
    const unavailable = finishOption(board, { ...facts, cel_finish: false });
    expect(withFinish(graph, unavailable, true).steps[0]?.parameters["cel_finish"]).toBe(false);
  });

  it("uses the original scene size, chosen range, strength and actual seed without editing the pipeline", () => {
    const { read, graph, dit } = fixture();
    const route = read();
    if (!route) throw new Error("route missing");
    expect(route.prompt).toBe("text");
    for (const n of [22, 39, 56]) {
      expect(trialIssue(format, n, false, "a turn")).toBeNull();
      const plan = trialPipeline(graph, route, format, n, 17, 0.8);
      for (const id of ["prep", "enc"]) expect(plan.steps.find(s => s.step_id === id)?.parameters)
        .toMatchObject({ width: 1280, height: 736, frames: n });
      expect(plan.steps.find(s => s.step_id === "gen")?.parameters).toEqual({ seed: 17, steps: 8, board_strength: 0.8 });
      expect(dit.parameters["seed"]).toBe(5);
    }
    expect(() => trialPipeline(graph, route, format, 22, -1, 0.5)).toThrow();
    expect(() => trialPipeline(graph, route, format, 22, 0, 0)).toThrow();
  });
  it("can leave the in-between poses open without dropping the two drawings, sound, or finish", () => {
    const { read, graph, guide, board, dit, audio, mux } = fixture();
    const route = read();
    if (!route) throw new Error("route missing");
    const styled = withFinish(graph, finishOption(board, { cel_finish: true }), true);
    const original = JSON.stringify(styled);
    const plan = trialPipeline(styled, route, format, 39, 74, "endpoints");
    const find = (id: string) => plan.steps.find(s => s.step_id === id);
    expect(find("paint")?.parameters).toMatchObject({ cel_finish: true, export_endpoints: true });
    expect(find("prep")?.inputs).toMatchObject({ first_frame: fromStep("paint", "first_frame"), last_frame: fromStep("paint", "last_frame") });
    expect(find("guide")?.inputs).toEqual({ prepared: guide.inputs["prepared"], job: guide.inputs["job"] });
    expect(find("gen")?.parameters).toEqual({ steps: 8, seed: 74 });
    expect(find("gen")?.inputs).toEqual({ prepared: dit.inputs["prepared"], job: dit.inputs["job"],
      conditioning: dit.inputs["conditioning"], video_references: fromStep("guide", "video_references") });
    expect(find("a")).toEqual(audio);
    expect(find("combine")).toEqual(mux);
    expect(plan.outputs).toEqual(graph.outputs);
    expect(JSON.stringify(styled)).toBe(original);
    const restored = trialPipeline(styled, route, format, 39, 74, 0.31);
    expect(restored.steps.find(s => s.step_id === "guide")).toEqual(guide);
    expect(restored.steps.find(s => s.step_id === "gen")?.inputs).toEqual(dit.inputs);
  });
  it("keeps a separately published motion guide available to its other consumers", () => {
    const { read, graph, guide } = fixture();
    graph.outputs["motion"] = { from_step: guide.step_id, output: "motion_guide" };
    const route = read();
    if (!route) throw new Error("route missing");
    const plan = trialPipeline(graph, route, format, 39, 74, "endpoints");
    expect(plan.steps.find(s => s.step_id === "guide")).toEqual(guide);
    expect(plan.steps.find(s => s.step_id === "gen")?.inputs).not.toHaveProperty("motion_guide");
  });
  it("rejects a different endpoint, guide, source of sound, or silent final", () => {
    const first = fixture();
    first.prep.inputs["last_frame"] = fromStep("other", "last_frame");
    expect(first.read()).toBeNull();
    const second = fixture();
    second.audio.inputs["latent"] = fromStep("other", "audio_latent");
    expect(second.read()).toBeNull();
    const third = fixture();
    third.guide.inputs["storyboard"] = fromStep("other", "video");
    expect(third.read()).toBeNull();
    const fourth = fixture();
    fourth.graph.outputs["final"] = { from_step: "v", output: "asset" };
    expect(fourth.read()).toBeNull();
    const fifth = fixture();
    fifth.dit.parameters["steps"] = 50;
    expect(fifth.read()).toBeNull();
  });
  it("blocks depth, unaligned canvases, empty prompts and bad clocks", () => {
    expect(trialIssue(format, 22, true, "turn")).not.toBeNull();
    expect(trialIssue(format, 23, false, "turn")).not.toBeNull();
    expect(trialIssue(format, 22, false, "   ")).not.toBeNull();
    expect(trialIssue({ ...format, height: 720 }, 22, false, "turn")).not.toBeNull();
    expect(trialIssue({ ...format, fps: { num: 30, den: 1 } }, 22, false, "turn")).not.toBeNull();
  });
  it("detects changed prompt or seed after saving", () => {
    const shot = studioShot({ prompt: "move", seed: 4 });
    expect(sameTrialShot(shot, shot)).toBe(true);
    expect(sameTrialShot({ ...shot, seed: 9 }, shot)).toBe(false);
    expect(sameTrialShot({ ...shot, prompt: "stop" }, shot)).toBe(false);
    expect(sameTrialShot(undefined, shot)).toBe(false);
  });
});
