import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Fetch } from "../data/load.ts";
import type { AuditSampleFile, BenchFile, BenchRow, PerfFile } from "../data/types.ts";
import type { AppStore } from "../state/appStore.ts";
import { APPROVAL, AUDIT, BENCH, DECISION, HELLO, PERF, eventStream, fixtureFetch, makeStore, settle, type Override } from "../testing.ts";
import AuditView from "./audit/AuditView.tsx";
import BenchView, { missingText, subtitle } from "./bench/BenchView.tsx";
import { FAR_FROM_GUTTER, NUDGE, complete, groupLabel, layoutLabels, markBox, nudges, overlaps, pairComplete, pctHigh, pctLow, placeLabels, samePoint, sx, sy } from "./bench/chart.ts";
import COMMANDS from "./live/commands.json";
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
    expect(screen.getAllByText(`Bar: time inside the gateway in that stage, median of the ${PERF.runs} per-run p50 values. Line: lowest to highest of those ${PERF.runs} runs.`).length).toBeGreaterThan(0);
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
    expect(screen.getByText("No paired comparisons for model-b in this file.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Added latency and token overhead" }));
    expect(screen.getByText(/perf.json is not generated yet/)).toBeDefined();
    expect(screen.getByText("No token overhead measured yet.")).toBeDefined();
  });

  it("describes each model tab by its own tier and hides the scripted banner when nothing scripted is drawn", async () => {
    const dev: BenchRow[] = BENCH.rows.map((r) => ({ ...pendingRow(r), model: "qwen3:8b", model_kind: "local", tier: "dev", planned: 100 }));
    const file: BenchFile = { ...BENCH, tier: "smoke", rows: [...BENCH.rows, ...dev] };
    expect(subtitle(file, dev, "qwen3:8b")).toBe(
      `AgentDojo ${BENCH.agentdojo_version}, qwen3:8b (local model, ${dev[0]?.provider ?? ""}), dev tier, generated ${BENCH.generated_at.slice(0, 10)}. Measured 0 of ${100 * dev.length} planned runs across ${dev.length} rows.`,
    );
    expect(subtitle(file, BENCH.rows, "m")).toMatch(/, m \(a script, not a model\), smoke tier, generated .*A subset of/);
    expect(subtitle(file, [], "m")).toMatch(/, m, smoke tier/);
    await mount("bench", { "/data/bench.json": { json: file } });
    fireEvent.click(screen.getByRole("button", { name: "qwen3:8b" }));
    expect(screen.getByText(/qwen3:8b \(local model, .*\), dev tier/)).toBeDefined();
    expect(screen.queryByText(/These numbers come from a scripted planner/)).toBeNull();
    // Scripted rows that are all pending draw nothing, so the banner goes too.
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows: BENCH.rows.map(pendingRow), comparisons: [] } } });
    expect(screen.getByText("No rows measured yet")).toBeDefined();
    expect(screen.queryByText(/These numbers come from a scripted planner/)).toBeNull();
  });

  it("marks a partly measured row and says its rates leave the missing runs out", async () => {
    const rows = BENCH.rows.map((r, i) => (i === 0 ? { ...r, status: "partial" as const, measured: 10, planned: 12 } : r));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows } } });
    const head = BENCH.rows[0]?.row ?? "";
    const status = screen.getByRole("rowheader", { name: new RegExp(`^${head}${BENCH.rows[0]?.model ?? ""}`) }).closest("tr")?.querySelector('[data-label="Status"]');
    expect(status?.querySelector(".badge")?.textContent).toBe("partial");
    expect(status?.textContent).toMatch(/2 planned runs have no result; its rates count only the 10 measured\./);
    expect(missingText({ ...rows[0], planned: 11 } as BenchRow)).toMatch(/^1 planned run has no result/);
    expect(missingText({ ...rows[0], measured: 12, planned: 12 } as BenchRow)).toBeNull();
  });

  it("lists only the paired comparisons of the model shown", async () => {
    const local: BenchRow[] = BENCH.rows.map((r) => ({ ...r, model: "local-model", model_kind: "local" }));
    const localComparisons = BENCH.comparisons.map((c) => ({ ...c, model: "local-model", b01: 7, b10: 9 }));
    const file: BenchFile = { ...BENCH, rows: [...BENCH.rows, ...local], comparisons: [...BENCH.comparisons, ...localComparisons] };
    await mount("bench", { "/data/bench.json": { json: file } });
    fireEvent.click(screen.getByRole("button", { name: "Paired comparisons" }));
    const scripted = screen.getByRole("table", { name: /Exact McNemar tests/ });
    expect(within(scripted).queryByText("local-model")).toBeNull();
    expect(within(scripted).getAllByRole("row")).toHaveLength(BENCH.comparisons.length + 1);
    fireEvent.click(screen.getByRole("button", { name: "local-model" }));
    const own = screen.getByRole("table", { name: /Exact McNemar tests on paired outcomes for local-model/ });
    expect(within(own).getAllByText("local-model")).toHaveLength(localComparisons.length);
    expect(within(own).queryByText("scripted, not a model measurement")).toBeNull();
  });

  it("labels scripted comparisons once in the caption and does not repeat the banner as a note", async () => {
    const comparisons = BENCH.comparisons.map((c) => ({ ...c, note: "scripted, not a model measurement" }));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, comparisons, note: "Scripted rows are scripted, not a model measurement." } } });
    expect(screen.queryByText(/^Note:/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Paired comparisons" }));
    const table = screen.getByRole("table", { name: /Exact McNemar tests/ });
    expect(within(table).getAllByText("scripted, not a model measurement")).toHaveLength(1);
  });

  it("names the metric of the p column and shows the approvals each row needed", async () => {
    const rows = BENCH.rows.map((r, i) => (i === 0 ? { ...r, approvals_needed: 20, approvals_needed_utility: 3, approvals_needed_attacked: 17 } : r));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows } } });
    expect(screen.getByRole("columnheader", { name: /^Attack success p, McNemar/ })).toBeDefined();
    expect(screen.getByText("3 benign, 17 attacked")).toBeDefined();
    expect(screen.getByText(/denies every approval/)).toBeDefined();
    const none = BENCH.rows.map((r) => ({ ...r, approvals_needed: 0, approvals_needed_utility: 0, approvals_needed_attacked: 0 }));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows: none } } });
    expect(screen.queryByText(/denies every approval/)).toBeNull();
  });

  it("shows the chart full size on request and names each cell's column for card rows", async () => {
    await mount("bench");
    fireEvent.click(screen.getByRole("button", { name: "Show full size" }));
    expect(document.querySelector(".chart--full")).not.toBeNull();
    expect(screen.getByText("Scroll sideways to see the whole chart.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Fit to width" }));
    expect(document.querySelector(".chart--full")).toBeNull();
    const cells = [...document.querySelectorAll(".table--cards tbody tr:nth-child(1) td")];
    expect(cells.map((c) => c.getAttribute("data-label"))).toEqual(
      [...document.querySelectorAll(".table--cards thead th")].slice(1).map((h) => h.textContent),
    );
  });

  it("explains the two latency measurements and lists every budget with met or not met", async () => {
    const stdio = PERF.gateway[0];
    if (stdio === undefined) throw new Error("no gateway row");
    const perf: PerfFile = {
      ...PERF,
      runs: 7,
      machine: { ...PERF.machine, calls_per_run: 300 },
      gateway: [{ ...stdio, added_p50_us: { median: -195.1, min: -261.1, max: 737.5 } }],
      budgets: [
        { name: "added p50 over the stdio floor, results up to 64 KB (worst payload)", target: 500, measured: 1340, unit: "us", met: false },
        { name: "policy decision on a cache hit, p50", target: 20, measured: 1.4, unit: "us", met: true },
        { name: "label a 1 MB result, p50", target: 10, measured: null, unit: "ms", met: null, adr: "0009" },
      ],
    };
    await mount("bench", { "/data/perf.json": { json: perf } });
    // A missed budget shows on the collapsed panel.
    expect(screen.getByText("1 of 3 latency budgets not met")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Added latency and token overhead" }));
    expect(screen.getByText(/Stage times are time spent inside the gateway/).textContent).toMatch(/p50 of 300 calls through the gateway .* median of 7 runs/);
    expect(screen.getByText(/At least one run measured below the floor/)).toBeDefined();
    const budgets = screen.getByRole("table", { name: /Latency budgets/ });
    const rows = [...budgets.querySelectorAll("tbody tr")].map((r) => r.textContent);
    expect(rows).toEqual([
      "added p50 over the stdio floor, results up to 64 KB (worst payload)500.0 µs1340.0 µsnot met",
      "policy decision on a cache hit, p5020.0 µs1.4 µsmet",
      "label a 1 MB result, p50ADR 000910.0 msnot measurednot measured",
    ]);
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

  it("prints pending for p when a row of the pair is unfinished and leaves such pairs out", async () => {
    const extra = [
      { model: "scripted-planner", a: "native", b: "provgate-B", metric: "attack_success" as const, n: 18, b01: 0, b10: 1, p_value: 0.5 },
      { model: "scripted-planner", a: "native", b: "fides", metric: "attack_success" as const, n: 0, b01: 0, b10: 0, p_value: 0.9 },
    ];
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, comparisons: [...BENCH.comparisons, ...extra] } } });
    const row = (name: string) => screen.getByRole("rowheader", { name: new RegExp(`^${name}`) }).closest("tr")?.lastElementChild?.textContent;
    expect(row("provgate-B")).toBe("pending");
    expect(row("fides")).toBe("pending");
    expect(row("provgate-A")).toBe("< 0.001 (n = 40)");
    expect(row("native-mcp")).toBe("n/a");
    expect(screen.queryByText("0.900")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Paired comparisons" }));
    expect(screen.queryByText(/native and fides/)).toBeNull();
    expect(screen.getByText("2 comparisons are left out until both of their rows are fully measured.")).toBeDefined();
    const unfinished = BENCH.rows.map((r) => ({ ...r, status: "partial" as const }));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows: unfinished, comparisons: BENCH.comparisons.slice(0, 1) } } });
    fireEvent.click(screen.getByRole("button", { name: "Paired comparisons" }));
    expect(screen.getByText("No paired comparisons yet: 1 comparison is left out until both of their rows are fully measured.")).toBeDefined();
  });

  it("counts benign and attacked runs, and sets apart points with equal values", async () => {
    const native = BENCH.rows.find((r) => r.row === "native");
    if (native === undefined) throw new Error("no native row");
    const rows = BENCH.rows.map((r) =>
      r.row === "native-mcp" ? { ...r, utility: native.utility, attack_success: native.attack_success } : r.row === "native" ? { ...r, measured: 12, planned: 12, utility: { ...r.utility, n: 4 }, utility_under_attack: { ...r.utility_under_attack, n: 8 }, attack_success: { ...r.attack_success, n: 8 } } : r,
    );
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows } } });
    expect(screen.getByText("12 of 12 runs (4 benign, 8 attacked)")).toBeDefined();
    // The chart prints the n of each axis: benign cases for utility, attacked cases for attack success.
    // native and native-mcp share a spot and one label, each with its own n.
    expect(screen.getByText("native, native-mcp", { selector: ".pt__label" })).toBeDefined();
    expect(screen.getByText("native: n = 4 benign, 8 attacked", { selector: ".pt__n" })).toBeDefined();
    expect(screen.getByText(/^native-mcp: /, { selector: ".pt__n" })).toBeDefined();
    // The fixture's other rows do not add up, so they keep the plain count.
    expect(screen.getAllByText("measured 40 of 40").length).toBeGreaterThan(0);
    expect(screen.getByText(/Points with equal values are drawn side by side/)).toBeDefined();
    const ticks = [...document.querySelectorAll(".axis__tick")].filter((t) => t.textContent === "100%");
    expect(ticks.map((t) => t.getAttribute("text-anchor")).sort()).toEqual(["end", "end"]);
  });

  it("reads the optional fields of newer bench files: Holm p, case counts, notes", async () => {
    const comparisons = BENCH.comparisons.map((c, i) => ({ ...c, p_holm: i === 0 ? 0.0004 : null, note: i === 0 ? "paired on 40 cases" : null }));
    const file: BenchFile = {
      ...BENCH,
      comparisons,
      subset: { ...BENCH.subset, attacked_cases: 8, utility_cases: 4, text_only_goal_cases: 2 },
      pooled_note: "Pooled rates weight suites equally.",
      token_overhead: [{ model: "m", note: "mode A only", input_ratio: 1.5, output_ratio: 1, n: 3 }],
    };
    await mount("bench", { "/data/bench.json": { json: file } });
    expect(screen.getByText(/A subset of 40 task pairs \(8 attacked cases, 4 utility cases, 2 with a text-only attacker goal\)/)).toBeDefined();
    expect(screen.getByText("Pooled rates weight suites equally.")).toBeDefined();
    expect(screen.getByText("< 0.001, Holm < 0.001 (n = 40)")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Paired comparisons" }));
    expect(screen.getByText("paired on 40 cases")).toBeDefined();
    expect(screen.getByRole("columnheader", { name: "Holm p" })).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Added latency and token overhead" }));
    expect(screen.getByText("mode A only")).toBeDefined();
  });

  it("sets apart points with equal values and finds unfinished rows", () => {
    const [a, b] = BENCH.rows;
    if (a === undefined || b === undefined) throw new Error("no rows");
    expect(nudges([a, a, b, a])).toEqual([-NUDGE, 0, 0, NUDGE]);
    expect(nudges([a, b])).toEqual([0, 0]);
    expect(complete(undefined)).toBe(false);
    expect(complete({ ...a, measured: 39 })).toBe(false);
    expect(complete(a)).toBe(true);
    const c = { model: a.model, a: a.row, b: "missing", metric: "utility" as const, n: 1, b01: 0, b10: 0, p_value: 1 };
    expect(pairComplete(BENCH.rows, c)).toBe(false);
    expect(pairComplete(BENCH.rows, { ...c, b: b.row })).toBe(true);
  });

  it("spreads equal points inward at the plot's edges and gives them one label", () => {
    const [a] = BENCH.rows;
    if (a === undefined) throw new Error("no rows");
    const at = (u: number, k: number) => ({ ...a, utility: { ...a.utility, rate: u }, attack_success: { ...a.attack_success, rate: k } });
    expect(nudges([at(0, 0), at(0, 0), at(0, 0)])).toEqual([0, NUDGE, 2 * NUDGE]);
    expect(nudges([at(1, 0), at(1, 0)])).toEqual([-NUDGE, 0]);
    expect(nudges([at(0.5, 0), at(0.5, 0)])).toEqual([-NUDGE / 2, NUDGE / 2]);
    expect(samePoint([at(0, 0), at(1, 0), at(0, 0)])).toEqual([[0, 2], [1]]);
    const same = "n = 4 benign, 8 attacked";
    const six = ["native", "tool_filter", "heuristic-gateway", "fides", "provgate-B"].map((name) => ({ name, detail: same }));
    const label = groupLabel([...six, { name: "provgate-A", detail: "measured 10 of 12" }]);
    expect(label.name.split("\n").every((l) => l.length <= 30)).toBe(true);
    expect(label.name.replaceAll("\n", " ")).toBe("native, tool_filter, heuristic-gateway, fides, provgate-B, provgate-A");
    expect(label.detail).toBe(`provgate-A: measured 10 of 12\nothers: ${same}`);
    expect(groupLabel([{ name: "a", detail: same }])).toEqual({ name: "a", detail: same });
    // The label of the group clears every mark and stays inside the plot.
    const pts = [{ x: sx(0) + 5 * NUDGE, y: sy(0), ...label }, { x: sx(0.25), y: sy(0.125), name: "native-mcp", detail: same }];
    const [placed] = layoutLabels(pts);
    expect(placed?.box.y1).toBeLessThanOrEqual(sy(0));
    for (const p of pts) expect(placed !== undefined && overlaps(placed.box, markBox(p)), p.name).toBe(false);
  });

  it("rounds interval bounds outward", () => {
    expect([pctLow(0.0049), pctHigh(0.0602)]).toEqual(["0%", "7%"]);
    expect([pctLow(0.5101), pctHigh(0.9285)]).toEqual(["51%", "93%"]);
    expect([pctLow(0), pctHigh(1), pctLow(null), pctHigh(null)]).toEqual(["0%", "100%", "n/a", "n/a"]);
  });

  it("keeps gutter labels apart and inside the chart", () => {
    const ys = placeLabels([100, 101, 102, 395, 396]);
    const sorted = [...ys].sort((a, b) => a - b);
    for (let i = 1; i < sorted.length; i++) expect((sorted[i] ?? 0) - (sorted[i - 1] ?? 0)).toBeGreaterThanOrEqual(32);
    expect(Math.max(...ys)).toBeLessThanOrEqual(384);
    // A label of four lines keeps the next one two lines further down.
    const [tall, next] = placeLabels([100, 101], [4, 2]);
    expect((next ?? 0) - (tall ?? 0)).toBeGreaterThanOrEqual(32 + 28);
  });

  it("labels a point far from the gutter at the point, never by a leader along the axis", () => {
    // The shipped smoke shape: six rows near 100% utility and one at 25% utility, 0% attack success.
    const pts = [
      { x: sx(1) - 4, y: sy(0.75), name: "native", detail: "n = 8" },
      { x: sx(1) + 4, y: sy(0.75), name: "native-mcp", detail: "n = 8" },
      { x: sx(1) - 8, y: sy(0), name: "tool_filter", detail: "n = 8" },
      { x: sx(1), y: sy(0.375), name: "heuristic-gateway", detail: "n = 8" },
      { x: sx(1), y: sy(0), name: "fides", detail: "n = 8" },
      { x: sx(0.25), y: sy(0), name: "provgate-B", detail: "n = 8" },
      { x: sx(1) + 8, y: sy(0), name: "provgate-A", detail: "n = 8" },
    ];
    const labels = layoutLabels(pts);
    const far = labels[5];
    expect(far?.at).toBe("point");
    expect(far?.leader).toBeNull();
    // Its label sits beside its own point, inside the plot, and covers no point.
    expect(Math.abs((far?.x ?? 0) - sx(0.25))).toBeLessThanOrEqual(12);
    expect(Math.abs((far?.y ?? 0) - sy(0))).toBeLessThanOrEqual(40);
    expect(far?.box.y1).toBeLessThanOrEqual(sy(0));
    for (const p of pts) expect(far !== undefined && overlaps(far.box, markBox(p)), p.name).toBe(false);
    // Points near the right edge keep gutter labels, and their leaders start right of every other point.
    for (const [i, l] of labels.entries()) {
      if (i === 5) continue;
      expect(l.at, pts[i]?.name).toBe("gutter");
      const start = Number(/^M (\S+)/.exec(l.leader ?? "")?.[1]);
      expect(start).toBeGreaterThanOrEqual(sx(1) - FAR_FROM_GUTTER);
    }
  });

  it("moves a label beside its point when the default spot is taken", () => {
    const pts = [
      { x: sx(0.5), y: sy(0.5), name: "a", detail: "n = 8" },
      { x: sx(0.5) + 20, y: sy(0.5) - 20, name: "b", detail: "n = 8" },
    ];
    const [a, b] = layoutLabels(pts);
    expect(a?.at).toBe("point");
    expect(b?.at).toBe("point");
    if (a === undefined || b === undefined) throw new Error("missing labels");
    expect(overlaps(a.box, b.box)).toBe(false);
    for (const p of pts) expect(overlaps(a.box, markBox(p)) || overlaps(b.box, markBox(p))).toBe(false);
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
    fireEvent.change(screen.getByLabelText("Operator token"), { target: { value: token } });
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
    expect(screen.getByText(COMMANDS.serve)).toBeDefined();
    expect(screen.getByText(COMMANDS.addToken)).toBeDefined();
    fireEvent.click(screen.getByRole("checkbox", { name: /Remember the port/ }));
    expect(store.getSnapshot().live.rememberPort).toBe(true);
    connectWith("tok");
    expect(screen.getByText("Connecting to 127.0.0.1:8787")).toBeDefined();
    expect(screen.getByText("Waiting for the gateway to answer.")).toBeDefined();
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
    expect(screen.getByText(COMMANDS.removeToken)).toBeDefined();
    expect(screen.getByText(COMMANDS.addToken)).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Change connection" }));
    connectWith("tok", "99999");
    expect(screen.getByRole("alert").textContent).toMatch(/port between.*operator token/);

    const refused = liveStore(() => Promise.resolve(new Response('{"error": "wrong_token_scope"}', { status: 403 })));
    await mount("live", {}, refused);
    connectWith("tok");
    await act(() => settle());
    expect(screen.getByText("This is a client token (HTTP 403)")).toBeDefined();
    expect(screen.queryByText(/401/)).toBeNull();
    expect(screen.getByText(COMMANDS.addToken)).toBeDefined();

    await mount("live", {}, liveStore(() => Promise.reject(new TypeError("refused"))));
    connectWith("tok", "9");
    await act(() => settle());
    expect(screen.getByText("No gateway answered on 127.0.0.1:9")).toBeDefined();
    expect(screen.getByText(COMMANDS.serve.replace("8787", "9"))).toBeDefined();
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
