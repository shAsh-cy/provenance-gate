// A damped spring held in a plain object, so a frame loop can step many of
// them without allocating or rendering. It knows nothing about the DOM.

export class Spring {
  /** Current value. */
  v: number;
  /** Target. */
  to: number;
  /** Speed, in units a second. */
  s = 0;
  private readonly stiffness: number;
  private readonly damping: number;

  constructor(value: number, stiffness = 120, damping = 17) {
    this.v = value;
    this.to = value;
    this.stiffness = stiffness;
    this.damping = damping;
  }

  /** Advance by `dt` seconds. Long frames are split so the spring stays stable. */
  step(dt: number): void {
    const parts = Math.max(1, Math.ceil(dt / 0.0167));
    const h = dt / parts;
    for (let i = 0; i < parts; i++) {
      this.s += ((this.to - this.v) * this.stiffness - this.s * this.damping) * h;
      this.v += this.s * h;
    }
  }

  /** Go to the target at once: the still version under reduced motion. */
  snap(): void {
    this.v = this.to;
    this.s = 0;
  }

  /** Stay where it is now. */
  hold(): void {
    this.to = this.v;
    this.s = 0;
  }

  settled(epsilon = 0.001): boolean {
    return Math.abs(this.to - this.v) < epsilon && Math.abs(this.s) < epsilon * 10;
  }
}
