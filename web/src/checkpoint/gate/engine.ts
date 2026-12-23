// The moving half of the exploded gate. One frame loop owns every moving part
// of a gate: the sheets, the thread, the beads, the labels and, for the hero,
// the background. Spring values live in plain objects and each frame writes
// attributes and transforms straight to the elements React rendered once, so
// no frame causes a render. It decides nothing about calls: it is told them.
import { FrameLoop, Spring, onReducedMotion, reducedMotion } from "../../motion/index.ts";
import type { Origin } from "../model/words.ts";
import { FLATTEN, MARK, SHEETS, THICKNESS, focusAt, giveRooms, keepRoom, makeRoom, passage, sheetCentres, stageFor, turnAt, type Stage } from "./geometry.ts";

export const BEADS = 4;
/** Shapes carry the origin as well as the colour: circle, square, triangle, and an open diamond for an origin nobody recorded. */
export const BEAD_SHAPES: Record<Origin, string> = {
  user: "M-8 0a8 8 0 1 0 16 0a8 8 0 1 0-16 0z",
  tool: "M-7 -7h14v14h-14z",
  untrusted: "M0 -9 9 7H-9z",
  unknown: "M0 -10 10 0 0 10-10 0zM0 -5-5 0 0 5 5 0z",
};
export const ORIGIN_COLOURS: Record<Origin, string> = { user: "var(--pg-user)", tool: "var(--pg-tool)", untrusted: "var(--pg-untrusted)", unknown: "var(--pg-text-2)" };

/** What the engine needs to know of a call. */
export interface FallingCall {
  origin: Origin;
  /** The refusing sheet, or -1. */
  stop: number;
  /** The last sheet it is known to have come to. */
  reach: number;
  /** False for something no stage sees, such as an answer: nothing falls. */
  falls: boolean;
  /** Nobody knows what the log says of it, so the log sheet does not answer. */
  unclear?: boolean;
}

export interface GateState {
  /** The selected call. Only its kind of bead falls. */
  call: FallingCall | null;
  keepOpen: boolean;
  /** An approval is waiting at the refusing sheet: the stack holds still, open at that sheet. */
  waiting: boolean;
}

interface Bead {
  /** Place on the way: -1 above the top sheet, i when it reaches sheet i. */
  at: number;
  passed: number;
}

interface Sheet {
  group: SVGGElement;
  edge: SVGPathElement;
  top: SVGGElement;
  glow: SVGPathElement;
  ring: SVGCircleElement;
  label: HTMLElement;
  title: HTMLElement;
  answer: HTMLElement;
  /** Distance to the next sheet that the label needs to show its answer. */
  room: number;
  flash: number;
  refused: boolean;
}

const SPEED = 1.15;
const SPACING = 2.2;
/** Beads are smaller than the mark on the sheet: they show the way, the mark shows the end. */
const BEAD_SIZE = 0.9;
/** Between the lowest corner of the stack and the button under it. Beside the text the button keeps the place it has under the open stack. */
const UNDER = 16;
const NARROW_UNDER = 28;

// The caller names the element type its own drawing uses.
// eslint-disable-next-line @typescript-eslint/no-unnecessary-type-parameters
function need<T extends Element>(root: Element, selector: string): T {
  const el = root.querySelector<T>(selector);
  if (el === null) throw new Error(`gate: ${selector} is missing`);
  return el;
}

function sameCall(a: FallingCall | null, b: FallingCall | null): boolean {
  return a?.origin === b?.origin && a?.stop === b?.stop && a?.reach === b?.reach && a?.falls === b?.falls && a?.unclear === b?.unclear;
}

/** Give a mark the shape and colour of an origin. */
function shape(el: SVGPathElement, origin: Origin): void {
  if (el.dataset.origin === origin) return;
  el.dataset.origin = origin;
  el.setAttribute("d", BEAD_SHAPES[origin]);
  el.style.fill = ORIGIN_COLOURS[origin];
}

