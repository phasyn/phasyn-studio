import { useEffect, useRef, useState } from "react";
import type { StudioPrevis, StudioShot } from "@/api/generated/contracts";
import { mediaUrl } from "@/api/http";
import { useCreateRun, useRun } from "@/api/runs";
import { Button } from "@/components/ui/button";
import { t } from "@/i18n";
import { errorText } from "@/lib/errors";
import { MAX_LIBRARY_ITEMS, MAX_SHOTS } from "../model/project";
import { useStudio } from "../studioContext";
import { moveDrawingFocus } from "./drawingGrid";
import { drawingDraft, fitsTrial, replaceMiddle } from "./drawingTake";
import { TrialCadence } from "./TrialCadence";
import {
  collectDrawings, drawingRequest, frameReader, readDrawings, sampleEvery, savedDrawings,
  type DrawingSet, type TrialClip,
} from "./trialDrawings";

export interface TrialPreview { src: string; label: string }
interface Props {
  clip: TrialClip;
  onSaved: (drawings: DrawingSet) => void;
  preview: (pose: TrialPreview | null) => void;
}

export function TrialDrawingsPanel({ clip, onSaved, preview }: Props) {
  const { project, catalog, runTimelineCommands, runBlockedReason } = useStudio();
  const reader = frameReader(catalog, clip.asset.file);
  const create = useCreateRun();
  const result = useRun(create.data?.run_id ?? null);
  const [stride, setStride] = useState(2);
  const [submitted, setSubmitted] = useState<number[]>([]);
  const [omit, setOmit] = useState<number[]>([]);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState("");
  const choicesRef = useRef<HTMLDivElement>(null);
  const count = clip.asset.frame_count;
  const timed = stride === 0;
  const indices = sampleEvery(count, timed ? 1 : stride);
  const pending = saving || create.isPending || (Boolean(create.data) && result.isPending) || result.data?.state === "running";
  const set = result.data && submitted.length > 0 ? readDrawings(result.data, clip, submitted) : null;
  const selected = set?.poses.filter(p => !omit.includes(p.frame)) ?? [];
  const ready = set?.run;
  useEffect(() => {
    if (ready !== undefined) choicesRef.current?.scrollIntoView({ block: "nearest" });
    return () => { preview(null); };
  }, [ready, preview]);
  const room = MAX_LIBRARY_ITEMS - (project.library?.length ?? 0);
  const full = selected.length > room;
  const failure = create.error ?? result.error ?? result.data?.error;
  const error = problem || (failure ? errorText(failure) :
    (result.data && !pending && !set && submitted.length > 0 ? t("原畫與來源影片不符或擷取未完成，未加入素材庫。") : ""));
  const extract = () => {
    if (!reader || pending || runBlockedReason !== null) return;
    setProblem("");
    setSubmitted(indices);
    setOmit([]);
    create.mutate(drawingRequest(clip, reader, indices));
  };
  const save = async (drawings: DrawingSet) => {
    if (!set || pending || drawings.run !== set.run || drawings.poses.length > room || drawings.poses.length === 0) return;
    setSaving(true);
    setProblem("");
    try {
      await runTimelineCommands(collectDrawings(drawings));
      onSaved(drawings);
    } catch (cause) { setProblem(errorText(cause)); }
    finally { setSaving(false); }
  };
  return <details className="rounded-md bg-sunken p-2 text-caption"
    onToggle={event => { if (!event.currentTarget.open) preview(null); }}>
    <summary className="cursor-pointer font-semibold">{t("把試拍拆回原畫")}</summary>
    <div className="mt-2 grid gap-2">
      <p>{timed ? t("逐格取回試拍，鎖定碰肩、落地或轉身的時間。") :
        t("取出原尺寸圖片，保留有聲短片。點圖可略過中間姿勢。")}</p>
      <div className="flex flex-wrap gap-1">
        {[1, 2, 3, 4, 0].map(n => <Button key={n} size="sm" disabled={pending} aria-pressed={stride === n}
          onClick={() => { if (n !== stride) { setStride(n); setSubmitted([]); setProblem(""); create.reset(); } }}>
          {n === 0 ? t("動作對拍") : n === 1 ? t("每格") : t("每 {n} 格", { n })}</Button>)}
      </div>
      {!set && <Button size="sm" disabled={!reader || runBlockedReason !== null || pending} onClick={extract}>
        {pending && !saving ? t("正在擷取原畫…") : t("擷取 {count} 張", { count: indices.length })}
      </Button>}
      {!reader && <p>{t("需要可用的取影格元件。")}</p>}
      {runBlockedReason !== null && <p>{runBlockedReason}</p>}
      {set && <div className="grid gap-2" ref={choicesRef}>
        {timed ? <TrialCadence key={set.run} set={set} pending={pending} room={room}
          retry={reader && runBlockedReason === null ? extract : null}
          preview={preview} save={drawings => { void save(drawings); }} /> : <>
        <Button size="sm" pending={saving} disabled={pending || full} onClick={() => { void save({ ...set, poses: selected }); }}>
          {t("保存 {count} 張原畫", { count: selected.length })}</Button>
        {full && <p role="alert">{t("素材庫空間不足，請少選幾張。")}</p>}
        <div className="grid max-h-56 grid-cols-3 gap-1 overflow-y-auto" onPointerLeave={() => { preview(null); }}>
          {set.poses.map(({ file, frame }, index) => {
            const label = t("第 {frame} 格", { frame: clip.start + frame });
            const src = mediaUrl(file.node_id, file.file_id);
            const locked = frame === 0 || frame === count - 1;
            const show = () => { preview({ src, label }); };
            return <button type="button" key={frame} disabled={saving} aria-disabled={locked}
              aria-pressed={!omit.includes(frame)} aria-label={label}
              className="rounded-md border border-line-subtle p-0.5 aria-disabled:cursor-default aria-pressed:border-action-fg aria-[pressed=false]:opacity-40"
              onPointerEnter={show} onFocus={show} onBlur={() => { preview(null); }}
              onKeyDown={event => { moveDrawingFocus(event, index); }}
              onClick={() => {
                if (!locked) setOmit(old => old.includes(frame) ? old.filter(i => i !== frame) : [...old, frame]);
              }}>
              <img alt="" src={src} loading="lazy" className="mx-auto max-h-20 rounded-md" />
              {clip.start + frame}
            </button>;
          })}
        </div>
        </>}
      </div>}
      {error && <p role="alert" className="text-warning">{error}</p>}
    </div>
  </details>;
}

