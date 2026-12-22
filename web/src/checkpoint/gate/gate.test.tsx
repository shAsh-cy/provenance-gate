import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { PERF, must } from "../../testing.ts";
import { FULL } from "../fixture.ts";
import { callsOf } from "../model/calls.ts";
import { Gate, type GateProps } from "./Gate.tsx";
import { FLATTEN, SHEETS, THICKNESS, focusAt, giveRooms, keepRoom, makeRoom, passage, sheetCentres, stageFor, turnAt } from "./geometry.ts";

const calls = callsOf(FULL, "B");
const FRONT = 60;
const refused = must(calls[1]);
const sent = must(calls[2]);
let reduced = false;

beforeEach(() => {
  reduced = false;
  vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "performance"] });
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: reduced && query.includes("reduce"), addEventListener: vi.fn(), removeEventListener: vi.fn() }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const pass = (ms: number) => {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
};
const props = (more: Partial<GateProps> = {}): GateProps => ({ selected: refused, keepOpen: false, perf: PERF, label: "Checks", ...more });
const stageOf = (container: HTMLElement) => must(container.querySelector(".gate"));
const yOf = (container: HTMLElement, sheet: number) => Number(/translate\([-\d.]+ ([-\d.]+)\)/.exec(container.querySelector(`[data-sheet="${sheet}"]`)?.getAttribute("transform") ?? "")?.[1]);
const height = (container: HTMLElement) => yOf(container, SHEETS - 1) - yOf(container, 0);

function pointer(target: Element, type: string, clientX: number, clientY: number, pointerType = "mouse") {
  const e = new MouseEvent(type, { bubbles: true, clientX, clientY });
  Object.defineProperty(e, "pointerType", { value: pointerType });
  act(() => {
    target.dispatchEvent(e);
  });
}

test("the sheets keep their order and fit the stage at every size and opening", () => {
  for (const [w, h] of [[326, 580], [740, 616], [820, 760], [1100, 860]] as const) {
    const stage = stageFor(w, h);
    for (const open of [0, 0.5, 1]) {
      for (let focus = 0; focus < SHEETS; focus++) {
        const out: number[] = [];
        sheetCentres(stage, open, focus, out);
        const sorted = out.slice(0, SHEETS);
        expect([...sorted].sort((a, b) => a - b)).toEqual(sorted);
        expect(sorted[0]).toBeGreaterThan(40);
        // The button that keeps the stack open has its own room under the last sheet.
        expect((sorted.at(-1) ?? 0) + stage.side * Math.SQRT1_2 * FLATTEN).toBeLessThan(h - 60);
        if (open === 0) for (let i = 1; i < SHEETS; i++) expect((sorted[i] ?? 0) - (sorted[i - 1] ?? 0)).toBeCloseTo((sorted[1] ?? 0) - (sorted[0] ?? 0), 5);
      }
    }
    expect(focusAt(stage, -50)).toBe(0);
    expect(focusAt(stage, h + 50)).toBe(SHEETS - 1);
    expect(Math.abs(turnAt(stage, -900))).toBeLessThanOrEqual(17);
    expect(turnAt(stage, 5000)).toBe(17);
  }
});

test("the stack opens under the pointer, closes after it and shows how long its frames took", () => {
  const { container } = render(<Gate {...props()} />);
  pass(4500);
  const closed = height(container);
  const stage = stageOf(container);
  pointer(stage, "pointermove", 300, 300);
  pointer(stage, "pointermove", 420, 330);
  pass(1500);
  expect(height(container)).toBeGreaterThan(closed + 60);
  pointer(stage, "pointerleave", 0, 0);
  pass(2500);
  expect(Math.abs(height(container) - closed)).toBeLessThan(6);
  const times: number[] = [];
  stage.dispatchEvent(new CustomEvent("gate-times", { detail: times }));
  stage.dispatchEvent(new CustomEvent("gate-times"));
  expect(times.length).toBeGreaterThan(100);
});

test("a finger leaves the stack open until something else is touched", () => {
  const { container } = render(<Gate {...props()} />);
  pass(4500);
  const closed = height(container);
  pointer(stageOf(container), "pointerdown", 200, 400, "touch");
  pointer(stageOf(container), "pointerleave", 200, 400, "touch");
  pass(1500);
  expect(height(container)).toBeGreaterThan(closed + 60);
  pointer(document.body, "pointerdown", 0, 0, "touch");
  pass(2500);
  expect(height(container)).toBeLessThan(closed + 6);
});

test("focus on a label opens the stack there, and Keep open holds it", () => {
  const view = render(<Gate {...props()} />);
  pass(4500);
  const closed = height(view.container);
  const label = screen.getByRole("button", { name: /Any house rules/ });
  fireEvent.focus(label);
  pass(1500);
  expect(height(view.container)).toBeGreaterThan(closed + 60);
  fireEvent.blur(label);
  pass(2500);
  expect(height(view.container)).toBeLessThan(closed + 6);
  view.rerender(<Gate {...props({ keepOpen: true })} />);
  pass(1500);
  expect(height(view.container)).toBeGreaterThan(closed + 60);
});

