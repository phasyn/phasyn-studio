// 比較檢視: several takes of the shot side by side at the same moment, with the original (the shot's first video
// reference, from its clip window's start) first. One clock drives every picture: the scrub bar, ←／→ (one frame),
// Shift＋←／→ (half a second) and Space (play／pause; while playing, a picture that drifts is put back on the first
// take's time). Which takes are shown is a row of toggles above the grid (up to MAX_TILES pictures, the active take and
// the newest ones first). The grid fills the dialog without scrolling: 2 columns up to 4 pictures, 3 above that.
// Motion: the dialog's own entrance; tiles fade in; toggles are pressable chips.
import { Columns3, Pause, Play } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import type { StudioShot, StudioTake } from "@/api/generated/contracts";
import { mediaUrl } from "@/api/http";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { HUD_CHIP } from "@/components/ui/look";
import { cn } from "@/lib/cn";
import { t } from "@/i18n";
import { formatTimecode } from "../../model/frames";
import { activeTake } from "../../model/project";
import { takeNumber } from "../../model/takeDownload";
import { useStudio } from "../../studioContext";
import { takeUrl } from "./media";
import { isPlayable } from "./monitorTakes";

/** Most pictures at once (the original counts). */
const MAX_TILES = 6;
/** While playing, a picture this far (seconds) from the clock is moved back to it. */
const DRIFT = 0.12;

interface Tile {
  key: string;
  label: string;
  url: string;
  /** Seconds into its file at clock 0 (the original's clip window). */
  offset: number;
}

/** The takes shown first: the active one, then the newest. */
function initialTakes(shot: StudioShot, takes: readonly StudioTake[]): string[] {
  const active = activeTake(shot)?.take_id;
  const ordered = [...takes].reverse().sort((a, b) => Number(b.take_id === active) - Number(a.take_id === active));
  return ordered.slice(0, MAX_TILES - 1).map((take) => take.take_id);
}

function useOriginal(shot: StudioShot): Tile | null {
  const { project } = useStudio();
  return useMemo(() => {
    const ref = (shot.references ?? []).find((item) => item.kind === "video");
    const item = ref ? (project.library ?? []).find((entry) => entry.item_id === ref.item_id) : undefined;
    if (!ref || !item) return null;
    return { key: "original", label: t("原片 @{alias}", { alias: ref.alias }), url: mediaUrl(item.file.node_id, item.file.file_id), offset: ref.start_seconds ?? 0 };
  }, [shot.references, project.library]);
}

