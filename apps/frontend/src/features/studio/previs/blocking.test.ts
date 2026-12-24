import { describe, expect, it } from "vitest";
import type { StudioPrevisBlocking as Stage, TimelineClip } from "@/api/generated/contracts";
import { studioProject, studioShot } from "@/test/fixtures";
import { defaultMotion, newTrack } from "../editor/model";
import { emptyTimeline, shotSource } from "../editor/sources";
import { addActor, angle, blockingAt, blockingIssue, clearObservations, continueAt, dropActor, initialStage,
  moveActor, recordPin, writeBeat } from "./blocking";
import { checkCut, checkScreen, cutsInto } from "./cutBlocking";
import { retainPins } from "./observations";
import { DEFAULT_SCENE } from "./composition";
import { sourceIds } from "../model/drawings";
import { CAMERA, lensAt, NEUTRAL, placement } from "./spaceModel";
import { METRE, rehearsal } from "./stageMotion";

function plan(): Stage {
  return { stage_id: "woods", actors: [{ id: "a", name: "A" }, { id: "b", name: "B" }],
    keys: [{ frame: 0, view_deg: 0, marks: [
      { id: "a", x: -2, z: 1, facing_deg: 0, screen: { x: 20, y: 76 } },
      { id: "b", x: 1, z: 1, facing_deg: 180, screen: { x: 74, y: 70 } },
    ] }] };
}
const flags = (from: Stage, to: Stage) => checkCut(from, 11, to, 0, 24).map(r => r.flag);

