import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { StudioPrevis, StudioPrevisLayer, StudioPrevisPose, StudioShot } from "@/api/generated/contracts";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/controls";
import { t } from "@/i18n";
import { errorText } from "@/lib/errors";
import { valuesEqual } from "@/lib/json";
import { newLocalId } from "../references/ids";
import { MAX_IMAGE_SOURCES, sourceIds } from "../model/drawings";
import { useStudio } from "../studioContext";
import { createPlayheadStore, usePlayheadFrame, type PlayheadStore } from "../hooks/playhead";
import { NumberField } from "../components/fields";
import { DEFAULT_SCENE, invalidScene, MAX_KEYS, MAX_LAYERS, sample, writeKey } from "./composition";
import { PrevisCanvas, RehearsalCanvas } from "./PrevisCanvas";
import { DrawingStrip } from "./DrawingStrip";
import type { DrawingSet } from "./trialDrawings";
import { PlaceDrawings, type TrialPreview } from "./TrialDrawingsPanel";
import { useLayerImages } from "./useLayerImages";
import { PrevisPainter } from "./spacePainter";
import { SpaceControls } from "./SpaceControls";
import { AnimaticExport } from "./AnimaticExport";
import { PrevisExport } from "./PrevisExport";
import { BlockingPanel } from "./BlockingPanel";
import { CutPreview } from "./CutPreview";
import { cutsInto } from "./cutBlocking";
import { blockingAt, canWrite, recordPin } from "./blocking";
import { retainPins } from "./observations";
import { METRE, rehearsal } from "./stageMotion";
import { startPreview } from "./previewClock";

function Field({
  label,
  value,
  min,
  max,
  disabled,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  disabled?: boolean;
  onChange: (value: number) => void;
}) {
  const id = useId();
  return (
    <fieldset disabled={disabled} className="min-w-0">
      <label className="grid gap-1 text-caption text-fg-secondary" htmlFor={id}>
        {label}
        <NumberField
          id={id}
          value={Math.round(value * 10) / 10}
          min={min}
          max={max}
          onCommit={(v) => {
            if (v !== null) onChange(v);
          }}
        />
      </label>
    </fieldset>
  );
}

export default function PrevisEditor({ shot }: { shot: StudioShot }) {
  const { documentGeneration } = useStudio();
  // Collecting verified outputs replaces the project document. Keep the receipt across that reload.
  const [drawings, setDrawings] = useState<DrawingSet | null>(null);
  return <EditSession key={shot.shot_id + "/" + String(documentGeneration)} shot={shot}
    drawings={drawings} onSaved={setDrawings} />;
}

interface Snapshot { scene: StudioPrevis | undefined; target: string; frame: number }

function LiveFrame({ clock, last, children }: {
  clock: PlayheadStore; last: number; children: (frame: number) => React.ReactNode;
}) {
  return children(Math.min(last, usePlayheadFrame(clock)));
}

