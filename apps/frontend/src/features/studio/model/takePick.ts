// What the take strip says about choosing among a shot's takes: which takes are the same file as another take of the
// project (a duplicated shot keeps the file under a new take id, so its reviews are shared by sha256), and the pick
// order of the reviewed takes with the shot's suggestion (選這支 #n, or 再換 seed when no reviewed take passes).
// Pick order (method policy, not a measured result): a take with confirmed residue is never suggested; the others rank
// by adherence score, a residue that needs a look costs SUSPECT_PENALTY, and an unchecked residue ranks after every
// checked take (as batch picking leaves unchecked takes out). Pure.
import type { StudioProject, StudioShot, StudioTake } from "@/api/generated/contracts";
import { takeNumber } from "./takeDownload";
import { LOW_SCORE, type TakeReviewSummary } from "./takeReviews";

/** Another take with the same file: where it is, for 「與 鏡頭 3 #2 同檔」. */
export interface SameFileTake {
  shotId: string;
  takeId: string;
  shotTitle: string;
  number: number;
  /** In the same shot (「與 #2 同檔」). */
  sameShot: boolean;
}

/** Score taken off a take whose residue needs a look. */
export const SUSPECT_PENALTY = 0.15;

const fileOf = (take: StudioTake): string | null => (take.state === "succeeded" ? (take.asset?.file.sha256 ?? null) : null);

/** For each take of `shot` that shares its file with another take of the project, those other takes (project order). */
export function sameFileTakes(project: StudioProject, shot: StudioShot): Map<string, SameFileTake[]> {
  const wanted = new Set(shot.takes.map(fileOf).filter((sha): sha is string => sha !== null && sha !== ""));
  const out = new Map<string, SameFileTake[]>();
  if (wanted.size === 0) return out;
  const bySha = new Map<string, { shot: StudioShot; take: StudioTake }[]>();
  for (const item of project.shots) {
    for (const take of item.takes) {
      const sha = fileOf(take);
      if (sha === null || !wanted.has(sha)) continue;
      const list = bySha.get(sha);
      if (list) list.push({ shot: item, take });
      else bySha.set(sha, [{ shot: item, take }]);
    }
  }
  for (const take of shot.takes) {
    const sha = fileOf(take);
    const peers = (sha === null ? [] : (bySha.get(sha) ?? [])).filter((peer) => peer.take.take_id !== take.take_id);
    if (peers.length === 0) continue;
    out.set(
      take.take_id,
      peers.map((peer) => ({ shotId: peer.shot.shot_id, takeId: peer.take.take_id, shotTitle: peer.shot.title, number: takeNumber(peer.shot, peer.take), sameShot: peer.shot.shot_id === shot.shot_id })),
    );
  }
  return out;
}

/** A summary used for a take that has none of its own: from a take with the same file. */
export interface SharedSummary extends TakeReviewSummary {
  /** The take whose reviews these are; absent for the take's own reviews. */
  sharedFrom?: SameFileTake;
}

/** The take's own reviews, else those of the first same-file take that has any (scores follow the file, not the id). */
export function reviewsWithSameFile(summaries: ReadonlyMap<string, TakeReviewSummary>, takeId: string, same: readonly SameFileTake[] | undefined): SharedSummary | null {
  const own = summaries.get(takeId);
  if (own) return own;
  for (const peer of same ?? []) {
    const found = summaries.get(peer.takeId);
    if (found) return { ...found, sharedFrom: peer };
  }
  return null;
}

/** Pick score of a reviewed take: null = not to be suggested (confirmed residue, or no adherence score). */
export function pickScore(summary: TakeReviewSummary): number | null {
  const score = summary.adherence?.score ?? null;
  if (summary.residue === "confirmed" || score === null) return null;
  return summary.residue === "suspect" ? score - SUSPECT_PENALTY : score;
}

export interface TakePick {
  /** Rank of each ranked take (1 = best), by take id. */
  ranks: Map<string, number>;
  /** How many takes are ranked. */
  ranked: number;
  /** pick = this take is the suggestion; reseed = reviewed takes exist and none passes; null = nothing to say. */
  suggestion: { kind: "pick"; take: StudioTake; score: number; checked: boolean } | { kind: "reseed"; reviewed: number } | null;
}

/** The pick order of the shot's playable takes and the suggestion; `summaryOf` gives a take's (own or shared) reviews. */
export function pickTakes(takes: readonly StudioTake[], summaryOf: (take: StudioTake) => TakeReviewSummary | null): TakePick {
  const scored: { take: StudioTake; score: number; checked: boolean }[] = [];
  let reviewed = 0;
  for (const take of takes) {
    const summary = summaryOf(take);
    if (!summary || (summary.adherence === null && summary.residue === "unchecked")) continue;
    reviewed += 1;
    const score = pickScore(summary);
    if (score !== null) scored.push({ take, score, checked: summary.residue !== "unchecked" });
  }
  scored.sort((a, b) => Number(b.checked) - Number(a.checked) || b.score - a.score);
  const ranks = new Map(scored.map((item, index) => [item.take.take_id, index + 1]));
  const best = scored[0];
  const suggestion =
    best && best.score >= LOW_SCORE ? { kind: "pick" as const, take: best.take, score: best.score, checked: best.checked } : reviewed > 0 ? { kind: "reseed" as const, reviewed } : null;
  return { ranks, ranked: scored.length, suggestion };
}
