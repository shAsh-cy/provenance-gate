import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Bar, DarkSwitch, HoldButton, OriginMenu, PillGlide, ProgressButton, SearchExpand, SkeletonHandoff, lazyPart, placeCard, pull, useGlide } from "./index.ts";
import { HOLD_MS } from "../motion/index.ts";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "performance", "setTimeout"] });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const pass = (ms: number) => {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
};

test("holding for the full time confirms once, by pointer and by key", () => {
  const confirm = vi.fn();
  render(<HoldButton label="Hold to send it anyway" onConfirm={confirm} />);
  const button = screen.getByRole("button");
  fireEvent.pointerDown(button, { button: 0 });
  pass(HOLD_MS + 300);
  expect(confirm).toHaveBeenCalledTimes(1);
  fireEvent.pointerUp(button);
  fireEvent.keyDown(button, { key: "Enter" });
  fireEvent.keyDown(button, { key: "Enter", repeat: true });
  pass(HOLD_MS + 300);
  expect(confirm).toHaveBeenCalledTimes(2);
});

test("few frames in a second do not make the hold longer", () => {
  vi.stubGlobal("requestAnimationFrame", (frame: FrameRequestCallback) => window.setTimeout(() => { frame(performance.now()); }, 200));
  vi.stubGlobal("cancelAnimationFrame", (id: number) => { window.clearTimeout(id); });
  const confirm = vi.fn();
  render(<HoldButton label="Hold" onConfirm={confirm} />);
  fireEvent.pointerDown(screen.getByRole("button"), { button: 0 });
  pass(HOLD_MS - 200);
  expect(confirm).not.toHaveBeenCalled();
  pass(400);
  expect(confirm).toHaveBeenCalledTimes(1);
  vi.unstubAllGlobals();
});

test("letting go early drains the button and a short press only explains", () => {
  const confirm = vi.fn();
  render(<HoldButton label="Hold" onConfirm={confirm} />);
  const button = screen.getByRole("button");
  fireEvent.pointerDown(button, { button: 0 });
  pass(400);
  expect(Number(button.style.getPropertyValue("--hold"))).toBeGreaterThan(0.1);
  fireEvent.pointerUp(button);
  fireEvent.click(button);
  pass(2000);
  expect(confirm).not.toHaveBeenCalled();
  expect(button.style.getPropertyValue("--hold")).toBe("0.000");
  expect(screen.getByRole("status").textContent).toBe("Keep it pressed until it fills.");
  fireEvent.pointerDown(button, { button: 2 });
  fireEvent.keyDown(button, { key: "a" });
  fireEvent.contextMenu(button);
  pass(2000);
  expect(confirm).not.toHaveBeenCalled();
});

test("a redraw during a hold does not lose the hold", () => {
  const late = vi.fn();
  const view = render(<HoldButton label="Hold" onConfirm={vi.fn()} />);
  fireEvent.pointerDown(screen.getByRole("button"), { button: 0 });
  pass(600);
  view.rerender(<HoldButton label="Hold" onConfirm={late} />);
  pass(HOLD_MS);
  expect(late).toHaveBeenCalledTimes(1);
});

test("a disabled hold does nothing", () => {
  const confirm = vi.fn();
  render(<HoldButton label="Hold" onConfirm={confirm} disabled />);
  fireEvent.pointerDown(screen.getByRole("button"), { button: 0 });
  pass(3000);
  expect(confirm).not.toHaveBeenCalled();
});

test("the switch reports and flips its state", () => {
  const change = vi.fn();
  render(<DarkSwitch dark={false} onChange={change} />);
  expect(screen.getByRole("switch").getAttribute("aria-checked")).toBe("false");
  fireEvent.click(screen.getByRole("switch"));
  expect(change).toHaveBeenCalledWith(true);
});

test("the pill sits over the chosen option", () => {
  const select = vi.fn();
  const options = [
    { id: "a", label: "Checkpoint" },
    { id: "b", label: "Minimal" },
  ];
  render(<PillGlide label="Interface" options={options} selected="a" onSelect={select} />);
  fireEvent.click(screen.getByText("Minimal"));
  expect(select).toHaveBeenCalledWith("b");
});