export class GateEngine {
  private readonly root: HTMLElement;
  private readonly sheets: Sheet[];
  /** gaps[i] lies above sheet i; gaps[SHEETS] is unused below the last one. */
  private readonly gaps: { thread: SVGLineElement; beads: SVGPathElement[]; mark: SVGGElement; ring: SVGEllipseElement; shape: SVGPathElement }[];
  private readonly fields: HTMLElement[];
  private readonly lines: SVGElement[];
  /** What stands under the stack and goes with its lowest sheet. */
  private readonly under: HTMLElement | null;
  private readonly loop: FrameLoop;
  private readonly open = new Spring(0, 70, 12);
  private readonly focus = new Spring(2, 130, 20);
  private readonly yaw = new Spring(0, 60, 13);
  private readonly lag = new Spring(0, 90, 9);
  private readonly px = new Spring(0, 30, 11);
  private readonly py = new Spring(0, 30, 11);
  private readonly centres: number[] = new Array<number>(SHEETS).fill(0);
  private readonly beads: Bead[] = [];
  private stage: Stage = stageFor(780, 660);
  private state: GateState = { call: null, keepOpen: false, waiting: false };
  private over = false;
  /** The mouse is on a label: nothing that moves the labels may move, or the target would run away from it. */
  private onLabel = false;
  private focused: number | null = null;
  private lastX = 0;
  private introUntil = 0;
  private still = reducedMotion();
  /** Seconds until the log sheet flashes for a refusal, or 0. */
  private logIn = 0;
  private turn = 0;
  /** Height the waiting call's label and buttons need, or 0. */
  private room = 0;

  constructor(root: HTMLElement, backdrop: Element | null) {
    this.root = root;
    const labels = [...root.querySelectorAll<HTMLElement>("[data-label]")];
    this.sheets = [...root.querySelectorAll<SVGGElement>("[data-sheet]")]
      .sort((a, b) => Number(a.dataset.sheet) - Number(b.dataset.sheet))
      .map((group, i) => {
        const label = labels[i];
        if (label === undefined) throw new Error("gate: a sheet has no label");
        return {
          group,
          edge: need(group, "[data-edge]"),
          top: need(group, "[data-top]"),
          glow: need(group, "[data-glow]"),
          ring: need(group, "[data-ring]"),
          label,
          title: need(label, "[data-title]"),
          answer: need(label, "[data-answer]"),
          room: 0,
          flash: 0,
          refused: false,
        };
      });
    this.gaps = [...root.querySelectorAll<SVGGElement>("[data-gap]")]
      .sort((a, b) => Number(a.dataset.gap) - Number(b.dataset.gap))
      .map((gap) => ({ thread: need(gap, "[data-thread]"), beads: [...gap.querySelectorAll<SVGPathElement>("[data-bead]")], mark: need(gap, "[data-mark]"), ring: need(gap, "[data-mark] ellipse"), shape: need(gap, "[data-mark] path") }));
    this.fields = backdrop === null ? [] : [...backdrop.querySelectorAll<HTMLElement>("[data-field]")];
    this.lines = backdrop === null ? [] : [...backdrop.querySelectorAll<SVGElement>("[data-lines]")];
    this.under = root.parentElement?.querySelector<HTMLElement>("[data-under]") ?? null;
    this.loop = new FrameLoop(this.frame);
  }

