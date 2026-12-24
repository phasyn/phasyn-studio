import { describe, expect, it } from "vitest";
import { matchBeat, SAMPLE_HEIGHT, SAMPLE_WIDTH, WHOLE } from "./beatMatch";

const pixels = (level: number) => new Uint8ClampedArray(SAMPLE_WIDTH * SAMPLE_HEIGHT * 4).fill(level);
const sequence = (...levels: number[]) => levels.flatMap((length, i) => Array.from({ length }, () => pixels(40 * i)));
const board = sequence(3, 4, 4, 3, 8);
const subject = { left: 54, top: 7, right: 93, bottom: 50 };

describe("compare the observed arrival to the beginning of the drawing", () => {
  it.each([5, 7, 9])("keeps an arrival at %i independent of the selected frame", candidate => {
    const trial = sequence(3, candidate - 3, 4, 3, 15 - candidate);
    const expected = { result: "estimate", start: 7, candidate };
    expect(matchBeat({ board, trial }, 10, subject)).toEqual(expected);
    expect(matchBeat({ board, trial }, 7, WHOLE)).toEqual(expected);
  });

  it("ignores compressed holds, not gradual changes", () => {
    const changed = [...board];
    for (let i = 0; i < 3; i++) changed[7 + i] = pixels(80 + i);
    expect(matchBeat({ board: changed, trial: changed }, 8, WHOLE).start).toBe(8);
    expect(matchBeat({ board: changed, trial: changed }, 9, WHOLE).start).toBe(9);
    const held = pixels(80);
    held.fill(81, 0, 480);
    changed[8] = held;
    expect(matchBeat({ board: changed, trial: changed }, 8, WHOLE).start).toBe(7);
  });

  it("requires local movement and rejects frozen, reversed or skipped actions", () => {
    const still = sequence(22);
    expect(matchBeat({ board, trial: still }, 7, subject).result).toBe("noMotion");
    expect(matchBeat({ board: still, trial: board }, 7, subject).result).toBe("noMotion");
    expect(matchBeat({ board, trial: board.slice().reverse() }, 7, subject).result).not.toBe("estimate");
    expect(matchBeat({ board, trial: sequence(3, 8, 0, 3, 8) }, 7, subject).result).toBe("uncertain");
    const half = board.map(row => row.slice().fill(0, 0, SAMPLE_WIDTH * 53 * 4));
    expect(matchBeat({ board: half, trial: half }, 7, subject).result).toBe("noMotion");
    expect(matchBeat({ board: half, trial: half }, 7, WHOLE).result).toBe("estimate");
  });

  it("does not treat the first and last poses or a disputed crop as reliable timings", () => {
    for (const i of [0, 2, 14, 21]) expect(matchBeat({ board, trial: board }, i, subject).result).toBe("edge");
    const trial = [...board];
    const split = pixels(80);
    for (let row = 1; row < SAMPLE_HEIGHT; row += 2) split.fill(40, row * SAMPLE_WIDTH * 4, (row + 1) * SAMPLE_WIDTH * 4);
    trial[7] = split;
    expect(matchBeat({ board, trial }, 7, WHOLE).result).toBe("uncertain");
  });

  it("refuses missing frames and invalid areas", () => {
    expect(() => matchBeat({ board, trial: board.slice(1) }, 7, subject)).toThrow();
    expect(() => matchBeat({ board, trial: board }, 22, subject)).toThrow();
    expect(() => matchBeat({ board, trial: board }, 4, { ...subject, right: 55 })).toThrow();
    expect(() => matchBeat({ board, trial: board }, 4, { ...subject, left: -1 })).toThrow();
  });
});
