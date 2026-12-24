// The step timeline of a run by card (the 「時間軸」 tab's 依顯示卡 view): one lane per Node and device, each step a
// bar where it ran, coloured by its stage, and before it a hatched bar for how long it waited once its inputs were
// ready (from the run's creation for a step without inputs). Steps that overlap on one device get a second row of the
// lane. The lane's label sums its run and wait time; a bar's tooltip has the step, its times, the Node and the step id.
// A data area: crisp bars, state colours only.
import { findComponent } from "@/api/catalog";
import { parseRunStep, type WireRun } from "@/api/types";
import { joinInline } from "@/i18n/format";
import { cn } from "@/lib/cn";
import { isoToMs } from "@/lib/time";
import { t } from "@/i18n";
import { runBranchSuffixes, runStepIds } from "../../model/pipelines";
import { stepLabel, stepRole, type ProviderLookup } from "../../model/progress";
import { nodeShortName } from "../../model/routes";
import { useStudio } from "../../studioContext";
import { formatSpan, formatSpanExact } from "./time";

/** One step on its lane (ms from the run's creation). */
interface LaneBar {
  stepId: string;
  title: string;
  role: string | null;
  failed: boolean;
  /** Inputs ready; equal to start when it did not wait. */
  ready: number;
  /** Null: still waiting. */
  start: number | null;
  end: number;
}

interface Lane {
  key: string;
  label: string;
  rows: LaneBar[][];
  runMs: number;
  waitMs: number;
}

/** Packs bars into rows so that bars of one row never overlap (first row that is free). */
function packRows(bars: readonly LaneBar[]): LaneBar[][] {
  const rows: LaneBar[][] = [];
  for (const bar of [...bars].sort((a, b) => a.ready - b.ready)) {
    const row = rows.find((items) => (items.at(-1)?.end ?? 0) <= bar.ready);
    if (row) row.push(bar);
    else rows.push([bar]);
  }
  return rows;
}

function deviceLanes(run: WireRun, end: number, lookup: ProviderLookup, label: (nodeId: string, componentId: string) => string): Lane[] {
  const origin = isoToMs(run.created_at) ?? 0;
  const suffixes = runBranchSuffixes(run);
  const steps = new Map(runStepIds(run).map((id) => [id, parseRunStep(id, run.steps[id])]));
  const deps = new Map(run.request.pipeline.steps.map((step) => [step.step_id, [...new Set(Object.values(step.inputs).flatMap((binding) => ("from_step" in binding ? [binding.from_step] : [])))]]));
  const finishOf = (id: string): number | null => {
    const step = steps.get(id);
    const finished = isoToMs(step?.finished_at ?? null);
    return finished === null ? null : finished - origin;
  };
  const lanes = new Map<string, { label: string; bars: LaneBar[] }>();
  for (const [id, step] of steps) {
    const planned = run.request.pipeline.steps.find((item) => item.step_id === id);
    const nodeId = step.node_id ?? planned?.node_id ?? null;
    const componentId = step.component_id ?? planned?.component_id ?? null;
    if (nodeId === null || componentId === null) continue;
    const startedAt = isoToMs(step.started_at);
    const inputs = (deps.get(id) ?? []).map(finishOf);
    // A step whose inputs are not all finished is not ready yet: it is not on a lane until it starts
    if (startedAt === null && inputs.some((value) => value === null)) continue;
    if (startedAt === null && (run.finished_at !== null || (step.state !== "waiting" && step.state !== "pending"))) continue;
    const ready = Math.max(0, ...inputs.filter((value): value is number => value !== null));
    const start = startedAt === null ? null : startedAt - origin;
    const finished = isoToMs(step.finished_at);
    const stop = finished !== null ? finished - origin : end - origin;
    const name = stepLabel(run, id, lookup, suffixes);
    const wait = Math.max(0, (start ?? stop) - ready);
    const ran = start === null ? null : Math.max(0, stop - start);
    const title = joinInline([name, ran !== null ? t("執行 {span}", { span: formatSpanExact(ran) }) : t("等待中"), wait > 0 ? t("等待 {span}", { span: formatSpanExact(wait) }) : "", id].filter(Boolean));
    const key = label(nodeId, componentId);
    const lane = lanes.get(key) ?? { label: key, bars: [] };
    lane.bars.push({ stepId: id, title, role: stepRole(run, id, lookup, suffixes), failed: step.state === "failed", ready: Math.min(ready, start ?? ready), start, end: stop });
    lanes.set(key, lane);
  }
  return [...lanes.entries()]
    .map(([key, lane]) => ({
      key,
      label: lane.label,
      rows: packRows(lane.bars),
      runMs: lane.bars.reduce((sum, bar) => sum + (bar.start === null ? 0 : bar.end - bar.start), 0),
      waitMs: lane.bars.reduce((sum, bar) => sum + Math.max(0, (bar.start ?? bar.end) - bar.ready), 0),
    }))
    .sort((a, b) => a.label.localeCompare(b.label));
}

