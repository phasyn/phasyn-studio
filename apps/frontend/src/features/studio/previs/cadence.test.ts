import { describe, expect, it } from "vitest";
import { beatRange, measureSpacing, shortestCut, timedFrames } from "./cadence";

const motion = (a: number, b: number) => b - a;

describe("picking real poses on a shorter clock", () => {
  it("holds the shoulder, inverted heels, palm and landing on the selected beats", () => {
    const beats = [{ source: 3, target: 2 }, { source: 11, target: 6 }, { source: 17, target: 9 }, { source: 24, target: 13 }];
    const cut = timedFrames(39, 20, beats, motion);
    expect(cut).toHaveLength(20);
    expect(cut?.[0]).toBe(0);
    expect(cut?.at(-1)).toBe(38);
    for (const beat of beats) expect(cut?.[beat.target]).toBe(beat.source);
    const changed = timedFrames(39, 20, beats.map(b => b.source === 11 ? { ...b, target: 7 } : b), motion);
    expect(changed?.[7]).toBe(11);
    expect(changed?.slice(0, 3)).toEqual(cut?.slice(0, 3));
    expect(changed?.slice(9)).toEqual(cut?.slice(9));
  });

  it("prefers a distinct pose to a held pose followed by a jump, even if alpha changes", () => {
    const samples = [0, 60, 60, 120, 120, 180, 240].map((level, i) =>
      new Uint8ClampedArray([level, level, level, 255 - i * 31]));
    const spacing = measureSpacing(samples);
    expect(spacing(1, 2)).toBe(0);
    const cut = timedFrames(7, 5, [], spacing);
    expect(cut?.map(i => samples[i]?.[0])).toEqual([0, 60, 120, 180, 240]);
    expect(() => measureSpacing([new Uint8ClampedArray(4), new Uint8ClampedArray(5)])).toThrow();
  });

  it("never silently moves, clamps, sorts or discards a contradictory pin", () => {
    for (const beats of [
      [{ source: 0, target: 1 }], [{ source: 11, target: 1 }], [{ source: 38, target: 19 }],
      [{ source: 6, target: 5 }, { source: 7, target: 5 }], [{ source: 8, target: 4 }, { source: 7, target: 7 }],
      [{ source: 8.5, target: 4 }], [{ source: 9, target: NaN }],
    ]) expect(timedFrames(39, 20, beats, motion)).toBeNull();
    for (const length of [0, 8, 20.5, 40, NaN]) expect(timedFrames(39, length, [], motion)).toBeNull();
    expect(timedFrames(57, 13, [], motion)).toBeNull();
    expect(timedFrames(22, 11, [], () => NaN)).toBeNull();
  });

  it.each([22, 39, 56])("offers reachable pins at every duration for a %i-frame shot", count => {
    for (let length = shortestCut(count); length <= count; length++) {
      const source = Math.floor(count / 2);
      const range = beatRange(count, length, [], source);
      if (!range) continue;
      for (const target of [range.min, range.nearest, range.max]) {
        const cut = timedFrames(count, length, [{ source, target }], motion);
        expect(cut).toHaveLength(length);
        expect(cut?.[target]).toBe(source);
        expect(cut?.slice(1).every((frame, i) => {
          const step = frame - (cut[i] ?? frame);
          return step >= 1 && step <= 5;
        })).toBe(true);
      }
    }
    expect(timedFrames(count, count, [], motion)).toEqual(Array.from({ length: count }, (_, i) => i));
  });
});
