import type { StudioPrevis, StudioPrevisDrawing, StudioPrevisLayer } from "@/api/generated/contracts";

const MAX_DRAWINGS = 56;
export const MAX_IMAGE_SOURCES = 256;

/** Frame zero is the original plane image, including in projects saved before timed drawings. */
export function drawingTrack(layer: StudioPrevisLayer): StudioPrevisDrawing[] {
  if (layer.kind !== "image" || layer.item_id === null || layer.item_id === "") return [];
  return [{ frame: 0, item_id: layer.item_id }, ...(layer.drawings ?? [])];
}

export function sourceIds(scene?: StudioPrevis | null, frame?: number): Set<string> {
  if (frame !== undefined) {
    const ids = new Set<string>();
    for (const layer of scene?.layers ?? []) {
      const id = drawingAt(layer, frame);
      if (layer.kind === "image" && id !== null && id !== "") ids.add(id);
    }
    return ids;
  }
  return new Set(scene?.layers.flatMap((layer) => drawingTrack(layer).map((key) => key.item_id)));
}

export function drawingAt(layer: StudioPrevisLayer, frame: number): string | null {
  let id = layer.item_id;
  for (const key of layer.drawings ?? []) {
    if (key.frame > frame) break;
    id = key.item_id;
  }
  return id;
}

export function validDrawings(layer: StudioPrevisLayer): boolean {
  if (layer.kind !== "image") return layer.item_id === null && layer.drawings === undefined;
  const keys = layer.drawings ?? [];
  return Boolean(layer.item_id) && keys.length < MAX_DRAWINGS && keys.every(({ frame, item_id }, i) =>
    Boolean(item_id) && Number.isInteger(frame) && frame > (keys[i - 1]?.frame ?? 0) && frame < 100_000);
}

function withDrawings(layer: StudioPrevisLayer, drawings: StudioPrevisDrawing[]): StudioPrevisLayer {
  if (drawings.length === 0) {
    const next = { ...layer };
    delete next.drawings;
    return next;
  }
  return { ...layer, drawings };
}

/** A later drawing is held. Moving it never overwrites a neighbor or crosses the next key. */
export function moveDrawing(layer: StudioPrevisLayer, from: number, to: number, last: number): StudioPrevisLayer {
  const keys = layer.drawings ?? [];
  const i = keys.findIndex((key) => key.frame === from);
  if (layer.kind !== "image" || i < 0 || from === to || !Number.isInteger(to) || to > last ||
      to <= (keys[i - 1]?.frame ?? 0) || to >= (keys[i + 1]?.frame ?? 100_000)) return layer;
  return withDrawings(layer, keys.map((key, index) => index === i ? { ...key, frame: to } : key));
}

export function removeDrawing(layer: StudioPrevisLayer, frame: number): StudioPrevisLayer {
  const keys = layer.drawings ?? [];
  if (!keys.some((key) => key.frame === frame)) return layer;
  return withDrawings(layer, keys.filter((key) => key.frame !== frame));
}

export function writeDrawing(layer: StudioPrevisLayer, frame: number, itemId: string, last: number): StudioPrevisLayer {
  if (layer.kind !== "image" || !itemId || !Number.isInteger(frame) || frame < 0 || frame > last || frame > 99_999) return layer;
  if (frame === 0) return layer.item_id === itemId ? layer : { ...layer, item_id: itemId };
  const keys = layer.drawings ?? [];
  const old = keys.find((key) => key.frame === frame);
  if (old?.item_id === itemId || (!old && keys.length >= MAX_DRAWINGS - 1)) return layer;
  const next = [...keys.filter((key) => key.frame !== frame), { frame, item_id: itemId }];
  return withDrawings(layer, next.sort((a, b) => a.frame - b.frame));
}

export function canUseSources(scene: StudioPrevis, candidate: StudioPrevisLayer): boolean {
  const layers = scene.layers.filter((layer) => layer.id !== candidate.id);
  return sourceIds({ ...scene, layers: [...layers, candidate] }).size <= MAX_IMAGE_SOURCES;
}
