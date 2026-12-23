import { afterEach, expect, test, vi } from "vitest";
import { fixtureFetch, shipped } from "../testing.ts";
import { publicSite } from "./appStore.ts";
import type { ConsoleState } from "./console.ts";
import { Recording, stepsOf, type RecordingState } from "./recording.ts";

const SAMPLE = shipped("live-sample.json") as { how: string; events: Record<string, unknown>[] };

afterEach(() => {
  vi.useRealTimers();
});

function player(json: unknown = SAMPLE) {
  const seen: { console: Partial<ConsoleState>; recording: RecordingState }[] = [];
  const recording = new Recording(fixtureFetch({ "/data/live-sample.json": { json } }), (console, state) => seen.push({ console, recording: state }), 100);
  return { recording, now: () => seen.at(-1), count: () => seen.length };
}

test("only an address that no console answers on is a public copy", () => {
  expect(["localhost", "gate-ab12.localhost", "127.0.0.1", "127.1.2.3", "[::1]"].filter(publicSite)).toEqual([]);
  expect(["provenance-gate.pages.dev", "localhost.example", "127.0.0.1.example", "10.0.0.1"].filter((h) => !publicSite(h))).toEqual([]);
});

test("the shipped recording goes from a read over a refused email to one that was allowed and sent", () => {
  const steps = stepsOf(SAMPLE.events);
  expect(steps.map((s) => s.approvals.map((a) => a.status))).toEqual([[], ["pending"], ["denied"], ["denied", "pending"], ["denied", "approved"], ["denied", "used"]]);
  expect(steps[0]?.decisions).toMatchObject([{ tool: "read_inbox", allowed: true }]);
  expect(steps.at(-1)?.decisions[0]).toMatchObject({ tool: "send_email", allowed: true });
});

test("the shipped recording says how it was made and holds no token and no long id", () => {
  expect(SAMPLE.how).toMatch(/GET \/events of a running gateway/);
  expect(JSON.stringify(SAMPLE)).not.toMatch(/pgt_|bearer|[0-9a-f]{24}/i);
});

test("it plays to the end, plays again, and stops on a press or when the reader leaves", async () => {
  vi.useFakeTimers();
  const p = player();
  await p.recording.start(true);
  expect(p.now()).toMatchObject({ console: { phase: "recorded" }, recording: { at: 0, of: 6, playing: true } });
  vi.advanceTimersByTime(1000);
  expect(p.now()?.recording).toEqual({ at: 5, of: 6, playing: false });
  const over = p.count();
  vi.advanceTimersByTime(1000);
  expect(p.count()).toBe(over);
  p.recording.play();
  p.recording.play();
  vi.advanceTimersByTime(100);
  expect(p.now()?.recording).toEqual({ at: 1, of: 6, playing: true });
  p.recording.stepBy(1);
  vi.advanceTimersByTime(1000);
  expect(p.now()?.recording).toEqual({ at: 2, of: 6, playing: false });
  p.recording.play();
  p.recording.stop();
  vi.advanceTimersByTime(1000);
  expect(p.now()?.recording).toEqual({ at: 2, of: 6, playing: false });
  // Coming back finds the recording where it was.
  await p.recording.start(true);
  expect(p.now()?.recording).toEqual({ at: 2, of: 6, playing: false });
});

test("it stands still when asked to, and a file that is not there or broken plays nothing", async () => {
  const still = player();
  await still.recording.start(false);
  expect(still.now()?.recording).toEqual({ at: 0, of: 6, playing: false });
  for (const broken of [{ schema: "other" }, { schema: "provgate.live-sample/1", events: "no" }]) {
    const p = player(broken);
    await p.recording.start(true);
    p.recording.play();
    p.recording.stop();
    expect(p.now()).toMatchObject({ console: { phase: "recorded" }, recording: { of: 0, playing: false } });
  }
});

test("a reader who left before the file came sees nothing start", async () => {
  const p = player();
  const loading = p.recording.start(true);
  p.recording.stop();
  await loading;
  expect(p.count()).toBe(0);
});
