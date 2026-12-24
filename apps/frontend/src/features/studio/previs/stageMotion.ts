import type {
  StudioPrevis, StudioPrevisBlocking as Stage, StudioPrevisMark as Mark, StudioPrevisRig,
} from "@/api/generated/contracts";
import { angle, blockingAt, STAGE_COLORS } from "./blocking";
import { DEFAULT_SCENE } from "./composition";
import { CAMERA, NEUTRAL } from "./spaceModel";

// One puppet unit is the height of a neutral actor. Keep the floor in the same units as the map.
export const METRE = 0.25;
const HEIGHT = 1.70;
const SIZE = HEIGHT * METRE;
const RAD = Math.PI / 180;
const clamp = (x: number) => Math.min(1, Math.max(0, x));
const distance = (a: Mark, b: Mark) => Math.hypot(b.x - a.x, b.z - a.z);

function travel(stage: Stage, id: string, frame: number, fps: number) {
  let path = 0;
  for (const [index, key] of stage.keys.entries()) {
    const end = stage.keys[index + 1];
    if (!end || frame < key.frame) break;
    const a = key.marks.find(m => m.id === id), b = end.marks.find(m => m.id === id);
    if (!a || !b) continue;
    const length = distance(a, b);
    if (frame < end.frame) {
      const dt = end.frame - key.frame;
      const speed = length * fps / dt;
      const heading = Math.atan2(b.z - a.z, b.x - a.x) / RAD;
      const metres = path + length * (frame - key.frame) / dt;
      return { speed, metres, heading };
    }
    path += length;
  }
  return { speed: 0, metres: path, heading: 0 };
}

// Solve a sagittal leg against the puppet's two actual bone lengths. During stance the ankle
// moves opposite the root by its travelled distance. During swing it clears the ground.
function stride(phase: number, span: number, stance: number, lift: number, direction: number, drop: number) {
  const onGround = phase < stance;
  const t = onGround ? phase / stance : (phase - stance) / (1 - stance);
  const swing = onGround ? 0 : Math.sin(t * Math.PI);
  const forward = direction * span * (onGround ? 0.5 - t : 0.5 - Math.cos(t * Math.PI / 2) ** 2);
  const down = drop - swing * swing * lift;
  const top = 0.19, bottom = 0.182;
  const knee = Math.acos(Math.max(-1, Math.min(1, (forward ** 2 + down ** 2 - top ** 2 - bottom ** 2) / (2 * top * bottom))));
  const hip = Math.atan2(forward, down) + Math.atan2(bottom * Math.sin(knee), top + bottom * Math.cos(knee));
  return { knee: knee / RAD, hip: hip / RAD, swing: 2 * forward / span };
}

function pose(stage: Stage, actor: Mark, frame: number, fps: number) {
  const { speed, metres, heading } = travel(stage, actor.id, frame, fps);
  const rig: StudioPrevisRig = { ...NEUTRAL, body_yaw: angle(90 - actor.facing_deg) };
  if (speed < 0.08) return { rig, y: 0.491 };
  const run = clamp((speed - 1.5) / 2.5);
  const period = 0.72 + 0.62 * run + clamp((speed - 4) / 6) * 0.54;
  const stance = Math.min(0.54 - run * 0.25, 0.31 / period);
  const phase = (metres / (HEIGHT * period)) % 1;
  const direction = Math.cos((heading - actor.facing_deg) * RAD);
  const span = period * stance;
  const dip = Math.sin(2 * Math.PI * (phase - stance / 2)) ** 2;
  const drop = 0.33 + 0.018 * (1 - dip);
  const airborne = run * Math.max(0, Math.sin(2 * Math.PI * (2 * phase - stance) - Math.PI / 2));
  rig.body_pitch = 6 + 16 * run;
  for (const side of ["left", "right"] as const) {
    const offset = side === "left" ? 0 : 0.5;
    const leg = stride((phase + offset) % 1, span, stance, 0.06 + 0.095 * run, direction, drop);
    rig[`${side}_hip`] = leg.hip;
    rig[`${side}_knee`] = leg.knee;
    rig[`${side}_leg_spread`] = 1;
    rig[`${side}_arm_raise`] = -(22 + 27 * run) * leg.swing - 15 * run;
    rig[`${side}_elbow`] = 22 + run * 55;
  }
  return { rig, y: 0.122 + drop + airborne * 0.052 };
}

/** A disposable preview. No proxy geometry or poses are written back to the drawing tracks. */
export function rehearsal(stage: Stage, frame: number, aspect: number, fps: number): StudioPrevis {
  const current = blockingAt(stage, frame);
  const all = stage.keys.flatMap(k => k.marks);
  const xs = all.map(p => p.x), zs = all.map(p => p.z);
  const x = METRE * (Math.min(...xs) + Math.max(...xs)) / 2;
  const z = METRE * (Math.min(...zs) + Math.max(...zs)) / 2;
  const radius = Math.max(...all.map(p => Math.hypot(p.x * METRE - x, p.z * METRE - z)));
  const span = Math.max(0.65 * SIZE * Math.max(1, aspect), radius + 0.32 * SIZE);
  const d = 2.3 * span / Math.min(1, aspect);
  const azimuth = current.view_deg * RAD;
  return {
    ...DEFAULT_SCENE,
    projection: "stage3d",
    background: "#111927",
    lens_keys: [{ ...CAMERA, x: x + d * Math.sin(azimuth), z: z + d * Math.cos(azimuth), y: SIZE / 2 + 0.24 * d,
      target_x: x, target_y: SIZE / 2, target_z: z, focal_mm: 34 }],
    layers: stage.actors.flatMap(({ id, name }, index) => {
      const mark = current.marks.find(p => p.id === id);
      if (!mark) return [];
      const { rig, y } = pose(stage, mark, frame, fps);
      return [{ kind: "puppet" as const, id, name, item_id: null, z_m: mark.z * METRE, color: STAGE_COLORS[index] ?? "#ffffff",
        rig_keys: [rig], keys: [{ frame: 0, x: 50 + 50 * METRE * mark.x / aspect, y: 50 - 50 * y * SIZE, scale: SIZE * 50 }] }];
    }),
  };
}
