// Hold to confirm: for sending a stopped call anyway. Holding fills the
// button, letting go drains it. It helps against slips and habit; it is not
// what protects the call (the server demands an approval of its own).
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { FrameLoop, HoldTimer } from "../motion/index.ts";
import "./controls.css";

export interface HoldButtonProps {
  label: string;
  onConfirm: () => void;
  disabled?: boolean;
}

/** The longest step between two frames, in ms. A slow machine draws few frames, and the hold must not take longer for it. */
const LONGEST = 250;

class HoldControl {
  private last = 0;
  private readonly timer = new HoldTimer();
  private readonly loop: FrameLoop;
  private readonly button: HTMLButtonElement;

  constructor(button: HTMLButtonElement, done: () => void) {
    this.button = button;
    this.loop = new FrameLoop((_, now) => {
      const phase = this.timer.advance(Math.max(0, Math.min(LONGEST, now - this.last)));
      this.last = now;
      this.paint();
      if (phase === "filling" || phase === "draining") return;
      this.loop.stop();
      if (phase === "done") {
        this.timer.reset();
        done();
      }
    });
  }

  press(): void {
    if (!this.loop.running) this.last = performance.now();
    this.timer.press();
    this.loop.start();
  }

  release(): void {
    this.timer.release();
  }

  stop(): void {
    this.loop.stop();
    this.timer.reset();
  }

  private paint(): void {
    this.button.style.setProperty("--hold", this.timer.progress.toFixed(3));
  }
}

export function HoldButton({ label, onConfirm, disabled = false }: HoldButtonProps) {
  const button = useRef<HTMLButtonElement>(null);
  const control = useRef<HoldControl | null>(null);
  const [short, setShort] = useState(false);
  const hint = useId();
  // The page may redraw during a hold, so the hold calls whatever is current when it fills.
  const confirm = useRef(onConfirm);
  useEffect(() => {
    confirm.current = onConfirm;
  }, [onConfirm]);
  useEffect(() => {
    if (button.current === null) return undefined;
    const made = new HoldControl(button.current, () => {
      confirm.current();
    });
    control.current = made;
    return () => {
      made.stop();
    };
  }, []);

  const press = () => {
    if (!disabled) control.current?.press();
  };
  const release = () => {
    control.current?.release();
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key !== " " && e.key !== "Enter") return;
    e.preventDefault();
    if (!e.repeat) press();
  };
  return (
    <span className="pgx-hold-wrap">
      <button
        ref={button}
        type="button"
        className="pgx-button pgx-hold"
        disabled={disabled}
        aria-describedby={short ? hint : undefined}
        onPointerDown={(e) => {
          if (e.button === 0) press();
        }}
        onPointerUp={release}
        onPointerLeave={release}
        onPointerCancel={release}
        onBlur={release}
        onKeyDown={onKey}
        onKeyUp={release}
        onContextMenu={(e) => {
          e.preventDefault();
        }}
        onClick={() => {
          // A plain click or a screen reader's press does nothing but say how.
          setShort(true);
        }}
      >
        <span className="pgx-hold__fill" aria-hidden="true" data-text={label} />
        <span>{label}</span>
      </button>
      <span className="pgx-hold__hint" role="status" id={hint}>
        {short ? "Keep it pressed until it fills." : ""}
      </span>
    </span>
  );
}
