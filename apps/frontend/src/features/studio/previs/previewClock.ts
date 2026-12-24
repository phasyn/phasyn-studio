interface Scheduler {
  now(): number;
  schedule(fn: () => void, delay: number): number;
  clear(id: number): void;
}

const browser: Scheduler = {
  now: () => performance.now(),
  schedule: (fn, delay) => window.setTimeout(fn, delay),
  clear: id => { window.clearTimeout(id); },
};

/** Each drawing gets one turn, including single-frame poses. Account for painting time in the next
 * deadline. Rebase after a long stall so resuming a background tab cannot race through the shot. */
export function startPreview(
  first: number, last: number, period: number, show: (frame: number) => void, timer: Scheduler = browser,
): () => void {
  let at = first;
  let due = timer.now() + period;
  let cancelled = false;
  const active = () => !cancelled;
  let handle = timer.schedule(advance, Math.round(period));
  function advance() {
    if (!active()) return;
    at = Math.min(last, at + 1);
    show(at);
    if (at === last || !active()) return;
    const now = timer.now();
    due = now - due > period * 2 ? now + period : due + period;
    handle = timer.schedule(advance, Math.max(0, Math.round(due - now)));
  }
  return () => { cancelled = true; timer.clear(handle); };
}
