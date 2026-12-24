import { memo, useEffect, useRef, useState } from "react";
import type { StudioPrevis, StudioShot } from "@/api/generated/contracts";
import { t } from "@/i18n";
import { errorText } from "@/lib/errors";
import { useStudio } from "../studioContext";
import { DEFAULT_SCENE, invalidScene } from "./composition";
import type { BoardCut } from "./cutBlocking";
import type { PrevisPainter } from "./spacePainter";
import { useLayerImages } from "./useLayerImages";

interface Props { painter: PrevisPainter; shot: StudioShot }

interface Drawing {
  painter: PrevisPainter;
  scene: StudioPrevis;
  frame: number;
  images: ReadonlyMap<string, HTMLImageElement>;
  label: string;
}

// Draw the requested source frame independently of the playback head.
export const ExposureCanvas = memo(function ExposureCanvas({ painter, scene, frame, label, images }: Drawing) {
  const { project } = useStudio();
  const { width, height } = project.format;
  const scale = Math.min(1, 480 / width, 300 / height);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const target = canvasRef.current;
    if (!target) return;
    const id = requestAnimationFrame(() => {
      try {
        painter.draw(target, scene, frame, images, false);
        setError(null);
      } catch (cause) {
        setError(errorText(cause));
      }
    });
    return () => { cancelAnimationFrame(id); };
  }, [painter, scene, frame, images, width, height]);

  return <>
    {error !== null && <span className="text-caption text-fg-secondary">{error}</span>}
    <canvas ref={canvasRef} aria-label={label}
      width={Math.max(1, Math.round(width * scale))} height={Math.max(1, Math.round(height * scale))}
      className={error === null ? "mx-auto block h-auto max-h-40 max-w-full rounded-md" : "hidden"} />
  </>;
});

function Exposure({ painter, shot, frame, label }: Props & { frame: number; label: string }) {
  const { project } = useStudio();
  const scene = shot.previs ?? DEFAULT_SCENE;
  const { images, problem, loading } = useLayerImages(scene, project.library ?? [], frame);
  const issue = invalidScene(scene) ?? problem ?? (loading ? t("正在讀取預演素材…") :
    scene.layers.length === 0 ? t("這一鏡還沒有分鏡圖層。") : null);

  return <figure className="grid min-w-0 content-start gap-1">
    <figcaption className="flex gap-2 text-caption">
      <span className="shrink-0 font-semibold">{label}</span>
      <span className="truncate text-fg-secondary">{shot.title || shot.shot_id}</span>
    </figcaption>
    {issue !== null ? <p className="text-caption text-fg-secondary">{issue}</p> :
      <ExposureCanvas painter={painter} scene={scene} frame={frame} images={images} label={label} />}
  </figure>;
}

export const CutPreview = memo(function CutPreview({ painter, shot, cut }: Props & { cut: BoardCut }) {
  return <section className="grid grid-cols-2 gap-3 rounded-lg bg-sunken p-2" aria-label={t("剪點原畫對照")}>
    <Exposure painter={painter} shot={cut.prior} frame={cut.previousFrame}
      label={t("上一鏡 · 第 {frame} 格", { frame: cut.previousFrame })} />
    <Exposure painter={painter} shot={shot} frame={cut.first}
      label={t("這一鏡 · 第 {frame} 格", { frame: cut.first })} />
  </section>;
});