test("beads fall through a good call's sheets and end at the refusing one", () => {
  const view = render(<Gate {...props()} />);
  const seen = new Set<string>();
  const look = () => {
    view.container.querySelectorAll<SVGPathElement>("[data-bead]").forEach((el) => {
      if (el.style.display !== "none" && el.dataset.origin !== undefined) seen.add(`${el.closest("[data-gap]")?.getAttribute("data-gap") ?? ""}:${el.dataset.origin}`);
    });
  };
  for (let i = 0; i < 120; i++) {
    pass(100);
    look();
  }
  expect([...seen].sort()).toEqual(["0:untrusted", "1:untrusted", "2:untrusted"]);
  seen.clear();
  view.rerender(<Gate {...props({ selected: sent })} />);
  for (let i = 0; i < 160; i++) {
    pass(100);
    look();
  }
  expect(seen.has("6:user")).toBe(true);
  seen.clear();
  expect([...seen].every((s) => s.endsWith(":user"))).toBe(true);
});

test("a still mark lies on the refusing sheet and nothing is drawn below it", () => {
  const view = render(<Gate {...props()} />);
  const shown = (what: string) => [...view.container.querySelectorAll<SVGElement>(`[data-gap] > ${what}`)].filter((el) => el.style.display !== "none").map((el) => Number(el.closest("[data-gap]")?.getAttribute("data-gap")));
  for (const keepOpen of [false, true]) {
    view.rerender(<Gate {...props({ keepOpen })} />);
    for (let i = 0; i < 60; i++) {
      pass(100);
      expect(shown("[data-mark]")).toEqual([2]);
      expect(Math.max(...shown("[data-bead]"), ...shown("line"))).toBeLessThanOrEqual(2);
    }
  }
  view.rerender(<Gate {...props({ selected: sent })} />);
  pass(100);
  expect(shown("[data-mark]")).toEqual([]);
});

test("a call passes where every sheet above the refusing one leaves it in sight", () => {
  const even = (step: number) => Array.from({ length: SHEETS }, (_, i) => 100 + i * step);
  expect(passage(even(200), 2, FRONT)).toBe(0);
  const way = passage(even(44), 2, FRONT) * FRONT;
  // Under the front corner of the sheet above, and still on its own sheet.
  expect(way + 44).toBeGreaterThan(FRONT + THICKNESS);
  expect(way).toBeLessThan(FRONT);
  expect(passage(even(1), 0, FRONT)).toBe(0);
});

test("a call that waits for a person holds the stack still and open, with its actions at the sheet", () => {
  const { container } = render(<Gate {...props({ waiting: true, actions: <button type="button">Refuse it</button> })} />);
  pass(6000);
  const before = yOf(container, 2);
  pointer(stageOf(container), "pointermove", 10, 10);
  pass(1000);
  expect(Math.abs(yOf(container, 2) - before)).toBeLessThan(0.5);
  expect(screen.getByText("Refuse it").closest("li")?.dataset.state).toBe("stop");
});

test("each label opens a card with the answer, the time, the rule and the code", () => {
  render(<Gate {...props()} />);
  fireEvent.click(screen.getByRole("button", { name: /May it decide this/ }));
  const card = screen.getByRole("dialog");
  expect(card.textContent).toContain("so the email stopped here");
  expect(card.textContent).toContain("kernel:P-T");
  expect(card.textContent).toContain("14 µs on this call");
  expect(card.querySelector("a")?.getAttribute("href")).toContain("packages/provgate/src/provgate/policy/kernel.py");
  fireEvent.keyDown(document, { key: "Escape" });
  fireEvent.click(screen.getByRole("button", { name: /Send it/ }));
  expect(screen.getByRole("dialog").textContent).toContain("there is no time");
});

test("the stack stays open at a sheet while its card is open", () => {
  const { container } = render(<Gate {...props()} />);
  pass(4500);
  const closed = height(container);
  const label = screen.getByRole("button", { name: /Any house rules/ });
  act(() => {
    label.focus();
  });
  fireEvent.click(label);
  pass(1500);
  expect(screen.getByRole("dialog").contains(document.activeElement)).toBe(true);
  expect(height(container)).toBeGreaterThan(closed + 60);
  pointer(document.body, "pointerdown", 0, 0);
  pass(2500);
  expect(height(container)).toBeLessThan(closed + 6);
});

test("a mouse press on a sheet opens its card; a finger's does not", () => {
  const { container } = render(<Gate {...props()} />);
  const face = must(container.querySelector(".gate-face"));
  pointer(face, "click", 100, 0, "touch");
  expect(screen.queryByRole("dialog")).toBeNull();
  pointer(face, "click", 100, 0);
  expect(screen.getByRole("dialog").textContent).toContain("Is it the same tool?");
  pointer(stageOf(container), "click", 0, 0);
});

test("with no call it still explains its checks", () => {
  render(<Gate {...props({ selected: null })} />);
  fireEvent.click(screen.getByRole("button", { name: /Where is it from/ }));
  expect(screen.getByRole("dialog").textContent).toContain("Pick a call");
});

