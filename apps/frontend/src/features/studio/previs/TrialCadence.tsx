import { useEffect, useMemo, useRef, useState } from "react";
import { mediaUrl } from "@/api/http";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/controls";
import { t } from "@/i18n";
import { H3_FPS } from "../model/frames";
import { beatRange, measureSpacing, shortestCut, timedFrames, type Beat } from "./cadence";
import { moveDrawingFocus } from "./drawingGrid";
import { startPreview } from "./previewClock";
import type { DrawingSet } from "./trialDrawings";
import type { TrialPreview } from "./TrialDrawingsPanel";

interface Props {
  set: DrawingSet;
  pending: boolean;
  room: number;
  retry: (() => void) | null;
  save: (drawings: DrawingSet) => void;
  preview: (pose: TrialPreview | null) => void;
}

function sample(img: HTMLImageElement) {
  const canvas = document.createElement("canvas");
  canvas.width = 96;
  canvas.height = 54;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  return ctx.getImageData(0, 0, canvas.width, canvas.height).data;
}

export function TrialCadence({ set, pending, room, retry, preview, save }: Props) {
  const { poses, clip } = set;
  const count = clip.asset.frame_count;
  const [samples, setSamples] = useState(() => new Map<number, Uint8ClampedArray>());
  const [failed, setFailed] = useState(false);
  const [duration, setDuration] = useState(String(Math.ceil(count / 2)));
  const [pins, setPins] = useState<Beat[]>([]);
  const [source, setSource] = useState(Math.floor(count / 2));
  const [playing, setPlaying] = useState(false);
  const cancelRef = useRef<(() => void) | null>(null);
  const sectionRef = useRef<HTMLElement>(null);
  useEffect(() => {
    // A closed disclosure keeps its children mounted, including the preview clock.
    const panel = sectionRef.current?.closest("details");
    const stop = () => { cancelRef.current?.(); preview(null); };
    const toggle = () => {
      if (panel?.open === true) return;
      stop();
      setPlaying(false);
    };
    panel?.addEventListener("toggle", toggle);
    return () => { panel?.removeEventListener("toggle", toggle); stop(); };
  }, [preview]);
  const length = Number(duration);
  const spacing = useMemo(() => {
    if (samples.size !== count) return null;
    return measureSpacing(Array.from({ length: count }, (_, i) => samples.get(i) ?? new Uint8ClampedArray()));
  }, [count, samples]);
  const cut = !failed && spacing ? timedFrames(count, length, pins, spacing) : null;
  const range = beatRange(count, length, pins, source);
  const pin = pins.find(p => p.source === source);
  const target = pin?.target ?? cut?.findIndex(i => i === source);
  const blocked = pending || playing;
  const show = (id: number) => {
    const pose = poses[id];
    if (!pose) return;
    const at = cut?.indexOf(id) ?? -1;
    const original = clip.start + id;
    const label = at < 0 ? t("第 {frame} 格", { frame: original }) :
      t("原片 {source} → 短版 {target}", { source: original, target: at });
    preview({ src: mediaUrl(pose.file.node_id, pose.file.file_id), label });
  };
  const load = (frame: number, img: HTMLImageElement) => {
    try {
      const rgb = sample(img);
      if (rgb) setSamples(old => new Map(old).set(frame, rgb));
      else setFailed(true);
    } catch { setFailed(true); }
  };
  const setPin = (value: string) => {
    const next = pins.filter(p => p.source !== source);
    if (value !== "") next.push({ source, target: Number(value) });
    setPins(next.sort((a, b) => a.source - b.source));
  };
  const play = () => {
    cancelRef.current?.();
    if (playing || !cut) { setPlaying(false); preview(null); return; }
    show(0);
    setPlaying(true);
    cancelRef.current = startPreview(0, cut.length - 1, 1000 / H3_FPS, frame => {
      show(cut[frame] ?? 0);
      if (frame === cut.length - 1) setPlaying(false);
    });
  };
  const enough = length <= room;
  return <section ref={sectionRef} className="grid min-w-0 gap-2" aria-label={t("動作對拍")}>
    <p>{t("先選原片姿勢，再指定短版格號。頭尾固定，暗色是略過的格子。")}</p>
    <div className="flex flex-wrap items-end gap-2">
      <label className="grid w-24 gap-1">{t("短版格數")}
        <Input compact type="number" min={shortestCut(count)} max={count} value={duration} disabled={blocked}
          onChange={e => { setDuration(e.target.value); preview(null); }} />
      </label>
      <Button size="sm" variant="secondary" disabled={pending || !cut} onClick={play}>
        {playing ? t("停止試播") : t("試播動作")}</Button>
      <Button size="sm" variant="quiet" disabled={blocked || pins.length === 0}
        onClick={() => { setPins([]); preview(null); }}>{t("清除鎖定")}</Button>
    </div>
    <div className="grid max-h-56 grid-cols-3 gap-1 overflow-y-auto" onPointerLeave={() => { if (!blocked) show(source); }}>
      {poses.map(({ file, frame }) => {
        const selected = frame === source;
        const to = cut?.indexOf(frame) ?? -1;
        const pinned = frame === 0 || frame === count - 1 || pins.some(p => p.source === frame);
        const label = to < 0 ? t("第 {frame} 格", { frame: clip.start + frame }) :
          t("原片 {source} → 短版 {target}", { source: clip.start + frame, target: to });
        return <button key={frame} type="button" disabled={blocked} aria-label={label} aria-pressed={selected}
          className="rounded-md border border-line-subtle p-0.5 tabular-nums aria-pressed:border-action-fg"
          onKeyDown={event => { moveDrawingFocus(event, frame); }}
          onClick={() => { setSource(frame); show(frame); }} onFocus={() => { if (!blocked) show(frame); }}
          onPointerEnter={() => { if (!blocked) show(frame); }}>
          <img alt="" src={mediaUrl(file.node_id, file.file_id)} onLoad={e => { load(frame, e.currentTarget); }}
            onError={() => { setFailed(true); }} className={to < 0 && !selected ? "w-full rounded-sm opacity-40" : "w-full rounded-sm"} />
          {pinned && "★ "}{clip.start + frame}{to >= 0 && <> → {to}</>}
        </button>;
      })}
    </div>
    <label className="grid gap-1">{t("原片第 {source} 格", { source: clip.start + source })}
      <Select compact disabled={blocked || (!range && !pin)} value={pin?.target ?? ""}
        onChange={e => { setPin(e.target.value); preview(null); }}>
        <option value="">{source === 0 || source === count - 1 ? t("頭尾固定") :
          (target !== undefined && target >= 0 ? t("自動放在第 {frame} 格", { frame: target }) : t("自動略過"))}</option>
        {range && Array.from({ length: range.max - range.min + 1 }, (_, i) => range.min + i).map(i =>
          <option key={i} value={i}>{t("鎖定在第 {frame} 格", { frame: i })}</option>)}
        {pin && (!range || pin.target < range.min || pin.target > range.max) &&
          <option value={pin.target}>{t("鎖定在第 {frame} 格", { frame: pin.target })}</option>}
      </Select>
    </label>
    {pins.length > 0 && <div className="flex flex-wrap gap-1">
      {pins.map(b => <Button key={b.source} size="sm" variant="secondary" disabled={blocked}
        onClick={() => { setSource(b.source); show(b.source); }}>★ {clip.start + b.source} → {b.target}</Button>)}
    </div>}
    {failed ? <>
      <p role="alert">{t("無法比對全部原畫，請重新擷取。")}</p>
      <Button size="sm" variant="secondary" disabled={blocked || !retry}
        onClick={() => { retry?.(); }}>{t("擷取 {count} 張", { count })}</Button>
    </> :
      !spacing ? <p role="status">{t("正在比對動作…")}</p> :
      !cut ? <p role="alert">{t("請選 {min} 至 {max} 格，或調整鎖定位置。", { min: shortestCut(count), max: count })}</p> :
      !enough ? <p role="alert">{t("素材庫空間不足，請少選幾張。")}</p> : null}
    <Button size="sm" disabled={blocked || failed || !cut || !enough}
      onClick={() => { if (cut) save({ ...set, poses: poses.filter(p => cut.includes(p.frame)), beats: pins }); }}>
      {t("保存短版原畫")}</Button>
    <p className="text-fg-secondary">{t("短版只排畫面，原片和聲音都保留。")}</p>
  </section>;
}
