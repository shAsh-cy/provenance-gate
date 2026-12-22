import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FrameLoop, HOLD_MS, HoldTimer, Spring, followSelected, onReducedMotion, placePill, reducedMotion } from "./index.ts";

describe("Spring", () => {
  it("reaches its target and settles", () => {
    const s = new Spring(0);
    s.to = 1;
    expect(s.settled()).toBe(false);
    for (let i = 0; i < 180; i++) s.step(1 / 60);
    expect(s.v).toBeCloseTo(1, 2);
    expect(s.settled(0.01)).toBe(true);
  });

  it("stays stable when frames are long", () => {
    const s = new Spring(0, 140, 20);
    s.to = 1;
    for (let i = 0; i < 40; i++) {
      s.step(0.05);
      expect(Math.abs(s.v)).toBeLessThan(2);
    }
    expect(s.v).toBeCloseTo(1, 1);
  });

  it("snaps to the target without speed", () => {
    const s = new Spring(5);
    s.to = 9;
    s.step(0.016);
    s.snap();
    expect([s.v, s.s, s.settled()]).toEqual([9, 0, true]);
  });
});

describe("HoldTimer", () => {
  it("completes only after the full hold and stays done", () => {
    const h = new HoldTimer();
    expect(h.advance(500)).toBe("idle");
    h.press();
    expect(h.advance(HOLD_MS - 1)).toBe("filling");
    expect(h.advance(1)).toBe("done");
    h.release();
    expect(h.advance(5000)).toBe("done");
    h.reset();
    expect([h.phase, h.progress]).toEqual(["idle", 0]);
  });

  it("drains when let go", () => {
    const h = new HoldTimer(1000);
    h.press();
    h.advance(600);
    h.release();
    expect(h.advance(100)).toBe("draining");
    expect(h.progress).toBeCloseTo(0.3);
    expect(h.advance(200)).toBe("idle");
  });
});

describe("pill glide", () => {
  const sized = (el: HTMLElement, box: Record<string, number>) => {
    for (const [k, v] of Object.entries(box)) Object.defineProperty(el, k, { configurable: true, value: v });
  };

  it("puts the pill over a box and marks it ready once placed", () => {
    const pill = document.createElement("span");
    placePill(pill, { left: 10, top: 4, width: 80, height: 30 });
    expect(pill.style.transform).toBe("translate(10px, 4px)");
    expect([pill.style.width, pill.style.height, pill.dataset.ready]).toEqual(["80px", "30px", ""]);
    placePill(pill, { left: 0, top: 0, width: 1, height: 1 });
    expect(pill.dataset.ready).toBe("");
  });

  it("follows the selected item, hides without one, and observes layout changes", () => {
    const disconnect = vi.fn();
    let resized: (() => void) | null = null;
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(cb: () => void) {
          resized = cb;
        }
        observe() {
          return undefined;
        }
        disconnect = disconnect;
      },
    );
    const box = document.createElement("div");
    box.innerHTML = '<span data-pill></span><button data-glide="a"></button><button data-glide="b"></button>';
    const [pill, , b] = [...box.children] as HTMLElement[];
    if (pill === undefined || b === undefined) throw new Error("setup");
    sized(b, { offsetLeft: 50, offsetTop: 5, offsetWidth: 20, offsetHeight: 10 });
    const stop = followSelected(box, "b");
    expect(pill.style.transform).toBe("translate(50px, 5px)");
    sized(b, { offsetLeft: 70 });
    (resized as (() => void) | null)?.();
    expect(pill.style.transform).toBe("translate(70px, 5px)");
    stop();
    expect(disconnect).toHaveBeenCalled();
    vi.unstubAllGlobals();
    followSelected(box, "none")();
    expect(pill.hidden).toBe(true);
    expect(() => {
      followSelected(document.createElement("div"), "x")();
    }).not.toThrow();
  });
});

describe("FrameLoop", () => {
  let queue: FrameRequestCallback[] = [];
  beforeEach(() => {
    queue = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => queue.push(cb));
    vi.stubGlobal("cancelAnimationFrame", () => {
      queue = [];
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });
  const run = (now: number) => {
    const cb = queue.shift();
    cb?.(now);
  };

  it("runs frames with a bounded step and records script time", () => {
    const seen: number[] = [];
    const loop = new FrameLoop((dt) => seen.push(dt));
    loop.start();
    loop.start();
    expect(queue).toHaveLength(1);
    const t = performance.now();
    run(t + 16);
    run(t + 5000);
    expect(seen[1]).toBe(0.05);
    expect(loop.scriptTimes()).toHaveLength(2);
    loop.stop();
    expect(loop.running).toBe(false);
  });

  it("pauses off screen and in a hidden tab, and stops when unwatched", () => {
    let seen: ((entries: { isIntersecting: boolean }[]) => void) | null = null;
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(cb: (entries: { isIntersecting: boolean }[]) => void) {
          seen = cb;
        }
        observe() {
          return undefined;
        }
        disconnect() {
          return undefined;
        }
      },
    );
    const loop = new FrameLoop(() => undefined);
    const stop = loop.watch(document.body);
    loop.start();
    expect(loop.running).toBe(true);
    const report = seen as ((entries: { isIntersecting: boolean }[]) => void) | null;
    report?.([{ isIntersecting: false }]);
    expect(loop.running).toBe(false);
    report?.([{ isIntersecting: true }]);
    expect(loop.running).toBe(true);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(loop.running).toBe(false);
    hidden.mockRestore();
    document.dispatchEvent(new Event("visibilitychange"));
    expect(loop.running).toBe(true);
    stop();
    expect(loop.running).toBe(false);
  });
});

describe("reduced motion", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });
  it("reads the setting and reports changes", () => {
    vi.stubGlobal("matchMedia", undefined);
    expect(reducedMotion()).toBe(false);
    onReducedMotion(() => undefined)();
    const listeners = new Set<() => void>();
    vi.stubGlobal("matchMedia", () => ({
      matches: true,
      addEventListener: (_: string, l: () => void) => listeners.add(l),
      removeEventListener: (_: string, l: () => void) => listeners.delete(l),
    }));
    expect(reducedMotion()).toBe(true);
    const seen = vi.fn();
    const stop = onReducedMotion(seen);
    for (const l of listeners) l();
    expect(seen).toHaveBeenCalledTimes(1);
    stop();
    expect(listeners.size).toBe(0);
  });
});
