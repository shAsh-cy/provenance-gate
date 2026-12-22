// A button that turns into its own progress and then into its result, in the
// same place and width. The fraction must be a true count of finished work.
import { useEffect, useRef } from "react";
import { reducedMotion } from "../motion/index.ts";
import "./controls.css";

export type ProgressState = { phase: "idle" } | { phase: "running"; done: number; total: number } | { phase: "good" | "bad"; result: string };

export interface ProgressButtonProps {
  label: string;
  state: ProgressState;
  onStart: () => void;
  /** Lean at most 10 px towards a mouse. Only for a button that can do no harm. */
  magnetic?: boolean;
}

const REACH = 150;
const MAX_PULL = 10;

/** How far a magnetic button leans towards a pointer `dx`, `dy` from its centre. */
export function pull(dx: number, dy: number): { x: number; y: number } {
  if (Math.hypot(dx, dy) > REACH) return { x: 0, y: 0 };
  const limit = (v: number) => Math.max(-MAX_PULL, Math.min(MAX_PULL, v));
  return { x: limit(dx * 0.07), y: limit(dy * 0.12) };
}

export function ProgressButton({ label, state, onStart, magnetic = false }: ProgressButtonProps) {
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const el = button.current;
    if (!magnetic || el === null) return undefined;
    const onMove = (e: PointerEvent) => {
      if (e.pointerType !== "mouse" || reducedMotion()) return;
      const box = el.getBoundingClientRect();
      const { x, y } = pull(e.clientX - box.left - box.width / 2, e.clientY - box.top - box.height / 2);
      el.style.transform = x === 0 && y === 0 ? "" : `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
    };
    window.addEventListener("pointermove", onMove, { passive: true });
    return () => {
      window.removeEventListener("pointermove", onMove);
    };
  }, [magnetic]);

  const running = state.phase === "running";
  const text = running ? `${state.done.toLocaleString("en")} of ${state.total.toLocaleString("en")}` : state.phase === "idle" ? label : state.result;
  return (
    <>
    <button ref={button} type="button" className="pgx-button pgx-progress" data-phase={state.phase} aria-disabled={running} onClick={running ? undefined : onStart}>
      <span className="pgx-progress__fill" aria-hidden="true" data-text={text} style={{ clipPath: `inset(0 ${running ? 100 - (100 * state.done) / Math.max(1, state.total) : 100}% 0 0)` }} />
      <span>{text}</span>
    </button>
    {/* Outside the button: a live region inside one is neither announced nor part of its name. */}
    <span className="pgx-quiet" role="status">
      {state.phase === "good" || state.phase === "bad" ? state.result : ""}
    </span>
    </>
  );
}
