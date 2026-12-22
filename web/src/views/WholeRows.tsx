// A box that scrolls and never shows half a row. When more follows, the last
// row that does not fit is covered by a button that says so and moves on by
// what was shown. Where the page itself scrolls, nothing is covered.
import { useLayoutEffect, useRef, type ReactNode, type RefObject } from "react";
import { reducedMotion } from "../motion/index.ts";

/** The least height of the button that covers what does not fit. */
export const CUE = 26;
const ROWS = "li, p, h3, dt, dd, pre, summary";
/** Running text may end after any of its lines; every other row is whole or covered. */
const TEXT = "p, dd, pre";

export interface RowBox {
  top: number;
  bottom: number;
  /** The height of one line of running text, or null for a row that must stay whole. */
  line: number | null;
}

/** Where the last whole row ends in a box that ends at `bottom`, or null when everything fits. */
export function lastWhole(rows: readonly RowBox[], bottom: number): number | null {
  if (rows.every((r) => r.bottom <= bottom + 1)) return null;
  const limit = bottom - CUE;
  const ends = rows.map((r) => (r.bottom <= limit ? r.bottom : r.line === null || r.top >= limit ? -Infinity : r.top + Math.floor((limit - r.top) / r.line) * r.line));
  const end = Math.max(...ends);
  return end === -Infinity ? limit : end;
}

function rowsOf(box: HTMLElement): RowBox[] {
  return [...box.querySelectorAll<HTMLElement>(ROWS)]
    // A step that the replay has not reached is not shown, so it is nothing that follows.
    .filter((el) => el.closest("[data-future]") === null && el.querySelector(ROWS) === null && (el.tagName === "SUMMARY" || el.closest("details:not([open])") === null))
    .map((el) => ({ rect: el.getBoundingClientRect(), line: el.matches(TEXT) ? parseFloat(getComputedStyle(el).lineHeight) || null : null }))
    .filter(({ rect }) => rect.height > 0)
    .map(({ rect, line }) => ({ top: rect.top, bottom: rect.bottom, line }));
}

export function WholeRows({ className, box, children }: { className: string; box?: RefObject<HTMLDivElement | null>; children: ReactNode }) {
  const own = useRef<HTMLDivElement>(null);
  const ref = box ?? own;
  const cue = useRef<HTMLButtonElement>(null);
  // What fits is only known once the rows are laid out.
  useLayoutEffect(() => {
    const [el, button] = [ref.current, cue.current];
    if (el === null || button === null) return undefined;
    const measure = () => {
      const { top, bottom } = el.getBoundingClientRect();
      const end = el.scrollHeight <= el.clientHeight + 1 ? null : lastWhole(rowsOf(el), bottom);
      button.hidden = end === null;
      if (end !== null) button.style.top = `${String(end - top)}px`;
    };
    measure();
    const events = new AbortController();
    const { signal } = events;
    el.addEventListener("scroll", measure, { signal, passive: true });
    // A fold inside opens without a new render. Its event does not bubble.
    el.addEventListener("toggle", measure, { signal, capture: true });
    const size = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    size?.observe(el);
    // The rows can grow in a box of the same size, for example when a font arrives.
    for (const child of el.children) size?.observe(child);
    return () => {
      events.abort();
      size?.disconnect();
    };
  });
  return (
    <div className="whole">
      <div className={className} ref={ref}>
        {children}
      </div>
      <button
        ref={cue}
        type="button"
        className="whole__more"
        hidden
        onClick={() => {
          ref.current?.scrollBy({ top: cue.current?.offsetTop ?? 0, behavior: reducedMotion() ? "auto" : "smooth" });
        }}
      >
        More below
      </button>
    </div>
  );
}
