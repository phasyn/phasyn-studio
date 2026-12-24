import type {
  StudioPrevisBlocking as Stage, StudioPrevisBlockingKey as Beat, StudioPrevisMark as Mark,
} from "@/api/generated/contracts";
import { newLocalId } from "../references/ids";
import { t } from "@/i18n";

export const MAX_BEATS = 56;
export const MAX_CAST = 8;
export const STAGE_COLORS = ["#ffbb76", "#81d7ff", "#67dbb8", "#ed9dbc", "#c7b3ff", "#f5dd7f", "#8eb1ff", "#a3d977"];
export const angle = (degrees: number) => ((degrees % 360 + 540) % 360) - 180;
const radians = Math.PI / 180;
const mix = (a: number, b: number, t: number) => a + (b - a) * t;
const turn = (a: number, b: number, t: number) => angle(a + angle(b - a) * t);

export function blockingIssue(plan: Stage | undefined): string | null {
  if (!plan) return null;
  const ids = new Set(plan.actors.map(a => a.id));
  if (ids.size !== plan.actors.length || !ids.size || ids.size > MAX_CAST || plan.actors.some(a => !a.name.trim()))
    return t("走位角色的識別不可重複，名稱不可空白。");
  if (!plan.keys.length || plan.keys.length > MAX_BEATS || plan.keys.some((k, i) =>
    !Number.isInteger(k.frame) || k.frame <= (plan.keys[i - 1]?.frame ?? -1)))
    return t("走位須依影格順序排列，同一格只能記錄一次。");
  if (plan.keys.some(k => k.marks.length !== ids.size || new Set(k.marks.map(m => m.id)).size !== ids.size ||
        k.marks.some(m => !ids.has(m.id))))
    return t("每個走位關鍵格都要包含每位角色，且每人只有一個位置。");
  return null;
}

export function initialStage(): Stage {
  const actors = [t("角色甲"), t("角色乙")].map(name => ({ name, id: newLocalId("actor") }));
  return { stage_id: newLocalId("stage"), actors, keys: [{
    frame: 0, view_deg: 0,
    marks: actors.map(({ id }, i) => ({ id, x: i === 0 ? -3 : 3, z: 0, facing_deg: i === 0 ? 0 : 180 })),
  }] };
}

export function unpin(m: Mark): Mark {
  return { id: m.id, x: m.x, z: m.z, facing_deg: m.facing_deg };
}

export function clearObservations(stage: Stage): Stage {
  return { ...stage, keys: stage.keys.map(k => ({ ...k, marks: k.marks.map(unpin) })) };
}

/** Screen pins belong to an exact source image. Interpolate only the ground plan. */
export function blockingAt(plan: Stage, frame: number): Beat {
  const right = plan.keys.findIndex(k => k.frame >= frame);
  const b = plan.keys[right] ?? plan.keys.at(-1);
  if (!b) throw new RangeError("Empty blocking track");
  if (frame === b.frame) return b;
  const a = plan.keys[right - 1];
  if (!a) return { frame, view_deg: b.view_deg, marks: b.marks.map(unpin) };
  const f = (frame - a.frame) / (b.frame - a.frame);
  const marks = a.marks.map(first => {
    const last = b.marks.find(m => m.id === first.id);
    if (!last) throw new RangeError("Missing actor");
    return { id: first.id, x: mix(first.x, last.x, f), z: mix(first.z, last.z, f),
      facing_deg: turn(first.facing_deg, last.facing_deg, f) };
  });
  return { frame, view_deg: turn(a.view_deg, b.view_deg, f), marks };
}

export function writeBeat(stage: Stage, beat: Beat): Stage {
  const copy = { ...stage, keys: [...stage.keys.filter(k => k.frame !== beat.frame), beat].sort((a, b) => a.frame - b.frame) };
  return blockingIssue(copy) !== null ? stage : copy;
}

/** A fresh shot inherits stable IDs and its predecessor's actual cut pose, never its screen measurements. */
export function continueAt(previous: Stage, previousFrame: number, frame: number): Stage {
  const base = blockingAt(previous, previousFrame);
  return { stage_id: previous.stage_id, actors: previous.actors.map(a => ({ ...a })),
    keys: [{ ...base, frame, marks: base.marks.map(unpin) }] };
}

export function moveActor(stage: Stage, frame: number, id: string, patch: Partial<Omit<Mark, "id">>): Stage {
  const key = blockingAt(stage, frame);
  return writeBeat(stage, { ...key, marks: key.marks.map(m => m.id === id ? { ...m, ...patch } : m) });
}

export function recordPin(stage: Stage, frame: number, id: string, pin: Mark["screen"]): Stage {
  const key = blockingAt(stage, frame);
  return writeBeat(stage, { ...key, marks: key.marks.map(m => m.id !== id ? m : pin ? { ...m, screen: pin } : unpin(m)) });
}

export function addActor(stage: Stage): Stage {
  if (stage.actors.length >= MAX_CAST) return stage;
  const actor = { id: newLocalId("actor"), name: t("角色 {number}", { number: stage.actors.length + 1 }) };
  return { ...stage, actors: [...stage.actors, actor], keys: stage.keys.map(k => ({
    ...k, marks: [...k.marks, { id: actor.id, x: 0, z: 3 - (stage.actors.length - 2), facing_deg: 0 }],
  })) };
}

export function dropActor(stage: Stage, id: string): Stage {
  if (stage.actors.length <= 1) return stage;
  return { ...stage, actors: stage.actors.filter(a => a.id !== id),
    keys: stage.keys.map(k => ({ ...k, marks: k.marks.filter(m => m.id !== id) })) };
}

/** Positive means B is to the right of A in a level, distant view. Near-zero means depth overlap. */
export function lateral(a: Mark, b: Mark, view: number): number {
  return (b.x - a.x) * Math.cos(view * radians) - (b.z - a.z) * Math.sin(view * radians);
}
export function ahead(observer: Mark, subject: Mark): number {
  return lateral(observer, subject, -observer.facing_deg);
}

export function canWrite(stage: Stage, at: number) {
  return stage.keys.length < MAX_BEATS || stage.keys.some(k => k.frame === at);
}
