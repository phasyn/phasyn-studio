import type {
  StudioPrevisBlocking as Stage, StudioPrevisMark as Mark, StudioProject, StudioShot,
} from "@/api/generated/contracts";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/controls";
import { t } from "@/i18n";
import { addActor, canWrite, angle, blockingAt, continueAt, dropActor, initialStage, MAX_CAST,
  moveActor, recordPin, STAGE_COLORS, writeBeat } from "./blocking";
import type { BoardCut } from "./cutBlocking";
import { BlockingReport } from "./BlockingReport";
import { StageMap } from "./StageMap";

interface Props {
  cut: BoardCut | undefined;
  cuts: BoardCut[];
  setCutId: (id: string) => void;
  playing: boolean;
  project: StudioProject;
  shot: StudioShot;
  at: number;
  selected: string;
  choose: (id: string) => void;
  update: (stage: Stage | undefined) => void;
  seek: (frame: number) => void;
}

export function BlockingPanel({ project, shot, at, selected, choose, update, seek, cut, cuts, setCutId, playing }: Props) {
  const prior = cut?.prior.previs?.blocking;
  const stage = shot.previs?.blocking;
  const actor = stage?.actors.find(a => a.id === selected) ?? stage?.actors[0];
  const beat = stage && blockingAt(stage, at);
  const mark = beat?.marks.find(m => m.id === actor?.id);
  const prev = cut && prior ? blockingAt(prior, cut.previousFrame) : undefined;
  const same = !!prior && prior.stage_id === stage?.stage_id;
  const cutRow = cut ? <div className="grid min-w-0 gap-1">
    <label>{t("接自上一鏡")}
      <Select compact value={cut.id} onChange={e => { setCutId(e.target.value); }}>
        {cuts.map(c => <option key={c.id} value={c.id}>{t("{title} · 剪點 {frame}", {
          title: c.prior.title || c.prior.shot_id, frame: c.timelineFrame,
        })}</option>)}
      </Select>
    </label>
    <Button size="sm" onClick={() => { seek(cut.first); }}>{t("看入鏡第 {frame} 格", { frame: cut.first })}</Button>
  </div> : <p className="text-fg-secondary">{t("沒有可直接比對的相鄰剪點，先排這一鏡。")}</p>;

  if (!stage || !beat || !actor || !mark) return <div className="grid gap-3 text-caption">
    {cutRow}
    {cut && prior && <Button variant="primary" onClick={() => {
      update(continueAt(prior, cut.previousFrame, cut.first)); seek(cut.first);
    }}>{t("沿用上一鏡站位")}</Button>}
    <Button onClick={() => { update(initialStage()); }}>{t("建立雙人走位圖")}</Button>
    <p className="text-fg-secondary">{t("先在俯視圖排出兩人的位置，再到畫面點出各自的站位。標記只供檢查，不會出現在影片裡。")}</p>
  </div>;

  const canKey = canWrite(stage, at);
  if (playing) return <div className="grid gap-3 text-caption">
    <div className="flex flex-wrap gap-2">
      {stage.actors.map((a, i) => <span key={a.id} style={{ color: STAGE_COLORS[i] }}>{i + 1} · {a.name}</span>)}
    </div>
    <StageMap stage={stage} current={beat} previous={same ? prev : undefined} active={actor.id} enabled={false} onMove={() => undefined} />
    <p>{t("{name} · 橫向 {x} m · 縱向 {z} m", { name: actor.name, x: mark.x.toFixed(1), z: mark.z.toFixed(1) })}</p>
    <Button size="sm" onClick={() => { seek(at); }}>{t("暫停並調整走位")}</Button>
  </div>;
  const commit = (patch: Partial<Omit<Mark, "id">>) => { update(moveActor(stage, at, actor.id, patch)); };
  const keyHere = stage.keys.some(k => k.frame === at);
  const camera = (view: number) => { update(writeBeat(stage, { ...beat, view_deg: view })); };
  const rename = (raw: string) => {
    const name = raw.trim();
    if (name && name !== actor.name) update({ ...stage, actors: stage.actors.map(a => a.id === actor.id ? { ...a, name } : a) });
  };
  return <div className="grid min-w-0 gap-3 text-caption">
    <div className="flex flex-wrap items-center gap-1">
      {stage.actors.map((a, i) => <Button key={a.id} size="sm" aria-pressed={a.id === actor.id}
        variant={a.id === actor.id ? "secondary" : "quiet"} onClick={() => { choose(a.id); }}>
        <span className="rounded-full px-1.5 font-semibold text-black" style={{ backgroundColor: STAGE_COLORS[i] }}>{i + 1}</span>
        <span className="max-w-28 truncate">{a.name}</span>
      </Button>)}
      <Button size="sm" disabled={stage.actors.length >= MAX_CAST} onClick={() => {
        const next = addActor(stage);
        update(next); choose(next.actors.at(-1)?.id ?? "");
      }}>{t("加角色")}</Button>
    </div>
    <div className="grid gap-1">
      <StageMap stage={stage} current={beat} previous={same ? prev : undefined} active={actor.id}
        enabled={canKey} onMove={(x, z) => { commit({ x, z }); }} />
      <p className="text-fg-secondary">{t("每格一公尺。點地圖移動角色，點畫面記錄實際位置。")}</p>
      <p>{t("{name} · 橫向 {x} m · 縱向 {z} m", { name: actor.name, x: mark.x.toFixed(1), z: mark.z.toFixed(1) })}</p>
    </div>
    <div className="grid gap-2">
      <label className="grid grid-cols-[auto_1fr_3rem] items-center gap-2">
        {t("角色面向")}
        <input type="range" min="-180" max="180" step="5" disabled={!canKey} value={Math.round(mark.facing_deg)}
          onChange={e => { commit({ facing_deg: e.currentTarget.valueAsNumber }); }} />
        <span className="text-end">{Math.round(mark.facing_deg)}°</span>
      </label>
      <label className="grid grid-cols-[auto_1fr_3rem] items-center gap-2">
        {t("機位方向")}
        <input type="range" min="-180" max="180" step="5" disabled={!canKey} value={Math.round(beat.view_deg)}
          onChange={e => { camera(e.currentTarget.valueAsNumber); }} />
        <span className="text-end">{Math.round(beat.view_deg)}°</span>
      </label>
      <div className="flex flex-wrap gap-1">
        <Button size="sm" disabled={!canKey} onClick={() => { camera(angle(beat.view_deg + 180)); }}>{t("反打機位")}</Button>
        <Button size="sm" disabled={!mark.screen} onClick={() => { update(recordPin(stage, at, actor.id, undefined)); }}>
          {t("清除畫面標記")}
        </Button>
      </div>
    </div>
    <BlockingReport cut={cut} stage={stage} current={beat} fps={project.format.fps.num / project.format.fps.den} />
    <div className="flex flex-wrap items-center gap-1">
      {stage.keys.map(k => <Button size="sm" key={k.frame} aria-pressed={at === k.frame} disabled={k.frame >= shot.frames}
        onClick={() => { seek(k.frame); }}>{t("第 {frame} 格", { frame: k.frame })}</Button>)}
      <Button size="sm" disabled={!canKey || keyHere} onClick={() => { update(writeBeat(stage, beat)); }}>{t("記錄此格")}</Button>
      <Button size="sm" disabled={!keyHere || stage.keys.length <= 1}
        onClick={() => { update({ ...stage, keys: stage.keys.filter(k => k.frame !== at) }); }}>{t("移除這格走位")}</Button>
    </div>
    {!canKey && <p className="text-warning">{t("一鏡最多 56 個走位關鍵格。")}</p>}
    {cutRow}
    {cut && same && prev && <Button size="sm" disabled={!canWrite(stage, cut.first)}
      onClick={() => {
        const first = blockingAt(stage, cut.first);
        const marks = first.marks.map(m => {
          const p = prev.marks.find(old => old.id === m.id);
          return p ? { ...m, x: p.x, z: p.z, facing_deg: p.facing_deg } : m;
        });
        update(writeBeat(stage, { ...first, marks })); seek(cut.first);
      }}>{t("入鏡接回上鏡站位")}</Button>}
    <div className="flex items-end gap-1">
      <label className="min-w-0 flex-1">{t("角色名稱")}
        <Input key={actor.id + actor.name} compact maxLength={40} defaultValue={actor.name}
          onBlur={e => { rename(e.currentTarget.value); e.currentTarget.value = e.currentTarget.value.trim() || actor.name; }}
          onKeyDown={e => { if (e.key === "Enter") e.currentTarget.blur(); }} />
      </label>
      <Button size="sm" disabled={stage.actors.length < 2} onClick={() => { update(dropActor(stage, actor.id)); }}>
        {t("移除角色")}
      </Button>
    </div>
    <details className="text-fg-secondary">
      <summary>{t("如何判斷接鏡")}</summary>
      <p>{t("地圖以正上方看場地。虛線圓代表上鏡末格。切點位移超過每秒 15 公尺會提醒。角色重疊、近距離透視和遮擋仍需看原畫。")}</p>
      <Button size="sm" className="mt-2" onClick={() => { update(undefined); }}>{t("移除本鏡走位圖")}</Button>
    </details>
  </div>;
}
