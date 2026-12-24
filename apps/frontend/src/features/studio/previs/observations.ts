import type { StudioPrevis } from "@/api/generated/contracts";
import { valuesEqual } from "@/lib/json";
import { drawingAt } from "../model/drawings";
import { sample } from "./composition";
import { CAMERA, interpolate, NEUTRAL, zOf } from "./spaceModel";
import { unpin } from "./blocking";

function exposed(scene: StudioPrevis, frame: number) {
  const spatial = scene.projection === "stage3d";
  return {
    projection: scene.projection,
    camera: spatial ? interpolate(scene.lens_keys, CAMERA, frame) : sample(scene.camera, frame),
    layers: scene.layers.map((l, i) => ({
      id: l.id, kind: l.kind, drawing: drawingAt(l, frame), pose: sample(l.keys, frame),
      depth: spatial ? zOf(l, i, scene.layers.length) : null,
      rig: spatial && l.kind === "puppet" ? interpolate(l.rig_keys, NEUTRAL, frame) : null,
    })),
  };
}

/** Editing a drawing, lens or rig can invalidate the evidence under a pin. Never clear the floor plan. */
export function retainPins(old: StudioPrevis, next: StudioPrevis): StudioPrevis {
  if (!next.blocking || next.blocking !== old.blocking) return next;
  const keys = next.blocking.keys.map(k => {
    if (!k.marks.some(m => m.screen) || valuesEqual(exposed(old, k.frame), exposed(next, k.frame))) return k;
    return { ...k, marks: k.marks.map(unpin) };
  });
  return keys.some((k, i) => k !== old.blocking?.keys[i]) ? { ...next, blocking: { ...next.blocking, keys } } : next;
}
