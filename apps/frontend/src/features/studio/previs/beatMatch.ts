/** Locate a pose without feeding its requested time into the matcher. */
export const SAMPLE_WIDTH = 192;
export const SAMPLE_HEIGHT = 108;
export interface Region { left: number; top: number; right: number; bottom: number }
export const WHOLE: Region = { left: 0, top: 0, right: SAMPLE_WIDTH, bottom: SAMPLE_HEIGHT };
export interface TrialSamples { board: Uint8ClampedArray[]; trial: Uint8ClampedArray[] }
export interface Match {
  start: number;
  candidate: number | null;
  result: "estimate" | "uncertain" | "noMotion" | "edge";
}

function difference(a: Uint8ClampedArray, b: Uint8ClampedArray, area: Region) {
  let even = 0, odd = 0;
  for (let y = area.top; y < area.bottom; y++) {
    let row = 0;
    for (let x = area.left; x < area.right; x++) {
      const i = (y * SAMPLE_WIDTH + x) * 4;
      row += Math.abs((a[i] ?? 0) - (b[i] ?? 0)) +
        Math.abs((a[i + 1] ?? 0) - (b[i + 1] ?? 0)) +
        Math.abs((a[i + 2] ?? 0) - (b[i + 2] ?? 0));
    }
    if (y % 2 === 0) even += row;
    else odd += row;
  }
  return { even, odd, total: even + odd };
}

// Ignore small compression fluctuations in held drawings. Compare against the first frame
// of the hold so that several tiny changes cannot hide a slow head turn.
function exposures(board: Uint8ClampedArray[]) {
  const keys: { frame: number; pixels: Uint8ClampedArray }[] = [];
  board.forEach((pixels, frame) => {
    const prior = keys.at(-1);
    if (!prior || difference(prior.pixels, pixels, WHOLE).total >= 3 * SAMPLE_WIDTH * SAMPLE_HEIGHT) {
      keys.push({ frame, pixels });
    }
  });
  return keys;
}

function nearest(row: number[]) {
  return row.indexOf(Math.min(...row));
}

function arrival(order: number[], target: number) {
  return order.findIndex((v, i) => v >= target && (order[i + 1] ?? -1) >= target);
}

// Minimum-error monotone path, with either a hold or a one-drawing advance per output frame.
// This path checks a free match. It cannot supply a missing action by imposing a chronology.
function orderedPath(costs: number[][], poses: number) {
  let previous: number[] = [0];
  const steps = costs.map((row, i) => {
    const advance = row.map((_, j) => i > 0 && (previous[j - 1] ?? Infinity) < (previous[j] ?? Infinity));
    previous = row.map((value, j) => value + (previous[advance[j] === true ? j - 1 : j] ?? Infinity));
    return advance;
  });
  let index = poses - 1;
  const order = [];
  for (let i = costs.length - 1; i >= 0; i--) {
    order.push(index);
    if (steps[i]?.[index] === true) index--;
  }
  return order.reverse();
}

export function matchBeat({ board, trial }: TrialSamples, frame: number, area: Region): Match {
  const { left, top, right, bottom } = area;
  if (board.length !== trial.length || board.length > 56 || !Number.isInteger(frame) || !board[frame] ||
    ![left, top, right, bottom].every(Number.isInteger) || left < 0 || top < 0 ||
    right > SAMPLE_WIDTH || bottom > SAMPLE_HEIGHT || right - left < 8 || bottom - top < 8 ||
    [...board, ...trial].some(row => row.length !== SAMPLE_WIDTH * SAMPLE_HEIGHT * 4)) {
    throw new Error("Invalid trial comparison");
  }
  const keys = exposures(board);
  const target = keys.findLastIndex(key => key.frame <= frame);
  const selected = keys[target];
  const start = selected?.frame ?? frame;
  const missing: Match = { start, candidate: null, result: "noMotion" };
  if (keys.length < 3 || !selected) return missing;
  const prior = keys[target - 1];
  if (!prior || target === keys.length - 1) return { ...missing, result: "edge" };
  if (difference(prior.pixels, selected.pixels, area).total < 3 * (right - left) * (bottom - top)) return missing;

  const grid = trial.map(output => keys.map(key => difference(key.pixels, output, area)));
  const costs = grid.map(row => row.map(x => x.total));
  const free = costs.map(nearest);
  const at = arrival(free, target);
  if (at < 0 || new Set(free).size < keys.length / 2) return missing;
  const reverse = nearest(costs.map(row => row[target] ?? Infinity));
  const ordered = orderedPath(costs, keys.length);
  const conflict = free.some((v, i) => i > 0 && Math.max(...free.slice(0, i)) - v > 1) ||
    arrival(ordered, target) !== at || free[at] !== target || free[reverse] !== target ||
    ordered[reverse] !== target || free[0] === target ||
    ["even", "odd"].some(part => arrival(grid.map(row => nearest(row.map(x => part === "even" ? x.even : x.odd))), target) !== at) ||
    [at, reverse].some(i => {
      const row = costs[i] ?? [];
      return row.filter(v => v === Math.min(...row)).length !== 1;
    });
  return { start, candidate: at, result: conflict ? "uncertain" : "estimate" };
}
