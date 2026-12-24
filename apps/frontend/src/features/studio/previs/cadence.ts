/** Frame numbers are relative to the trial and the new drawing track, respectively. */
export interface Beat { source: number; target: number }
export type Spacing = (from: number, to: number) => number;

const MAX_GAP = 5;
const MAX_FRAMES = 56;
const DRIFT = 2.5;
const EPSILON = 0.1;

export const shortestCut = (count: number) => 1 + Math.ceil((count - 1) / MAX_GAP);

// Cache only reachable pairs. A fixed change to timing can reuse the same image measurements.
export function measureSpacing(samples: Uint8ClampedArray[]): Spacing {
  const bytes = samples[0]?.length ?? 0;
  if (samples.length > MAX_FRAMES || bytes === 0 || bytes % 4 !== 0 || samples.some(s => s.length !== bytes)) {
    throw new Error("Invalid drawing samples");
  }
  const costs = samples.map((b, j) => {
    const row = new Map<number, number>();
    for (let i = Math.max(0, j - MAX_GAP); i < j; i++) {
      const a = samples[i];
      if (!a) continue;
      let sum = 0;
      for (let k = 0; k < bytes; k++) {
        if (k % 4 !== 3) sum += Math.abs((a[k] ?? 0) - (b[k] ?? 0));
      }
      row.set(i, sum / (bytes * .75));
    }
    return row;
  });
  return (from, to) => costs[to]?.get(from) ?? Infinity;
}

function anchors(count: number, length: number, beats: Beat[]): Beat[] | null {
  if (!Number.isInteger(count) || !Number.isInteger(length) || count < 2 || count > MAX_FRAMES ||
    length < shortestCut(count) || length > count) return null;
  const points = [{ source: 0, target: 0 }, ...beats, { source: count - 1, target: length - 1 }];
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1], b = points[i];
    if (!a || !b || !Number.isInteger(b.source) || !Number.isInteger(b.target)) return null;
    const steps = b.target - a.target, gap = b.source - a.source;
    if (steps < 1 || gap < steps || gap > MAX_GAP * steps) return null;
  }
  return points;
}

/** Validate the saved choice independently of the preview and the image cache. */
export function validCut(count: number, frames: number[], beats: Beat[]): boolean {
  const points = anchors(count, frames.length, beats);
  if (points?.every(({ source, target }) => frames[target] === source) !== true) return false;
  for (let i = 1; i < frames.length; i++) {
    const a = frames[i - 1], b = frames[i];
    if (a === undefined || b === undefined || !Number.isInteger(b) || b <= a || b - a > MAX_GAP) return false;
  }
  return true;
}

export function beatRange(count: number, length: number, beats: Beat[], source: number) {
  if (!Number.isInteger(source) || source <= 0 || source >= count - 1) return null;
  const points = anchors(count, length, beats.filter(b => b.source !== source));
  const i = points?.findIndex(b => b.source > source) ?? -1;
  const a = points?.[i - 1], b = points?.[i];
  if (!a || !b) return null;
  const min = Math.max(a.target + Math.ceil((source - a.source) / MAX_GAP), b.target - (b.source - source));
  const max = Math.min(a.target + source - a.source, b.target - Math.ceil((b.source - source) / MAX_GAP));
  const nearest = Math.round(a.target + (source - a.source) * (b.target - a.target) / (b.source - a.source));
  return min > max ? null : { min, max, nearest: Math.max(min, Math.min(max, nearest)) };
}

interface Path { score: number; frames: number[] }

function segment(first: Beat, last: Beat, spacing: Spacing): number[] | null {
  const steps = last.target - first.target;
  const stride = (last.source - first.source) / steps;
  let total = 0;
  for (let i = first.source; i < last.source; i++) total += spacing(i, i + 1);
  if (!Number.isFinite(total) || total < 0) return null;
  const rate = Math.max(EPSILON, total / steps);
  let paths = new Map<number, Path>([[first.source, { score: 0, frames: [] }]]);
  for (let t = 1; t <= steps; t++) {
    const center = first.source + stride * t;
    const lo = Math.max(first.source + t, last.source - MAX_GAP * (steps - t), Math.ceil(center - DRIFT));
    const hi = Math.min(first.source + MAX_GAP * t, last.source - (steps - t), Math.floor(center + DRIFT));
    const next = new Map<number, Path>();
    for (let i = lo; i <= hi; i++) {
      for (const [prev, path] of paths) {
        if (prev >= i || i - prev > MAX_GAP) continue;
        const relative = spacing(prev, i) / rate;
        if (!Number.isFinite(relative) || relative < 0) continue;
        // Guard against a repeated pose followed by a jump. Pins always win over spacing.
        const score = path.score + (relative - .82) ** 2 + .04 * (i - prev - stride) ** 2 + 2 * Math.max(0, .25 - relative);
        if (score < (next.get(i)?.score ?? Infinity)) next.set(i, { score, frames: [...path.frames, i] });
      }
    }
    paths = next;
  }
  return paths.get(last.source)?.frames ?? null;
}

/** Pick real poses in order. An impossible lock fails without changing an earlier choice. */
export function timedFrames(count: number, length: number, beats: Beat[], spacing: Spacing): number[] | null {
  const points = anchors(count, length, beats);
  if (!points) return null;
  const indices = [0];
  for (let i = 1; i < points.length; i++) {
    const left = points[i - 1], right = points[i];
    if (!left || !right) return null;
    const frames = segment(left, right, spacing);
    if (!frames) return null;
    indices.push(...frames);
  }
  return indices;
}
