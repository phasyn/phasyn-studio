import type { StudioProject, StudioShot } from "@/api/generated/contracts";
import type { WirePipeline, WireStep } from "@/api/types";
import { t } from "@/i18n";
import { H3_FPS } from "../model/frames";

export const TRIAL_LENGTHS = [22, 39, 56];
export interface Trial {
  prompt: string;
  prepare: string;
  encode: string;
  videoEncode: string;
  dit: string;
  strength: number;
}

function bound(step: WireStep, name: string, from: WireStep, output: string): boolean {
  const edge = step.inputs[name];
  return !!edge && "from_step" in edge && edge.from_step === from.step_id && edge.output === output;
}

function external(step: WireStep, name: string, input: string): boolean {
  const edge = step.inputs[name];
  return !!edge && "from_input" in edge && edge.from_input === input;
}

/** Only offer an explicit native sound trial if one frozen board drives both endpoints,
 * all intervening motion and the same denoiser's video and audio decoders. */
export function recognizeTrial(pipe: WirePipeline, board: WireStep, provider: (step: WireStep) => string | undefined): Trial | null {
  const by = (type: string) => pipe.steps.filter(step => provider(step) === type);
  const prompts = pipe.inputs.filter(p => p.type_id === "text.prompt.v1" && p.transport === "inline" && p.required);
  const prompt = prompts[0]?.name;
  if (prompt === undefined || prompt === "" || prompts.length !== 1 || pipe.inputs.length !== 2 || pipe.steps.length !== 8 ||
      board.parameters["export_endpoints"] !== true) return null;
  const prepare = by("h3.conditioning").find(s => s.parameters["phase"] === "prepare");
  const encode = by("h3.conditioning").find(s => s.parameters["phase"] === "encode");
  const [venc] = by("h3.video_encode"), [dit] = by("h3.dit"), [video] = by("h3.video_decode");
  const [audio] = by("h3.audio_decode"), [mux] = by("media.mux");
  if (!prepare || !encode || !venc || !dit || !video || !audio || !mux ||
      prepare.parameters["task"] !== "fl2va" || encode.parameters["task"] !== "fl2va" ||
      !external(prepare, "prompt", prompt) || !external(encode, "prompt", prompt) ||
      !bound(prepare, "first_frame", board, "first_frame") || !bound(prepare, "last_frame", board, "last_frame") ||
      !bound(venc, "storyboard", board, "video")) return null;
  if (![encode, venc, dit].every(step => bound(step, "prepared", prepare, "prepared") && bound(step, "job", prepare, "job"))) return null;
  if (!bound(dit, "conditioning", encode, "conditioning") || !bound(dit, "video_references", venc, "video_references") ||
      !bound(dit, "motion_guide", venc, "motion_guide") || dit.parameters["steps"] !== 8 ||
      !bound(video, "latent", dit, "video_latent") || !bound(audio, "latent", dit, "audio_latent") ||
      !bound(mux, "video", video, "asset") || !bound(mux, "audio", audio, "audio") || mux.parameters["audio_fit"] !== "conform" ||
      pipe.outputs["final"]?.from_step !== mux.step_id || pipe.outputs["final"].output !== "asset") return null;
  const strength = dit.parameters["board_strength"];
  if (typeof strength !== "number" || !(strength > 0 && strength <= 1)) return null;
  return { prompt, prepare: prepare.step_id, encode: encode.step_id, videoEncode: venc.step_id, dit: dit.step_id, strength };
}

export function trialIssue(format: StudioProject["format"], length: number, depth: boolean, prompt: string): string | null {
  if (depth) return t("請關閉深度顯示，讓試拍使用彩色分鏡。");
  if (!prompt.trim()) return t("請先在鏡頭填入試拍提示詞。");
  if (format.fps.num !== H3_FPS * format.fps.den || !TRIAL_LENGTHS.includes(length)) {
    return t("有聲試拍須為每秒 24 格，選取 22、39 或 56 格。");
  }
  if ([format.width, format.height].some(n => n < 32 || n > 4096 || n % 32 !== 0)) {
    return t("試拍畫布的寬和高都須為 32 的倍數，最多 4096 像素。");
  }
  return null;
}

export function sameTrialShot(saved: StudioShot | undefined, shot: StudioShot): boolean {
  return saved?.prompt === shot.prompt && saved.seed === shot.seed;
}

// A custom graph may also publish the guide or consume it on a separate port.
// Keep that output available even when the denoiser only uses the endpoints.
function needsGuide(pipe: WirePipeline, trial: Trial): boolean {
  const guide = (edge: WireStep["inputs"][string]) =>
    "from_step" in edge && edge.from_step === trial.videoEncode && edge.output === "motion_guide";
  return Object.values(pipe.outputs).some(guide) || pipe.steps.some(step => Object.entries(step.inputs).some(([port, edge]) =>
    (step.step_id !== trial.dit || port !== "motion_guide") && guide(edge)));
}

export function trialPipeline(
  pipe: WirePipeline, trial: Trial, format: StudioProject["format"], frames: number, seed: number, strength: number | "endpoints",
): WirePipeline {
  if ((strength !== "endpoints" && !(strength > 0 && strength <= 1)) || !Number.isSafeInteger(seed) || seed < 0 || !TRIAL_LENGTHS.includes(frames)) {
    throw new Error(t("請確認試拍格數、種子與引導強度。"));
  }
  const steps = pipe.steps.map(step => {
    if (step.step_id === trial.prepare || step.step_id === trial.encode) {
      return { ...step, parameters: { ...step.parameters, frames, width: format.width, height: format.height } };
    }
    if (strength === "endpoints" && step.step_id === trial.videoEncode && !needsGuide(pipe, trial)) {
      const inputs = { ...step.inputs };
      delete inputs["storyboard"];
      return { ...step, inputs };
    }
    if (step.step_id === trial.dit) {
      const parameters: WireStep["parameters"] = { ...step.parameters, seed };
      if (strength !== "endpoints") return { ...step, parameters: { ...parameters, board_strength: strength } };
      const inputs = { ...step.inputs };
      delete inputs["motion_guide"];
      delete parameters["board_strength"];
      return { ...step, inputs, parameters };
    }
    return step;
  });
  return { ...pipe, steps };
}
