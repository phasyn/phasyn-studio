// The 參考生成 template fills the recommended reference image short edge (736) into a new route's conditioning step,
// over the provider's schema default (2048, the pinned path when the field is omitted); a provider whose enum lacks the
// value gets nothing filled.
import { describe, expect, it } from "vitest";
import { componentEntries } from "@/api/catalog";
import { catalog, descriptor, fixtureValue } from "@/test/fixtures";
import { NODE_A_ID } from "@/test/ids";
import { templateDefault } from "./catalogIndex";
import { buildFromTemplate, templateById } from "./templates";

function conditioning(edges: (number | null)[]) {
  return descriptor(NODE_A_ID, "te", "h3.conditioning", {
    parametersSchema: {
      type: "object",
      properties: {
        task: { enum: ["t2va", "fl2va", "ref2va"] },
        reference_image_short_edge: { type: ["integer", "null"], enum: edges, default: 2048 },
      },
    },
  });
}

function teParameters(edges: (number | null)[]): Record<string, unknown> {
  const spec = templateById("reference");
  const built = buildFromTemplate(spec, [{ slot: { id: "conditioning" }, descriptor: conditioning(edges) }], "p", "p");
  return built.pipeline.steps[0]?.parameters ?? {};
}

describe("reference template", () => {
  it("leaves the DiT unselected unless an available FP8 PAI 8 component matches the template", () => {
    const slot = fixtureValue(templateById("reference").slots.find((item) => item.id === "denoise"), "denoise");
    const slow = descriptor(NODE_A_ID, "dit-ref2va-fp8-pai8", "h3.dit", { invoke: { steps: 50 } });
    const fast = descriptor(NODE_A_ID, "fast", "h3.dit", {
      providerOptions: { variant: "ref2va", mode: "approximate", lora: { manifest_path: "renamed.json" } },
      invoke: { steps: 8, video_shift: 12, audio_shift: 3 },
      facts: { lora_compatibility: { rules: [{ role: "acceleration", id: "pai-h3-ref2va-acc8" }] } },
    });
    fast.settings.stored.load.precision = { quantization: { scheme: "fp8_e4m3" } };
    const candidates = componentEntries(catalog([slow, fast])).map(({ key, node, descriptor }) => ({ value: key, node, descriptor, provider: null, kind: "dit.denoise" }));
    expect(templateDefault("reference", slot, candidates)?.descriptor).toBe(fast);
    expect(templateDefault("reference", slot, candidates.slice(0, 1))).toBeNull();
    expect(templateDefault("generation", { ...slot, variant: "fl2va" }, candidates)).toBeNull();
    fast.component_id = "x-fast";
    expect(templateDefault("reference", slot, candidates)).toBeNull();
  });

  it("chooses 736 over the schema default", () => {
    expect(teParameters([null, 736, 768, 1024, 2048])).toEqual({ task: "ref2va", reference_image_short_edge: 736 });
  });

  it("fills nothing when the provider does not offer 736", () => {
    expect(teParameters([null, 1024, 2048])).toEqual({ task: "ref2va" });
  });
});