  /** Start listening and moving. Returns the function that ends both. */
  attach(): () => void {
    const measure = () => {
      this.measureRoom();
      // The button under the stack stays under it.
      this.root.parentElement?.style.setProperty("--gate-x", `${this.stage.cx.toFixed(1)}px`);
      this.draw(0);
    };
    measure();
    const resize = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    resize?.observe(this.root);
    // The web fonts change the height of the labels.
    if ("fonts" in document) void document.fonts.ready.then(measure);
    const events = new AbortController();
    const { signal } = events;
    this.root.addEventListener("pointermove", this.aim, { signal });
    this.root.addEventListener("pointerdown", this.aim, { signal });
    this.root.addEventListener(
      "pointerleave",
      (e) => {
        if (e.pointerType === "mouse") this.over = false;
        this.onLabel = false;
        this.settle();
      },
      { signal },
    );
    // In a narrow window the button goes with the lowest sheet, so it holds still under the mouse, like the labels.
    this.under?.addEventListener(
      "pointermove",
      (e) => {
        if (e.pointerType !== "mouse" || this.onLabel || !this.stage.narrow) return;
        this.onLabel = true;
        this.over = true;
        for (const s of [this.open, this.focus]) s.hold();
      },
      { signal },
    );
    this.under?.addEventListener(
      "pointerleave",
      () => {
        this.onLabel = false;
        this.over = false;
      },
      { signal },
    );
    // A mouse press on a sheet opens its label's card. A finger only opens the stack there; its card is on the label.
    this.root.addEventListener(
      "click",
      (e) => {
        const mouse = (e as Partial<PointerEvent>).pointerType === "mouse";
        if (!mouse || !(e.target instanceof Element) || e.target.closest("[data-sheet]") === null) return;
        const box = this.root.getBoundingClientRect();
        const sheet = this.sheets[Math.round(focusAt(this.stage, e.clientY - box.top))];
        sheet?.label.querySelector("button")?.click();
      },
      { signal },
    );
    // Lets a test or the console read the script time of the latest frames.
    this.root.addEventListener(
      "gate-times",
      (e) => {
        if (e instanceof CustomEvent && Array.isArray(e.detail)) e.detail.push(...this.loop.scriptTimes());
      },
      { signal },
    );
    // A finger leaves the gate open; touching anything else closes it.
    document.addEventListener(
      "pointerdown",
      (e) => {
        if (e.target instanceof Node && !this.root.contains(e.target)) {
          this.over = false;
          this.focused = null;
        }
      },
      { signal },
    );
    if (this.fields.length > 0) {
      window.addEventListener(
        "pointermove",
        (e) => {
          this.px.to = e.clientX / window.innerWidth - 0.5;
          this.py.to = e.clientY / window.innerHeight - 0.5;
        },
        { signal, passive: true },
      );
    }
    const unwatch = this.loop.watch(this.root);
    const setMotion = () => {
      this.still = reducedMotion();
      if (this.still) this.loop.stop();
      else this.loop.start();
      this.settle();
    };
    const unmotion = onReducedMotion(setMotion);
    this.introUntil = performance.now() + 2600;
    setMotion();
    return () => {
      events.abort();
      resize?.disconnect();
      unwatch();
      unmotion();
    };
  }

  /** Take a new state from the page. */
  show(state: GateState): void {
    const before = this.state;
    this.state = state;
    const same = sameCall(before.call, state.call);
    if (!same) this.refill();
    const stop = state.call?.stop ?? -1;
    this.measureRoom();
    if (stop >= 0 && !same) this.focus.to = stop;
    this.settle();
    if (this.loop.paused) this.jump();
  }

  /** Open the stack at one sheet (a label has the focus), or let go of it with null. */
  lookAt(sheet: number | null): void {
    this.focused = sheet;
    // A click gives the focus too. The label it hit is under the mouse and stays there.
    if (sheet !== null && !this.onLabel) this.focus.to = sheet;
    this.settle();
  }

  private measureRoom(): void {
    for (const s of this.sheets) s.room = s.title.offsetHeight + s.answer.offsetHeight + 10;
    const label = this.sheets[this.state.call?.stop ?? -1]?.label;
    const width = this.root.clientWidth || 780;
    // Beside the text the closed stack is tight, so that it springs open; only the sheet that refuses keeps its answer.
    const step = width < 560 ? this.sheets[this.state.call?.stop ?? -1]?.room : 0;
    this.stage = stageFor(width, this.root.clientHeight || 660, step);
    // Under the text of a waiting call the gate is as high as its answers need, so the queue follows it at once.
    const needs = this.sheets.slice(0, -1).reduce((sum, s) => sum + Math.max(s.room, 56), 0);
    const high = this.stage.narrow && this.state.waiting ? this.stage.openedTop + needs + (this.stage.side * Math.SQRT1_2) * FLATTEN + THICKNESS + NARROW_UNDER + 40 : 0;
    this.root.parentElement?.style.setProperty("--gate-high", `${high.toFixed(0)}px`);
    this.room = this.state.waiting && label !== undefined ? label.offsetHeight + 14 : 0;
  }

