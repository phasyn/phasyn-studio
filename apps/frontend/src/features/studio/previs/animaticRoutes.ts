import { downstreamOf } from "@/api/pipelineGraph";
import { findComponent } from "@/api/catalog";
import type { Catalog, Port } from "@/api/generated/contracts";
import type { WirePipeline, WireStep } from "@/api/types";
import { isRecord } from "@/lib/json";
import { recognizeTrial, type Trial } from "./soundTrial";

function publicInput(pipe: WirePipeline, step: WireStep, name: unknown, type: string): Port | undefined {
  if (typeof name !== "string") return undefined;
  const binding = step.inputs[name];
  if (!binding || !("from_input" in binding)) return undefined;
  return pipe.inputs.find(port => port.name === binding.from_input && port.type_id === type && port.transport !== "inline");
}

/** Follow declared media connections so a composed graph can publish a processed animatic. */
function mediaResults(pipe: WirePipeline, catalog: Catalog, step: WireStep, asset: string) {
  const resultPorts = (id: string) => {
    const source = pipe.steps.find(item => item.step_id === id);
    return source && findComponent(catalog, source.node_id, source.component_id)?.descriptor.outputs;
  };
  const mediaType = (id: string, output: string) =>
    resultPorts(id)?.find(port => port.name === output)?.type_id;
  const videoPort = (stepId: string, output: string) =>
    ["media.asset.v1", "media.video.v1"].includes(mediaType(stepId, output) ?? "");
  const reachable = downstreamOf(pipe, step.step_id, videoPort);
  const outputs = Object.entries(pipe.outputs).filter(([, edge]) => reachable.has(edge.from_step) && videoPort(edge.from_step, edge.output));
  const primary = outputs.find(([name]) => name === "final");
  const original = outputs.find(([, edge]) => edge.from_step === step.step_id && edge.output === asset);
  return (primary ?? original ?? (outputs.length === 1 ? outputs[0] : undefined))?.[0];
}

interface AnimaticRoute {
  pipe: WirePipeline;
  frames: string;
  audio: Port | undefined;
  port: string;
  trial: Trial | null;
  finish: FinishOption | null;
}

interface FinishOption {
  step: string;
  enabled: boolean;
  available: boolean;
  smooth?: boolean;
}

/** A missing flag means an older node. Never send it a new parameter. */
export function finishOption(step: WireStep, facts: Record<string, unknown>): FinishOption | null {
  if (typeof facts["cel_finish"] !== "boolean") return null;
  const enabled = (step.parameters["cel_finish"] ?? facts["cel_finish_default"]) === true;
  if (!enabled && !facts["cel_finish"]) return null;
  const option: FinishOption = { step: step.step_id, enabled, available: facts["cel_finish"] };
  if (facts["cel_smooth"] === true) {
    option.smooth = (step.parameters["cel_smooth"] ?? facts["cel_smooth_default"]) === true;
  }
  return option;
}

export function withFinish(pipe: WirePipeline, finish: FinishOption | null, enabled: boolean, smooth = finish?.smooth): WirePipeline {
  if (!finish) return pipe;
  const apply = enabled && finish.available;
  return { ...pipe, steps: pipe.steps.map(s => {
    if (s.step_id !== finish.step) return s;
    const parameters: WireStep["parameters"] = { ...s.parameters, cel_finish: apply };
    if (finish.smooth === undefined) delete parameters["cel_smooth"];
    else parameters["cel_smooth"] = apply && smooth === true;
    return { ...s, parameters };
  }) };
}

export function animaticRoutes(graphs: WirePipeline[], catalog: Catalog | undefined): AnimaticRoute[] {
  if (!catalog) return [];
  return graphs.flatMap<AnimaticRoute>(pipe => {
    const steps = pipe.steps.map(step => ({ step, entry: findComponent(catalog, step.node_id, step.component_id) }));
    if (steps.some(({ entry }) => !entry || entry.node.stale || entry.descriptor.state !== "ready")) return [];
    const encoders = steps.flatMap(({ step, entry }) => {
      const facts = entry?.descriptor.facts?.["studio_animatic"];
      return isRecord(facts) && facts["version"] === 1 ? [{ step, facts }] : [];
    });
    if (encoders.length !== 1 || !encoders[0]) return [];
    const { step, facts } = encoders[0];
    const finish = finishOption(step, facts);
    const frames = publicInput(pipe, step, facts["frames"], "media.previs-frames.v1");
    const audio = publicInput(pipe, step, facts["audio"], "media.audio.v1");
    if (!frames || typeof facts["asset"] !== "string") return [];
    const hasMotion = steps.some(({ entry }) => entry?.descriptor.provider_id === "h3.dit");
    if (hasMotion) {
      if (!Array.isArray(facts["endpoints"]) || facts["video"] !== "video" ||
          !frames.required || !externalFrames(step, frames.name)) return [];
      const trial = recognizeTrial(pipe, step, item => steps.find(s => s.step === item)?.entry?.descriptor.provider_id);
      return trial ? [{ pipe, frames: frames.name, audio: undefined, port: "final", trial, finish }] : [];
    }
    if (pipe.inputs.some(p => p.required && p.name !== frames.name && p.name !== audio?.name)) return [];
    const port = mediaResults(pipe, catalog, step, facts["asset"]);
    return port === undefined ? [] : [{ pipe, frames: frames.name, audio, port, trial: null, finish }];
  });
}

function externalFrames(step: WireStep, name: string): boolean {
  const binding = step.inputs["frames"];
  return !!binding && "from_input" in binding && binding.from_input === name;
}
