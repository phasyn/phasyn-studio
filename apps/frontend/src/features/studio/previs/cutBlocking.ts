import type {
  StudioPrevisBlocking as Stage, StudioPrevisBlockingKey as Beat, StudioPrevisMark as Mark,
  StudioProject, StudioShot, TimelineClip,
} from "@/api/generated/contracts";
import { clipEnabled, clipEnd, sourceFrameAtTimeline, visibleClips } from "../editor/model";
import { shotClips } from "../editor/sources";
import { activeTransition } from "../model/clipEffects";
import { ahead, blockingAt, lateral } from "./blocking";

export interface BoardCut {
  id: string;
  timelineFrame: number;
  first: number;
  last: number;
  prior: StudioShot;
  previousFrame: number;
}

/** Resolve only exposed hard cuts. A dissolve or a layered shot needs a human choice. */
export function cutsInto(project: StudioProject, current: StudioShot): BoardCut[] {
  const timeline = project.timeline;
  if (!timeline || timeline.fps.num * project.format.fps.den !== project.format.fps.num * timeline.fps.den) return [];
  const sources = new Map(timeline.sources.map(s => [s.source_id, s]));
  const shots = new Map(project.shots.map(s => [s.shot_id, s]));
  const exposed = (at: number) => visibleClips(timeline, at).filter(clipEnabled);
  function inBoard(clip: TimelineClip, shot: StudioShot, frame: number): boolean {
    const source = sources.get(clip.source_id);
    return !!source && source.kind === "video" && source.pending_take_id == null &&
      frame >= 0 && frame < Math.min(source.duration_frames, shot.frames);
  }
  return shotClips(timeline, current.shot_id).flatMap(clip => {
    const at = clip.start_frame;
    if (!clipEnabled(clip) || at === 0 || clipEnd(clip) <= at) return [];
    const incoming = exposed(at), outgoing = exposed(at - 1);
    const prev = outgoing[0];
    if (incoming.length !== 1 || incoming[0]?.clip_id !== clip.clip_id || outgoing.length !== 1 || !prev ||
        clipEnd(prev) !== at || activeTransition(prev.effects)) return [];
    const prior = shots.get(sources.get(prev.source_id)?.shot_id ?? "");
    if (!prior) return [];
    const first = sourceFrameAtTimeline(clip, at);
    const last = sourceFrameAtTimeline(clip, clipEnd(clip) - 1);
    const previousFrame = sourceFrameAtTimeline(prev, at - 1);
    if (!inBoard(prev, prior, previousFrame) || !inBoard(clip, current, first) || !inBoard(clip, current, last)) return [];
    return [{ id: clip.clip_id, timelineFrame: at, prior, previousFrame, first, last }];
  });
}

export type ContinuityFlag = "unmarked" | "otherScene" | "cast" | "cross" | "behind" | "jump" |
  "camera" | "aligned" | "occluded" | "unobserved" | "conflict" | "verified";
export interface Finding {
  flag: ContinuityFlag;
  actor?: string;
  other?: string;
  metres?: number;
}

// A plan is in metres. Ignore near-coincident marks and readings inside the same silhouette.
const MIN_SEPARATION = 0.10;
const SCREEN_MARGIN = 2;
const opposite = (a: number, b: number) => a * b < 0 && Math.min(Math.abs(a), Math.abs(b)) > MIN_SEPARATION;
const dist = (a: Mark, b: Mark) => Math.hypot(a.x - b.x, a.z - b.z);

function pairs<T>(all: T[], inspect: (a: T, b: T) => void) {
  all.forEach((a, i) => { all.slice(i + 1).forEach(b => { inspect(a, b); }); });
}

/** Screen readings are never inferred from a floor plan or copied to another drawing. */
export function checkScreen(beat: Beat): Finding[] {
  const results: Finding[] = [];
  pairs(beat.marks, (a, b) => {
    const order = lateral(a, b, beat.view_deg);
    const screen = a.screen && b.screen ? b.screen.x - a.screen.x : undefined;
    let flag: ContinuityFlag;
    if (screen === undefined) flag = "unobserved";
    else if (Math.abs(order) < MIN_SEPARATION || Math.abs(screen) <= SCREEN_MARGIN) flag = "occluded";
    else flag = screen * order < 0 ? "conflict" : "verified";
    results.push({ flag, actor: a.id, other: b.id });
  });
  return results;
}

/** One frame of travel above 15 m/s is a review cue, not a generation veto. */
export function checkCut(previous: Stage | undefined, tail: number, current: Stage | undefined, head: number, fps: number): Finding[] {
  if (!previous || !current) return [{ flag: "unmarked" }];
  if (previous.stage_id !== current.stage_id) return [{ flag: "otherScene" }];
  const from = blockingAt(previous, tail), to = blockingAt(current, head);
  const joined = from.marks.flatMap(a => {
    const b = to.marks.find(p => p.id === a.id);
    return b ? [{ from: a, to: b }] : [];
  });
  const findings: Finding[] = [];
  if (!joined.length || joined.length !== from.marks.length || joined.length !== to.marks.length) findings.push({ flag: "cast" });
  for (const item of joined) {
    const metres = dist(item.from, item.to);
    if (metres * fps > 15) findings.push({ flag: "jump", actor: item.to.id, metres });
  }
  pairs(joined, (a, b) => {
    const before = { x: b.from.x - a.from.x, z: b.from.z - a.from.z };
    const after = { x: b.to.x - a.to.x, z: b.to.z - a.to.z };
    const dot = before.x * after.x + before.z * after.z;
    const reversed = dot < 0 && Math.min(Math.hypot(before.x, before.z), Math.hypot(after.x, after.z)) > MIN_SEPARATION;
    const left = lateral(a.from, b.from, from.view_deg);
    const right = lateral(a.to, b.to, to.view_deg);
    if (reversed) findings.push({ flag: "cross", actor: a.to.id, other: b.to.id });
    for (const [observer, visitor] of [[a, b], [b, a]] as const) {
      // Test both points in the observer's original frame. A head turn alone is not a crossing.
      const old = ahead(observer.from, visitor.from);
      const next = ahead({ ...observer.to, facing_deg: observer.from.facing_deg }, visitor.to);
      const approach = old - ahead(observer.from, visitor.to);
      if (old > MIN_SEPARATION && next < -MIN_SEPARATION && approach > (old - next) / 2)
        findings.push({ flag: "behind", actor: visitor.to.id, other: observer.to.id });
    }
    if (opposite(left, right) && !reversed && opposite(left, lateral(a.from, b.from, to.view_deg)))
      findings.push({ flag: "camera", actor: a.to.id, other: b.to.id });
    else if (!reversed && (Math.abs(left) < MIN_SEPARATION || Math.abs(right) < MIN_SEPARATION))
      findings.push({ flag: "occluded", actor: a.to.id, other: b.to.id });
  });
  return findings.length ? findings : [{ flag: "aligned" }];
}