const pct = (value: number, span: number) => `${String((value / span) * 100)}%`;

function LaneRow({ bars, span, stageBar }: { bars: readonly LaneBar[]; span: number; stageBar: Readonly<Record<string, string>> }) {
  return (
    <span className="relative block h-3.5 min-w-0 overflow-hidden rounded-sm bg-canvas">
      {bars.map((bar) => {
        const waitEnd = bar.start ?? bar.end;
        return (
          <span key={bar.stepId} title={bar.title}>
            {waitEnd > bar.ready ? (
              <span
                className="absolute inset-y-0.5 rounded-sm border border-warning/50 bg-[repeating-linear-gradient(135deg,var(--color-warning)_0_2px,transparent_2px_6px)] opacity-60"
                style={{ left: pct(bar.ready, span), width: pct(Math.max(span * 0.003, waitEnd - bar.ready), span) }}
              />
            ) : null}
            {bar.start !== null ? (
              <span
                className={cn("absolute inset-y-0 rounded-sm transition-[width] duration-(--duration-base) ease-linear", ((bar.role != null && bar.role !== "") ? stageBar[bar.role] : undefined) ?? "bg-fg-tertiary/60", bar.failed && "bg-danger/70")}
                style={{ left: pct(bar.start, span), width: pct(Math.max(span * 0.004, bar.end - bar.start), span) }}
              />
            ) : null}
          </span>
        );
      })}
    </span>
  );
}

export function DeviceGantt({ run, now, lookup, stageBar }: { run: WireRun; now: number | null; lookup: ProviderLookup; stageBar: Readonly<Record<string, string>> }) {
  const { catalog } = useStudio();
  const origin = isoToMs(run.created_at) ?? 0;
  const end = isoToMs(run.finished_at) ?? now ?? origin;
  const span = Math.max(1, end - origin);
  const label = (nodeId: string, componentId: string) => {
    const node = nodeShortName(catalog?.nodes.find((item) => item.node_id === nodeId)?.label ?? nodeId);
    const device = findComponent(catalog, nodeId, componentId)?.descriptor.device;
    // A card by its resource group (gpu-0, gpu-1, gpu-uma), not its UUID; every CPU group of a Node is one lane
    if (!device) return node;
    return device.kind === "cpu" ? `${node} · CPU` : `${node} · ${device.resource_group}`;
  };
  const lanes = deviceLanes(run, end, lookup, label);
  if (lanes.length === 0) return <p className="text-data text-fg-tertiary">{t("還沒有步驟開始。")}</p>;
  return (
    <div className="grid gap-2">
      <div role="list" aria-label={t("各顯示卡的步驟")} className="grid gap-1.5">
        {lanes.map((lane) => (
          <div key={lane.key} role="listitem" className="grid grid-cols-[minmax(0,9rem)_minmax(0,1fr)_6.5rem] items-start gap-2 text-caption">
            <span className="truncate pt-px font-medium text-fg-secondary" title={lane.label}>
              {lane.label}
            </span>
            <span className="grid gap-0.5">
              {lane.rows.map((bars) => (
                <LaneRow key={bars.map((bar) => bar.stepId).join(" ")} bars={bars} span={span} stageBar={stageBar} />
              ))}
            </span>
            <span className="machine pt-px text-right whitespace-nowrap text-fg-secondary" title={t("執行 {run}・等待 {wait}", { run: formatSpanExact(lane.runMs), wait: formatSpanExact(lane.waitMs) })}>
              {formatSpan(lane.runMs)}
              {lane.waitMs > 0 ? <span className="text-warning">{` +${formatSpan(lane.waitMs)}`}</span> : null}
            </span>
          </div>
        ))}
      </div>
      <p className="flex flex-wrap items-center justify-end gap-x-3 gap-y-1 text-caption text-fg-tertiary">
        <span className="inline-flex items-center gap-1">
          <span aria-hidden className="inline-block h-2.5 w-4 rounded-sm bg-action/70" />
          {t("執行")}
        </span>
        <span className="inline-flex items-center gap-1">
          <span aria-hidden className="inline-block h-2.5 w-4 rounded-sm border border-warning/50 bg-[repeating-linear-gradient(135deg,var(--color-warning)_0_2px,transparent_2px_6px)] opacity-60" />
          {t("等待（輸入已備妥、還沒開始）")}
        </span>
        <span className="machine" title={formatSpanExact(span)}>{t("總計 {span}", { span: formatSpan(span) })}</span>
      </p>
    </div>
  );
}
