import { afterEach, describe, expect, it, vi } from "vitest";
import { APPROVAL, DECISION, HELLO, fixtureFetch, makeStore, nodeDigest, settle, shipped } from "../testing.ts";
import { AppStore, nextFrame, parseHash } from "./appStore.ts";
import { applyEvent, initialLive } from "./live.ts";

afterEach(() => {
  vi.useRealTimers();
});

describe("routing", () => {
  it("reads hashes", () => {
    expect(parseHash("#flow/banking-x")).toEqual({ view: "flow", scenarioId: "banking-x" });
    expect(parseHash("")).toEqual({ view: "replay", scenarioId: null });
    expect(parseHash("#nope/")).toEqual({ view: "replay", scenarioId: null });
  });

  it("selects views, loads their data once and writes the hash", async () => {
    const writeHash = vi.fn();
    const fetch = vi.fn(fixtureFetch());
    const store = makeStore({ fetch, writeHash });
    store.start();
    await settle();
    expect(store.getSnapshot().data.scenarios.status).toBe("ready");
    expect(store.getSnapshot().data.evidence.status).toBe("ready");
    store.selectView("bench");
    await settle();
    expect(writeHash).toHaveBeenLastCalledWith("#bench");
    expect(store.getSnapshot().data.perf.status).toBe("ready");
    store.selectView("replay");
    expect(fetch).toHaveBeenCalledTimes(4);
    store.applyRoute({ view: "flow", scenarioId: "travel-passport" });
    expect(store.getSnapshot().scenarioId).toBe("travel-passport");
    store.setTheme("dark");
    expect(store.getSnapshot().theme).toBe("dark");
  });
});

describe("replay playback", () => {
  it("steps, seeks, plays to the end and stops", async () => {
    vi.useFakeTimers();
    const store = makeStore();
    expect(store.stepCount()).toBe(0);
    store.play();
    expect(store.getSnapshot().playing).toBe(false);
    await store.reload("scenarios");
    const count = store.stepCount();
    expect(store.position()).toBe(count - 1);
    store.stepBy(-1);
    expect(store.position()).toBe(count - 2);
    store.seek(-5);
    expect(store.position()).toBe(0);
    store.play();
    store.play();
    expect(store.getSnapshot().playing).toBe(true);
    vi.advanceTimersByTime(100 * count);
    expect(store.position()).toBe(count - 1);
    expect(store.getSnapshot().playing).toBe(false);
    store.play();
    expect(store.position()).toBe(0);
    store.selectScenario("banking-service-fee");
    expect(store.getSnapshot().playing).toBe(false);
    expect(store.getSnapshot().step).toBeNull();
    store.applyRoute({ view: "audit", scenarioId: null });
    expect(store.getSnapshot().view).toBe("audit");
  });

  it("opens in mode A and switching mode pauses and goes to the end of the new alignment", async () => {
    vi.useFakeTimers();
    const store = makeStore();
    await store.reload("scenarios");
    expect(store.getSnapshot().replayMode).toBe("A");
    store.seek(0);
    store.play();
    store.setReplayMode("B");
    expect(store.getSnapshot()).toMatchObject({ replayMode: "B", playing: false, step: null });
    expect(store.position()).toBe(store.stepCount() - 1);
  });
});

describe("audit", () => {
  it("verifies on load and again after tampering", async () => {
    const store = makeStore({ route: { view: "audit" } });
    await store.verifyAudit();
    expect(store.getSnapshot().audit.checks).toBeNull();
    store.start();
    await settle(60);
    expect(store.getSnapshot().audit.checks?.every((c) => c.status === "verified")).toBe(true);
    store.setTampered(true);
    expect(store.getSnapshot().audit.checks).toBeNull();
    await settle(60);
    expect(store.getSnapshot().audit.checks?.[12]?.status).toBe("hash_mismatch");
  });
});

describe("live reducer", () => {
  it("applies events", () => {
    let s = initialLive();
    s = applyEvent(s, HELLO as never);
    expect(s.phase).toBe("connected");
    s = applyEvent(s, DECISION as never);
    s = applyEvent(s, APPROVAL as never);
    s = applyEvent(s, APPROVAL as never);
    expect(s.approvals).toHaveLength(1);
    s = applyEvent(s, { type: "approval_resolved", ts: 1, seq: 3, approval_id: "a1", status: "expired" });
    expect(s.approvals[0]?.status).toBe("expired");
    s = applyEvent(s, { type: "heartbeat", ts: 1, seq: 4 });
    expect(s.events).toBe(6);
    expect(s.decisionsSeen).toBe(1);
    expect(applyEvent(s, { ...HELLO, schema_version: 2 } as never).phase).toBe("version_mismatch");
  });
});

it("a broken escape in the address names no run and does not stop the page", () => {
  for (const hash of ["#replay/%", "#replay/%E0%A4%A", "#flow/%zz"]) expect(parseHash(hash).scenarioId).toBeNull();
  expect(parseHash("#replay/a%20b").scenarioId).toBe("a b");
});

describe("checking the log", () => {
  /** Breaths taken and counts shown while the sample log is checked, when each record costs `cost` milliseconds. */
  const checked = async (cost: number) => {
    let clock = 0;
    const breathe = vi.fn(() => {
      clock += 16;
      return Promise.resolve();
    });
    const digest: typeof nodeDigest = (bytes) => {
      clock += cost;
      return nodeDigest(bytes);
    };
    const fetch = fixtureFetch({ "/data/audit-sample.json": { json: shipped("audit-sample.json") } });
    const store = new AppStore({ fetch, breathe, digest, now: () => clock }, { route: { view: "replay", scenarioId: null }, theme: "light", ui: "checkpoint" });
    await store.reload("audit");
    const total = store.getSnapshot().data.audit.data?.records.length ?? 0;
    const shown = new Set<number>();
    store.subscribe(() => {
      const check = store.getSnapshot().logCheck;
      if (check.phase === "running") shown.add(check.done);
    });
    await store.checkLog();
    expect(store.getSnapshot().logCheck).toEqual({ phase: "good", total });
    return { breaths: breathe.mock.calls.length, shown: shown.size, total };
  };

  it("waits for a frame only when the work has taken longer than one", async () => {
    const cheap = await checked(0.1);
    expect(cheap.total).toBeGreaterThanOrEqual(30);
    expect(cheap.breaths).toBeLessThanOrEqual(2);
    const dear = await checked(20);
    expect(dear.breaths).toBe(dear.total);
    expect(dear.shown).toBe(dear.total + 1);
  });

  it("does not wait for ever in a hidden tab, which draws no frames", async () => {
    vi.stubGlobal("requestAnimationFrame", () => 0);
    try {
      await nextFrame();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