describe("ground positions and observed frame marks", () => {
  it("keeps the same ground points when reversing the rehearsal camera and leaves the drawings untouched", () => {
    const first = plan(), beat = blockingAt(first, 0), snapshot = JSON.stringify(first);
    const back = writeBeat(first, { ...beat, view_deg: 180 });
    const aspect = 16 / 9;
    for (const [index, stage] of [first, back].entries()) {
      const scene = rehearsal(stage, 0, aspect, 24);
      const camera = lensAt(scene, 0, aspect);
      const left = placement(scene, 0, 0, aspect), right = placement(scene, 0, 1, aspect);
      expect(scene.layers[0]?.rig_keys?.[0]?.body_yaw).toBe(90);
      expect(scene.layers[1]?.rig_keys?.[0]?.body_yaw).toBe(-90);
      expect(left.position.x).toBeCloseTo(-2 * METRE);
      expect(right.position.z).toBeCloseTo(METRE);
      const x = left.position.project(camera).x, y = right.position.project(camera).x;
      expect(Math.max(Math.abs(x), Math.abs(y))).toBeLessThan(1);
      expect(x < y).toBe(index === 0);
      expect(scene.blocking).toBeUndefined();
    }
    expect(JSON.stringify(first)).toBe(snapshot);
  });
  it("holds a planted ankle over the floor while the pelvis advances and keeps a stationary actor still", () => {
    const stage = moveActor(plan(), 24, "a", { x: -0.6 });
    const feet = [0, 1, 2, 3].map(frame => {
      const scene = rehearsal(stage, frame, 1.78, 24);
      const position = placement(scene, frame, 0, 1.78);
      const moving = scene.layers[0]?.rig_keys?.[0];
      if (!moving) throw new Error("missing puppet");
      expect(scene.layers[1]?.rig_keys?.[0]).toEqual({ ...NEUTRAL, body_yaw: -90 });
      const leg = moving.left_hip * Math.PI / 180;
      const shin = leg - moving.left_knee * Math.PI / 180;
      return position.position.x + position.size * (0.19 * Math.sin(leg) + 0.182 * Math.sin(shin));
    });
    expect(Math.max(...feet) - Math.min(...feet)).toBeLessThan(0.00001);
    const final = rehearsal(stage, 24, 1.78, 24);
    expect(final.layers[0]?.rig_keys?.[0]?.left_hip).toBe(0);
  });
  it("fetches just the visible drawing and retires only the observations affected by a retime", () => {
    const stage = plan();
    const pinned = writeBeat(stage, { ...blockingAt(stage, 0), frame: 8 });
    const plane = { id: "p", name: "art", color: "#aaaaaa", kind: "image" as const, keys: DEFAULT_SCENE.camera,
      item_id: "start", drawings: [{ frame: 8, item_id: "contact" }, { frame: 12, item_id: "leave" }] };
    const old = { ...DEFAULT_SCENE, blocking: pinned, layers: [plane] };
    expect([...sourceIds(old, 7)]).toEqual(["start"]);
    expect([...sourceIds(old, 8)]).toEqual(["contact"]);
    expect(sourceIds(old).size).toBe(3);
    const fresh = retainPins(old, { ...old, layers: [{ ...plane, drawings: [{ frame: 10, item_id: "contact" }] }] });
    expect(fresh.blocking?.keys[0]).toBe(pinned.keys[0]);
    expect(fresh.blocking?.keys[1]?.marks.some(m => m.screen)).toBe(false);
    expect(fresh.blocking?.keys[1]?.marks[0]?.x).toBe(-2);
    expect(retainPins(old, { ...old, layers: [{ ...plane, name: "new" }] }).blocking).toBe(pinned);
  });
  it("invalidates screen readings when a lens or rig changes under a marker", () => {
    const puppet = { id: "p", name: "actor", kind: "puppet" as const, color: "#ffaa00", item_id: null, keys: DEFAULT_SCENE.camera };
    const old = { ...DEFAULT_SCENE, projection: "stage3d" as const, blocking: plan(), layers: [puppet] };
    for (const next of [
      { ...old, lens_keys: [{ ...CAMERA, x: 1 }] },
      { ...old, layers: [{ ...puppet, rig_keys: [{ ...NEUTRAL, body_yaw: 45 }] }] },
    ]) {
      expect(retainPins(old, next).blocking?.keys[0]?.marks[0]?.screen).toBeUndefined();
    }
  });
  it("tracks identity through reordered arrays and turns via the shorter arc", () => {
    const stage = plan(), first = blockingAt(stage, 0);
    const newStart = { ...first, view_deg: 170 };
    const last = { frame: 10, view_deg: -170, marks: [
      { id: "b", x: 1, z: 1, facing_deg: -170 }, { id: "a", x: 0, z: 3, facing_deg: 20 },
    ] };
    const track = writeBeat(writeBeat(stage, newStart), last);
    const middle = blockingAt(track, 5);
    expect(Math.abs(middle.view_deg)).toBe(180);
    expect(middle.marks[0]).toEqual({ id: "a", x: -1, z: 2, facing_deg: 10 });
    expect(middle.marks[1]?.facing_deg).toBe(-175);
    expect(blockingAt(track, 99).marks).toEqual(last.marks);
    expect(angle(370)).toBe(10);
  });
  it("never invents an observation on held drawings or a different shot", () => {
    const stage = plan();
    expect(checkScreen(blockingAt(stage, 0))[0]?.flag).toBe("verified");
    for (const other of [continueAt(stage, 0, 5), clearObservations(stage)]) {
      expect(checkScreen(blockingAt(other, 5))[0]?.flag).toBe("unobserved");
    }
    expect(checkScreen(blockingAt(stage, 1))[0]?.flag).toBe("unobserved");
    const bad = recordPin(stage, 0, "a", { x: 95, y: 70 });
    expect(checkScreen(blockingAt(bad, 0))[0]?.flag).toBe("conflict");
    expect(checkScreen(blockingAt(recordPin(stage, 0, "a", { x: 74, y: 50 }), 0))[0]?.flag).toBe("occluded");
  });
  it("distinguishes a reverse shot from an approach that jumps behind the partner", () => {
    const stage = plan();
    const saved = continueAt(stage, 11, 0);
    const reverse = writeBeat(saved, { ...blockingAt(saved, 0), view_deg: 180 });
    expect(flags(stage, reverse)).toEqual(["camera"]);
    const swapped = moveActor(saved, 0, "a", { x: 2.5 });
    expect(flags(stage, swapped)).toEqual(expect.arrayContaining(["cross", "behind", "jump"]));
    expect(checkCut(stage, 11, swapped, 0, 24)).toContainEqual({ flag: "behind", actor: "a", other: "b" });
    expect(checkCut(stage, 11, swapped, 0, 24).filter(f => f.flag === "behind")).toHaveLength(1);
    expect(flags(stage, moveActor(saved, 0, "a", { facing_deg: 180 }))).toEqual(["aligned"]);
    expect(flags(stage, moveActor(saved, 0, "a", { x: -1.7 }))).toEqual(["aligned"]);
  });
  it("checks the last visible point, not the start of an intentional crossing", () => {
    const crossing = moveActor(plan(), 10, "a", { x: 3 });
    const after = continueAt(crossing, 10, 0);
    expect(flags(crossing, after)).toEqual(["aligned"]);
    expect(checkCut(crossing, 1, after, 0, 24).map(f => f.flag)).toContain("behind");
    expect(flags(crossing, { ...after, stage_id: "pier" })).toEqual(["otherScene"]);
    expect(flags(crossing, dropActor(after, "a"))).toEqual(["cast"]);
    expect(checkCut(undefined, 0, after, 0, 24)).toEqual([{ flag: "unmarked" }]);
  });
  it("checks direction on Z, too, with a stable heading for the observer", () => {
    const before = moveActor(moveActor(plan(), 0, "b", { x: 0, z: 0, facing_deg: -90 }), 0, "a", { x: 0, z: -1 });
    const after = moveActor(before, 0, "a", { z: 2 });
    expect(checkCut(before, 0, after, 0, 24)).toContainEqual({ flag: "behind", actor: "a", other: "b" });
  });
  it("enforces one complete key per frame and stable cast identities", () => {
    const stage = plan();
    expect(blockingIssue(initialStage())).toBeNull();
    const beat = blockingAt(stage, 0);
    expect(writeBeat(stage, { ...beat, marks: [] })).toBe(stage);
    let full = stage;
    for (let i = 1; i < 56; i++) full = writeBeat(full, { ...beat, frame: i });
    expect(writeBeat(full, { ...beat, frame: 56 })).toBe(full);
    expect(moveActor(full, 4, "a", { x: 1 })).not.toBe(full);
    expect(blockingIssue(addActor(full))).toBeNull();
    expect(blockingIssue({ ...stage, keys: [beat, beat] })).not.toBeNull();
  });
});