interface PlacementProps {
  set: DrawingSet;
  shot: StudioShot;
  apply: (next: StudioPrevis, frame: number) => void;
  dismiss: () => void;
}

export function PlaceDrawings({ set, shot, apply, dismiss }: PlacementProps) {
  const { project, dispatch } = useStudio();
  const [created, setCreated] = useState("");
  const { clip } = set;
  if (clip.shot !== shot.shot_id || clip.project !== project.project_id) return null;
  const track = savedDrawings(project, set);
  const usable = track !== null && fitsTrial(project, clip);
  const next = usable && !set.beats ? replaceMiddle(shot, clip, track) : null;
  return <section className="grid gap-1 rounded-md bg-sunken p-2 text-caption" aria-label={t("試拍原畫")}>
    <p role="status">{created || (usable ? t("已保存 {count} 張原畫。", { count: track.length }) : t("請核對原畫、畫布大小與格率。"))}</p>
    {!created && usable && <p>{next ? t("只重排第 {first} 至 {last} 格之間的原畫，保留兩端與片段外的畫面。", {
      first: clip.start, last: clip.start + clip.asset.frame_count - 1,
    }) : set.beats ? t("短版將存為獨立草稿，保留原來的剪點與聲音。") :
      t("可將整段放進獨立草稿，避免重複套用運鏡。")}</p>}
    <div className="flex flex-wrap gap-2">
      {!created && next && <Button size="sm" onClick={() => { apply(next, clip.start); dismiss(); }}>{t("套用中間原畫")}</Button>}
      {!created && usable && <Button size="sm" variant="secondary" disabled={project.shots.length >= MAX_SHOTS} onClick={() => {
        const draft = drawingDraft(project, shot, clip, track, set.beats);
        dispatch({ type: "addShot", shot: draft, afterShotId: shot.shot_id });
        setCreated(t("已在本鏡後建立「{title}」，草稿暫不參與成片。", { title: draft.title }));
      }}>{t("建立獨立草稿")}</Button>}
      <Button size="sm" variant="secondary" onClick={dismiss}>{t("關閉")}</Button>
    </div>
  </section>;
}
