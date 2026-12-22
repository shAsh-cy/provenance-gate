// The hold-to-confirm timer: progress fills while pressed, drains when let go
// and completes once. It is a guard against slips, not a security control; the
// server checks every approval on its own (ADR 0078).

export const HOLD_MS = 1300;
/** Letting go drains three times as fast as holding fills. */
export const DRAIN_RATE = 3;

export type HoldPhase = "idle" | "filling" | "draining" | "done";

export class HoldTimer {
  /** 0 to 1. */
  progress = 0;
  private pressed = false;
  private readonly holdMs: number;

  constructor(holdMs = HOLD_MS) {
    this.holdMs = holdMs;
  }

  get phase(): HoldPhase {
    if (this.progress >= 1) return "done";
    if (this.pressed) return "filling";
    return this.progress > 0 ? "draining" : "idle";
  }

  press(): void {
    this.pressed = true;
  }

  release(): void {
    this.pressed = false;
  }

  /** Advance by `ms`. Once done, it stays done until reset. */
  advance(ms: number): HoldPhase {
    if (this.progress < 1) {
      const delta = ((this.pressed ? 1 : -DRAIN_RATE) * ms) / this.holdMs;
      this.progress = Math.max(0, Math.min(1, this.progress + delta));
    }
    return this.phase;
  }

  reset(): void {
    this.progress = 0;
    this.pressed = false;
  }
}
