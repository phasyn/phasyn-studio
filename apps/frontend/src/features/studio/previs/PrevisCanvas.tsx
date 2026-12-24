import { useLayoutEffect, useRef, useState } from "react";
import type { StudioPrevis, StudioPrevisPose } from "@/api/generated/contracts";
import { t } from "@/i18n";
import { errorText } from "@/lib/errors";
import { drag3D } from "./spaceModel";
import { openRehearsal, type PrevisPainter } from "./spacePainter";
import { movedPose, writeKey } from "./composition";
import { ScreenPins, type PinOverlay } from "./StageMap";

interface Props {
  painter: PrevisPainter;
  scene: StudioPrevis;
  frame: number;
  width: number;
  height: number;
  images: Map<string, HTMLImageElement>;
  depth: boolean;
  problem: string | null;
  layerIndex: number;
  canKey: boolean;
  onMove: (pose: StudioPrevisPose) => void;
  pins?: PinOverlay | undefined;
  playing?: boolean;
}
const canvasStyle = "m-auto block h-auto max-h-96 max-w-full touch-none rounded-md border border-line-subtle bg-stage lg:max-h-[clamp(10rem,calc(74dvh-20rem),27rem)]";

export function RehearsalCanvas({ scene, frame, width, height, gridUnit }: Pick<Props, "scene" | "frame" | "width" | "height"> & { gridUnit: number }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const viewRef = useRef<ReturnType<typeof openRehearsal> | null>(null);
  const alertRef = useRef<HTMLParagraphElement>(null);
  const label = t("預演畫面");
  useLayoutEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    try {
      const view = openRehearsal();
      viewRef.current = view;
      view.canvas.className = canvasStyle;
      view.canvas.setAttribute("aria-label", label);
      host.appendChild(view.canvas);
      return () => { view.dispose(); viewRef.current = null; };
    } catch (cause) {
      if (alertRef.current) alertRef.current.textContent = errorText(cause);
      return;
    }
  }, [label]);
  useLayoutEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    try {
      const ratio = Math.min(1, 720 / width, 440 / height);
      view.draw(scene, frame, Math.max(1, Math.round(width * ratio)), Math.max(1, Math.round(height * ratio)), gridUnit);
      if (alertRef.current && alertRef.current.textContent !== "") alertRef.current.textContent = "";
    } catch (cause) {
      if (alertRef.current) alertRef.current.textContent = errorText(cause);
    }
  }, [scene, frame, width, height, gridUnit, label]);
  return <div className="grid gap-2">
    <div ref={hostRef} className="min-w-0" />
    <p ref={alertRef} role="status" className="text-warning empty:hidden" />
  </div>;
}

export function PrevisCanvas({ painter, scene, frame, width, height, images, depth, layerIndex, problem, canKey, onMove, pins, playing = false }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const pointerRef = useRef<{ id: number; x: number; y: number } | null>(null);
  const [drag, setDrag] = useState<StudioPrevisPose | null>(null);
  const [error, setError] = useState<string | null>(null);
  useLayoutEffect(() => {
    const target = canvasRef.current;
    if (!target) return;
    const draw = () => {
      if ((problem != null && problem !== "")) {
        target.getContext("2d")?.clearRect(0, 0, target.width, target.height);
        return;
      }
      try {
        const composed = drag
          ? { ...scene, layers: scene.layers.map((layer, i) => (i === layerIndex ? { ...layer, keys: writeKey(layer.keys, drag) } : layer)) }
          : scene;
        painter.draw(target, composed, frame, images, depth);
        if (error !== null) setError(null);
      } catch (cause) {
        setError(errorText(cause));
      }
    };
    // Playback already runs on the presentation clock. Deferring one more refresh
    // here can cancel every outstanding draw when the next frame arrives.
    if (playing) {
      draw();
      return;
    }
    const id = requestAnimationFrame(draw);
    return () => { cancelAnimationFrame(id); };
  }, [painter, scene, frame, images, depth, problem, layerIndex, drag, width, height, playing, error]);
  const dragTo = (dx: number, dy: number) =>
    scene.projection === "stage3d" ? drag3D(scene, frame, layerIndex, width / height, dx, dy) : movedPose(scene, frame, layerIndex, dx, dy);
  const ratio = Math.min(1, 1000 / width, 650 / height);
  return (
    <div className="grid gap-2">
      <div className="relative m-auto w-fit max-w-full">
      <canvas
        ref={canvasRef}
        width={Math.max(1, Math.round(width * ratio))}
        height={Math.max(1, Math.round(height * ratio))}
        aria-label={t("預演畫面")}
        className={canvasStyle}
        onPointerDown={(e) => {
          if (layerIndex < 0 || (error != null && error !== "") || (problem != null && problem !== "") || !canKey || e.button !== 0) return;
          pointerRef.current = { id: e.pointerId, x: e.clientX, y: e.clientY };
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => {
          const p = pointerRef.current;
          if (p?.id !== e.pointerId) return;
          const box = e.currentTarget.getBoundingClientRect();
          setDrag(dragTo((e.clientX - p.x) / box.width, (e.clientY - p.y) / box.height));
        }}
        onPointerUp={(e) => {
          const p = pointerRef.current;
          if (p?.id !== e.pointerId) return;
          pointerRef.current = null;
          const box = e.currentTarget.getBoundingClientRect();
          const pose = dragTo((e.clientX - p.x) / box.width, (e.clientY - p.y) / box.height);
          setDrag(null);
          if (pose && (p.x !== e.clientX || p.y !== e.clientY)) onMove(pose);
        }}
        onLostPointerCapture={() => {
          pointerRef.current = null;
          setDrag(null);
        }}
      />
      {pins && problem === null && error === null && <ScreenPins {...pins} />}
      </div>
      {(problem != null && problem !== "") || (error != null && error !== "") ? (
        <p role="status" className="text-warning">
          {problem ?? error}
        </p>
      ) : null}
    </div>
  );
}
