import type { StudioPrevis, StudioPrevisLayer } from "@/api/generated/contracts";
import { Button } from "@/components/ui/button";
import { t } from "@/i18n";
import { canUseSources, drawingTrack, moveDrawing, removeDrawing, writeDrawing } from "../model/drawings";

interface Props {
  scene: StudioPrevis;
  layer: StudioPrevisLayer;
  images: ReadonlyMap<string, HTMLImageElement>;
  at: number;
  last: number;
  item: string;
  onSeek: (frame: number) => void;
  onChange: (next: StudioPrevisLayer, frame: number) => void;
}

/** The selected exposure is independent of transform and camera keys. */
export function DrawingStrip({ scene, layer, images, at, last, item, onSeek, onChange }: Props) {
  const keys = drawingTrack(layer);
  const selected = keys.reduce((start, key) => key.frame <= at ? key.frame : start, 0);
  const written = writeDrawing(layer, at, item, last);
  const over = written !== layer && !canUseSources(scene, written);
  const move = (by: number) => moveDrawing(layer, selected, selected + by, last);
  return (
    <section className="grid min-w-0 gap-2 rounded-lg border border-line bg-sunken p-2" aria-label={t("原畫軌")}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-data font-medium">{t("原畫軌")}</span>
        <span className="mr-auto text-caption text-fg-secondary">{t("共 {count} 張", { count: keys.length })}</span>
        <Button size="sm" disabled={written === layer || over} onClick={() => { onChange(written, at); }}>
          {selected === at ? t("替換這張原畫") : t("從這格換圖")}
        </Button>
      </div>
      <div className="flex min-w-0 gap-1.5 overflow-x-auto p-1">
        {keys.map((key, i) => {
          const held = Math.max(0, Math.min(last + 1, keys[i + 1]?.frame ?? last + 1) - key.frame);
          const image = images.get(key.item_id);
          return (
            <button key={key.frame} type="button" aria-pressed={key.frame === selected}
              className="grid w-24 shrink-0 gap-1 overflow-hidden rounded-md border border-line bg-raised p-1 text-caption tabular-nums hover:border-action aria-pressed:border-action aria-pressed:ring-1 aria-pressed:ring-action"
              disabled={held === 0} onClick={() => { onSeek(key.frame); }}>
              {image ? <img alt="" className="aspect-video w-full rounded-sm object-contain" src={image.src} /> :
                <span className="aspect-video w-full bg-sunken" />}
              <span>{t("第 {frame} 格", { frame: key.frame })}</span>
              <span className="text-fg-secondary">{held ? t("停 {count} 格", { count: held }) : t("超出鏡頭")}</span>
            </button>
          );
        })}
      </div>
      <div className="flex flex-wrap items-center gap-1">
        {[-2, -1, 1, 2].map(by => (
          <Button key={by} size="sm" disabled={move(by) === layer}
            onClick={() => { onChange(move(by), selected + by); }}>
            {by < 0 ? t("提前 {count} 格", { count: -by }) : t("延後 {count} 格", { count: by })}
          </Button>
        ))}
        <Button className="ml-auto" size="sm" variant="quiet" disabled={selected === 0}
          onClick={() => { onChange(removeDrawing(layer, selected), at); }}>{t("移除這次換圖")}</Button>
      </div>
      <p className="text-caption text-fg-secondary">
        {over ? t("這個鏡頭最多使用 256 張不同圖片。") :
          t("選素材庫圖片，在播放頭換圖。點原畫可調整出現時間，機位和走位保持不變。")}
      </p>
    </section>
  );
}
