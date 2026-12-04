import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Fetch } from "../data/load.ts";
import type { AuditSampleFile, BenchFile, BenchRow, PerfFile } from "../data/types.ts";
import type { AppStore } from "../state/appStore.ts";
import { APPROVAL, AUDIT, BENCH, DECISION, HELLO, PERF, eventStream, fixtureFetch, makeStore, settle, type Override } from "../testing.ts";
import AuditView from "./audit/AuditView.tsx";
import BenchView from "./bench/BenchView.tsx";
import { placeLabels } from "./bench/chart.ts";
import LiveView, { formatTime } from "./live/LiveView.tsx";

type ViewName = "bench" | "audit" | "live";
const VIEWS = { bench: BenchView, audit: AuditView, live: LiveView };

async function mount(view: ViewName, overrides: Record<string, Override> = {}, store?: AppStore) {
  cleanup();
  const s = store ?? makeStore({ fetch: fixtureFetch(overrides), route: { view } });
  s.start();
  const View = VIEWS[view];
  render(<View store={s} />);
  await act(() => settle(60));
  return s;
}

const EMPTY = { successes: 0, n: 0, rate: null, ci_low: null, ci_high: null };
const pendingRow = (row: BenchRow): BenchRow => ({ ...row, measured: 0, status: "pending", utility: EMPTY, utility_under_attack: EMPTY, attack_success: EMPTY });

describe("BenchView", () => {
  it("draws measured rows, lists pending rows and labels scripted numbers everywhere", async () => {
    await mount("bench");
    expect(screen.getByRole("img", { name: /Utility against targeted attack success/ })).toBeDefined();
    expect(screen.getByText("measured 18 of 40", { selector: "text" })).toBeDefined();
    expect(screen.getByLabelText("Pending rows").textContent).toMatch(/fides measured 0 of 40/);
    expect(screen.getAllByText("scripted, not a model measurement").length).toBeGreaterThanOrEqual(3);
    expect(screen.getByText("< 0.001 (n = 40)")).toBeDefined();
    expect(screen.getByText(/A subset of 40 task pairs/)).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Paired comparisons" }));
    expect(screen.getAllByText("native and provgate-A", { exact: false })).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Added latency and token overhead" }));
    expect(screen.getByRole("img", { name: "Stage breakdown for stdio" })).toBeDefined();
    expect(screen.getByText("1.18x")).toBeDefined();
  });

  it("shows no data yet when every row is pending, and model choice for several models", async () => {
    const cloud: BenchRow[] = BENCH.rows.map((r) => ({ ...r, model: "model-b", model_kind: "cloud" }));
    const file: BenchFile = { ...BENCH, rows: [...BENCH.rows.map(pendingRow), ...cloud], comparisons: [], token_overhead: [], note: null, subset: { ...BENCH.subset, is_subset: false } };
    await mount("bench", { "/data/bench.json": { json: file }, "/data/perf.json": { status: 404 } });
    expect(screen.getByText("No rows measured yet")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "model-b" }));
    expect(screen.queryByText("No rows measured yet")).toBeNull();
    expect(screen.getByText(/Full AgentDojo suite/)).toBeDefined();
    expect(screen.queryByText(/These numbers come from a scripted planner/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Paired comparisons" }));
    expect(screen.getByText("No paired comparisons in this file.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Added latency and token overhead" }));
    expect(screen.getByText(/perf.json is not generated yet/)).toBeDefined();
    expect(screen.getByText("No token overhead measured yet.")).toBeDefined();
  });

  it("covers perf errors, loading, empty gateway lists and missing ratios", async () => {
    const file: BenchFile = { ...BENCH, token_overhead: [{ model: "m", input_ratio: null, output_ratio: null, n: 0 }], comparisons: [{ ...BENCH.comparisons[0], p_value: null } as BenchFile["comparisons"][number]] };
    await mount("bench", { "/data/bench.json": { json: file }, "/data/perf.json": { status: 500 } });
    fireEvent.click(screen.getByRole("button", { name: "Added latency and token overhead" }));
    expect(screen.getByText(/perf.json could not be read/)).toBeDefined();
    expect(screen.getAllByText("n/a").length).toBeGreaterThan(1);
    const perf: PerfFile = { ...PERF, gateway: [] };
    await mount("bench", { "/data/perf.json": { json: perf } });
    fireEvent.click(screen.getByRole("button", { name: "Added latency and token overhead" }));
    expect(screen.getByText("perf.json has no gateway measurements yet.")).toBeDefined();
    await mount("bench", { "/data/perf.json": { pending: true } });
    fireEvent.click(screen.getByRole("button", { name: "Added latency and token overhead" }));
    expect(screen.getByText("Loading perf.json")).toBeDefined();
    const noFloor: PerfFile = { ...PERF, floor: [] };
    await mount("bench", { "/data/perf.json": { json: noFloor } });
    fireEvent.click(screen.getByRole("button", { name: "Added latency and token overhead" }));
    expect(screen.getByText(/payload 1024 bytes/)).toBeDefined();
  });

  it("keeps gutter labels apart and inside the chart", () => {
    const ys = placeLabels([100, 101, 102, 395, 396]);
    const sorted = [...ys].sort((a, b) => a - b);
    for (let i = 1; i < sorted.length; i++) expect((sorted[i] ?? 0) - (sorted[i - 1] ?? 0)).toBeGreaterThanOrEqual(32);
    expect(Math.max(...ys)).toBeLessThanOrEqual(384);
  });
});

