import { describe, expect, it } from "vitest";
import type { StudioPrevisLayer } from "@/api/generated/contracts";
import { DEFAULT_SCENE, invalidScene } from "../previs/composition";
import { canUseSources, drawingAt, drawingTrack, moveDrawing, removeDrawing, sourceIds, validDrawings, writeDrawing } from "./drawings";

const base: StudioPrevisLayer = {
  id: "rescue", kind: "image", name: "Action", color: "#123456", item_id: "reach",
  keys: [{ frame: 0, x: 50, y: 50, scale: 100 }, { frame: 15, x: 63, y: 48, scale: 110 }],
};
const active = writeDrawing(writeDrawing(base, 14, "recoil", 21), 9, "touch", 21);
const scene = { ...DEFAULT_SCENE, layers: [active] };

describe("editable exposure timing", () => {
  it("holds an old project's single drawing and inserts or replaces without shifting neighbors", () => {
    expect(drawingAt(base, 19)).toBe("reach");
    expect(drawingTrack(active).map(key => key.frame)).toEqual([0, 9, 14]);
    expect([8, 9, 13, 14].map(f => drawingAt(active, f))).toEqual(["reach", "touch", "touch", "recoil"]);
    const revision = writeDrawing(active, 9, "grip", 21);
    expect(drawingAt(revision, 10)).toBe("grip");
    expect(drawingAt(active, 10)).toBe("touch");
    expect(writeDrawing(active, 9, "touch", 21)).toBe(active);
    expect(writeDrawing(active, 0, "start", 21).drawings).toBe(active.drawings);
  });
  it("delays contact by two frames with all other exposures and transform keys intact", () => {
    const delayed = moveDrawing(active, 9, 11, 21);
    expect(delayed.keys).toBe(active.keys);
    expect(delayed.drawings?.[1]).toBe(active.drawings?.[1]);
    expect(Array.from({ length: 22 }, (_, f) => f).filter(f => drawingAt(delayed, f) !== drawingAt(active, f))).toEqual([9, 10]);
    const reopened = structuredClone(delayed);
    expect(moveDrawing(reopened, 11, 9, 21)).toEqual(active);
    expect(removeDrawing(removeDrawing(active, 9), 14)).toEqual(base);
  });
  it("never moves the first drawing, goes outside a shot, or overwrites the next exposure", () => {
    for (const target of [-1, 0, 3.5, 9, 14, 18, 22]) expect(moveDrawing(active, 9, target, 21)).toBe(active);
    expect(moveDrawing(active, 0, 1, 21)).toBe(active);
    expect(removeDrawing(active, 0)).toBe(active);
    expect(writeDrawing(active, 22, "late", 21)).toBe(active);
  });
  it("collects all unique sources even when the first image is held again", () => {
    expect([...sourceIds(scene)]).toEqual(["reach", "touch", "recoil"]);
    const repeat = writeDrawing(active, 21, "reach", 21);
    expect(sourceIds({ ...scene, layers: [repeat] })).toEqual(sourceIds(scene));
    expect(validDrawings({ ...active, item_id: null })).toBe(false);
    expect(validDrawings({ ...active, item_id: null, kind: "figure" })).toBe(false);
    const same = { frame: 3, item_id: "aa" };
    expect(invalidScene({ ...scene, layers: [{ ...active, drawings: [same, same] }] })).not.toBeNull();
    expect(invalidScene(scene)).toBeNull();
  });
  it("allows replacing at capacity and rejects an extra drawing or more than 256 distinct images", () => {
    const layers = Array.from({ length: 5 }, (_, n) => ({
      ...base, id: String(n), drawings: Array.from({ length: 55 }, (__, i) => ({ frame: i + 1, item_id: [n, i].join("-") })),
    }));
    const full = layers[0];
    if (!full) throw new Error("missing fixture");
    expect(validDrawings(full)).toBe(true);
    expect(writeDrawing(full, 56, "extra", 60)).toBe(full);
    expect(writeDrawing(full, 55, "extra", 60)).not.toBe(full);
    expect(canUseSources({ ...scene, layers: layers.slice(0, 4) }, full)).toBe(true);
    expect(canUseSources({ ...scene, layers }, base)).toBe(false);
  });
});
