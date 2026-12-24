import { describe, expect, it } from "vitest";
import { fixtureValue, studioProject, studioShot } from "@/test/fixtures";
import { NODE_A_ID, PIPELINE_ID } from "@/test/ids";
import { rankModeRoutes } from "./generationMode";
import { defaultRouteFor, deriveStudioRoutes, pickDefaultRoute } from "./routes";
import { exampleCatalog, fl2vaPipeline, ref2vaPipeline, t2vaPipeline } from "./studioFixtures";

function nativeCatalog() {
  const catalog = exampleCatalog();
  const components = fixtureValue(catalog.nodes.find((node) => node.node_id === NODE_A_ID), "node").components;
  for (const variant of ["fl2va", "ref2va"]) {
    const dit = fixtureValue(components.find((component) => component.component_id === `dit-${variant}-bf16-base`), variant);
    dit.settings.stored.load.precision = { quantization: { scheme: "fp8_e4m3" } };
    dit.settings.stored.load.provider_options = { variant, mode: "approximate", loras: [{ manifest_path: "style.json", scale: 0.5 }, { manifest_path: `pai-h3-${variant}-acc8.json`, scale: 1 }] };
    dit.settings.stored.invoke = { steps: 8, video_shift: 12, audio_shift: 3 };
  }
  return catalog;
}

describe("native H3 automatic routes", () => {
  it("prefers a ready local PAI pipeline by task and keeps explicit choices", () => {
    const catalog = nativeCatalog();
    const pipelines = [ref2vaPipeline(), fl2vaPipeline(), t2vaPipeline(), t2vaPipeline(PIPELINE_ID.t2va, NODE_A_ID, "te-gpu0")];
    const routes = deriveStudioRoutes(pipelines, catalog);
    expect(pickDefaultRoute(routes)?.id).toBe(PIPELINE_ID.t2va);
    const context = { routes, catalog, project: studioProject(), shot: studioShot() };
    expect(rankModeRoutes("references", context)[0]?.id).toBe(PIPELINE_ID.ref2va);
    expect(rankModeRoutes("image", context)[0]?.id).toBe(PIPELINE_ID.fl2va);
    const manual = deriveStudioRoutes(pipelines, exampleCatalog());
    expect(pickDefaultRoute(manual)).toBeUndefined();
    expect(defaultRouteFor(context.project, manual)).toBe(PIPELINE_ID.t2va);
  });

  it("does not fall back to an unaccelerated pipeline or trust a local name", () => {
    const catalog = nativeCatalog();
    const bad = t2vaPipeline(PIPELINE_ID.t2va, NODE_A_ID, "te-gpu0");
    const fast = t2vaPipeline();
    const audio = fixtureValue(bad.steps.find((step) => step.step_id === "audio"), "audio");
    audio.inputs["latent"] = { from_input: "other" };
    expect(pickDefaultRoute(deriveStudioRoutes([bad, fast], catalog))?.id).toBe(fast.pipeline_id);
    expect(pickDefaultRoute(deriveStudioRoutes([bad], catalog))).toBeUndefined();
    const slow = exampleCatalog({ "dit-fl2va-bf16-base": { invoke: { steps: 50 } } });
    expect(pickDefaultRoute(deriveStudioRoutes([fast], slow))).toBeUndefined();
  });

  it("keeps x- routes and denoisers available only for explicit selection", () => {
    const catalog = nativeCatalog();
    const pipeline = t2vaPipeline();
    const dit = fixtureValue(catalog.nodes.flatMap((node) => node.components).find((component) => component.component_id === "dit-fl2va-bf16-base"), "dit");
    const routes = () => deriveStudioRoutes([pipeline], catalog);
    expect(pickDefaultRoute(routes())?.id).toBe(pipeline.pipeline_id);
    const label = pipeline.label;
    pipeline.label = "X-preview";
    expect(pickDefaultRoute(routes())).toBeUndefined();
    pipeline.label = label;
    dit.label = "x-preview";
    expect(pickDefaultRoute(routes())).toBeUndefined();
    expect(routes()[0]?.ready).toBe(true);
  });

  it("requires native attention for automatic selection", () => {
    const catalog = nativeCatalog();
    const dit = fixtureValue(catalog.nodes.flatMap((node) => node.components).find((component) => component.component_id === "dit-fl2va-bf16-base"), "dit");
    const load = dit.settings.stored.load;
    load.provider_options = { ...load.provider_options, ext_attention: {} };
    expect(pickDefaultRoute(deriveStudioRoutes([t2vaPipeline()], catalog))).toBeUndefined();
  });

  it("checks effective sampling, attention and availability before selecting a route", () => {
    const catalog = nativeCatalog();
    for (const params of [{ steps: 50 }, { video_shift: 6 }, { audio_shift: 4 }, { ext_attn: true }, { ext_attn: false }, { custom_option: 2 }, { lora_scales: { "pai-h3-fl2va-acc8": 0 } }]) {
      const pipeline = t2vaPipeline("p", NODE_A_ID, "te-gpu0", params);
      expect(pickDefaultRoute(deriveStudioRoutes([pipeline], catalog))).toBeUndefined();
    }
    const dit = fixtureValue(catalog.nodes.flatMap((node) => node.components).find((component) => component.provider_id === "h3.dit"), "dit");
    dit.state = "stopped";
    expect(pickDefaultRoute(deriveStudioRoutes([t2vaPipeline()], catalog))).toBeUndefined();
    dit.state = "ready";
    const load = dit.settings.stored.load;
    for (const option of [{ mode: "exact" }, { ref_kv_cache: { mode: "skip" } }, { attention: { provider: "subblock_sparse_attn" } }]) {
      dit.settings.loaded = { ...load, provider_options: { ...load.provider_options, ...option } };
      expect(pickDefaultRoute(deriveStudioRoutes([t2vaPipeline()], catalog))).toBeUndefined();
    }
    dit.settings.loaded = { ...dit.settings.stored.load, precision: { quantization: { scheme: "none" } } };
    expect(pickDefaultRoute(deriveStudioRoutes([t2vaPipeline()], catalog))).toBeUndefined();
  });
});
