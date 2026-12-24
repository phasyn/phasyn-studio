// H3 DiT 的採樣參數（步數與 shift）。帶加速 LoRA 的 DiT（PAI、Turbo），元件保存的 invoke 值就是 LoRA 採樣合約要求的值：
// 元件組合或鏡頭固定了別的值時，元件會在 DiT 步驟回 INVALID_ARGUMENT（前面的文字條件、VAE 編碼已經白跑）。
// 沒有 LoRA 的原版 DiT 沒有合約，固定別的步數會照跑——不會失敗，但跑的不是元件預設（例如原版 50 步被固定成 8 步）。
import type { ComponentDescriptor } from "@/api/generated/contracts";
import { namesExperiment } from "@/lib/experimental";
import { isListed, isRecord } from "@/lib/json";
import { t } from "@/i18n";
import { formatList } from "@/i18n/format";

export const DIT_PROVIDER = "h3.dit";
export const SAMPLING_KEYS = ["steps", "video_shift", "audio_shift"] as const;
export type SamplingKey = (typeof SAMPLING_KEYS)[number];

const LABELS: Record<SamplingKey, string> = { steps: t("步數"), video_shift: "video shift", audio_shift: "audio shift" };

type Dit = Pick<ComponentDescriptor, "component_id" | "provider_id" | "settings">;

const PAI8_PARAMETERS = new Set<string>([...SAMPLING_KEYS, "seed", "lora_scales"]);
const PAI8_ATTENTION = ["auto_exact", "pytorch_sdpa", "flash_attention_3", "flash_attention_4", "fp8_fa_sm120"] as const;

/** The H3 automatic picker excludes x- variants even with an ordinary display name. */
export function isH3Experiment(id: string, label: string): boolean {
  return /^x-/iu.test(id) || /^x-/iu.test(label) || namesExperiment(id, label);
}

/** Only auto-select the native FP8 PAI recipe. An explicit ext_attn=false also opts out. */
export function isPai8Dit(component: ComponentDescriptor, variant: string, parameters: Readonly<Record<string, unknown>> = {}): boolean {
  const { settings } = component;
  if (component.provider_id !== DIT_PROVIDER || settings.restart_required || isH3Experiment(component.component_id, component.label)) return false;
  const load = settings.loaded ?? settings.stored.load;
  const options = load.provider_options;
  if (options?.["mode"] !== "approximate" || (options["variant"] ?? "fl2va") !== variant || load.precision?.quantization?.["scheme"] !== "fp8_e4m3") return false;
  const cache = options["ref_kv_cache"];
  if (cache != null && (!isRecord(cache) || cache["mode"] !== "off")) return false;
  const attention = options["attention"];
  if (attention != null && (!isRecord(attention) || !isListed(attention["provider"] ?? "auto_exact", PAI8_ATTENTION))) return false;
  if ("ext_attention" in options) return false;
  const invoke = { ...settings.stored.invoke, ...parameters };
  if (Object.keys(invoke).some((key) => !PAI8_PARAMETERS.has(key))) return false;
  if (invoke["steps"] !== 8 || invoke["video_shift"] !== 12 || invoke["audio_shift"] !== 3 || acceptedSteps(component)?.includes(8) === false) return false;

  // The runtime publishes contract IDs even for renamed manifests. Older catalogs only have the configured paths.
  const id = `pai-h3-${variant}-acc8`;
  const scales = invoke["lora_scales"];
  if (isRecord(scales) && id in scales) return false;
  const compatibility = component.facts?.["lora_compatibility"];
  const rules = isRecord(compatibility) ? compatibility["rules"] : null;
  const acceleration = Array.isArray(rules) ? rules.filter(isRecord).filter((rule) => rule["role"] === "acceleration") : [];
  if (acceleration.length > 0 && (acceleration.length !== 1 || acceleration[0]?.["id"] !== id)) return false;
  const stack = options["loras"];
  const single = options["lora"];
  const stacked = Array.isArray(stack) && stack.length > 0;
  if (stacked && single != null) return false;
  const entries: unknown[] = stacked ? stack : [single];
  const named = entries.filter(isRecord).filter((entry) => {
    const path = entry["manifest_path"];
    return typeof path === "string" && /(?:^|[/\\])pai-h3-(?:fl2va|ref2va)-acc8\.json$/u.test(path);
  });
  if (named.length === 0) return acceleration.length === 1;
  const adapter = named[0];
  return named.length === 1 && adapter !== undefined && String(adapter["manifest_path"]).endsWith(`${id}.json`) && (adapter["scale"] ?? 1) === 1;
}

/** 元件保存的 invoke 預設（steps／video_shift／audio_shift）；沒有回報的鍵不列。 */
export function storedSampling(component: Dit): Partial<Record<SamplingKey, number>> {
  const invoke: unknown = component.settings.stored.invoke;
  const out: Partial<Record<SamplingKey, number>> = {};
  if (!isRecord(invoke)) return out;
  for (const key of SAMPLING_KEYS) if (typeof invoke[key] === "number") out[key] = invoke[key];
  return out;
}