  private refill(): void {
    this.logIn = 0;
    this.beads.length = 0;
    for (let i = 0; i < BEADS; i++) this.beads.push({ at: -1 - i * SPACING, passed: -1 });
    for (const s of this.sheets) {
      s.flash = 0;
      // A sheet that this call never reaches must not keep the colour of the one before.
      s.group.style.removeProperty("--hit");
    }
  }

  /** The still version: under reduced motion every change is drawn once, at its end. */
  private settle(): void {
    if (!this.still) return;
    this.open.to = 1;
    this.yaw.to = 0;
    this.lag.to = 0;
    for (const s of [this.open, this.focus, this.yaw, this.lag]) s.snap();
    this.draw(0);
  }

  /** Out of sight no frames run, so a new state is drawn at its end at once. Nobody then scrolls to the old one. */
  private jump(): void {
    const now = performance.now();
    this.frame(0, now);
    for (const s of [this.open, this.focus, this.yaw, this.lag]) s.snap();
    this.draw(now);
  }

  private readonly aim = (e: PointerEvent): void => {
    if (this.state.waiting) return;
    this.onLabel = e.pointerType === "mouse" && e.target instanceof Element && e.target.closest(".gate-label") !== null;
    if (this.onLabel) {
      this.over = true;
      for (const s of [this.open, this.focus]) s.hold();
      return;
    }
    // Under reduced motion the stack stands open already, and nothing moves because the mouse does.
    if (this.still) return;
    const box = this.root.getBoundingClientRect();
    this.focus.to = focusAt(this.stage, e.clientY - box.top);
    this.yaw.to = turnAt(this.stage, e.clientX - box.left);
    // Fast sideways movement makes the loose sheets lag behind, then settle.
    if (this.over) this.lag.s += Math.max(-90, Math.min(90, (e.clientX - this.lastX) * 7));
    this.lastX = e.clientX;
    this.over = true;
    this.settle();
  };

  private readonly frame = (dt: number, now: number): void => {
    const { keepOpen, waiting } = this.state;
    if (waiting) {
      this.open.to = 1;
      this.yaw.to = 0;
      this.focus.to = Math.max(0, this.state.call?.stop ?? 0);
    } else if (this.onLabel) {
      this.yaw.to = 0;
    } else if (this.over || keepOpen || this.focused !== null) {
      this.open.to = 1;
    } else {
      const intro = now < this.introUntil && now > this.introUntil - 2000;
      this.open.to = intro ? 1 : 0;
      const stop = this.state.call?.stop ?? -1;
      this.focus.to = stop >= 0 ? stop : 2;
      this.yaw.to = Math.sin(now / 3000) * 3;
    }
    this.open.step(dt);
    this.focus.step(dt);
    this.yaw.step(dt);
    this.lag.step(dt);
    this.px.step(dt);
    this.py.step(dt);
    this.fall(dt);
    this.draw(now);
  };

  private hit(sheet: number, call: FallingCall): void {
    const s = this.sheets[sheet];
    if (s === undefined) return;
    s.flash = 1;
    s.refused = call.stop === sheet;
    s.group.style.setProperty("--hit", ORIGIN_COLOURS[call.origin]);
  }

