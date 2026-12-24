import { ExternalLink } from "lucide-react";
import { Link } from "react-router";
import type { RunStepView } from "@/api/types";
import { IdText } from "@/components/common/values";
import { StatusChip } from "@/components/workbench/StatusChip";
import { recordingPath } from "@/app/paths";
import { t } from "@/i18n";
import { formatElapsed } from "@/lib/time";

/** 步驟重用了快取輸出（沒有送出呼叫）時，狀態旁的小標記。 */
export function CachedBadge({ step }: { step: RunStepView }) {
  if (step.output_cache?.hit !== true) return null;
  return <StatusChip tone="info" label={t("快取")} title={t("沒有送出呼叫：輸出取自先前輸入完全相同的呼叫")} />;
}

/** Inspector「時間與紀錄」裡的輸出快取一列：重用了哪次呼叫，或這次的輸出是否已存入。 */
export function OutputCacheValue({ step }: { step: RunStepView }) {
  const cache = step.output_cache;
  if (cache === null) return <span className="text-fg-tertiary">—</span>;
  if (!cache.hit) {
    if (cache.stored === true) return <span>{t("已存入，之後相同輸入的步驟會重用")}</span>;
    if (cache.stored === false) return <span className="text-fg-secondary">{t("未存入（{reason}）", { reason: cache.skipped_reason ?? "—" })}</span>;
    return <span className="text-fg-secondary">{t("沒有可重用的輸出，已呼叫元件")}</span>;
  }
  const source = cache.source;
  return (
    <span className="grid min-w-0 gap-0.5">
      <span>{t("重用先前呼叫的輸出（原耗時 {elapsed}）", { elapsed: formatElapsed(source?.duration_ms ?? null) })}</span>
      <span className="inline-flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-caption text-fg-secondary">
        <span className="inline-flex min-w-0 items-center gap-1">
          call <IdText value={source?.call_id} length={8} />
        </span>
        {source?.recording_id != null && source.recording_id !== "" ? (
          <Link to={recordingPath(source.recording_id)} className="inline-flex items-center gap-1">
            recording {source.recording_id.slice(0, 8)}
            <ExternalLink aria-hidden className="size-3.5" />
          </Link>
        ) : null}
      </span>
    </span>
  );
}
