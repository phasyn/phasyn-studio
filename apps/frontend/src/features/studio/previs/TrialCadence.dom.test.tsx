import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fileRef } from "@/test/fixtures";
import { TrialCadence } from "./TrialCadence";
import type { DrawingSet } from "./trialDrawings";

const originalContext = Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, "getContext");
afterEach(() => {
  if (originalContext) Object.defineProperty(HTMLCanvasElement.prototype, "getContext", originalContext);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const button = (name: string) => screen.getByRole("button", { name });

function open(room = 22) {
  const preview = vi.fn<() => void>();
  const retry = vi.fn<() => void>();
  const save = vi.fn<(drawings: DrawingSet) => void>();
  const set: DrawingSet = {
    run: "take",
    clip: {
      project: "project", shot: "one", id: "recording", seed: 74, prompt: "turn", start: 5,
      asset: {
        asset_id: "final", kind: "final", complete: true, file: fileRef("clip", { media_type: "video/mp4" }),
        width: 1280, height: 736, frame_count: 22, fps: { num: 24, den: 1 }, actual_settings: {}, source_latent: null,
      },
    },
    poses: Array.from({ length: 22 }, (_, frame) => ({
      file: fileRef(String(frame), { media_type: "image/png" }), frame, port: "pose_" + String(frame),
    })),
  };
  const sample = new Uint8ClampedArray([0, 0, 0, 255]);
  const drawImage = vi.fn();
  Object.defineProperty(HTMLCanvasElement.prototype, "getContext", {
    value: () => ({ drawImage, getImageData: () => ({ data: sample }) }),
  });
  const { container } = render(<details open><summary>試拍</summary>
    <TrialCadence set={set} save={save} pending={false} room={room} retry={retry} preview={preview} />
  </details>);
  const poses = Array.from(container.querySelectorAll("img"));
  function load() {
    poses.forEach((image, i) => {
      sample[0] = i * 7;
      fireEvent.load(image);
    });
  }
  return { save, preview, set, load, poses, drawImage, retry };
}

describe("timing a sound trial", () => {
  it("locks an original pose at a new time and saves just the shortened selection", () => {
    const { save, set, load, drawImage } = open();
    expect(button("保存短版原畫")).toBeDisabled();
    load();
    expect(drawImage).toHaveBeenCalledTimes(22);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "6" } });
    expect(button("★ 16 → 6")).toBeEnabled();
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "6" } });
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(button("保存短版原畫")).toBeDisabled();
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "11" } });
    fireEvent.click(button("保存短版原畫"));
    const chosen = save.mock.calls[0]?.[0];
    expect(chosen?.poses).toHaveLength(11);
    expect(chosen?.poses[0]).toEqual(set.poses[0]);
    expect(chosen?.poses[6]).toEqual(set.poses[11]);
    expect(chosen?.poses.at(-1)).toEqual(set.poses.at(-1));
    expect(chosen?.beats).toEqual([{ source: 11, target: 6 }]);
    expect(set.poses).toHaveLength(22);
  });
  it("stops the clock on collapse and keeps the locked pose on reopening", () => {
    vi.useFakeTimers();
    const { preview, load } = open();
    load();
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "6" } });
    fireEvent.click(button("試播動作"));
    act(() => { vi.advanceTimersByTime(80); });
    expect(preview).toHaveBeenCalledTimes(3);
    const panel = screen.getByText("試拍").closest("details");
    if (!panel) throw new Error("Missing disclosure");
    panel.open = false;
    act(() => { vi.advanceTimersByTime(1); });
    expect(preview).toHaveBeenLastCalledWith(null);
    preview.mockClear();
    act(() => { vi.advanceTimersByTime(700); });
    expect(preview).not.toHaveBeenCalled();
    panel.open = true;
    act(() => { vi.advanceTimersByTime(1); });
    expect(button("試播動作")).toBeEnabled();
    expect(button("★ 16 → 6")).toBeEnabled();
    fireEvent.click(button("試播動作"));
    act(() => { vi.advanceTimersByTime(800); });
    expect(preview).toHaveBeenCalledTimes(11);
    expect(preview).toHaveBeenLastCalledWith(expect.objectContaining({ label: "原片 26 → 短版 10" }));
  });
  it("never saves over the library limit or with missing samples", () => {
    const { load, poses, save, retry } = open(10);
    load();
    expect(button("保存短版原畫")).toBeDisabled();
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "10" } });
    expect(button("保存短版原畫")).toBeEnabled();
    const frame = poses[8];
    if (!frame) throw new Error("Missing image");
    fireEvent.error(frame);
    expect(button("試播動作")).toBeDisabled();
    fireEvent.click(button("保存短版原畫"));
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(button("擷取 22 張"));
    expect(retry).toHaveBeenCalledOnce();
  });
  it("moves keyboard focus by column and row without changing the current pin", () => {
    const { load, poses } = open();
    load();
    const first = poses[0]?.closest("button");
    if (!first) throw new Error("Missing button");
    first.focus();
    fireEvent.keyDown(first, { key: "ArrowRight" });
    expect(poses[1]?.closest("button")).toHaveFocus();
    fireEvent.keyDown(document.activeElement ?? first, { key: "ArrowDown" });
    expect(poses[4]?.closest("button")).toHaveFocus();
    expect(poses[11]?.closest("button")).toHaveAttribute("aria-pressed", "true");
  });
});
