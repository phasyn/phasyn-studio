import { useState } from "react";
import type { Asset } from "@/api/generated/contracts";
import { useCreateRun, useRun } from "@/api/runs";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { t } from "@/i18n";
import { errorText } from "@/lib/errors";
import { useStudio } from "../studioContext";
import { MatchViewer } from "./MatchViewer";
import { comparisonFrames } from "./trialSources";
import { drawingRequest, frameReader, sampleEvery, type TrialClip } from "./trialDrawings";

export function TrialCompare({ clip, board }: { clip: TrialClip; board: Asset }) {
  const { catalog, runBlockedReason } = useStudio();
  const create = useCreateRun();
  const run = useRun(create.data?.run_id ?? null);
  const [open, setOpen] = useState(false);
  const left = frameReader(catalog, board.file), right = frameReader(catalog, clip.asset.file);
  const pending = create.isPending || (Boolean(create.data) && run.isPending) || run.data?.state === "running";
  const pair = run.data ? comparisonFrames(run.data, clip, board) : null;
  const blocked = runBlockedReason ?? ((!left || !right) ? t("找不到可用的逐格讀取節點。") : null);
  const error = create.error ?? run.error ?? run.data?.error;
  const issue = error ? errorText(error) : run.data && !pending && !pair ? t("兩組影格與試拍來源不符或不完整。") : "";
  const extract = () => {
    if (pending || !left || !right || blocked !== null) return;
    const indices = sampleEvery(clip.asset.frame_count, 1);
    create.mutate(drawingRequest(clip, right, indices, { asset: board, reader: left }));
  };
  return <Dialog open={open} onOpenChange={value => {
    setOpen(value);
    if (value && !create.data && !create.error) extract();
  }}>
    <DialogTrigger asChild>
      <Button size="sm" variant="secondary">{t("對照分鏡與試拍")}</Button>
    </DialogTrigger>
    <DialogContent className="max-h-[94dvh] max-w-7xl" onKeyDown={e => { e.stopPropagation(); }}>
      <DialogHeader>
        <DialogTitle>{t("對照分鏡與試拍")}</DialogTitle>
        <DialogDescription>{t("選到想看的姿勢，再框出手、腳或臉。兩邊預設顯示同一格，時間依畫面相似度估計。")}</DialogDescription>
      </DialogHeader>
      <DialogBody>
        {open && pair ? <MatchViewer key={pair.board.run} pair={pair} /> : pending ?
          <p role="status">{t("正在擷取兩組影格，每組 {count} 格。", { count: clip.asset.frame_count })}</p> :
          <div className="space-y-2">
            {issue && <p role="alert" className="text-warning">{issue}</p>}
            {blocked !== null && <p>{blocked}</p>}
            <Button size="sm" disabled={blocked !== null} onClick={extract}>{t("擷取對照影格")}</Button>
          </div>}
      </DialogBody>
    </DialogContent>
  </Dialog>;
}
