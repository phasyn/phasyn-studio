import type { StudioPrevis, StudioPrevisDrawing, StudioProject, StudioShot } from "@/api/generated/contracts";
import { t } from "@/i18n";
import { drawingAt, drawingTrack, validDrawings } from "../model/drawings";
import { H3_FPS } from "../model/frames";
import { newShot } from "../model/project";
import { validCut, type Beat } from "./cadence";
import { DEFAULT_SCENE, sample } from "./composition";
import type { TrialClip } from "./trialDrawings";

export function fitsTrial(project: StudioProject, clip: TrialClip): boolean {
  const { fps, width, height } = project.format;
  return project.project_id === clip.project && width === clip.asset.width && height === clip.asset.height &&
    fps.num === H3_FPS * fps.den;
}

// A baked picture already contains camera and layer movement. Never project it a second time.
export function replaceMiddle(shot: StudioShot, clip: TrialClip, track: StudioPrevisDrawing[]): StudioPrevis | null {
  const scene = shot.previs;
  const layer = scene?.layers[0];
  const last = clip.start + clip.asset.frame_count - 1;
  if (shot.shot_id !== clip.shot || scene?.projection !== "orthographic" || layer?.kind !== "image" ||
    scene.layers.length !== 1 || last >= shot.frames || track.length < 3 ||
    track[0]?.frame !== 0 || track.at(-1)?.frame !== clip.asset.frame_count - 1) return null;
  const anchor = drawingAt(layer, last);
  if (anchor === null || anchor === "") return null;
  const interior = track.slice(1, -1).map(key => ({ ...key, frame: key.frame + clip.start }));
  for (let frame = clip.start; frame <= last; frame++) {
    const camera = sample(scene.camera, frame), plane = sample(layer.keys, frame);
    if (camera.x !== plane.x || camera.y !== plane.y || camera.scale * plane.scale !== 10000) return null;
  }
  const prior = drawingTrack(layer);
  const drawings = [
    ...prior.slice(1).filter(d => d.frame <= clip.start),
    ...interior,
    { frame: last, item_id: anchor },
    ...prior.filter(d => d.frame > last),
  ];
  const edited = { ...layer, drawings };
  return validDrawings(edited) ? { ...scene, layers: [edited] } : null;
}

export function drawingDraft(
  project: StudioProject, shot: StudioShot, clip: TrialClip, track: StudioPrevisDrawing[], beats?: Beat[],
): StudioShot {
  const first = track[0];
  if (first?.frame !== 0 || track.at(-1)?.frame !== clip.asset.frame_count - 1 ||
    shot.shot_id !== clip.shot || !fitsTrial(project, clip)) throw new Error(t("請重新選取原畫。"));
  if (beats && !validCut(clip.asset.frame_count, track.map(({ frame }) => frame), beats)) {
    throw new Error(t("請重新選取原畫。"));
  }
  const poses = beats ? track.map((drawing, frame) => ({ ...drawing, frame })) : track;
  const pose = { frame: 0, x: 50, y: 50, scale: 100 };
  const layer = {
    id: "drawings", kind: "image" as const, name: t("試拍原畫"), color: "#ffffff", keys: [pose],
    item_id: first.item_id, drawings: poses.slice(1),
  };
  if (!validDrawings(layer)) throw new Error(t("請重新選取原畫。"));
  const note = t("取自有聲試拍 {id}，從第 {frame} 格開始。", { id: clip.id, frame: clip.start });
  const result = newShot(project, {
    title: t("{shot} · 原畫草稿", { shot: shot.title.slice(0, 130) }),
    prompt: clip.prompt, seed: clip.seed, frames: beats ? track.length : clip.asset.frame_count,
    previs: { ...DEFAULT_SCENE, layers: [layer] },
    note: beats ? note + "\n" + t("原片格號（★ 表示鎖定） {frames}", {
      frames: track.map(({ frame }, i) => (beats.some(b => b.target === i) ? "★" : "") + String(clip.start + frame)).join(" "),
    }) : note,
  });
  return { ...result, enabled: false };
}