function EditSession({ shot, drawings, onSaved }: {
  shot: StudioShot; drawings: DrawingSet | null; onSaved: (value: DrawingSet | null) => void;
}) {
  const { project, dispatch, flush } = useStudio();
  const [painter] = useState(() => new PrevisPainter());
  useEffect(() => () => { painter.dispose(); }, [painter]);
  const scene = shot.previs ?? DEFAULT_SCENE;
  const [before, setBefore] = useState<Snapshot[]>([]);
  const [after, setAfter] = useState<Snapshot[]>([]);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<Snapshot | null>(null);
  const [saveError, setSaveError] = useState("");
  const library = project.library ?? [];
  const [target, setTarget] = useState(() => scene.layers.find(l => (l.drawings?.length ?? 0) > 0)?.id ??
    scene.layers.find(l => l.kind === "image")?.id ?? "camera");
  const [page, setPage] = useState<"layers" | "cuts" | "export">("layers");
  const [actor, setActor] = useState("");
  const output = page === "export";
  const [preview, setPreview] = useState<TrialPreview | null>(null);
  const blocking = page === "cuts";
  const [cutId, setCutId] = useState("");
  const [spatial, setSpatial] = useState(false);
  const cuts = useMemo(() => blocking ? cutsInto(project, shot) : [], [blocking, project, shot]);
  const cut = cuts.find(c => c.id === cutId) ?? cuts[0];
  const [frame, setFrame] = useState(0);
  const [clock] = useState(createPlayheadStore);
  const [playing, setPlaying] = useState(false);
  const animationRef = useRef<(() => void) | null>(null);
  useEffect(() => () => { animationRef.current?.(); }, []);
  const pause = () => {
    animationRef.current?.();
    animationRef.current = null;
    setFrame(clock.getFrame());
    setPlaying(false);
  };
  const seekFrame = (value: number) => {
    pause();
    clock.setFrame(value);
    setFrame(value);
  };
  const [itemId, setItemId] = useState("");
  const [depth, setDepth] = useState(false);
  const lastFrame = shot.frames - 1,
    at = Math.min(lastFrame, frame);
  const { width, height, fps } = project.format;
  const proxy = blocking && spatial ? scene.blocking : undefined;
  const play = () => {
    if (playing) {
      pause();
      return;
    }
    const start = at === lastFrame ? 0 : at;
    const period = 1000 * fps.den / fps.num;
    clock.setFrame(start);
    setPlaying(true);
    animationRef.current = startPreview(start, lastFrame, period, next => {
      clock.setFrame(next);
      if (!blocking || next === lastFrame) setFrame(next);
      if (next === lastFrame) setPlaying(false);
    });
  };
  const layerIndex = scene.layers.findIndex((layer) => layer.id === target);
  const layer = scene.layers[layerIndex];
  const keys = layer?.keys ?? scene.camera,
    pose = sample(keys, at);
  const isKey = keys.some((k) => k.frame === at),
    canKey = isKey || keys.length < MAX_KEYS;
  const { images, problem, loading } = useLayerImages(scene, library);
  const issue = invalidScene(scene) ?? problem ?? (loading ? t("正在讀取預演素材…") : null);
  const now = (): Snapshot => ({ scene: shot.previs, target, frame: Math.min(lastFrame, clock.getFrame()) });
  const update = (previs: StudioPrevis) => {
    if (valuesEqual(shot.previs, previs)) return;
    setBefore([...before.slice(-63), now()]);
    setAfter([]);
    setSaveError("");
    dispatch({ type: "updateShot", shotId: shot.shot_id, patch: { previs: retainPins(scene, previs) } });
  };
  const setStage = (stage: StudioPrevis["blocking"]) => {
    pause();
    const next = { ...scene };
    if (stage) next.blocking = stage;
    else delete next.blocking;
    update(next);
  };
  const selectedActor = scene.blocking?.actors.find(a => a.id === actor) ?? scene.blocking?.actors[0];
  const travel = (redo: boolean) => {
    const goal = (redo ? after : before).at(-1);
    if (!goal) return;
    setBefore(redo ? [...before, now()] : before.slice(0, -1));
    setAfter(redo ? after.slice(0, -1) : [...after, now()]);
    setSaveError("");
    seekFrame(Math.min(lastFrame, goal.frame));
    setTarget(goal.target);
    if (goal.scene) dispatch({ type: "updateShot", shotId: shot.shot_id, patch: { previs: goal.scene } });
    else dispatch({ type: "clearPrevis", shotId: shot.shot_id });
  };
  const save = async () => {
    setSaving(true);
    setSaveError("");
    setSaved(null);
    const snapshot = now();
    try {
      await flush();
      setSaved(snapshot);
    } catch (cause) {
      setSaveError(errorText(cause));
    } finally {
      setSaving(false);
    }
  };
  const layerChange = (patch: Partial<StudioPrevisLayer>) => { update({ ...scene, layers: scene.layers.map((l, i) => (i === layerIndex ? { ...l, ...patch } : l)) }); };
  const setKeys = (next: StudioPrevisPose[]) => {
    if (layer) layerChange({ keys: next });
    else update({ ...scene, camera: next });
  };
  const setPose = (next: StudioPrevisPose) => {
    pause();
    if (canKey) setKeys(writeKey(keys, next));
  };
  const libraryImages = library.filter((i) => i.kind === "image");
  const sources = sourceIds(scene);
  const selectedImage = libraryImages.find((i) => i.item_id === itemId);
  const canAddImage = selectedImage !== undefined && scene.layers.length < MAX_LAYERS &&
    (sources.has(itemId) || sources.size < MAX_IMAGE_SOURCES);
  const add = (kind: StudioPrevisLayer["kind"], fullFrame = false) => {
    if (scene.layers.length >= MAX_LAYERS) return;
    const item = selectedImage;
    if (kind === "image" && !canAddImage) return;
    const id = newLocalId("plane"),
      name =
        kind === "image" ? (item?.name ?? "").slice(0, 80) : kind === "puppet" ? t("立體人偶") : kind === "figure" ? t("角色剪影") : t("色塊");
    const next: StudioPrevisLayer = {
      id,
      name,
      kind,
      item_id: kind === "image" ? itemId : null,
      color: kind === "rectangle" ? "#688aa1" : "#f1bd79",
      keys: [{ frame: 0, x: 50, y: 50, scale: fullFrame ? 100 : kind === "figure" ? 64 : kind === "puppet" ? 76 : 44 }],
    };
    update({ ...scene, projection: kind === "puppet" ? "stage3d" : scene.projection, layers: [...scene.layers, next] });
    setTarget(id);
    if (fullFrame) seekFrame(0);
  };
  const move = (by: number) => {
    const to = layerIndex + by;
    if (!layer || to < 0 || to >= scene.layers.length) return;
    const layers = scene.layers.slice();
    layers.splice(layerIndex, 1);
    layers.splice(to, 0, layer);
    update({ ...scene, layers });
  };
  const remove = () => {
    if (layer) {
      update({ ...scene, layers: scene.layers.filter((l) => l.id !== layer.id) });
      setTarget("camera");
    }
  };
  const editorRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    // A drag can leave focus on the dialog. A drawing action can disable or remove its own button.
    // Recover focus locally after that edit without taking shortcuts from text fields or other dialogs.
    const host = editorRef.current;
    if (!host || (before.length === 0 && after.length === 0) || host.closest('[aria-hidden="true"],[inert]')) return;
    const { activeElement, body } = host.ownerDocument;
    if (activeElement === body || activeElement === host.closest('[role="dialog"]') ||
        (host.contains(activeElement) && activeElement?.matches(":disabled") === true)) {
      host.focus({ preventScroll: true });
    }
  }, [before, after]);
  useEffect(() => {
    const host = editorRef.current;
    if (!host) return;
    const shortcut = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.altKey || !(event.metaKey || event.ctrlKey) || event.isComposing) return;
      if (event.target instanceof HTMLElement && event.target.closest("input:not([type=range]),textarea,select,[contenteditable]")) return;
      const key = event.key.toLowerCase();
      if (key === "z" || key === "y") {
        event.preventDefault();
        travel(event.shiftKey || key === "y");
      }
    };
    host.addEventListener("keydown", shortcut);
    return () => { host.removeEventListener("keydown", shortcut); };
  });
  return (
    <div ref={editorRef} tabIndex={-1} className="grid min-w-0 gap-4 lg:h-[min(74dvh,48rem)] lg:grid-cols-[minmax(0,1fr)_22rem]">
      <div className="grid min-h-0 min-w-0 content-start gap-2 lg:overflow-y-auto lg:pr-1">
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" aria-disabled={before.length === 0} className="aria-disabled:cursor-not-allowed aria-disabled:opacity-50"
            onClick={() => { travel(false); }}>{t("復原")}</Button>
          <Button size="sm" aria-disabled={after.length === 0} className="aria-disabled:cursor-not-allowed aria-disabled:opacity-50"
            onClick={() => { travel(true); }}>{t("重做")}</Button>
          {blocking && scene.blocking && <Button size="sm" aria-pressed={spatial}
            variant={spatial ? "secondary" : "quiet"} onClick={() => { setSpatial(!spatial); }}>
            {spatial ? t("看原畫") : t("立體走位")}
          </Button>}
          <Button size="sm" className="ml-auto" pending={saving} onClick={() => { void save(); }}>
            {saving ? t("儲存中…") : t("儲存分鏡")}
          </Button>
          {saved && valuesEqual(saved.scene, shot.previs) && <span role="status" className="text-caption">{t("已儲存")}</span>}
        </div>
        {saveError !== "" && <p role="alert" className="text-warning">{saveError}</p>}
        <LiveFrame clock={clock} last={lastFrame}>{live => <>
        <div className="relative min-w-0">
        {proxy ? <RehearsalCanvas scene={rehearsal(proxy, live, width / height, fps.num / fps.den)}
          gridUnit={METRE} width={width} height={height} frame={live} /> : <PrevisCanvas
          playing={playing}
          painter={painter}
          scene={scene}
          images={images}
          width={project.format.width}
          height={project.format.height}
          frame={live}
          layerIndex={blocking ? -1 : layerIndex}
          pins={blocking && !playing && scene.layers.length && scene.blocking && selectedActor ? {
            stage: scene.blocking, beat: blockingAt(scene.blocking, live), enabled: canWrite(scene.blocking, live),
            selected: selectedActor.id, label: t("在畫面標記 {name}", { name: selectedActor.name }),
            record: (x, y) => { if (scene.blocking) setStage(recordPin(scene.blocking, live, selectedActor.id, { x, y })); },
          } : undefined}
          depth={!blocking && depth}
          problem={issue}
          canKey={canKey}
          onMove={setPose}
        />}
        {output && !playing && preview && <figure className="pointer-events-none absolute inset-0 rounded-md bg-stage">
          <img key={preview.src} src={preview.src} alt={preview.label} className="size-full rounded-md object-contain"
            onError={() => { setPreview(null); }} />
          <figcaption className="absolute bottom-2 left-2 rounded-md bg-canvas px-2 py-1 text-caption">{t("試拍原畫")} · {preview.label}</figcaption>
        </figure>}
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <Button size="sm" onClick={play}>
            {playing ? t("暫停預演") : t("播放預演")}
          </Button>
          <div className="w-20">
            <Field label={t("預演影格")} value={live} min={0} max={lastFrame} onChange={(v) => { seekFrame(Math.round(v)); }} />
          </div>
          <label className="min-w-32 flex-1 text-caption">
            {t("鏡頭時間（秒）")} · {((live * project.format.fps.den) / project.format.fps.num).toFixed(3)}
            <input
              aria-label={t("預演播放頭")}
              type="range"
              className="block w-full"
              min={0}
              max={lastFrame}
              value={live}
              onChange={(e) => { seekFrame(e.currentTarget.valueAsNumber); }}
            />
          </label>
          <Button size="sm" onClick={() => { seekFrame(0); }}>
            {t("第一格")}
          </Button>
          <Button size="sm" onClick={() => { seekFrame(lastFrame); }}>
            {t("最後一格")}
          </Button>
        </div>
        </>}</LiveFrame>
        {drawings && <PlaceDrawings key={drawings.run} set={drawings} shot={shot} dismiss={() => { onSaved(null); }}
          apply={(next, frame) => {
            update(next);
            seekFrame(frame);
            setTarget(next.layers[0]?.id ?? "camera");
            setPage("layers");
          }} />}
        {proxy && <p className="text-caption text-fg-secondary">{t("人偶只示範路線、朝向和步速，試拍仍使用原畫。")}</p>}
        {cut && <CutPreview cut={cut} shot={shot} painter={painter} />}
        {!blocking && layer?.kind === "image" && (
          <DrawingStrip scene={scene} layer={layer} images={images} at={at} last={lastFrame}
            item={selectedImage?.item_id ?? ""} onSeek={seekFrame}
            onChange={(next, time) => {
              seekFrame(time);
              update({ ...scene, layers: scene.layers.map((old, i) => i === layerIndex ? next : old) });
            }} />
        )}
      </div>
      <div className="grid min-h-0 min-w-0 grid-rows-[auto_minmax(0,1fr)] gap-3">
        <div className="grid grid-cols-[1fr_auto_1fr] gap-1 rounded-lg bg-sunken p-1">
          <Button size="sm" variant={page === "layers" ? "secondary" : "quiet"} aria-pressed={page === "layers"}
            onClick={() => { pause(); setPage("layers"); }}>{t("圖層與機位")}</Button>
          <Button size="sm" variant={blocking ? "secondary" : "quiet"} aria-pressed={blocking}
            onClick={() => { pause(); setPage("cuts"); }}>{t("走位接鏡")}</Button>
          <Button size="sm" variant={output ? "secondary" : "quiet"} aria-pressed={output}
            onClick={() => { pause(); setPage("export"); }}>{t("試拍與輸出")}</Button>
        </div>
        <div className={blocking ? "min-w-0 lg:overflow-y-auto lg:pr-1" : "hidden"}>
          {blocking && <LiveFrame clock={clock} last={lastFrame}>{live =>
            <BlockingPanel project={project} shot={shot} at={live} playing={playing} selected={actor} choose={setActor}
              update={setStage} seek={seekFrame} cut={cut} cuts={cuts} setCutId={setCutId} />}
          </LiveFrame>}
        </div>
        <div className={output ? "grid min-w-0 content-start gap-3 lg:overflow-y-auto lg:pr-1" : "hidden"}>
        <label className="flex items-center gap-2 text-data">
          <input type="checkbox" checked={depth} onChange={(e) => { setDepth(e.target.checked); }} />
          {scene.projection === "stage3d" ? t("鏡頭深度（0.15–14 公尺，近白遠黑）") : t("分層深度（近白遠黑）")}
        </label>
        <PrevisExport
          painter={painter}
          shot={shot}
          scene={scene}
          images={images}
          frame={at}
          depth={depth}
          blocked={Boolean(issue) || !scene.layers.length}
        />
        <AnimaticExport key={shot.shot_id} shot={shot} scene={scene} painter={painter} depth={depth} images={images}
          visible={output} seek={seekFrame} onSaved={onSaved} preview={setPreview}
          blocked={Boolean(issue) || !scene.layers.length} />
      </div>
      <div className={page !== "layers" ? "hidden" : "grid min-w-0 content-start gap-3 lg:overflow-y-auto lg:pr-1"}>
        <label className="grid gap-1 text-caption">
          {t("預演投影")}
          <Select
            compact
            value={scene.projection}
            onChange={(e) => { update({
                ...scene,
                projection: e.target.value === "stage3d" ? "stage3d" : e.target.value === "perspective" ? "perspective" : "orthographic",
              }); }
            }
          >
            <option value="orthographic">{t("平面構圖")}</option>
            <option value="perspective">{t("透視與視差")}</option>
            <option value="stage3d">{t("立體攝影棚")}</option>
          </Select>
        </label>
        <label className="flex items-center justify-between text-caption">
          {t("預演背景色")}
          <input type="color" value={scene.background} onChange={(e) => { update({ ...scene, background: e.target.value }); }} />
        </label>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={scene.layers.length >= MAX_LAYERS} onClick={() => { add("figure"); }}>
            {t("加入角色剪影")}
          </Button>
          <Button size="sm" disabled={scene.layers.length >= MAX_LAYERS} onClick={() => { add("puppet"); }}>
            {t("加入立體人偶")}
          </Button>
          <Button size="sm" disabled={scene.layers.length >= MAX_LAYERS} onClick={() => { add("rectangle"); }}>
            {t("加入色塊")}
          </Button>
        </div>
        <label className="grid gap-1 text-caption">
          {t("素材圖層來源")}
          <Select compact value={itemId} onChange={(e) => { setItemId(e.target.value); }}>
            <option value="">{t("選擇素材庫圖片")}</option>
            {libraryImages.map((i) => (
              <option key={i.item_id} value={i.item_id}>
                {i.name}
              </option>
            ))}
          </Select>
        </label>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={!canAddImage} onClick={() => { add("image", true); }}>
            {t("加入原畫軌")}
          </Button>
          <Button size="sm" disabled={!canAddImage} onClick={() => { add("image"); }}>
            {t("加入圖片圖層")}
          </Button>
        </div>
        <label className="grid gap-1 text-caption">
          {t("編輯相機或圖層（由後至前）")}
          <Select compact value={layer?.id ?? "camera"} onChange={(e) => { setTarget(e.target.value); }}>
            <option value="camera">{t("預演相機")}</option>
            {scene.layers.map((l, i) => (
              <option key={l.id} value={l.id}>
                {i + 1} · {l.name}
              </option>
            ))}
          </Select>
        </label>
        {layer ? (
          <>
            <label className="grid gap-1 text-caption">
              {t("預演圖層名稱")}
              <Input
                compact
                value={layer.name}
                maxLength={80}
                onChange={(e) => {
                  if (e.target.value) layerChange({ name: e.target.value });
                }}
              />
            </label>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" disabled={layerIndex === 0} onClick={() => { move(-1); }}>
                {t("移後一層")}
              </Button>
              <Button size="sm" disabled={layerIndex === scene.layers.length - 1} onClick={() => { move(1); }}>
                {t("移前一層")}
              </Button>
              <Button size="sm" onClick={remove}>
                {t("移除圖層")}
              </Button>
            </div>
            {layer.kind !== "image" ? (
              <label className="flex items-center justify-between text-caption">
                {t("圖層顏色")}
                <input type="color" value={layer.color} onChange={(e) => { layerChange({ color: e.target.value }); }} />
              </label>
            ) : null}
          </>
        ) : null}
        {scene.projection === "stage3d" ? (
          <SpaceControls
            scene={scene}
            index={layerIndex}
            frame={at}
            last={lastFrame}
            seek={seekFrame}
            change={update}
            layerChange={layerChange}
          />
        ) : null}
        {scene.projection !== "stage3d" || layer ? (
          <>
            <div className="grid grid-cols-3 gap-2">
              <Field
                label={t("水平位置 %")}
                value={pose.x}
                min={-100}
                max={200}
                disabled={!canKey}
                onChange={(v) => { setPose({ ...pose, x: v }); }}
              />
              <Field
                label={t("垂直位置 %")}
                value={pose.y}
                min={-100}
                max={200}
                disabled={!canKey}
                onChange={(v) => { setPose({ ...pose, y: v }); }}
              />
              <Field
                label={layer ? t("畫高占比 %") : t("相機倍率 %")}
                value={pose.scale}
                min={1}
                max={400}
                disabled={!canKey}
                onChange={(v) => { setPose({ ...pose, scale: v }); }}
              />
            </div>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" disabled={isKey || !canKey} onClick={() => { setPose(pose); }}>
                {t("新增當前關鍵格")}
              </Button>
              <Button size="sm" disabled={!isKey || keys.length === 1} onClick={() => { setKeys(keys.filter((k) => k.frame !== at)); }}>
                {t("移除當前關鍵格")}
              </Button>
            </div>
            <div className="flex flex-wrap gap-1" aria-label={t("時間關鍵格")}>
              {keys.map((k) => (
                <Button key={k.frame} size="sm" aria-pressed={at === k.frame} disabled={k.frame > lastFrame} onClick={() => { seekFrame(k.frame); }}>
                  {t("第 {frame} 格", { frame: k.frame })}
                </Button>
              ))}
            </div>
          </>
        ) : null}
      </div>
      </div>
    </div>
  );
}