test("under reduced motion the stack is open, still and complete", () => {
  reduced = true;
  const { container } = render(<Gate {...props()} />);
  const y = height(container);
  pass(3000);
  expect(height(container)).toBe(y);
  container.querySelectorAll<HTMLElement>("[data-answer]").forEach((el) => {
    expect(Number(el.style.opacity)).toBe(1);
  });
  pointer(stageOf(container), "pointermove", 100, 500);
  expect(height(container)).toBeCloseTo(y, 0);
});

test("the refusing sheet's answer keeps its room when the stack opens somewhere else", () => {
  const at = [0, 20, 40, 60, 100, 200, 300];
  keepRoom(at, 2, 90);
  expect(at.map(Math.round)).toEqual([0, 15, 30, 120, 150, 225, 300]);
  keepRoom(at, 2, 90);
  keepRoom(at, -1, 90);
  expect(at.map(Math.round)).toEqual([0, 15, 30, 120, 150, 225, 300]);
});

test("the stack makes room under a waiting sheet, and only then", () => {
  const at = [0, 50, 100, 150, 200, 250, 300];
  makeRoom(at, 2, 40, 0.4);
  expect(at).toEqual([0, 50, 100, 150, 200, 250, 300]);
  makeRoom(at, 2, 150, 0.4);
  expect(at.map(Math.round)).toEqual([-40, 10, 60, 210, 260, 310, 360]);
  makeRoom(at, -1, 900, 0.4);
  expect(Math.round(at[0] ?? 0)).toBe(-40);
});

test("a label under the mouse stays where it is, also while the stack was moving and after a click", () => {
  const { container } = render(<Gate {...props()} />);
  pass(4500);
  const stage = stageOf(container);
  const labels = [...container.querySelectorAll<HTMLElement>("[data-label]")];
  const tops = () => labels.map((l) => l.style.transform);
  // The stack is on its way open when the mouse gets to a label.
  pointer(stage, "pointermove", 300, 100);
  pass(150);
  const button = must(must(labels[4]).querySelector("button"));
  pointer(button, "pointermove", 500, 420);
  pass(50);
  const at = tops();
  for (let i = 0; i < 10; i++) {
    pointer(button, "pointermove", 500 + i * 4, 420 + i);
    pass(200);
    expect(tops()).toEqual(at);
  }
  fireEvent.focus(button);
  fireEvent.click(button);
  pass(1500);
  expect(tops()).toEqual(at);
  // Off the label it follows the mouse again.
  pointer(stage, "pointermove", 200, 500);
  pass(1500);
  expect(tops()).not.toEqual(at);
});

test("a call that a person allowed is only drawn as far as the record goes, and worked-out reports say so", () => {
  const { container } = render(<Gate {...props({ selected: { ...sent, reach: 2, derived: true } })} />);
  let last = -1;
  for (let i = 0; i < 120; i++) {
    pass(100);
    container.querySelectorAll<SVGElement>("[data-gap] > line, [data-bead]").forEach((el) => {
      if (el.style.display !== "none") last = Math.max(last, Number(el.closest("[data-gap]")?.getAttribute("data-gap")));
    });
  }
  expect(last).toBe(2);
  expect(screen.queryByText(/worked out/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /May it decide/ }));
  expect(screen.getByRole("dialog").textContent).toContain("The log keeps only the final answer. We worked out the steps from it.");
});

test("a new state is drawn while the gate is out of sight, so nobody scrolls to the old one", () => {
  let see: (entries: { isIntersecting: boolean }[]) => void = () => undefined;
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(tell: typeof see) {
        see = tell;
      }
      observe() {
        see([{ isIntersecting: true }]);
      }
      disconnect() {
        see = () => undefined;
      }
    },
  );
  const at = (c: HTMLElement) => [...c.querySelectorAll<HTMLElement>("[data-label]")].map((l) => Number(/, ([-\d.]+)px/.exec(l.style.transform)?.[1]));
  const { container, rerender } = render(<Gate {...props()} />);
  pass(4500);
  const before = at(container);
  see([{ isIntersecting: false }]);
  rerender(<Gate {...props({ waiting: true })} />);
  const after = at(container);
  expect(after).not.toEqual(before);
  see([{ isIntersecting: true }]);
  pass(3000);
  at(container).forEach((y, i) => {
    expect(y).toBeCloseTo(after[i] ?? NaN, 0);
  });
});

test("a held call gives every answer its place, and takes the room from the wide gaps", () => {
  const centres = [0, 100, 130, 160, 300];
  giveRooms(centres, [50, 50, 50, 50]);
  expect(centres.slice(1).map((y, i) => y - must(centres[i]))).toEqual([expect.closeTo(85.7, 1), 50, 50, expect.closeTo(114.3, 1)]);
  expect(centres.at(-1)).toBeCloseTo(300);
  const tight = [0, 10, 20];
  giveRooms(tight, [30, 40]);
  expect(tight).toEqual([0, 30, 70]);
  const enough = [0, 60, 120];
  giveRooms(enough, [50, 50]);
  expect(enough).toEqual([0, 60, 120]);
});
