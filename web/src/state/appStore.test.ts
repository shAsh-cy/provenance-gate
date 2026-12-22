import { afterEach, describe, expect, it, vi } from "vitest";
import type { Fetch } from "../data/load.ts";
import { APPROVAL, DECISION, HELLO, eventStream, fixtureFetch, makeStore, memoryStorage, nodeDigest, settle, shipped } from "../testing.ts";
import { AppStore, nextFrame, parseHash, routeHash } from "./appStore.ts";
import { PORT_KEY, applyEvent, eventCountText, initialLive, parseEvent, validPort } from "./live.ts";

afterEach(() => {
  vi.useRealTimers();
});

describe("routing", () => {
  it("parses and writes hashes", () => {
    expect(parseHash("#flow/banking-x")).toEqual({ view: "flow", scenarioId: "banking-x" });
    expect(parseHash("")).toEqual({ view: "replay", scenarioId: null });
    expect(parseHash("#nope/")).toEqual({ view: "replay", scenarioId: null });
    expect(routeHash("replay", "a b")).toBe("#replay/a%20b");
    expect(routeHash("bench", "x")).toBe("#bench");
    expect(routeHash("flow", null)).toBe("#flow");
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
  it("parses events and applies them", () => {
    expect(parseEvent("{")).toBeNull();
    expect(parseEvent("[]")).toBeNull();
    expect(parseEvent('{"type":"heartbeat","ts":1,"seq":1}')?.type).toBe("heartbeat");
    let s = initialLive(null);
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
    expect(eventCountText(s)).toBe("1 decision, 5 other events");
    expect(eventCountText({ events: 4, decisionsSeen: 3 })).toBe("3 decisions, 1 other event");
    expect(eventCountText({ events: 0, decisionsSeen: 0 })).toBe("0 decisions, 0 other events");
    expect(applyEvent(s, { ...HELLO, schema_version: 2 } as never).phase).toBe("version_mismatch");
    expect(validPort("8787")).toBe(true);
    expect(validPort("0")).toBe(false);
    expect(validPort("70000")).toBe(false);
    expect(validPort("80a")).toBe(false);
  });
});

describe("live connection", () => {
  function liveStore(fetch: Fetch, storage = memoryStorage()) {
    const store = makeStore({ fetch, storage, route: { view: "live" } });
    store.setPort("8787");
    return store;
  }

  it("rejects an invalid port or empty token", async () => {
    const store = liveStore(fixtureFetch());
    store.setPort("x");
    await store.connect("tok");
    expect(store.getSnapshot().live.detail).toMatch(/port/);
    store.setPort("8787");
    await store.connect("  ");
    expect(store.getSnapshot().live.phase).toBe("unconfigured");
  });

  it("streams events with a bearer header, remembers only the port, and resolves approvals", async () => {
    const stream = eventStream();
    const calls: { url: string; init?: RequestInit }[] = [];
    const fetch: Fetch = (url, init) => {
      calls.push({ url, ...(init === undefined ? {} : { init }) });
      if (url.endsWith("/events")) return Promise.resolve(stream.response);
      if (url.includes("/approve")) return Promise.resolve(new Response(null, { status: 204 }));
      return Promise.resolve(new Response("", { status: 500 }));
    };
    const storage = memoryStorage();
    const store = liveStore(fetch, storage);
    store.setRememberPort(true);
    const done = store.connect("secret-token");
    expect(store.getSnapshot().live.phase).toBe("connecting");
    stream.send(HELLO);
    stream.raw("data: not json\n\n");
    stream.send(DECISION);
    stream.send(APPROVAL);
    await settle();
    expect(calls[0]?.url).toBe("http://127.0.0.1:8787/events");
    expect(new Headers(calls[0]?.init?.headers).get("Authorization")).toBe("Bearer secret-token");
    expect(storage.map.get(PORT_KEY)).toBe("8787");
    expect([...storage.map.values()].join()).not.toContain("secret-token");
    const live = store.getSnapshot().live;
    expect(live.phase).toBe("connected");
    expect(live.decisions).toHaveLength(1);
    await store.resolveApproval("a1", "approve");
    expect(calls.at(-1)?.url).toBe("http://127.0.0.1:8787/approvals/a1/approve");
    expect(calls.at(-1)?.init?.method).toBe("POST");
    expect(store.getSnapshot().live.approvals[0]?.status).toBe("approved");
    await store.resolveApproval("a1", "deny");
    expect(store.getSnapshot().live.approvals[0]?.status).toBe("failed");
    stream.close();
    await done;
    expect(store.getSnapshot().live.phase).toBe("unreachable");
    expect(store.getSnapshot().live.detail).toMatch(/closed/);
    store.setRememberPort(false);
    expect(storage.map.has(PORT_KEY)).toBe(false);
  });

  it("restores a remembered port", () => {
    const store = makeStore({ storage: memoryStorage({ [PORT_KEY]: "9000" }) });
    expect(store.getSnapshot().live.port).toBe("9000");
    expect(store.getSnapshot().live.rememberPort).toBe(true);
  });

  it("maps 401, server errors and network failures to their screens", async () => {
    const status = (code: number): Fetch => () => Promise.resolve(new Response("", { status: code }));
    let store = liveStore(status(401));
    await store.connect("t");
    expect(store.getSnapshot().live.phase).toBe("unauthorized");
    store = liveStore(() => Promise.resolve(new Response('{"error": "wrong_token_scope"}', { status: 403 })));
    await store.connect("t");
    expect(store.getSnapshot().live.phase).toBe("wrong_scope");
    store = liveStore(() => Promise.resolve(new Response('{"error": "not_local"}', { status: 403 })));
    await store.connect("t");
    expect(store.getSnapshot().live).toMatchObject({ phase: "unreachable", detail: "The gateway answered HTTP 403." });
    store = liveStore(status(503));
    await store.connect("t");
    expect(store.getSnapshot().live.detail).toMatch(/503/);
    store = liveStore(() => Promise.reject(new TypeError("refused")));
    await store.connect("t");
    expect(store.getSnapshot().live.phase).toBe("unreachable");
    await store.resolveApproval("zz", "deny");
    expect(store.getSnapshot().live.approvals).toHaveLength(0);
  });

  it("stops on a version mismatch, survives a reset stream, and disconnects", async () => {
    let stream = eventStream();
    const store = liveStore(() => Promise.resolve(stream.response));
    const a = store.connect("t");
    stream.send({ ...HELLO, schema_version: 2 });
    await a;
    expect(store.getSnapshot().live.phase).toBe("version_mismatch");
    stream = eventStream();
    const b = store.retry();
    stream.fail();
    await b;
    expect(store.getSnapshot().live.phase).toBe("unreachable");
    stream = eventStream();
    const c = store.retry();
    await settle();
    store.disconnect();
    stream.send(HELLO);
    await c;
    expect(store.getSnapshot().live.phase).toBe("unconfigured");
    expect(store.getSnapshot().live.port).toBe("8787");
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
