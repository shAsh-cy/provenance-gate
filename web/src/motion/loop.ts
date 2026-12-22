// One requestAnimationFrame loop. It runs only while something asked for it
// and while its element is on screen in a visible tab, and it records how long
// its own script takes in each frame so the cost can be published.

export type Frame = (dt: number, now: number) => void;

const SAMPLES = 600;

export class FrameLoop {
  private raf = 0;
  private last = 0;
  private wanted = false;
  private onScreen = true;
  private readonly frame: Frame;
  private readonly times: number[] = [];

  constructor(frame: Frame) {
    this.frame = frame;
  }

  get running(): boolean {
    return this.raf !== 0;
  }

  /** Asked for, but off screen or in a hidden tab. */
  get paused(): boolean {
    return this.wanted && this.raf === 0;
  }

  start(): void {
    this.wanted = true;
    this.sync();
  }

  stop(): void {
    this.wanted = false;
    this.sync();
  }

  /** Pause while `el` is off screen or the tab is hidden. Returns a function that ends it. */
  watch(el: Element): () => void {
    const onVisibility = () => {
      this.sync();
    };
    document.addEventListener("visibilitychange", onVisibility);
    let observer: IntersectionObserver | null = null;
    if (typeof IntersectionObserver !== "undefined") {
      observer = new IntersectionObserver((entries) => {
        this.onScreen = entries.at(-1)?.isIntersecting ?? true;
        this.sync();
      });
      observer.observe(el);
    }
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      observer?.disconnect();
      this.stop();
    };
  }

  /** Script milliseconds of the latest frames, oldest at the front. */
  scriptTimes(): readonly number[] {
    return this.times;
  }

  private sync(): void {
    const run = this.wanted && this.onScreen && !document.hidden;
    if (run && this.raf === 0) {
      this.last = performance.now();
      this.raf = requestAnimationFrame(this.tick);
    } else if (!run && this.raf !== 0) {
      cancelAnimationFrame(this.raf);
      this.raf = 0;
    }
  }

  private readonly tick = (now: number): void => {
    this.raf = requestAnimationFrame(this.tick);
    const begin = performance.now();
    const dt = Math.max(0, Math.min(0.05, (now - this.last) / 1000));
    this.last = now;
    this.frame(dt, now);
    this.times.push(performance.now() - begin);
    if (this.times.length > SAMPLES) this.times.shift();
  };
}