function sequence() {
  const prior = studioShot({ shot_id: "out", frames: 39, in_frame: 0, out_frame: 39 });
  const current = studioShot({ shot_id: "in", frames: 56 });
  const project = studioProject({ shots: [current, prior] });
  const timeline = emptyTimeline(project.format.fps);
  project.timeline = timeline;
  timeline.tracks = [newTrack("v", "video", "Main")];
  function place(id: string, shot: typeof prior, at: number, first: number, last: number): TimelineClip {
    const source = shotSource(project, shot);
    timeline.sources.push(source);
    const clip = { clip_id: id, name: id, track_id: "v", source_id: source.source_id,
      start_frame: at, in_frame: first, out_frame: last, motion: defaultMotion() };
    timeline.clips.push(clip);
    return clip;
  }
  const left = place("left", prior, 0, 4, 26);
  const right = place("right", current, 22, 8, 35);
  return { prior, current, project, timeline, left, right };
}

describe("shot cuts in the actual edit", () => {
  it("uses clip ownership, trim and processing windows even in an out-of-order shot list", () => {
    const { project, current, prior, left, right } = sequence();
    left.output_window = { start_frame: 2, end_frame: 18 };
    right.start_frame = 16;
    right.output_window = { start_frame: 3, end_frame: 23 };
    expect(cutsInto(project, current)).toEqual([{ id: "right", timelineFrame: 16, first: 11, last: 30, prior, previousFrame: 21 }]);
  });
  it("uses source exposure times when the outgoing clip is sped up", () => {
    const { project, current, left, right } = sequence();
    left.effects = { speed_percent: 200 };
    right.start_frame = 11;
    expect(cutsInto(project, current)[0]?.previousFrame).toBe(24);
  });
  it("does not guess across a gap, blend, disabled clip, overlay or an unbound source", () => {
    for (const change of ["gap", "overlap", "disabled", "overlay", "missing", "muted"]) {
      const { project, current, left, right, timeline } = sequence();
      if (change === "gap") right.start_frame++;
      if (change === "overlap") right.start_frame--;
      if (change === "disabled") left.enabled = false;
      if (change === "overlay") timeline.clips.push({ ...left, clip_id: "above" });
      if (change === "missing") timeline.sources.shift();
      if (change === "muted") timeline.tracks = [newTrack("other", "audio", "Music")];
      expect(cutsInto(project, current)).toEqual([]);
    }
  });
});