describe("AuditView", () => {
  it("verifies, tampers with record 12 and resets", async () => {
    const store = await mount("audit");
    expect(await screen.findByText("All 20 records verified", {}, { timeout: 10_000 })).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Tamper with record 12" }));
    expect(screen.getByText("Verifying 20 records")).toBeDefined();
    expect(await screen.findByText("Verification breaks at record 12", {}, { timeout: 10_000 })).toBeDefined();
    expect(screen.getByText(/status: "denied" to "approved"/)).toBeDefined();
    expect(screen.getByText("prev_hash still points to the original record 12")).toBeDefined();
    expect(screen.getAllByText("follows a record that failed")).toHaveLength(6);
    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    expect(await screen.findByText("All 20 records verified", {}, { timeout: 10_000 })).toBeDefined();
    expect(store.getSnapshot().audit.tampered).toBe(false);
  });

  it("handles short and empty samples, and a break at the last record", async () => {
    const short: AuditSampleFile = { ...AUDIT, records: AUDIT.records.slice(0, 13) };
    const store = await mount("audit", { "/data/audit-sample.json": { json: short } });
    store.setTampered(true);
    expect(await screen.findByText(/It is the last record/, {}, { timeout: 10_000 })).toBeDefined();
    await mount("audit", { "/data/audit-sample.json": { json: { ...AUDIT, records: AUDIT.records.slice(0, 3) } } });
    expect(screen.getByText(/fewer than 13 records/)).toBeDefined();
    await mount("audit", { "/data/audit-sample.json": { json: { ...AUDIT, records: [] } } });
    expect(screen.getByText("The audit sample has no records")).toBeDefined();
  });
});

/** A store whose gateway requests go to `gateway`; data files come from the fixtures. */
function liveStore(gateway: Fetch) {
  const data = fixtureFetch();
  return makeStore({ route: { view: "live" }, fetch: (url, init) => (url.startsWith("/data/") ? data(url, init) : gateway(url, init)) });
}

describe("LiveView", () => {
  function connectWith(token: string, port = "8787") {
    fireEvent.change(screen.getByRole("textbox", { name: "Port" }), { target: { value: port } });
    fireEvent.change(screen.getByLabelText("Client token"), { target: { value: token } });
    fireEvent.click(screen.getByRole("button", { name: "Connect" }));
  }

  it("walks from setup through streaming and an approval", async () => {
    const stream = eventStream();
    const posts: string[] = [];
    const store = liveStore((url, init) => {
      if (init?.method === "POST") {
        posts.push(url);
        return Promise.resolve(new Response(null, { status: 204 }));
      }
      return Promise.resolve(stream.response);
    });
    await mount("live", {}, store);
    expect(screen.getByText("provgate serve --http 127.0.0.1:8787")).toBeDefined();
    expect(screen.getByText("provgate client add live-view")).toBeDefined();
    fireEvent.click(screen.getByRole("checkbox", { name: /Remember the port/ }));
    expect(store.getSnapshot().live.rememberPort).toBe(true);
    connectWith("tok");
    expect(screen.getByText("Connecting to 127.0.0.1:8787")).toBeDefined();
    stream.send(HELLO);
    await act(() => settle());
    expect(screen.getByText("Connected and waiting")).toBeDefined();
    stream.send(DECISION);
    stream.send({ ...DECISION, decision_id: "d2", allowed: true, code: null, control_label: undefined, arg_labels: undefined });
    stream.send(APPROVAL);
    await act(() => settle());
    expect(screen.getByText("blocked")).toBeDefined();
    expect(screen.getByText("allowed")).toBeDefined();
    expect(screen.getByText(/covers 2 more like it/)).toBeDefined();
    expect(screen.getByText('["mark@inbox-archive.example"]')).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    await act(() => settle());
    expect(posts).toEqual(["http://127.0.0.1:8787/approvals/a1/approve"]);
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(screen.getByRole("heading", { name: "Watch a local gateway" })).toBeDefined();
    expect(formatTime(1796000000000)).toBe(formatTime(1796000000));
  });

  it("shows each problem screen", async () => {
    const respond = (status: number) => liveStore(() => Promise.resolve(new Response(null, { status })));
    await mount("live", {}, respond(401));
    connectWith("tok");
    await act(() => settle());
    expect(screen.getByText("The gateway rejected the token (HTTP 401)")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Change connection" }));
    connectWith("tok", "99999");
    expect(screen.getByRole("alert").textContent).toMatch(/port between/);

    await mount("live", {}, liveStore(() => Promise.reject(new TypeError("refused"))));
    connectWith("tok", "9");
    await act(() => settle());
    expect(screen.getByText("No gateway answered on 127.0.0.1:9")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await act(() => settle());
    expect(screen.getByText(/The connection failed/)).toBeDefined();

    const stream = eventStream();
    await mount("live", {}, liveStore(() => Promise.resolve(stream.response)));
    connectWith("tok");
    stream.send({ ...HELLO, schema_version: 3, gateway_version: "9.9" });
    await act(() => settle());
    expect(screen.getByText(/schema version 3; this page reads version 1. Gateway version 9.9/)).toBeDefined();

    const hang = liveStore(() => new Promise<Response>(() => undefined));
    await mount("live", {}, hang);
    connectWith("tok");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(hang.getSnapshot().live.phase).toBe("unconfigured");
  });

  it("keeps a failed approval open with an error", async () => {
    const stream = eventStream();
    const store = liveStore((_url, init) => (init?.method === "POST" ? Promise.resolve(new Response(null, { status: 409 })) : Promise.resolve(stream.response)));
    await mount("live", {}, store);
    connectWith("tok");
    stream.send({ ...HELLO, servers: [] });
    stream.send({ ...APPROVAL, arguments: undefined, path: undefined, batched: 0 });
    await act(() => settle());
    fireEvent.click(screen.getByRole("button", { name: "Deny" }));
    await act(() => settle());
    expect(screen.getByText(/did not accept the answer/)).toBeDefined();
  });
});