test("a card opens under its trigger, above when there is no room, and grows from it", () => {
  const view = { width: 800, height: 600 };
  const at = (top: number, left = 100) => new DOMRect(left, top, 120, 30);
  const below = placeCard(at(100), 300, 200, view);
  expect(below.top).toBeGreaterThan(129);
  expect(below.originY).toBeLessThanOrEqual(0);
  const above = placeCard(at(500), 300, 200, view);
  expect(above.top + 200).toBeLessThanOrEqual(500);
  const edge = placeCard(at(100, 700), 300, 200, view);
  expect(edge.left + 300).toBeLessThanOrEqual(800);
});

function Menu({ kind }: { kind?: "menu" | "dialog" }) {
  return (
    <>
      <OriginMenu label="Runs" trigger="Open" {...(kind === undefined ? {} : { kind })}>
        {(close) =>
          ["one", "two"].map((n) => (
            <button key={n} type="button" role={kind === "menu" ? "menuitem" : undefined} onClick={close}>
              {n}
            </button>
          ))
        }
      </OriginMenu>
      <button type="button">outside</button>
    </>
  );
}

test("a menu takes the focus, moves by arrow keys and gives the focus back", () => {
  render(<Menu kind="menu" />);
  const trigger = screen.getByText("Open");
  fireEvent.click(trigger);
  expect(document.activeElement?.textContent).toBe("one");
  fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowDown" });
  expect(document.activeElement?.textContent).toBe("two");
  fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowDown" });
  expect(document.activeElement?.textContent).toBe("one");
  fireEvent.keyDown(screen.getByRole("menu"), { key: "ArrowUp" });
  expect(document.activeElement?.textContent).toBe("two");
  fireEvent.click(screen.getByText("two"));
  expect(screen.queryByRole("menu")).toBeNull();
  expect(document.activeElement).toBe(trigger);
});

test("a card closes on Escape, on a press outside, on scroll and when the focus leaves", () => {
  render(<Menu />);
  const trigger = screen.getByText("Open");
  const shown = () => screen.queryByRole("dialog") !== null;
  const open = () => {
    fireEvent.click(trigger);
    expect(shown()).toBe(true);
  };
  open();
  fireEvent.keyDown(document, { key: "x" });
  expect(shown()).toBe(true);
  fireEvent.keyDown(document, { key: "Escape" });
  expect(shown()).toBe(false);
  expect(document.activeElement).toBe(trigger);
  open();
  fireEvent.pointerDown(screen.getByText("one"));
  expect(shown()).toBe(true);
  fireEvent.pointerDown(document.body);
  expect(shown()).toBe(false);
  open();
  fireEvent.scroll(window);
  expect(shown()).toBe(false);
  open();
  fireEvent.blur(screen.getByText("one"), { relatedTarget: screen.getByText("outside") });
  expect(shown()).toBe(false);
});

test("a magnetic pull is at most 10 px and stops far away", () => {
  expect(pull(140, 40)).toEqual({ x: expect.closeTo(9.8, 5) as number, y: expect.closeTo(4.8, 5) as number });
  expect(pull(20, 140).y).toBe(10);
  expect(pull(400, 0)).toEqual({ x: 0, y: 0 });
});

test("the progress button counts, then shows its result", () => {
  const start = vi.fn();
  const view = render(<ProgressButton label="Check 30 records" state={{ phase: "idle" }} onStart={start} magnetic />);
  const button = screen.getByRole("button");
  fireEvent.click(button);
  expect(start).toHaveBeenCalledTimes(1);
  const mouse = (clientX: number, pointerType = "mouse") => {
    const e = new MouseEvent("pointermove", { clientX, clientY: 0 });
    Object.defineProperty(e, "pointerType", { value: pointerType });
    window.dispatchEvent(e);
  };
  mouse(100, "touch");
  expect(button.style.transform).toBe("");
  mouse(100);
  expect(button.style.transform).toBe("translate(7px)");
  mouse(900);
  expect(button.style.transform).toBe("");
  view.rerender(<ProgressButton label="Check" state={{ phase: "running", done: 12, total: 30 }} onStart={start} />);
  expect(button.textContent).toBe("12 of 30");
  fireEvent.click(button);
  expect(start).toHaveBeenCalledTimes(1);
  view.rerender(<ProgressButton label="Check" state={{ phase: "bad", result: "Breaks at record 13" }} onStart={start} />);
  expect(button.textContent).toBe("Breaks at record 13");
  expect(screen.getByRole("status").textContent).toBe("Breaks at record 13");
});