  private fall(dt: number): void {
    if (this.logIn > 0) {
      this.logIn -= dt;
      const call = this.state.call;
      if (this.logIn <= 0 && call !== null) this.hit(5, { ...call, stop: -1 });
    }
    for (const s of this.sheets) s.flash = Math.max(0, s.flash - dt * 1.1);
    const { call, waiting } = this.state;
    if (call?.falls !== true) return;
    const end = call.reach;
    for (const bead of this.beads) {
      // A call that waits for a person has arrived; the mark on the sheet stands for it.
      if (waiting && bead.passed === end) continue;
      bead.at += dt * SPEED;
      const at = Math.floor(bead.at);
      if (at >= 0 && at !== bead.passed && at <= end) {
        bead.passed = at;
        this.hit(at, call);
        if (at === call.stop && call.unclear !== true) this.logIn = 0.45;
      }
      if (bead.at >= end && !waiting) {
        bead.at = Math.min(-1, ...this.beads.map((b) => b.at)) - SPACING;
        bead.passed = -1;
      }
    }
  }

  private draw(now: number): void {
    const { stage, centres, open, focus } = this;
    const { call } = this.state;
    const stop = call?.stop ?? -1;
    const falls = call?.falls ?? false;
    const end = falls && call !== null ? call.reach : -1;
    sheetCentres(stage, open.v, focus.v, centres);
    keepRoom(centres, stop, this.sheets[stop]?.room ?? 0);
    if (this.room > 0) makeRoom(centres, stop, this.room, stage.narrow ? 0 : 0.4);
    // A person who has to answer reads every sheet, and on a phone nothing opens the stack, so every answer gets its place.
    if (this.state.waiting || stage.narrow) giveRooms(centres, this.sheets.map((s, i) => (i === stop ? Math.max(s.room, this.room) : s.room)));

    const turn = ((45 + this.yaw.v) * Math.PI) / 180;
    const c = (Math.cos(turn) * stage.side) / 100;
    const n = (Math.sin(turn) * stage.side) / 100;
    const ax = -50 * c - 50 * n;
    const ay = (-50 * n + 50 * c) * FLATTEN;
    const fx = 50 * c - 50 * n;
    const fy = (50 * n + 50 * c) * FLATTEN;
    const bx = 50 * c + 50 * n;
    const by = (50 * n - 50 * c) * FLATTEN;
    const edge = `M${ax.toFixed(1)} ${ay.toFixed(1)}v${THICKNESS}L${fx.toFixed(1)} ${(fy + THICKNESS).toFixed(1)}L${bx.toFixed(1)} ${(by + THICKNESS).toFixed(1)}v${-THICKNESS}L${fx.toFixed(1)} ${fy.toFixed(1)}z`;
    const matrix = `matrix(${c.toFixed(4)} ${(n * FLATTEN).toFixed(4)} ${(-n).toFixed(4)} ${(c * FLATTEN).toFixed(4)} 0 0)`;

    // Every call goes through the same point of each sheet, one that is in sight.
    const way = passage(centres, end, fy);
    for (let i = 0; i < SHEETS; i++) {
      const s = this.sheets[i];
      const y = centres[i] ?? 0;
      if (s === undefined) continue;
      const near = Math.max(0, 1 - Math.abs(i - focus.v)) * Math.max(0, open.v);
      const x = stage.cx - this.lag.v * (i - (SHEETS - 1) / 2) * 0.35;
      s.group.setAttribute("transform", `translate(${x.toFixed(2)} ${y.toFixed(2)}) scale(${(1 + 0.05 * near).toFixed(4)})`);
      s.edge.setAttribute("d", edge);
      s.top.setAttribute("transform", matrix);
      s.glow.setAttribute("opacity", Math.min(0.6, near * 0.16 + s.flash * (s.refused ? 0.55 : 0.22)).toFixed(3));
      s.ring.setAttribute("r", s.flash > 0 ? ((1 - s.flash) * (s.refused ? 52 : 26)).toFixed(1) : "0");
      s.ring.setAttribute("cx", (way * 50).toFixed(1));
      s.ring.setAttribute("cy", (way * 50).toFixed(1));
      s.ring.setAttribute("opacity", s.flash.toFixed(2));
      // The last one has no question under it, and beside the text it comes and goes with the one above.
      const gap = centres[i + 1] === undefined ? (stage.narrow ? Infinity : y - (centres[i - 1] ?? 0)) : (centres[i + 1] ?? 0) - y;
      // An answer shows only when it fits above the next question; CSS fades it. The one that refused always fits.
      const shown = i === stop || this.still || this.state.waiting || gap >= s.room - 1;
      s.label.style.transform = `translate(${stage.labelX.toFixed(1)}px, ${(y - 11).toFixed(1)}px)`;
      s.title.style.transform = `scale(${(1 + near * (stage.narrow ? 0.05 : 0.12)).toFixed(3)})`;
      s.answer.style.opacity = shown ? "1" : "0";
    }
    this.drawThread(end, now, stage.cx + fx * way, fy * way);
    const lowest = stage.narrow ? (centres[SHEETS - 1] ?? 0) + NARROW_UNDER : stage.openedTop + stage.opened + UNDER;
    if (this.under !== null) this.under.style.transform = `translate(${stage.narrow ? "0" : "-50%"}, ${(lowest + stage.side * Math.SQRT1_2 * FLATTEN + THICKNESS).toFixed(1)}px)`;
    this.drawBackdrop(now);
  }

