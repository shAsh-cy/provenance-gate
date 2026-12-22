// One picture seen two ways, split by a line that follows the pointer. Both
// layers have the same layout, so what is under the line always matches. It
// follows a mouse without a press, a finger moving sideways, and the arrow
// keys through a real slider.
import { useLayoutEffect, useRef, type ReactNode } from "react";
import { FrameLoop, Spring, reducedMotion } from "../motion/index.ts";

export interface DividerProps {
  /** What the slider does, for example "Move the lamp". */
  label: string;
  /** Where the line starts, in percent. */
  start: number;
  /** The slider's value in words, for example how much of each side shows. */
  describe: (percent: number) => string;
  /** Both sides in words, for people who do not see the picture. The two layers are hidden from them, because one alone would tell half. */
  spoken: ReactNode;
  /** Left of the line. */
  plain: ReactNode;
  /** Right of the line. */
  lit: ReactNode;
  className?: string;
}

/**
 * Moves the line. Elements that carry `data-at` (a percentage) get `data-lit`
 * while the line is left of them, so rows can answer one at a time.
 */
class DividerControl {
  private readonly root: HTMLElement;
  private readonly slider: HTMLInputElement;
  private readonly describe: (percent: number) => string;
  private readonly x: Spring;
  private readonly loop: FrameLoop;

  constructor(root: HTMLElement, slider: HTMLInputElement, describe: (percent: number) => string) {
    this.root = root;
    this.describe = describe;
    this.slider = slider;
    this.x = new Spring(Number(slider.value), 140, 20);
    this.loop = new FrameLoop((dt) => {
      this.x.step(dt);
      if (this.x.settled(0.05)) {
        this.x.snap();
        this.loop.stop();
      }
      this.paint();
    });
    this.tell();
    this.paint();
  }

  private tell(): void {
    this.slider.setAttribute("aria-valuetext", this.describe(Number(this.slider.value)));
  }

  attach(): () => void {
    const events = new AbortController();
    const { signal } = events;
    const follow = (e: PointerEvent) => {
      const box = this.root.getBoundingClientRect();
      this.to(((e.clientX - box.left) / Math.max(1, box.width)) * 100);
    };
    this.root.addEventListener("pointermove", follow, { signal });
    this.root.addEventListener("pointerdown", follow, { signal });
    this.slider.addEventListener(
      "input",
      () => {
        this.to(Number(this.slider.value));
      },
      { signal },
    );
    const unwatch = this.loop.watch(this.root);
    return () => {
      events.abort();
      unwatch();
    };
  }

  private to(percent: number): void {
    const x = Math.max(0, Math.min(100, percent));
    this.slider.value = String(Math.round(x));
    this.tell();
    this.x.to = x;
    if (reducedMotion()) {
      this.x.snap();
      this.paint();
    } else {
      this.loop.start();
    }
  }

  private paint(): void {
    this.root.style.setProperty("--x", `${this.x.v.toFixed(2)}%`);
    for (const el of this.root.querySelectorAll<HTMLElement>("[data-at]")) el.toggleAttribute("data-lit", this.x.v < Number(el.dataset.at));
  }
}

export function Divider({ label, start, describe, spoken, plain, lit, className = "" }: DividerProps) {
  const root = useRef<HTMLDivElement>(null);
  const slider = useRef<HTMLInputElement>(null);
  const words = useRef(describe);
  useLayoutEffect(() => {
    if (root.current === null || slider.current === null) return undefined;
    return new DividerControl(root.current, slider.current, words.current).attach();
  }, []);
  return (
    <div className={`cp-divider ${className}`} ref={root}>
      <div className="pgx-quiet">{spoken}</div>
      <div className="cp-divider__plain" aria-hidden="true">
        {plain}
      </div>
      <div className="cp-divider__lit" aria-hidden="true">
        {lit}
      </div>
      <span className="cp-divider__line" aria-hidden="true" />
      <input ref={slider} type="range" min="0" max="100" step="2" defaultValue={start} aria-label={label} />
    </div>
  );
}
