import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { uploadBlob } from "@/api/files";
import type { StudioPrevis, StudioShot } from "@/api/generated/contracts";
import { mediaUrl } from "@/api/http";
import { usePipelines } from "@/api/pipelines";
import { useCreateRun, useRun, useRunList } from "@/api/runs";
import { fetchProject } from "@/api/studioProjects";
import type { RunRequestBody } from "@/api/types";
import { runPath } from "@/app/paths";
import { AssetVideo } from "@/components/common/AssetMedia";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/controls";
import { t } from "@/i18n";
import { errorText } from "@/lib/errors";
import { publishedMedia } from "../model/runMedia";
import { randomSeed, RANDOM_SEED } from "../model/project";
import { useStudio } from "../studioContext";
import { captureFrames, audioOffsetIssue, rangeIssue, sourceHeader } from "./animaticBundle";
import { animaticRoutes, withFinish } from "./animaticRoutes";
import { animaticJob, type AnimaticJob } from "./animaticHistory";
import { ExposureCanvas } from "./CutPreview";
import type { PrevisPainter } from "./spacePainter";
import { sameTrialShot, trialIssue, trialPipeline, TRIAL_LENGTHS } from "./soundTrial";
import { trialClip, type DrawingSet } from "./trialDrawings";
import { TrialCompare } from "./TrialCompare";
import { boardForTrial } from "./trialSources";
import { TrialDrawingsPanel, type TrialPreview } from "./TrialDrawingsPanel";

interface Props {
  shot: StudioShot;
  scene: StudioPrevis;
  images: Map<string, HTMLImageElement>;
  painter: PrevisPainter;
  depth: boolean;
  blocked: boolean;
  visible: boolean;
  seek: (frame: number) => void;
  onSaved: (drawings: DrawingSet) => void;
  preview: (pose: TrialPreview | null) => void;
}

