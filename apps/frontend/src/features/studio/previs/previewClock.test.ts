import { describe, expect, it } from "vitest";
import { startPreview } from "./previewClock";

describe("preview clock", () => {
  function setup() {
    let now = 0;
    let pending: (() => void) | undefined;
    let wait = 0;
    const seen: number[] = [];
    const stop = startPreview(0, 55, 1000 / 24, value => {
      seen.push(value);
      now += 7;
    }, {
      now: () => now,
      schedule(fn, delay) { pending = fn; wait = delay; return 1; },
      clear() { pending = undefined; },
    });
    const tick = (lag = 0) => {
      const handle = pending;
      pending = undefined;
      if (!handle) return;
      now += wait + lag;
      handle();
    };
    return { seen, tick, stop, wait: () => wait, elapsed: () => now, pending: () => pending };
  }

  it("absorbs paint cost and reaches the last drawing on its own deadline", () => {
    const run = setup();
    for (let i = 0; i < 56; i++) run.tick(i === 9 ? 31 : 0);
    expect(run.seen).toEqual(Array.from({ length: 55 }, (_, i) => i + 1));
    expect(Math.abs(run.elapsed() - 7 - 55 * 1000 / 24)).toBeLessThan(1);
    expect(run.pending()).toBeUndefined();
  });

  it("resumes one frame at a time after a pause and ignores cancelled callbacks", () => {
    const run = setup();
    run.tick(4000);
    expect(run.seen).toEqual([1]);
    expect(run.wait()).toBe(42);
    const stale = run.pending();
    run.stop();
    stale?.();
    expect(run.seen).toEqual([1]);
    expect(run.pending()).toBeUndefined();
  });
});