  /** The thread, the beads and the still mark, at `x` and `down` from the centre of each sheet. */
  private drawThread(end: number, now: number, x: number, down: number): void {
    const { call } = this.state;
    const at = (sheet: number) => (this.centres[sheet] ?? 0) + down;
    const from = (gap: number) => (gap === 0 ? at(0) - this.stage.entry : at(gap - 1));
    this.gaps.forEach((gap, i) => {
      const on = i <= end;
      gap.thread.style.display = on ? "" : "none";
      if (on) {
        gap.thread.setAttribute("x1", x.toFixed(1));
        gap.thread.setAttribute("x2", x.toFixed(1));
        gap.thread.setAttribute("y1", from(i).toFixed(1));
        gap.thread.setAttribute("y2", at(i).toFixed(1));
        gap.thread.setAttribute("stroke-dashoffset", (-(now / 64) % 11).toFixed(1));
      }
      const stopped = call !== null && call.falls && call.stop === i;
      gap.mark.style.display = stopped ? "" : "none";
      if (stopped) {
        gap.mark.setAttribute("transform", `translate(${x.toFixed(1)} ${at(i).toFixed(1)})`);
        gap.ring.setAttribute("rx", (MARK * 2).toFixed(0));
        gap.ring.setAttribute("ry", (MARK * 2 * FLATTEN).toFixed(1));
        shape(gap.shape, call.origin);
      }
      gap.beads.forEach((el, j) => {
        const bead = this.beads[j];
        // Nothing is ever drawn below the sheet that stopped the call.
        const here = !this.still && on && bead !== undefined && call?.falls === true && Math.floor(bead.at) + 1 === i;
        el.style.display = here ? "" : "none";
        if (!here) return;
        const part = bead.at - Math.floor(bead.at);
        shape(el, call.origin);
        el.setAttribute("transform", `translate(${x.toFixed(1)} ${(from(i) + (at(i) - from(i)) * part * part).toFixed(1)}) scale(${BEAD_SIZE})`);
      });
    });
  }

  private drawBackdrop(now: number): void {
    const x = this.px.v;
    const y = this.py.v;
    this.fields.forEach((el, i) => {
      const side = i % 2 === 0 ? 1 : -1;
      el.style.transform = `translate3d(${(x * side * 80).toFixed(1)}px, ${(y * side * 55).toFixed(1)}px, 0)`;
    });
    // The pattern drifts at most 10 px a second, so every third frame moves it by a fraction of a pixel.
    this.turn = (this.turn + 1) % 3;
    if (this.turn !== 0) return;
    this.lines.forEach((el, i) => {
      const drift = i % 2 === 0 ? Math.sin(now / 5200) * 46 + x * 22 : -Math.sin(now / 4100) * 60 - x * 30;
      el.style.transform = `translate3d(${drift.toFixed(1)}px, 0, 0)`;
    });
  }
}
