import { useRef, useState, type PointerEvent } from "react";
import { mediaUrl } from "@/api/http";
import { Button } from "@/components/ui/button";
import { t } from "@/i18n";
import { matchBeat, SAMPLE_HEIGHT, SAMPLE_WIDTH, WHOLE, type Match, type Region } from "./beatMatch";
import type { DrawingSet } from "./trialDrawings";
import { useComparisonSamples, type Pair } from "./useComparisonSamples";

function describe(match: Match, offset: number) {
  const frame = match.start + offset;
  if (match.result === "edge") return t("首尾姿勢只供逐格對照。");
  if (match.result === "noMotion") return t("這裡的動作不明顯，試著框住移動的部位。");
  if (match.result === "uncertain" || match.candidate === null) return t("比對結果不一致，請逐格確認。");
  const change = match.candidate - match.start;
  if (change === 0) return t("姿勢從第 {frame} 格開始，試拍估計同格到位。", { frame });
  return change > 0 ? t("姿勢從第 {frame} 格開始，試拍估計晚 {count} 格。", { frame, count: change }) :
    t("姿勢從第 {frame} 格開始，試拍估計早 {count} 格。", { frame, count: -change });
}

interface Selection { region: Region; select?: (region: Region) => void }

function point(e: PointerEvent<HTMLDivElement>) {
  const box = e.currentTarget.getBoundingClientRect();
  const scale = (v: number, size: number) => Math.round(Math.max(0, Math.min(1, v)) * size);
  return { x: scale((e.clientX - box.left) / box.width, SAMPLE_WIDTH), y: scale((e.clientY - box.top) / box.height, SAMPLE_HEIGHT) };
}

function Picture({ set, frame, title, region, select }: Selection & { set: DrawingSet; frame: number; title: string }) {
  const dragRef = useRef<{ x: number; y: number; id: number } | null>(null);
  const pose = set.poses[frame];
  if (!pose) return null;
  const label = t("{title} · 第 {frame} 格", { title, frame: frame + set.clip.start });
  const { width, height } = set.clip.asset;
  const move = (e: PointerEvent<HTMLDivElement>) => {
    const start = dragRef.current;
    if (!select || start?.id !== e.pointerId) return;
    const { x, y } = point(e);
    const left = Math.min(start.x, x), top = Math.min(start.y, y);
    const right = Math.max(start.x, x), bottom = Math.max(start.y, y);
    if (right - left >= 8 && bottom - top >= 8) select({ left, top, right, bottom });
  };
  return <figure className="min-w-0 space-y-2">
    <figcaption className="font-medium tabular-nums">{label}</figcaption>
    <div className="grid place-items-center overflow-hidden rounded-md bg-sunken">
      <div className={select ? "relative w-full cursor-crosshair touch-none select-none" : "relative w-full"}
        style={{ maxWidth: String(42 * width / height) + "dvh", aspectRatio: String(width) + "/" + String(height) }}
        onPointerDown={e => {
          if (!select || !e.isPrimary || e.button !== 0) return;
          e.currentTarget.setPointerCapture(e.pointerId);
          dragRef.current = { ...point(e), id: e.pointerId };
        }}
        onPointerMove={move}
        onPointerUp={e => { move(e); if (dragRef.current?.id === e.pointerId) dragRef.current = null; }}
        onLostPointerCapture={e => { if (dragRef.current?.id === e.pointerId) dragRef.current = null; }}>
        <img className="block size-full" alt={label} key={pose.file.file_id}
          src={mediaUrl(pose.file.node_id, pose.file.file_id)} draggable={false} />
        {region !== WHOLE && <span className="pointer-events-none absolute border-2 border-white ring-1 ring-black"
          style={{ left: String(region.left / SAMPLE_WIDTH * 100) + "%", top: String(region.top / SAMPLE_HEIGHT * 100) + "%",
            width: String((region.right - region.left) / SAMPLE_WIDTH * 100) + "%",
            height: String((region.bottom - region.top) / SAMPLE_HEIGHT * 100) + "%" }} />}
      </div>
    </div>
  </figure>;
}

export function MatchViewer({ pair }: { pair: Pair }) {
  const { trial, board } = pair;
  const { start, asset } = trial.clip;
  const count = asset.frame_count;
  const [frame, setFrame] = useState(0);
  const [region, setRegion] = useState(WHOLE);
  const [match, setMatch] = useState<Match | null>(null);
  const [aligned, setAligned] = useState(false);
  const samples = useComparisonSamples(pair);
  const candidate = match?.result === "estimate" ? match.candidate : null;
  const seek = (next: number) => { setAligned(false); setMatch(null); setFrame(next); };
  const select = (area: Region) => { setAligned(false); setMatch(null); setRegion(area); };
  const presets: [string, number][] = [[t("左側"), 0], [t("中央"), 48], [t("右側"), 96]];
  return <div className="space-y-4">
    <div className="grid gap-3 sm:grid-cols-2">
      <Picture set={board} frame={frame} title={t("拍攝時的分鏡")} region={region} select={select} />
      <Picture set={trial} frame={aligned && candidate !== null ? candidate : frame} title={t("有聲試拍")} region={region} />
    </div>
    <div className="flex items-center gap-2">
      <Button size="sm" variant="secondary" disabled={frame === 0} onClick={() => { seek(frame - 1); }}>{t("上一格")}</Button>
      <input type="range" className="min-w-0 flex-1" min={start} max={start + count - 1} step={1} value={start + frame}
        aria-label={t("對照影格")} onChange={e => { seek(e.target.valueAsNumber - start); }} />
      <Button size="sm" variant="secondary" disabled={frame === count - 1} onClick={() => { seek(frame + 1); }}>{t("下一格")}</Button>
    </div>
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-fg-secondary">{t("在分鏡上拖曳框選，或選範圍")}</span>
      <Button size="sm" variant="secondary" aria-pressed={region === WHOLE} onClick={() => { select(WHOLE); }}>{t("全畫面")}</Button>
      {presets.map(([label, left]) => <Button key={label} size="sm" variant="secondary"
        aria-pressed={region.left === left && region.right === left + 96 && region.top === 0 && region.bottom === SAMPLE_HEIGHT}
        onClick={() => { select({ ...WHOLE, left, right: left + 96 }); }}>{label}</Button>)}
    </div>
    <div className="flex flex-wrap items-center gap-3 rounded-md bg-sunken p-3">
      <Button size="sm" disabled={!samples.data} onClick={() => {
        if (samples.data) { setAligned(false); setMatch(matchBeat(samples.data, frame, region)); }
      }}>{t("檢查這個姿勢")}</Button>
      <p role="status" className="tabular-nums">{samples.isPending ? t("正在讀取姿勢…") : match ? describe(match, start) : null}</p>
      {candidate !== null && candidate !== frame &&
        <Button size="sm" variant="secondary" onClick={() => { setAligned(!aligned); }}>
          {aligned ? t("回到同一格") : t("看試拍第 {frame} 格", { frame: start + candidate })}
        </Button>}
      {samples.isError && <>
        <span role="alert">{t("無法讀取完整的影格，請重新載入。")}</span>
        <Button size="sm" variant="secondary" onClick={() => { void samples.refetch(); }}>{t("重新載入")}</Button>
      </>}
    </div>
  </div>;
}
