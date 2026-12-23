// The recorded session that a public copy of this site plays in Live. Such a
// copy has no console, so nothing is asked of one: the events come from a data
// file and go through the same reducer as those of a running gate.
import { loadJson, type Fetch } from "../data/load.ts";
import type { GatewayEvent } from "../data/types.ts";
import type { ConsoleState } from "./console.ts";
import { applyEvent, initialLive, type LiveState } from "./live.ts";
import { cleanEvent } from "./outside.ts";

/** Where the reader is in the recording. `of` is 0 when it could not be read. */
export interface RecordingState {
  at: number;
  of: number;
  playing: boolean;
}

export const INITIAL_RECORDING: RecordingState = { at: 0, of: 0, playing: false };

interface SampleFile {
  schema: string;
  events: unknown[];
}

const URL = "/data/live-sample.json";
/** Events that came within this many seconds belong to one step. */
const TOGETHER = 1;
const PAUSE_MS = 6000;

/** What the page knows after each step of the recording. */
export function stepsOf(events: readonly unknown[]): LiveState[] {
  const steps: LiveState[] = [];
  let live = initialLive();
  let last: number | null = null;
  for (const event of events.map(cleanEvent).filter((e): e is GatewayEvent => e !== null)) {
    live = applyEvent(live, event);
    if (event.type === "hello") continue;
    if (last !== null && event.ts - last < TOGETHER) steps.pop();
    steps.push(live);
    last = event.ts;
  }
  return steps;
}

export class Recording {
  private readonly fetch: Fetch;
  private readonly publish: (patch: Partial<ConsoleState>, recording: RecordingState) => void;
  private readonly pauseMs: number;
  private steps: LiveState[] | null = null;
  private state = INITIAL_RECORDING;
  private timer: ReturnType<typeof setInterval> | undefined;
  private visit = 0;

  constructor(fetcher: Fetch, publish: (patch: Partial<ConsoleState>, recording: RecordingState) => void, pauseMs = PAUSE_MS) {
    this.fetch = fetcher;
    this.publish = publish;
    this.pauseMs = pauseMs;
  }

  /** Load the file once and play it, or stand still at its beginning. */
  async start(play: boolean): Promise<void> {
    const visit = ++this.visit;
    if (this.steps === null) {
      const { data } = await loadJson<SampleFile>(this.fetch, URL, "provgate.live-sample/1");
      this.steps = Array.isArray(data?.events) ? stepsOf(data.events) : [];
    }
    if (visit !== this.visit) return;
    this.go(this.state.at);
    if (play && this.state.at === 0) this.play();
  }

  /** The reader left. */
  stop(): void {
    this.visit++;
    if (this.state.of > 0) this.pause();
  }

  /** Show one step, counted from 0. */
  go(to: number): void {
    const steps = this.steps ?? [];
    const at = Math.max(0, Math.min(steps.length - 1, to));
    if (at === steps.length - 1) clearInterval(this.timer);
    this.state = { at, of: steps.length, playing: this.state.playing && at < steps.length - 1 };
    this.publish({ phase: "recorded", link: { state: "connected", url: "" }, live: steps[at] ?? initialLive() }, this.state);
  }

  /** Play on from here, or from the beginning when it is over. */
  play(): void {
    const last = this.state.of - 1;
    if (last <= 0 || this.state.playing) return;
    this.state = { ...this.state, playing: true };
    this.go(this.state.at >= last ? 0 : this.state.at);
    this.timer = setInterval(() => {
      this.go(this.state.at + 1);
    }, this.pauseMs);
  }

  pause(): void {
    clearInterval(this.timer);
    this.state = { ...this.state, playing: false };
    this.go(this.state.at);
  }

  /** One step on or back by hand. */
  stepBy(delta: number): void {
    this.pause();
    this.go(this.state.at + delta);
  }
}
