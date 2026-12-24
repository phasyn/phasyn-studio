import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fileRef } from "@/test/fixtures";
import { renderWithProviders } from "@/test/render";
import { SAMPLE_HEIGHT, SAMPLE_WIDTH } from "./beatMatch";
import { MatchViewer } from "./MatchViewer";
import type { DrawingSet } from "./trialDrawings";

const original = Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, "getContext");
afterEach(() => {
  if (original) Object.defineProperty(HTMLCanvasElement.prototype, "getContext", original);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function set(name: string): DrawingSet {
  return {
    run: "paired",
    clip: {
      id: "take", project: "film", shot: "one", start: 10, seed: 3, prompt: "pause",
      asset: {
        asset_id: name, kind: "final", complete: true, file: fileRef(name, { media_type: "video/mp4" }),
        width: 960, height: 544, frame_count: 22, fps: { num: 24, den: 1 }, source_latent: null, actual_settings: {},
      },
    },
    poses: Array.from({ length: 22 }, (_, frame) => ({
      file: fileRef(name + String(frame), { media_type: "image/png" }), frame, port: name + String(frame),
    })),
  };
}

const action = (name: string) => screen.getByRole("button", { name });

function open(broken = false) {
  let failed = broken;
  vi.stubGlobal("Image", class {
    naturalWidth = failed ? 480 : 960;
    naturalHeight = 544;
    src = "";
    decode() { return Promise.resolve(); }
  });
  Object.defineProperty(HTMLCanvasElement.prototype, "getContext", {
    configurable: true,
    value: () => {
      let level = 0;
      return {
        drawImage(image: HTMLImageElement) {
          const n = Number(/\d+$/.exec(image.src)?.[0]);
          const beat = image.src.includes("board") ? 7 : 9;
          level = n < 3 ? 0 : n < beat ? 40 : n < 12 ? 80 : n < 16 ? 120 : 160;
        },
        getImageData: () => ({ data: new Uint8ClampedArray(SAMPLE_WIDTH * SAMPLE_HEIGHT * 4).fill(level) }),
      };
    },
  });
  renderWithProviders(<MatchViewer pair={{ board: set("board"), trial: set("pose") }} />);
  return () => { failed = false; };
}

describe("compare a trial against its storyboard", () => {
  it("uses timeline positions, shows a match on request and clears it on a new crop or frame", async () => {
    open();
    const slider = screen.getByRole("slider", { name: "對照影格" });
    expect(slider).toHaveAttribute("min", "10");
    expect(action("上一格")).toBeDisabled();
    fireEvent.change(slider, { target: { value: "17" } });
    await waitFor(() => { expect(action("檢查這個姿勢")).toBeEnabled(); });
    fireEvent.click(action("檢查這個姿勢"));
    expect(screen.getByRole("status")).toHaveTextContent("姿勢從第 17 格開始，試拍估計晚 2 格。");
    expect(screen.getByAltText("有聲試拍 · 第 17 格")).toBeInTheDocument();
    fireEvent.click(action("看試拍第 19 格"));
    expect(screen.getByAltText("拍攝時的分鏡 · 第 17 格")).toBeInTheDocument();
    expect(screen.getByAltText("有聲試拍 · 第 19 格")).toBeInTheDocument();
    fireEvent.click(action("左側"));
    expect(screen.getByAltText("有聲試拍 · 第 17 格")).toBeInTheDocument();
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    fireEvent.click(action("檢查這個姿勢"));
    fireEvent.click(action("下一格"));
    expect(screen.getByAltText("有聲試拍 · 第 18 格")).toBeInTheDocument();
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("keeps manual scrubbing available after a decode mismatch and accepts a retry", async () => {
    const fix = open(true);
    expect(await screen.findByRole("alert")).toHaveTextContent("無法讀取完整的影格");
    expect(action("檢查這個姿勢")).toBeDisabled();
    fireEvent.click(action("下一格"));
    expect(screen.getByAltText("拍攝時的分鏡 · 第 11 格")).toBeInTheDocument();
    fix();
    fireEvent.click(action("重新載入"));
    await waitFor(() => { expect(action("檢查這個姿勢")).toBeEnabled(); });
    fireEvent.click(action("檢查這個姿勢"));
    expect(screen.getByRole("status")).toHaveTextContent("首尾姿勢只供逐格對照。");
  });
});
