import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { installFakeApi } from "@/test/fakeApi";
import { contractFixture, fileRef, studioProject, studioShot } from "@/test/fixtures";
import { FIXED_TIME } from "@/test/ids";
import { renderWithProviders } from "@/test/render";
import { exampleCatalog } from "../model/studioFixtures";
import { StudioProvider } from "../StudioProvider";
import { useStudio } from "../studioContext";
import { DEFAULT_SCENE } from "./composition";
import { PrevisDialog } from "./PrevisDialog";
import { PrevisPainter } from "./spacePainter";

// jsdom has neither image decoding nor a canvas. Keep the real dialog, editor and project reducer.
vi.mock("./useLayerImages", () => ({ useLayerImages: () => ({ images: new Map(), problem: null, loading: false }) }));
afterEach(() => { vi.restoreAllMocks(); });

function Board() {
  const shot = useStudio().project.shots[0];
  return shot ? <PrevisDialog shot={shot} /> : null;
}

const button = (name: string) => screen.getByRole("button", { name });
const drawing = (frame: number) =>
  within(screen.getByRole("region", { name: "原畫軌" })).getByRole("button", { name: new RegExp(`第 ${String(frame)} 格`) });

async function openEditor() {
  vi.spyOn(PrevisPainter.prototype, "draw").mockImplementation(() => undefined);
  const shot = studioShot({
    frames: 56,
    previs: {
      ...DEFAULT_SCENE,
      layers: [{
        id: "plane", name: "board", kind: "image", item_id: "one", color: "#eeeeee",
        keys: [{ frame: 0, x: 50, y: 50, scale: 100 }],
        drawings: [{ frame: 9, item_id: "two" }, { frame: 17, item_id: "one" }],
      }],
    },
  });
  const project = studioProject({
    shots: [shot],
    library: ["one", "two"].map(item_id => ({
      item_id, kind: "image", name: item_id, file: fileRef(item_id, { media_type: "image/png" }),
      created_at: FIXED_TIME, width: 768, height: 448, has_audio: false, duration_seconds: null,
    })),
  });
  installFakeApi({
    "GET /api/catalog": () => exampleCatalog(),
    "GET /api/pipelines": () => ({ items: [] }),
    "GET /api/runs": () => ({ items: [], next_cursor: null }),
    "GET /api/cost-profiles": () => ({ computed_at: FIXED_TIME, items: [] }),
    "PUT /api/studio/projects/project-1": ({ body }) => {
      const doc = contractFixture("StudioProject", body);
      return { ...doc, revision: doc.revision + 1 };
    },
  });
  const { user } = renderWithProviders(<StudioProvider initial={project}><Board /></StudioProvider>, {
    route: "/studio/generate?project=project-1",
  });
  await user.click(button("構圖預演"));
  await screen.findByRole("region", { name: "原畫軌" });
  return user;
}

describe("previs dialog", () => {
  it("separates blocking from drawing edits and restores it on undo", async () => {
    const user = await openEditor();
    await user.click(button("走位接鏡"));
    await user.click(button("建立雙人走位圖"));
    const map = button("俯視走位圖");
    expect(button("在畫面標記 角色甲")).toBeInTheDocument();
    fireEvent.keyDown(map, { key: "ArrowRight", shiftKey: true });
    expect(screen.getByText(/橫向 -2.0 m/)).toBeInTheDocument();
    await user.click(button("最後一格"));
    await user.click(button("記錄此格"));
    expect(button("第 55 格")).toBeInTheDocument();
    await user.click(button("復原"));
    expect(screen.queryByRole("button", { name: "第 55 格" })).toBeNull();
    await user.click(button("圖層與機位"));
    expect(screen.queryByRole("button", { name: "俯視走位圖" })).toBeNull();
    expect(drawing(9)).toBeInTheDocument();
    await user.click(button("走位接鏡"));
    expect(screen.getByText(/橫向 -2.0 m/)).toBeInTheDocument();
  });
  it("keeps undo local after a timing button disables itself, a drawing is removed or a new one is added", async () => {
    const user = await openEditor();
    await user.click(drawing(9));
    for (let step = 0; step < 3; step++) await user.click(button("延後 2 格"));
    expect(button("延後 2 格")).toBeDisabled();
    expect(drawing(15)).toHaveAttribute("aria-pressed", "true");
    await user.keyboard("{Meta>}z{/Meta}");
    expect(drawing(13)).toHaveAttribute("aria-pressed", "true");
    await user.click(button("移除這次換圖"));
    expect(button("移除這次換圖")).toBeDisabled();
    await user.keyboard("{Control>}z{/Control}");
    expect(drawing(13)).toHaveAttribute("aria-pressed", "true");

    fireEvent.change(screen.getByLabelText("預演播放頭"), { target: { value: "7" } });
    await user.selectOptions(screen.getByLabelText("素材圖層來源"), "two");
    await user.click(button("從這格換圖"));
    expect(drawing(7)).toHaveAttribute("aria-pressed", "true");
    await user.keyboard("{Meta>}z{/Meta}");
    expect(drawing(0)).toHaveAttribute("aria-pressed", "true");
    await user.keyboard("{Meta>}{Shift>}z{/Shift}{/Meta}");
    expect(drawing(7)).toHaveAttribute("aria-pressed", "true");
    const input = screen.getByLabelText("預演圖層名稱");
    await user.click(input);
    await user.keyboard("{Control>}z{/Control}");
    expect(input).toHaveFocus();
    expect(drawing(7)).toHaveAttribute("aria-pressed", "true");
  });

  it("recovers the shortcut after dragging a layer leaves focus on the dialog", async () => {
    const user = await openEditor();
    await user.click(drawing(9));
    const canvas = screen.getByLabelText("預演畫面");
    Object.defineProperty(canvas, "setPointerCapture", { value: vi.fn() });
    vi.spyOn(canvas, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 768, 448));
    screen.getByRole("dialog").focus();
    fireEvent.pointerDown(canvas, { pointerId: 1, button: 0, clientX: 20, clientY: 20 });
    fireEvent.pointerUp(canvas, { pointerId: 1, button: 0, clientX: 60, clientY: 20 });
    expect(button("移除當前關鍵格")).toBeEnabled();
    await user.keyboard("{Meta>}z{/Meta}");
    expect(button("移除當前關鍵格")).toBeDisabled();
    expect(drawing(9)).toHaveAttribute("aria-pressed", "true");
  });

  it("seeds a valid first sound trial and keeps the start and end of each mode independent", async () => {
    const user = await openEditor();
    await user.click(button("試拍與輸出"));
    const sound = screen.getByLabelText("H3 有聲試拍");
    const start = screen.getByLabelText("起始影格");
    const end = screen.getByLabelText(/結束影格/);
    fireEvent.change(start, { target: { value: "3" } });
    fireEvent.change(end, { target: { value: "38" } });
    await user.click(sound);
    expect(start).toHaveValue(3);
    expect(end).toHaveValue(25);
    fireEvent.change(start, { target: { value: "5" } });
    await user.click(button("39 格"));
    await user.click(sound);
    expect(start).toHaveValue(3);
    expect(end).toHaveValue(38);
    fireEvent.change(end, { target: { value: "40" } });
    await user.click(sound);
    expect(start).toHaveValue(5);
    expect(end).toHaveValue(44);
    await user.click(sound);
    expect(end).toHaveValue(40);
  });
});
