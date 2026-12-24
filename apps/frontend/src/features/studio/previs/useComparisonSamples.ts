import { useQuery } from "@tanstack/react-query";
import { mediaUrl } from "@/api/http";
import { t } from "@/i18n";
import { SAMPLE_WIDTH, SAMPLE_HEIGHT } from "./beatMatch";
import type { DrawingSet } from "./trialDrawings";

export interface Pair { board: DrawingSet; trial: DrawingSet }

// Keep one full resolution frame per source in flight. Retain only the small RGB samples.
async function sampleSequence(set: DrawingSet, signal: AbortSignal) {
  const canvas = document.createElement("canvas");
  canvas.width = SAMPLE_WIDTH;
  canvas.height = SAMPLE_HEIGHT;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  const fail = () => new Error(t("無法讀取完整的影格，請重新載入。"));
  if (!ctx) throw fail();
  const samples = [];
  for (const { file } of set.poses) {
    signal.throwIfAborted();
    const img = new Image();
    img.src = mediaUrl(file.node_id, file.file_id);
    await img.decode();
    signal.throwIfAborted();
    if (img.naturalWidth !== set.clip.asset.width || img.naturalHeight !== set.clip.asset.height) throw fail();
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    if (pixels.length !== SAMPLE_WIDTH * SAMPLE_HEIGHT * 4) throw fail();
    samples.push(pixels);
  }
  return samples;
}

export function useComparisonSamples({ board, trial }: Pair) {
  return useQuery({
    queryKey: ["trial-comparison", board.run, trial.run, board.clip.asset.file.sha256, trial.clip.asset.file.sha256],
    queryFn: async ({ signal }) => {
      const [a, b] = await Promise.all([sampleSequence(board, signal), sampleSequence(trial, signal)]);
      return { board: a, trial: b };
    },
    staleTime: Infinity,
    gcTime: 60000,
    retry: false,
  });
}