/** DiT 是否帶 LoRA（有採樣合約）：保存設定的 provider_options.lora，或串接清單 loras 的任一項有 manifest_path。 */
export function hasSamplingContract(component: Dit): boolean {
  const load: unknown = component.settings.stored.load;
  const options = isRecord(load) ? load["provider_options"] : null;
  if (!isRecord(options)) return false;
  const named = (entry: unknown) => isRecord(entry) && typeof entry["manifest_path"] === "string" && entry["manifest_path"].length > 0;
  const stack = options["loras"];
  return named(options["lora"]) || (Array.isArray(stack) && stack.some(named));
}

export interface SamplingConflict {
  key: SamplingKey;
  pinned: number;
  expected: number;
  /** true＝LoRA 採樣合約：元件會拒絕；false＝原版 DiT：會照跑但不是元件預設。 */
  blocking: boolean;
}

/** 固定的參數（元件組合步驟或鏡頭覆寫）與 DiT 保存的值不同的鍵。不是 h3.dit 時為空。 */
export function samplingConflicts(pinned: Readonly<Record<string, unknown>>, component: Dit): SamplingConflict[] {
  if (component.provider_id !== DIT_PROVIDER) return [];
  const stored = storedSampling(component);
  const blocking = hasSamplingContract(component);
  return SAMPLING_KEYS.flatMap((key) => {
    const value = pinned[key];
    const expected = stored[key];
    return typeof value === "number" && typeof expected === "number" && value !== expected ? [{ key, pinned: value, expected, blocking }] : [];
  });
}

/** DiT 回報可接受的步數（parameters_schema 的 steps enum，來自綁定 LoRA 的採樣合約）；沒有回報時為 null。 */
export function acceptedSteps(component: Dit): number[] | null {
  if (component.provider_id !== DIT_PROVIDER) return null;
  const properties: unknown = component.settings.parameters_schema["properties"];
  const steps = isRecord(properties) ? properties["steps"] : null;
  const values: unknown = isRecord(steps) ? steps["enum"] : null;
  if (!Array.isArray(values) || values.length === 0 || !values.every((value: unknown): value is number => typeof value === "number" && Number.isInteger(value))) return null;
  return values;
}

/** 這次實際會用的步數不在 DiT 的 LoRA 採樣合約內：說明原因（會在 DiT 步驟被拒絕）；合約允許或沒有回報時為 null。 */
export function stepsContractProblem(steps: number | null, component: Dit): string | null {
  const accepted = acceptedSteps(component);
  if (accepted === null || (steps !== null && accepted.includes(steps))) return null;
  const list = formatList(accepted.map(String));
  return steps === null
    ? t("{componentId} 的 LoRA 採樣合約只接受 {accepted} 步，但鏡頭、元件組合與元件保存設定都沒有指定步數；DiT 步驟會被拒絕，請在「畫質」分頁填入合約步數", { componentId: component.component_id, accepted: list })
    : t("{componentId} 的 LoRA 採樣合約只接受 {accepted} 步，這次會用 {steps} 步；DiT 步驟會被拒絕，請在「畫質」分頁或元件設定改成合約步數", { componentId: component.component_id, accepted: list, steps });
}

/** 一句話說明衝突；where 是「元件組合」或「這個鏡頭」等來源。 */
export function describeConflicts(conflicts: readonly SamplingConflict[], componentId: string, where: string): string {
  const parts = formatList(conflicts.map((item) => t("{key} {pinned}（應為 {expected}）", { key: LABELS[item.key], pinned: item.pinned, expected: item.expected })));
  return conflicts.some((item) => item.blocking)
    ? t("{where}固定的 {parts} 不符合 {componentId} 的 LoRA 採樣合約，DiT 步驟會被拒絕；清空這些參數改用元件預設，或改成合約值", { where, parts, componentId })
    : t("{where}固定的 {parts} 與 {componentId} 的預設不同，會照固定值執行（例如原版 50 步只跑 8 步）；確認是刻意的，否則清空改用元件預設", { where, parts, componentId });
}

/** 移除採樣參數（換 DiT 時用）：回傳新的參數與被移除的值。 */
export function stripSampling(parameters: Readonly<Record<string, unknown>>): { parameters: Record<string, unknown>; removed: Partial<Record<SamplingKey, unknown>> } {
  const next: Record<string, unknown> = {};
  const removed: Partial<Record<SamplingKey, unknown>> = {};
  for (const [key, value] of Object.entries(parameters)) {
    if (isListed(key, SAMPLING_KEYS)) removed[key] = value;
    else next[key] = value;
  }
  return { parameters: next, removed };
}

/** 「步數 8、video shift 12」：說明被移除或使用的值。 */
export function formatSampling(values: Partial<Record<SamplingKey, unknown>>): string {
  return formatList(SAMPLING_KEYS.filter((key) => values[key] !== undefined).map((key) => `${LABELS[key]} ${String(values[key])}`));
}