export function AnimaticExport({ shot, scene, painter, depth, images, blocked, visible, seek, onSaved, preview }: Props) {
  const { project, catalog, flush, runTimelineCommands, runBlockedReason } = useStudio();
  const graphs = usePipelines();
  const create = useCreateRun();
  const allRoutes = animaticRoutes(graphs.data?.items ?? [], catalog);
  const [sound, setSound] = useState(false);
  const routes = allRoutes.filter(r => (r.trial !== null) === sound);
  const [previewPipeline, setPreviewPipeline] = useState("");
  const [trialPipelineId, setTrialPipelineId] = useState("");
  const pipeline = sound ? trialPipelineId : previewPipeline;
  const route = pipeline === "" ? routes[0] : routes.find(r => r.pipe.pipeline_id === pipeline);
  const [strength, setStrength] = useState<number | null>(null);
  const [endpoints, setEndpoints] = useState(false);
  const [finishChoices, setFinishChoices] = useState(() => new Map<string, boolean>());
  const [smoothChoices, setSmoothChoices] = useState(() => new Map<string, boolean>());
  const finish = route?.finish;
  const useFinish = route !== undefined && finish?.available === true && !depth &&
    (finishChoices.get(route.pipe.pipeline_id) ?? finish.enabled);
  const smooth = route !== undefined && useFinish && finish.smooth !== undefined &&
    (smoothChoices.get(route.pipe.pipeline_id) ?? finish.smooth);
  const amount = strength ?? route?.trial?.strength ?? 0.65;
  const [previewRange, setPreviewRange] = useState({ start: "0", end: String(shot.frames) });
  const [trialRange, setTrialRange] = useState<typeof previewRange | null>(null);
  const { start, end } = sound && trialRange ? trialRange : previewRange;
  const setRange = sound ? setTrialRange : setPreviewRange;
  const [audioId, setAudioId] = useState("");
  const [offset, setOffset] = useState("0");
  const tracks = (project.library ?? []).filter(item => item.kind === "audio");
  const track = route?.audio ? tracks.find(i => i.item_id === audioId) : undefined;
  const first = start.trim() === "" ? NaN : Number(start);
  const last = end.trim() === "" ? NaN : Number(end);
  const sample = offset.trim() === "" ? NaN : Number(offset);
  const issue = rangeIssue(first, last, shot, project.format) ??
    (sound ? trialIssue(project.format, last - first, depth, shot.prompt) : null) ?? audioOffsetIssue(track, sample) ??
    (route?.audio?.required === true && !track ? t("此流程需要臨時音軌。") : null);
  const records = useRunList(25, "include", { project_id: project.project_id, shot_id: shot.shot_id, operation_kind: "animatic" }, "summary");
  const history = records.data?.pages.flatMap(page => page.items.flatMap(item => {
    const match = animaticJob(item, project.project_id, shot.shot_id);
    return match ? [match] : [];
  })) ?? [];
  const [selectedJob, setSelectedJob] = useState<AnimaticJob | null>(null);
  const job = history.find(item => item.id === selectedJob?.id) ?? selectedJob ?? history[0];
  const run = useRun(job?.id ?? null);
  const result = run.data ? publishedMedia(run.data).find(m => m.port === job?.port && m.kind === "video") : undefined;
  const clip = result && run.data ? trialClip(run.data, result.port, project.project_id, shot.shot_id) : null;
  const board = clip && run.data ? boardForTrial(run.data, clip) : null;
  const collected = (project.library ?? []).some(item => item.file.sha256 === result?.file.sha256);
  const [pending, setPending] = useState<string | null>(null);
  const [collecting, setCollecting] = useState(false);
  const [error, setError] = useState("");
  const activeRef = useRef<AbortController | null>(null);
  useEffect(() => () => { activeRef.current?.abort(); }, []);

  async function render() {
    if (!route || activeRef.current || issue !== null || blocked) return;
    const ctl = new AbortController();
    activeRef.current = ctl;
    setError("");
    setPending(t("正在準備預演…"));
    try {
      await flush();
      const saved = await fetchProject(project.project_id, ctl.signal);
      const header = sourceHeader(project, saved, shot, scene, first, last, depth, track, sample);
      const trial = route.trial;
      if (trial && !sameTrialShot(saved.shots.find(s => s.shot_id === shot.shot_id), shot)) {
        throw new Error(t("試拍提示詞或種子已變更，請重新確認。"));
      }
      const seed = trial && shot.seed === RANDOM_SEED ? randomSeed() : shot.seed;
      const styled = withFinish(route.pipe, route.finish, useFinish, smooth);
      const plan = trial ? trialPipeline(styled, trial, saved.format, last - first, seed, endpoints ? "endpoints" : amount) : styled;
      const capture = await captureFrames(painter, header, images, ctl.signal, n => {
        setPending(t("正在繪製預演 {done}/{total}", { done: n, total: last - first }));
      });
      const inputs: RunRequestBody["inputs"] = {};
      if (trial) inputs[trial.prompt] = { type_id: "text.prompt.v1", value: shot.prompt };
      try {
        setPending(t("正在上傳預演影格…"));
        const file = await uploadBlob(capture.blob, "application/octet-stream", ctl.signal);
        inputs[route.frames] = { type_id: "media.previs-frames.v1", file };
      } finally { await capture.dispose(); }
      ctl.signal.throwIfAborted();
      if (route.audio && track) inputs[route.audio.name] = { type_id: "media.audio.v1", file: track.file };
      const mode = endpoints ? t("只定首尾") : t("分鏡引導 {value}%", { value: Math.round(amount * 100) });
      const label = trial ?
        t("{shot} · 有聲試拍 [{start}, {end}) · {mode} · 種子 {seed}", { shot: shot.title.slice(0, 90), start: first, end: last, mode, seed }) :
        t("{shot} · 預演 [{start}, {end})", { shot: shot.title.slice(0, 110), start: first, end: last });
      setPending(t("正在送出預演編碼…"));
      const created = await create.mutateAsync({ pipeline: plan, inputs, label, origin: {
        studio_work: { project_id: saved.project_id, shot_id: shot.shot_id, operation_kind: "animatic" },
        note: JSON.stringify({ project_id: saved.project_id, revision: saved.revision, shot_id: shot.shot_id, start: first, end: last,
          output: route.port, ...(finish ? { cel_finish: useFinish } : {}),
          ...(finish?.smooth !== undefined ? { cel_smooth: smooth } : {}),
          ...(trial ? { seed, ...(endpoints ? { endpoints_only: true } : { board_strength: amount }) } : {}) }),
      } });
      setSelectedJob({ id: created.run_id, port: route.port, label });
    } catch (cause) {
      if (!ctl.signal.aborted) setError(errorText(cause));
    } finally { activeRef.current = null; setPending(null); }
  }
  async function collect() {
    if (!job || !result || collecting || collected) return;
    setCollecting(true);
    try { await runTimelineCommands([{ op: "collect_output", name: job.label, run_id: job.id, output_key: result.port,
      expected_source_sha256: result.file.sha256 }]); }
    catch (cause) { setError(errorText(cause)); }
    finally { setCollecting(false); }
  }
  return <section className="grid gap-2 rounded-md border border-line-subtle p-3">
    <div className="flex flex-wrap items-center gap-3">
      <h3 className="text-data font-semibold">{t("動態預演")}</h3>
      <label className="flex items-center gap-2 text-caption">
        <input type="checkbox" disabled={pending !== null} checked={sound} onChange={e => {
          const on = e.currentTarget.checked;
          setSound(on);
          setError("");
          if (on && trialRange === null) {
            // Seed the first trial from the preview. From then on each mode owns both endpoints.
            const shortest = Math.min(...TRIAL_LENGTHS);
            const shorten = Number.isInteger(first) && first >= 0 && first + shortest <= shot.frames && !TRIAL_LENGTHS.includes(last - first);
            setTrialRange({ start, end: shorten ? String(first + shortest) : end });
          }
        }} />{t("H3 有聲試拍")}
      </label>
    </div>
    <div className="flex flex-wrap gap-2 text-caption">
      <label>{t("起始影格")}<Input compact type="number" min={0} max={shot.frames - 1} value={start} onChange={e => { setRange({ start: e.target.value, end }); }} /></label>
      <label>{t("結束影格（不含）")}<Input compact type="number" min={1} max={shot.frames} value={end} onChange={e => { setRange({ start, end: e.target.value }); }} /></label>
      <span className="self-end">{project.format.fps.num}/{project.format.fps.den} fps</span>
    </div>
    {sound && <div className="grid gap-2 text-caption">
      <div className="flex flex-wrap items-center gap-2">
        {TRIAL_LENGTHS.map(n => <Button key={n} size="sm" aria-pressed={last - first === n}
          disabled={!Number.isInteger(first) || first < 0 || first + n > shot.frames}
          onClick={() => { setTrialRange({ start, end: String(first + n) }); }}>{t("{count} 格", { count: n })}</Button>)}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={endpoints} disabled={pending !== null}
            onChange={e => { setEndpoints(e.currentTarget.checked); }} />{t("只定首尾")}
        </label>
        {!endpoints && <label className="flex flex-wrap items-center gap-2">
          {t("分鏡引導")} · {Math.round(amount * 100)}%
          <input type="range" min={1} max={100} step={1} value={Math.round(amount * 100)}
            onChange={e => { setStrength(e.currentTarget.valueAsNumber / 100); }} />
        </label>}
      </div>
      {endpoints && visible && !blocked && issue === null && <div className="grid grid-cols-2 gap-2">
        {[first, last - 1].map(frame => {
          const title = frame === first ? t("首格原畫 · {frame}", { frame }) : t("尾格原畫 · {frame}", { frame });
          return <button key={frame} type="button" aria-label={title} onClick={() => { seek(frame); }}
            className="grid min-w-0 gap-1 rounded-md bg-sunken p-1 hover:text-action-fg">
            <ExposureCanvas painter={painter} scene={scene} frame={frame} images={images} label={title} />
            {title}
          </button>;
        })}
      </div>}
      {endpoints && <p className="text-fg-secondary">{t("讓角色在首尾之間自由跑動。中間原畫仍可預演，試拍時不會指定碰肩等動作的時間。")}</p>}
      <p className="text-fg-secondary">{t("使用鏡頭提示詞和這段分鏡生成有聲短片，會使用 GPU。試拍不會取代已選版本。")}</p>
      {shot.prompt.trim() !== "" && <details><summary>{t("查看試拍提示詞")}</summary>
        <p className="whitespace-pre-wrap break-words">{shot.prompt}</p></details>}
    </div>}
    {(routes.length > 1 || (routes.length > 0 && !route)) && <label>{t("預演編碼流程")}<Select compact value={route?.pipe.pipeline_id ?? ""} onChange={e => {
      if (sound) { setTrialPipelineId(e.target.value); setStrength(null); }
      else setPreviewPipeline(e.target.value);
    }}>
      {!route && <option disabled value="">{t("請重新選擇流程")}</option>}
      {routes.map(r => <option key={r.pipe.pipeline_id} value={r.pipe.pipeline_id}>{r.pipe.label}</option>)}</Select></label>}
    {route && finish && !depth && <div className="grid gap-1 text-caption">
      <label className="flex items-center gap-2">
        <input type="checkbox" disabled={pending !== null || !finish.available} checked={useFinish}
          onChange={e => {
            const on = e.currentTarget.checked;
            setFinishChoices(current => new Map(current).set(route.pipe.pipeline_id, on));
          }} />
        {t("柔化分鏡背景")}
      </label>
      <p className="text-fg-secondary">{finish.available
        ? t("保護人物輪廓，減少背景碎點。人物辨識不清時，整鏡保留原畫。")
        : t("這個節點尚未設定人物遮罩，將使用原畫。")}</p>
      {useFinish && finish.smooth !== undefined && <div className="grid gap-1 pl-4">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={smooth} disabled={pending !== null}
            onChange={e => {
              const on = e.currentTarget.checked;
              setSmoothChoices(current => new Map(current).set(route.pipe.pipeline_id, on));
            }} />
          {t("減少色面顆粒")}
        </label>
        <p className="text-fg-secondary">{t("讓膚色、衣服和背景更平滑。逐格保留線條，不混合前後格。")}</p>
      </div>}
    </div>}
    {route?.audio && <label className="text-caption">{t("臨時音軌")}<Select compact value={audioId} onChange={e => { setAudioId(e.target.value); }}>
      <option value="">{t("無音軌")}</option>{tracks.map(item => <option key={item.item_id} value={item.item_id}>{item.name}</option>)}</Select></label>}
    {track && <label className="text-caption">{t("來源音訊起始取樣（48 kHz，尾段不足時補靜音）")}
      <Input compact type="number" min={0} step={1} value={offset} onChange={e => { setOffset(e.target.value); }} /></label>}
    <div className="flex flex-wrap items-center gap-2">
      <Button size="sm" disabled={blocked || !route || issue !== null || pending !== null || runBlockedReason !== null}
        onClick={() => { void render(); }}>{sound ? t("開始有聲試拍") : t("產生預演影片")}</Button>
      {pending !== null && !create.isPending && <Button size="sm" onClick={() => { activeRef.current?.abort(); }}>{t("取消")}</Button>}
    </div>
    {pending !== null && <p role="status">{pending}</p>}
    {!route && routes.length === 0 && <p role="status">{sound ?
      t("請匯入 previs-fl2va-local，並確認預演、H3 與音畫合成元件都已就緒。") :
      t("請啟動預演編碼元件並匯入 previs-animatic 流程。")}</p>}
    {issue !== null && <p role="status">{issue}</p>}
    {runBlockedReason !== null && <p role="status">{runBlockedReason}</p>}
    {history.length > 0 && <label className="text-caption">{t("此鏡頭的預演紀錄")}
      <Select compact value={job?.id ?? ""} onChange={event => { setSelectedJob(history.find(item => item.id === event.target.value) ?? null); }}>
        {selectedJob && !history.some(item => item.id === selectedJob.id) && <option value={selectedJob.id}>{selectedJob.label}</option>}
        {history.map(item => <option key={item.id} value={item.id}>{item.label} · {item.id.slice(0, 8)}</option>)}
      </Select></label>}
    {records.hasNextPage && <Button size="sm" variant="quiet" disabled={records.isFetchingNextPage} onClick={() => { void records.fetchNextPage(); }}>
      {t("讀取較早的執行紀錄")}</Button>}
    {records.isError && <p role="alert">{errorText(records.error)}</p>}
    {job && <div className="flex flex-wrap items-center gap-2"><Link className="text-action-fg underline" to={runPath(job.id)}>{job.label}</Link>
      {run.data && <StatusBadge kind="run" value={run.data.state} />}</div>}
    {result && <><AssetVideo controls preload="metadata" className="max-h-60 w-full" src={mediaUrl(result.file.node_id, result.file.file_id)} />
      <Button size="sm" disabled={collected || collecting} onClick={() => { void collect(); }}>{collected ? t("已加入素材庫") : t("將預演影片加入素材庫")}</Button></>}
    {clip && board && <TrialCompare key={`compare-${clip.id}`} clip={clip} board={board} />}
    {clip && <TrialDrawingsPanel key={clip.id} clip={clip} onSaved={onSaved} preview={preview} />}
    {(error !== "" || run.isError) && <p role="alert" className="text-warning">{error || errorText(run.error)}</p>}
  </section>;
}