test("search opens with a slash, but not while typing, and clears when it closes", () => {
  const change = vi.fn();
  render(
    <>
      <input aria-label="other" />
      <SearchExpand label="Search the log" placeholder="Tool" value="x" onChange={change} />
    </>,
  );
  const toggle = () => screen.getByRole("button");
  fireEvent.keyDown(screen.getByLabelText("other"), { key: "/" });
  expect(toggle().getAttribute("aria-expanded")).toBe("false");
  fireEvent.keyDown(document.body, { key: "/" });
  expect(toggle().getAttribute("aria-expanded")).toBe("true");
  const input = screen.getByPlaceholderText("Tool");
  expect(document.activeElement).toBe(input);
  fireEvent.change(input, { target: { value: "send" } });
  expect(change).toHaveBeenCalledWith("send");
  fireEvent.keyDown(input, { key: "Escape" });
  expect(change).toHaveBeenLastCalledWith("");
  expect(document.activeElement).toBe(toggle());
  fireEvent.click(toggle());
  fireEvent.click(toggle());
  expect(toggle().getAttribute("aria-expanded")).toBe("false");
});

test("the skeleton hands over to the content", () => {
  const view = render(
    <SkeletonHandoff loading label="Loading the log" skeleton={<Bar width={40} />}>
      rows
    </SkeletonHandoff>,
  );
  expect(screen.getByRole("status").getAttribute("aria-busy")).toBe("true");
  view.rerender(
    <SkeletonHandoff loading={false} label="Loading the log" skeleton={null}>
      rows
    </SkeletonHandoff>,
  );
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.getByText("rows")).toBeTruthy();
});

test("the marker follows its item when the items change places", () => {
  const Row = ({ order }: { order: string[] }) => (
    <div ref={useGlide<HTMLDivElement>("a", order.join(" "))}>
      <span data-pill="" />
      {order.map((id) => (
        <b key={id} data-glide={id} />
      ))}
    </div>
  );
  // jsdom has no layout: an item's place among its siblings stands for its distance from the top.
  const top = vi.spyOn(HTMLElement.prototype, "offsetTop", "get").mockImplementation(function (this: HTMLElement) {
    return [...(this.parentElement?.children ?? [])].indexOf(this) * 10;
  });
  const { container, rerender } = render(<Row order={["a", "b"]} />);
  const pill = container.querySelector<HTMLElement>("[data-pill]");
  expect(pill?.style.transform).toBe("translate(0px, 10px)");
  rerender(<Row order={["b", "a"]} />);
  expect(pill?.style.transform).toBe("translate(0px, 20px)");
  top.mockRestore();
});

test("a part that does not come leaves the rest of the page, and trying again fetches it anew", async () => {
  vi.useRealTimers();
  const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
  let there = false;
  const load = vi.fn(() => (there ? Promise.resolve({ default: ({ word }: { word: string }) => <p>{word}</p> }) : Promise.reject(new TypeError("fetch"))));
  const Part = lazyPart(load);
  const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 5)); });
  render(<main><h1>Above</h1><Part word="here" waiting={<p>Wait</p>} /></main>);
  expect(screen.getByText("Wait")).toBeTruthy();
  await flush();
  expect(screen.getByRole("heading", { name: "Above" })).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toContain("This part of the page did not load. The program");
  fireEvent.click(screen.getByText("Try again"));
  await flush();
  expect(load).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("alert").textContent).toContain("also not this time");
  there = true;
  fireEvent.click(screen.getByText("Try again"));
  fireEvent.click(screen.getByText("Loading it again"));
  await flush();
  expect(load).toHaveBeenCalledTimes(3);
  expect(screen.getByText("here")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  quiet.mockRestore();
});
