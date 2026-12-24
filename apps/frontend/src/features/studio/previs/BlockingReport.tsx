import type { StudioPrevisBlocking as Stage, StudioPrevisBlockingKey as Beat } from "@/api/generated/contracts";
import { t } from "@/i18n";
import { checkCut, checkScreen, type BoardCut, type Finding } from "./cutBlocking";
import { blockingAt } from "./blocking";

function describe(item: Finding, stage: Stage) {
  const label = (id: string | undefined) => stage.actors.find(a => a.id === id)?.name ?? "";
  const actor = label(item.actor), other = label(item.other);
  switch (item.flag) {
    case "unmarked": return t("上一鏡還沒有走位圖。");
    case "otherScene": return t("兩鏡使用不同場地，請分開檢查。");
    case "cast": return t("角色不同，只比對兩鏡都在場的人。");
    case "cross": return t("{actor}和{other}在剪點換了邊，請檢查是否剪掉了交錯動作。", { actor, other });
    case "behind": return t("{actor}從{other}面前跳到背後。", { actor, other });
    case "jump": return t("{actor}在剪點移動 {distance} 公尺，請檢查。", { actor, distance: (item.metres ?? 0).toFixed(2) });
    case "camera": return t("{actor}和{other}的左右因換機位而反轉。", { actor, other });
    case "occluded": return t("{actor}和{other}前後重疊，左右難以判斷。", { actor, other });
    case "aligned": return t("切點的地面站位相接。");
    case "unobserved": return t("要核對畫面左右，請逐一點出角色位置。");
    case "conflict": return t("{actor}和{other}在畫面上的左右與走位圖相反。", { actor, other });
    case "verified": return t("標記的左右與走位圖一致。");
  }
}

function Findings({ items, stage }: { items: Finding[]; stage: Stage }) {
  const warning = (item: Finding) => ["behind", "cross", "jump", "conflict"].includes(item.flag);
  const important = items.filter(item => warning(item) && !(item.flag === "cross" && items.some(other =>
    other.flag === "behind" && [other.actor, other.other].includes(item.actor) && [other.actor, other.other].includes(item.other))));
  const rows = important.length ? important : items;
  return <ul className="grid gap-1">
    {Array.from(new Map(rows.map(item => [describe(item, stage), item]))).map(([message, item]) =>
      <li key={message} className={warning(item) ? "text-warning" : "text-fg-secondary"}>{message}</li>)}
  </ul>;
}

export function BlockingReport({ cut, stage, current, fps }: {
  cut?: BoardCut | undefined;
  stage: Stage;
  current: Beat;
  fps: number;
}) {
  const previous = cut?.prior.previs?.blocking;
  const first = cut && checkCut(previous, cut.previousFrame, stage, cut.first, fps);
  const reading = checkScreen(current);
  return <section className="grid gap-1 rounded-md border border-line-subtle p-2 text-caption" aria-label={t("走位檢查")}>
    {cut && first && <>
      <h4 className="font-semibold">{t("切點 · 第 {from} 格 → 第 {to} 格", { from: cut.previousFrame, to: cut.first })}</h4>
      <Findings items={first} stage={stage} />
      {cut.first !== current.frame && checkScreen(blockingAt(stage, cut.first)).some(f => f.flag === "conflict") &&
        <p className="text-warning">{t("入鏡畫面的標記和走位圖相反。")}</p>}
    </>}
    {reading.length > 0 && <>
      <h4 className="font-semibold">{t("畫面標記 · 第 {frame} 格", { frame: current.frame })}</h4>
      <Findings items={reading} stage={stage} />
    </>}
    {reading.length === 0 && !cut && <p>{t("加入另一位角色即可比對左右。")}</p>}
  </section>;
}