function CompareTiles({ shot, takes, fps }: { shot: StudioShot; takes: readonly StudioTake[]; fps: number }) {
  const original = useOriginal(shot);
  const [chosen, setChosen] = useState<string[]>(() => initialTakes(shot, takes));
  const [showOriginal, setShowOriginal] = useState(original !== null);
  const [time, setTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const videosRef = useRef(new Map<string, HTMLVideoElement>());
  const id = useId();
  const tiles: Tile[] = [
    ...(original && showOriginal ? [original] : []),
    ...takes.filter((take) => chosen.includes(take.take_id)).flatMap((take) => {
      const url = takeUrl(take);
      return url !== null && url !== "" ? [{ key: take.take_id, label: t("take {number}", { number: takeNumber(shot, take) }), url, offset: 0 }] : [];
    }),
  ];
  // Each take at its own frame rate (an interpolated take has twice the frames at twice the rate)
  const seconds = (take: StudioTake) => {
    const rate = take.asset?.fps ? take.asset.fps.num / take.asset.fps.den : fps;
    return take.frames / (rate > 0 ? rate : fps);
  };
  const duration = Math.max(0.04, ...takes.filter((take) => chosen.includes(take.take_id)).map(seconds));
  const room = MAX_TILES - (original && showOriginal ? 1 : 0);

  const seek = (seconds: number) => {
    const next = Math.min(duration, Math.max(0, seconds));
    setTime(next);
    for (const tile of tiles) {
      const video = videosRef.current.get(tile.key);
      if (video) video.currentTime = next + tile.offset;
    }
  };
  const toggle = () => {
    const next = !playing;
    setPlaying(next);
    for (const tile of tiles) {
      const video = videosRef.current.get(tile.key);
      if (!video) continue;
      if (next) void video.play().catch(() => undefined);
      else video.pause();
    }
  };
  // While playing, the first take's video is the clock; the others follow it
  useEffect(() => {
    if (!playing) return;
    let frame = 0;
    const tick = () => {
      const lead = tiles.find((tile) => tile.key !== "original") ?? tiles[0];
      const master = lead ? videosRef.current.get(lead.key) : undefined;
      if (master && lead) {
        const now = master.currentTime - lead.offset;
        setTime(now);
        for (const tile of tiles) {
          const video = videosRef.current.get(tile.key);
          if (video && video !== master && Math.abs(video.currentTime - tile.offset - now) > DRIFT) video.currentTime = now + tile.offset;
        }
        if (master.ended || now >= duration) {
          setPlaying(false);
          return;
        }
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => { cancelAnimationFrame(frame); };
  });
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target instanceof HTMLInputElement && event.target.type !== "range") return;
    const step = event.shiftKey ? 0.5 : 1 / fps;
    if (event.key === "ArrowLeft") seek(time - step);
    else if (event.key === "ArrowRight") seek(time + step);
    else if (event.key === " ") toggle();
    else return;
    event.preventDefault();
    event.stopPropagation();
  };
  // A phone stacks the pictures (the grid scrolls there); wider screens fill the dialog without scrolling
  const columns = tiles.length <= 1 ? "sm:grid-cols-1" : tiles.length <= 4 ? "sm:grid-cols-2" : "sm:grid-cols-3";
  const rows = tiles.length <= 2 ? "sm:grid-rows-1" : "sm:grid-rows-2";
  return (
    // eslint-disable-next-line jsx-a11y-x/no-static-element-interactions -- The scrub bar and buttons inside are the focusable controls; their keys bubble here so one handler drives the shared clock.
    <div className="grid h-full min-h-0 grid-rows-[auto_minmax(0,1fr)_auto] gap-3" onKeyDown={onKeyDown}>
      <div role="group" aria-label={t("要比較的 take")} className="flex flex-wrap items-center gap-1.5">
        {original ? (
          <ToggleChip pressed={showOriginal} onToggle={() => { setShowOriginal(!showOriginal); }} label={original.label} />
        ) : (
          <span className="text-caption text-fg-tertiary">{t("這個鏡頭沒有參考影片，只比較 take")}</span>
        )}
        {takes.map((take) => {
          const on = chosen.includes(take.take_id);
          const full = !on && chosen.length >= room;
          return (
            <ToggleChip
              key={take.take_id}
              pressed={on}
              disabled={full}
              title={full ? t("一次最多比較 {count} 個畫面", { count: MAX_TILES }) : undefined}
              onToggle={() => { setChosen(on ? chosen.filter((item) => item !== take.take_id) : [...chosen, take.take_id]); }}
              label={t("take {number}", { number: takeNumber(shot, take) })}
            />
          );
        })}
      </div>
      <div className={cn("grid min-h-0 auto-rows-[minmax(12rem,auto)] grid-cols-1 gap-2 overflow-y-auto sm:auto-rows-auto sm:overflow-hidden", columns, rows)}>
        {tiles.map((tile) => (
          <div key={tile.key} className="relative min-h-0 overflow-hidden rounded-lg bg-stage animate-fade-in">
            <video
              ref={(node) => {
                if (node) videosRef.current.set(tile.key, node);
                else videosRef.current.delete(tile.key);
              }}
              src={tile.url}
              muted
              playsInline
              preload="auto"
              onLoadedMetadata={(event) => { event.currentTarget.currentTime = time + tile.offset; }}
              className="size-full object-contain"
            />
            <span className={cn(HUD_CHIP, "pointer-events-none absolute top-2 left-2 text-data")}>{tile.label}</span>
          </div>
        ))}
        {tiles.length === 0 ? <p className="self-center justify-self-center text-data text-fg-tertiary">{t("選一個以上的 take 開始比較")}</p> : null}
      </div>
      <div className="grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-3 gap-y-1 sm:grid-cols-[auto_minmax(0,1fr)_auto]">
        <Button size="sm" variant="secondary" icon={playing ? <Pause aria-hidden /> : <Play aria-hidden />} onClick={toggle} disabled={tiles.length === 0} title={t("播放／暫停（空白鍵）")}>
          {playing ? t("暫停") : t("播放")}
        </Button>
        <input
          id={`${id}-scrub`}
          type="range"
          min={0}
          max={duration}
          step={1 / fps}
          value={Math.min(time, duration)}
          onChange={(event) => { seek(Number(event.target.value)); }}
          aria-label={t("比較的時間點（←／→ 一格，Shift 半秒）")}
          className="w-full accent-brand-cyan"
        />
        <span className="machine col-span-2 text-right text-body text-fg sm:col-span-1">{`${formatTimecode(Math.round(time * fps), fps)} / ${formatTimecode(Math.round(duration * fps), fps)}`}</span>
      </div>
    </div>
  );
}

function ToggleChip({ pressed, disabled = false, title, onToggle, label }: { pressed: boolean; disabled?: boolean; title?: string | undefined; onToggle: () => void; label: string }) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      disabled={disabled}
      title={title}
      onClick={onToggle}
      className={cn(
        "pressable inline-flex h-8 items-center rounded-full border px-3 text-data disabled:opacity-40",
        pressed ? "border-brand-cyan/60 bg-brand-soft text-fg" : "border-line-subtle bg-canvas text-fg-secondary hover:border-line-strong hover:text-fg",
      )}
    >
      {label}
    </button>
  );
}

/** The strip's 比較檢視 button and its dialog; disabled until the shot has two playable takes. */
export function CompareGridButton({ shot }: { shot: StudioShot }) {
  const { project } = useStudio();
  const [open, setOpen] = useState(false);
  const takes = shot.takes.filter(isPlayable);
  const fps = project.format.fps.num / project.format.fps.den;
  const blocked = takes.length < 2 ? t("至少要有兩個完成的 take 才能比較") : null;
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button size="icon-sm" variant="secondary" icon={<Columns3 aria-hidden />} disabled={blocked !== null} aria-label={t("比較檢視")} title={`${t("比較檢視")}\n${blocked ?? t("幾個 take 和原片並排，在同一個時間點比較")}`} className="shrink-0" />
      </DialogTrigger>
      <DialogContent className="h-[min(92vh,64rem)] max-h-[92vh] max-w-[min(96vw,110rem)]" onKeyDown={(event) => { event.stopPropagation(); }}>
        <DialogHeader>
          <DialogTitle>{t("比較檢視")}</DialogTitle>
          <DialogDescription>{t("{shot}：所有畫面跟著同一個時間點；原片從它的片段起點開始。", { shot: shot.title })}</DialogDescription>
        </DialogHeader>
        <DialogBody className="min-h-0 overflow-hidden">{open ? <CompareTiles shot={shot} takes={takes} fps={fps} /> : null}</DialogBody>
      </DialogContent>
    </Dialog>
  );
}
