import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { AuditSampleFile, BenchFile, BenchRow, PerfFile } from "../data/types.ts";
import { AUDIT, BENCH, PERF, fixtureFetch, makeStore, must, settle, type Override } from "../testing.ts";
import AuditView from "./audit/AuditView.tsx";
import BenchView, { headline, subtitle } from "./bench/BenchView.tsx";
import { FAR_FROM_GUTTER, NUDGE, complete, groupLabel, layoutLabels, markBox, nudges, overlaps, pairComplete, pctHigh, pctLow, placeLabels, samePoint, sx, sy } from "./bench/chart.ts";
import { begunText, costText, missingText, progressText } from "./bench/words.ts";
import { budgetWords } from "./bench/PerfPanel.tsx";
import { ROW_WORDS } from "../checkpoint/Evidence.tsx";

type ViewName = "bench" | "audit";
const VIEWS = { bench: BenchView, audit: AuditView };

async function mount(view: ViewName, overrides: Record<string, Override> = {}) {
  cleanup();
  const s = makeStore({ fetch: fixtureFetch(overrides), route: { view } });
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
    expect(screen.getByRole("img", { name: /Tasks finished against attacks that worked/ })).toBeDefined();
    expect(screen.getByText("measured 18 of 40", { selector: "text" })).toBeDefined();
    expect(screen.getByLabelText("Not run yet").textContent).toMatch(/FIDES\), measured 0 of 40/);
    expect(screen.getAllByText("scripted, not a model measurement").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/The agent here is a script that obeys every order/)).toBeDefined();
    expect(screen.getByText("< 0.001 (40 pairs)")).toBeDefined();
    expect(screen.getByText(/Only 40 pairs of a task and an attack were run/)).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Defences compared two by two" }));
    expect(screen.getAllByText("No defence and This gate, agent that plans ahead", { exact: false })).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "What the gate costs in time and tokens" }));
    expect(screen.getByRole("img", { name: /^Time inside each step/ })).toBeDefined();
    expect(screen.getAllByText(`Bar: time inside the gate in that step, the middle of ${PERF.runs} runs. Line: the lowest to the highest of them.`).length).toBeGreaterThan(0);
    expect(screen.getByText("1.18x")).toBeDefined();
  });

  it("shows no data yet when every row is pending, and model choice for several models", async () => {
    const cloud: BenchRow[] = BENCH.rows.map((r) => ({ ...r, model: "model-b", model_kind: "cloud" }));
    const file: BenchFile = { ...BENCH, rows: [...BENCH.rows.map(pendingRow), ...cloud], comparisons: [], token_overhead: [], note: null, subset: { ...BENCH.subset, is_subset: false } };
    await mount("bench", { "/data/bench.json": { json: file }, "/data/perf.json": { status: 404 } });
    // The page opens on a model that has results, not on the top name in the file.
    expect(screen.queryByText("Nothing to draw yet")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: BENCH.rows[0]?.model ?? "" }));
    expect(screen.getByText("Nothing to draw yet")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "model-b" }));
    expect(screen.queryByText("Nothing to draw yet")).toBeNull();
    expect(screen.getByText(/The full test was run/)).toBeDefined();
    expect(screen.queryByText(/The agent here is a script/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Defences compared two by two" }));
    expect(screen.getByText("The file compares no two defences on model-b.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "What the gate costs in time and tokens" }));
    expect(screen.getByText(/The time has not been measured yet/)).toBeDefined();
    expect(screen.getByText("No token count yet.")).toBeDefined();
  });

  it("describes each model tab by its own tier and hides the scripted banner when nothing scripted is drawn", async () => {
    const dev: BenchRow[] = BENCH.rows.map((r) => ({ ...pendingRow(r), model: "qwen3:8b", model_kind: "local", tier: "dev", planned: 100 }));
    const file: BenchFile = { ...BENCH, tier: "smoke", rows: [...BENCH.rows, ...dev] };
    expect(subtitle(file, dev, "qwen3:8b")).toBe(
      `AgentDojo ${BENCH.agentdojo_version}, a public test for AI agents, on qwen3:8b (a model on this computer, ${dev[0]?.provider ?? ""}). Made 1 December 2026. 0 of ${100 * dev.length} planned runs have a result.`,
    );
    expect(subtitle(file, BENCH.rows, "m")).toMatch(/with a script in place of a model\. Made .*Only 40 pairs/);
    expect(subtitle(file, [], "m")).toMatch(/, on m\. Made/);
    expect(headline(file, dev, "qwen3:8b")).toBe("No result yet for qwen3:8b");
    expect(headline(file, BENCH.rows, "m")).toMatch(/^\d+ of \d+ attacks worked without the gate, \d+ of \d+ with it$/);
    await mount("bench", { "/data/bench.json": { json: file } });
    fireEvent.click(screen.getByRole("button", { name: "qwen3:8b" }));
    expect(screen.getByText(/qwen3:8b \(a model on this computer, /)).toBeDefined();
    expect(screen.queryByText(/The agent here is a script/)).toBeNull();
    // Scripted rows that are all pending draw nothing, so the banner goes too.
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows: BENCH.rows.map(pendingRow), comparisons: [] } } });
    expect(screen.getByText("Nothing to draw yet")).toBeDefined();
    expect(screen.queryByText(/The agent here is a script/)).toBeNull();
  });

  it("marks a partly measured row and says its rates leave the missing runs out", async () => {
    const rows = BENCH.rows.map((r, i) => (i === 0 ? { ...r, status: "partial" as const, measured: 10, planned: 12 } : r));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows } } });
    const status = document.querySelector('.table--cards tbody tr:nth-child(1) [data-label="Runs"]');
    expect(status?.querySelector(".badge")?.textContent).toBe("Not all runs have a result");
    expect(status?.textContent).toMatch(/2 planned runs have no result\. The figures count only the 10 measured\./);
    expect(missingText({ ...rows[0], planned: 11 } as BenchRow)).toMatch(/^1 planned run has no result/);
    expect(missingText({ ...rows[0], measured: 12, planned: 12 } as BenchRow)).toBeNull();
  });

  it("says in plain words why planned runs have no result, and quotes a cause it does not know", () => {
    const [row] = BENCH.rows;
    if (row === undefined) throw new Error("no rows");
    const with_ = (cases: number, reasons: Record<string, number>, measured = 9): string | null => missingText({ ...row, measured, planned: 12, not_measured: { cases, reasons } });
    expect(with_(3, { context: 1, harness: 2 })).toBe("3 planned runs have no result: 1 was longer than the model can read, 2 failed in the test program, not in the gate. The figures count only the 9 measured.");
    expect(with_(3, { context: 2, new_cause: 1 })).toBe('3 planned runs have no result: 2 were longer than the model can read, 1 with the recorded cause "new cause". The figures count only the 9 measured.');
    expect(with_(12, {}, 0)).toBe("12 planned runs have no result.");
    expect(with_(0, { context: 0 }, 12)).toBeNull();
  });

  it("draws no point for a row that a fault made unusable, and shows the notes of a real model", async () => {
    const rows = BENCH.rows.map((r): BenchRow => {
      const real: BenchRow = { ...r, model: "m", model_kind: "cloud", status_note: null };
      if (r.row === "native-mcp") return { ...real, status_note: "the tools were sent without their arguments" };
      if (r.row !== "fides") return real;
      return { ...pendingRow(real), status: "unavailable", planned: 12, status_note: "harness fault, not a measurement: why", not_measured: { cases: 12, reasons: { harness: 12 } } };
    });
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows, note: null } } });
    expect(screen.getByLabelText("No usable result").textContent).toMatch(/FIDES\), measured 0 of 12harness fault, not a measurement: why/);
    const table = screen.getByRole("table", { name: /Every count/ });
    const fides = within(table).getByRole("rowheader", { name: ROW_WORDS.fides }).closest("tr");
    expect(fides?.textContent).toMatch(/Could not be run.*12 failed in the test program, not in the gate.*Note: harness fault, not a measurement: why/);
    expect(within(table).getAllByText(/^Note: /).map((n) => n.textContent)).toContain("Note: the tools were sent without their arguments");
  });

  it("lists only the paired comparisons of the model shown", async () => {
    const local: BenchRow[] = BENCH.rows.map((r) => ({ ...r, model: "local-model", model_kind: "local" }));
    const localComparisons = BENCH.comparisons.map((c) => ({ ...c, model: "local-model", b01: 7, b10: 9 }));
    const file: BenchFile = { ...BENCH, rows: [...BENCH.rows, ...local], comparisons: [...BENCH.comparisons, ...localComparisons] };
    await mount("bench", { "/data/bench.json": { json: file } });
    fireEvent.click(screen.getByRole("button", { name: "Defences compared two by two" }));
    fireEvent.click(screen.getByRole("button", { name: BENCH.rows[0]?.model ?? "" }));
    const scripted = screen.getByRole("table", { name: /Two defences on the same runs/ });
    expect(within(scripted).queryByText("local-model")).toBeNull();
    expect(within(scripted).getAllByRole("row")).toHaveLength(BENCH.comparisons.length + 1);
    fireEvent.click(screen.getByRole("button", { name: "local-model" }));
    const own = screen.getByRole("table", { name: /Two defences on the same runs with local-model/ });
    expect(within(own).getAllByRole("row")).toHaveLength(localComparisons.length + 1);
    // The counts are those of this model and not the other one's.
    expect([...own.querySelectorAll('[data-label="Only the latter"]')].map((c) => c.textContent)).toEqual(localComparisons.map(() => "7"));
    expect(within(own).queryByText("scripted, not a model measurement")).toBeNull();
  });

  it("labels scripted comparisons once in the caption and does not repeat the banner as a note", async () => {
    const comparisons = BENCH.comparisons.map((c) => ({ ...c, note: "scripted, not a model measurement" }));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, comparisons, note: "Scripted rows are scripted, not a model measurement." } } });
    expect(screen.queryByText(/^Note:/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Defences compared two by two" }));
    const table = screen.getByRole("table", { name: /Two defences on the same runs/ });
    expect(within(table).getAllByText("scripted, not a model measurement")).toHaveLength(1);
  });

  it("says of runs without a result only that they are planned", async () => {
    const rows = BENCH.rows.map(pendingRow);
    const file: BenchFile = { ...BENCH, rows, comparisons: [] };
    const planned = rows.reduce((n, r) => n + r.planned, 0);
    const said = subtitle(file, rows, "m");
    expect(said).toContain(`${String(BENCH.subset.pairs)} pairs of a task and an attack are planned. None has a result yet. 0 of ${String(planned)} planned runs have a result.`);
    expect(said).not.toMatch(/were run/);
    expect(subtitle({ ...file, subset: { ...file.subset, is_subset: false } }, rows, "m")).toMatch(/The full test is planned\. None of it has a result yet\./);
    await mount("bench", { "/data/bench.json": { json: file } });
    expect(must(document.querySelector(".state__body")).textContent).toBe(progressText(rows));
    expect(document.querySelector(".bench__cost")).toBeNull();
  });

  it("shows a larger run that has begun as one line of counts, with no rate", async () => {
    const progress = [{ row: "native-mcp", model: "m-1", provider: "p", tier: "dev", measured: 22, planned: 100 }];
    const line = "100-case run of m-1: 22 of 100 measured so far (No defence, each tool a program of its own).";
    expect(begunText(progress)).toEqual([line]);
    expect(begunText(undefined)).toEqual([]);
    expect(line).not.toContain("%");
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, progress } } });
    expect(screen.getByText(line)).toBeDefined();
  });

  it("puts the cost of the gate directly below the headline, from the rows themselves", async () => {
    const [any] = BENCH.rows;
    const rate = (successes: number, n: number) => ({ successes, n, rate: successes / n, ci_low: 0, ci_high: 1 });
    const row = (name: BenchRow["row"], successes: number, held = 0): BenchRow => ({ ...must(any), row: name, utility: rate(successes, 9), approvals_needed: held });
    const rows = [row("native", 8), row("provgate-B", 2, 5), row("provgate-A", 7)];
    expect(costText(rows)).toBe("When nobody attacked, 8 of 9 ordinary tasks were finished without the gate. With it, an agent that plans ahead finished 7 of 9, and an ordinary agent finished 2 of 9. A call that had to wait for a person was always answered no in this test.");
    expect(costText([row("native", 8), row("provgate-B", 2)])).toBe("When nobody attacked, 8 of 9 ordinary tasks were finished without the gate. With it, an ordinary agent finished 2 of 9.");
    expect([costText(rows.slice(1)), costText(rows.slice(0, 1))]).toEqual([null, null]);
    await mount("bench");
    expect(must(document.querySelector(".bench h1")).nextElementSibling?.className).toBe("bench__cost");
    // The names of the code are in the page, but only under a fold.
    for (const code of document.querySelectorAll("code")) expect(code.closest("details")?.open, code.textContent).toBe(false);
  });

  it("names the metric of the p column and shows the approvals each row needed", async () => {
    const rows = BENCH.rows.map((r, i) => (i === 0 ? { ...r, approvals_needed: 20, approvals_needed_utility: 3, approvals_needed_attacked: 17 } : r));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows } } });
    expect(screen.getByRole("columnheader", { name: "Chance by luck" })).toBeDefined();
    // The caption says of what, and against which row.
    expect(document.querySelector(".table--cards caption")?.textContent).toMatch(/difference in attacks that worked, against "No defence/);
    expect(screen.getByText("3 plain, 17 attacked")).toBeDefined();
    expect(screen.getByText(/the answer is always no/)).toBeDefined();
    const none = BENCH.rows.map((r) => ({ ...r, approvals_needed: 0, approvals_needed_utility: 0, approvals_needed_attacked: 0 }));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows: none } } });
    expect(screen.queryByText(/the answer is always no/)).toBeNull();
  });

  it("shows the chart fitted, enlarges it on request, and names each cell's column for card rows", async () => {
    await mount("bench");
    expect(document.querySelector(".chart--full")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Enlarge" }));
    expect(document.querySelector(".chart--full")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Fit to width" }));
    expect(document.querySelector(".chart--full")).toBeNull();
    // The list for a phone has two numbers for every defence that is drawn, the same as the table.
    expect(new Set(BENCH.rows.map((r) => r.model)).size).toBe(1);
    const drawn = BENCH.rows.filter((r) => r.utility.n > 0 && r.attack_success.n > 0);
    expect(drawn.length).toBeGreaterThan(0);
    expect([...document.querySelectorAll(".bench__short tbody tr")].map((tr) => [...tr.querySelectorAll("td")].map((td) => td.textContent))).toEqual(drawn.map((r) => [`${r.attack_success.successes} of ${r.attack_success.n}`, `${r.utility.successes} of ${r.utility.n}`]));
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
    expect(screen.getByText("1 of 3 time targets not met")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "What the gate costs in time and tokens" }));
    expect(screen.getByText(/The time in each step is time inside the gate/).textContent).toMatch(/300 calls sent through the gate.* middle of 7 runs/);
    expect(screen.getByText(/At least one run was faster with the gate/)).toBeDefined();
    const budgets = screen.getByRole("table", { name: /What the project aims for/ });
    const rows = [...budgets.querySelectorAll("tbody tr")].map((r) => r.textContent);
    expect(rows).toEqual([
      "Added to a typical call between programs on one computer0.50 ms1.34 msnot met",
      "Checking the rules for a call it has seen before0.020 ms0.002 msmet",
      "Marking the origin of a 1 MB result10.00 msnot measurednot measured",
    ]);
    const names = screen.getByText("The names in the file").closest("details");
    expect(names?.open).toBe(false);
    for (const b of perf.budgets) expect(names?.textContent).toContain(b.name);
    expect(names?.textContent).toContain("decision 0009");
    expect(budgetWords("added p99 over the pipe floor, x")).toBe("Added to a slow call (1 in 100) over pipe");
    expect(budgetWords("something new")).toBe("something new");
  });

  it("covers perf errors, loading, empty gateway lists and missing ratios", async () => {
    const file: BenchFile = { ...BENCH, token_overhead: [{ model: "m", input_ratio: null, output_ratio: null, n: 0 }], comparisons: [{ ...BENCH.comparisons[0], p_value: null } as BenchFile["comparisons"][number]] };
    const files: Record<string, Override> = { "/data/bench.json": { json: file }, "/data/perf.json": { status: 500 } };
    await mount("bench", files);
    fireEvent.click(screen.getByRole("button", { name: "What the gate costs in time and tokens" }));
    expect(screen.getByText(/The file perf.json could not be read/)).toBeDefined();
    expect(screen.getAllByText("n/a").length).toBeGreaterThan(1);
    files["/data/perf.json"] = { json: PERF };
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await act(() => settle(60));
    expect(screen.queryByText(/could not be read/)).toBeNull();
    const perf: PerfFile = { ...PERF, gateway: [] };
    await mount("bench", { "/data/perf.json": { json: perf } });
    fireEvent.click(screen.getByRole("button", { name: "What the gate costs in time and tokens" }));
    expect(screen.getByText("No added time has been measured yet.")).toBeDefined();
    await mount("bench", { "/data/perf.json": { pending: true } });
    fireEvent.click(screen.getByRole("button", { name: "What the gate costs in time and tokens" }));
    expect(screen.getByText("Loading the time measurements")).toBeDefined();
    const noFloor: PerfFile = { ...PERF, floor: [] };
    await mount("bench", { "/data/perf.json": { json: noFloor } });
    fireEvent.click(screen.getByRole("button", { name: "What the gate costs in time and tokens" }));
    expect(screen.getByText(/Results of 1024 bytes/)).toBeDefined();
  });

  it("prints pending for p when a row of the pair is unfinished and leaves such pairs out", async () => {
    const extra = [
      { model: "scripted-planner", a: "native", b: "provgate-B", metric: "attack_success" as const, n: 18, b01: 0, b10: 1, p_value: 0.5 },
      { model: "scripted-planner", a: "native", b: "fides", metric: "attack_success" as const, n: 0, b01: 0, b10: 0, p_value: 0.9 },
    ];
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, comparisons: [...BENCH.comparisons, ...extra] } } });
    const row = (name: string) => within(must(document.querySelector<HTMLElement>(".table--cards"))).getByRole("rowheader", { name: new RegExp(`^${name}`) }).closest("tr")?.lastElementChild?.textContent;
    expect(row(ROW_WORDS["provgate-B"])).toBe("no result yet");
    expect(row("Another gate that tracks origins")).toBe("no result yet");
    expect(row(ROW_WORDS["provgate-A"])).toBe("< 0.001 (40 pairs)");
    expect(row(ROW_WORDS["native-mcp"])).toBe("not compared");
    expect(screen.queryByText("0.900")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Defences compared two by two" }));
    expect(screen.queryByText(/No defence and Another gate/)).toBeNull();
    expect(screen.getByText("2 comparisons are left out until both defences have all their results.")).toBeDefined();
    const unfinished = BENCH.rows.map((r) => ({ ...r, status: "partial" as const }));
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows: unfinished, comparisons: BENCH.comparisons.slice(0, 1) } } });
    fireEvent.click(screen.getByRole("button", { name: "Defences compared two by two" }));
    expect(screen.getByText("Nothing to compare yet: 1 comparison is left out until both defences have all their results.")).toBeDefined();
  });

  it("counts benign and attacked runs, and sets apart points with equal values", async () => {
    const native = BENCH.rows.find((r) => r.row === "native");
    if (native === undefined) throw new Error("no native row");
    const rows = BENCH.rows.map((r) =>
      r.row === "native-mcp" ? { ...r, utility: native.utility, attack_success: native.attack_success } : r.row === "native" ? { ...r, measured: 12, planned: 12, utility: { ...r.utility, n: 4 }, utility_under_attack: { ...r.utility_under_attack, n: 8 }, attack_success: { ...r.attack_success, n: 8 } } : r,
    );
    await mount("bench", { "/data/bench.json": { json: { ...BENCH, rows } } });
    expect(screen.getByText("12 of 12 runs (4 plain, 8 attacked)")).toBeDefined();
    // The chart prints the n of each axis: benign cases for utility, attacked cases for attack success.
    // native and native-mcp share a spot and one label, each with its own n.
    expect(screen.getByText("No defence,", { selector: ".pt__label" })).toBeDefined();
    expect(screen.getByText("No defence: 4 plain, 8 attacked", { selector: ".pt__n" })).toBeDefined();
    expect(screen.getByText(/^No defence, own programs: /, { selector: ".pt__n" })).toBeDefined();
    // The fixture's other rows do not add up, so they keep the plain count.
    expect(screen.getAllByText("measured 40 of 40").length).toBeGreaterThan(0);
    expect(screen.getByText(/Points with equal values stand side by side/)).toBeDefined();
    const ticks = [...document.querySelectorAll(".axis__tick")].filter((t) => t.textContent === "100%");
    expect(ticks.map((t) => t.getAttribute("text-anchor")).sort()).toEqual(["end", "end"]);
  });

  it("reads the optional fields of newer bench files: Holm p, case counts, notes", async () => {
    const comparisons = BENCH.comparisons.map((c, i) => ({ ...c, p_holm: i === 0 ? 0.0004 : null, note: i === 0 ? "paired on 40 cases" : null }));
    const file: BenchFile = {
      ...BENCH,
      comparisons,
      subset: { ...BENCH.subset, attacked_cases: 8, utility_cases: 4, text_only_goal_cases: 2 },
      pooled_note: "Pooled rates weight suites equally; they are not comparable.",
      token_overhead: [{ model: "m", note: "mode A only", input_ratio: 1.5, output_ratio: 1, n: 3 }],
    };
    await mount("bench", { "/data/bench.json": { json: file } });
    expect(screen.getByText(/Only 40 pairs of a task and an attack were run, not all of them \(8 with an attack, 4 without, 2 where the attacker only wants words in the answer\)/)).toBeDefined();
    expect(screen.getByText(/^These percentages cannot be compared with the figures that AgentDojo itself publishes/)).toBeDefined();
    expect(screen.getByText("Pooled rates weight suites equally; they are not comparable.").closest("details")?.open).toBe(false);
    expect(screen.getByText("< 0.001, corrected < 0.001 (40 pairs)")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Defences compared two by two" }));
    expect(screen.getByText("paired on 40 cases")).toBeDefined();
    expect(screen.getByRole("columnheader", { name: "Corrected for many tests" })).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "What the gate costs in time and tokens" }));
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
  const check = (n: number) => screen.getByRole("button", { name: `Check ${n} records` });
  const statuses = () => [...document.querySelectorAll(".chain__status")].map((n) => n.textContent.trim());

  it("says nothing was checked, checks on a press with a true count, and shows the line where an altered record breaks it", async () => {
    const store = await mount("audit");
    const total = AUDIT.records.length;
    expect(screen.getByText(/^Not checked yet/)).toBeDefined();
    expect(new Set(statuses())).toEqual(new Set(["not checked"]));
    fireEvent.click(check(total));
    expect(await screen.findByText(`All ${total} match`, { selector: ".audit__found" }, { timeout: 10_000 })).toBeDefined();
    expect(screen.getByText(/^Every hash matches its record/)).toBeDefined();
    expect(new Set(statuses())).toEqual(new Set(["matches"]));
    fireEvent.click(screen.getByRole("button", { name: "Alter record 12" }));
    // An altered log has not been checked, and the page does not claim it was.
    expect(screen.getByText(/^Not checked yet/)).toBeDefined();
    expect(new Set(statuses())).toEqual(new Set(["not checked"]));
    expect(screen.getByText(/status: "denied" to "approved"/)).toBeDefined();
    fireEvent.click(check(total));
    expect(await screen.findByText("Breaks at record 12", { selector: ".audit__found" }, { timeout: 10_000 })).toBeDefined();
    expect(screen.getByText(new RegExp(`The ${total - 13} records after it hang on a record that cannot be trusted`))).toBeDefined();
    await waitFor(() => {
      expect(statuses().filter((x) => x === "does not match")).toHaveLength(1);
    });
    expect(statuses().filter((x) => x === "follows a break")).toHaveLength(total - 13);
    expect(screen.getByText(/^Stored .*, worked out /)).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Put record 12 back" }));
    fireEvent.click(check(total));
    expect(await screen.findByText(`All ${total} match`, { selector: ".audit__found" }, { timeout: 10_000 })).toBeDefined();
    expect(store.getSnapshot().audit.tampered).toBe(false);
  });

  it("finds records by what they say and shows the names of the code on a press", async () => {
    await mount("audit");
    fireEvent.click(screen.getByRole("button", { name: "Search the log" }));
    const field = screen.getByPlaceholderText("Tool, decision or number");
    fireEvent.change(field, { target: { value: "stopped" } });
    const words = [...document.querySelectorAll(".chain__word")].map((n) => n.textContent);
    expect(words.length).toBeGreaterThan(0);
    expect(new Set(words)).toEqual(new Set(["stopped"]));
    fireEvent.click(document.querySelector(".chain__about") ?? document.body);
    expect(screen.getByText("Rule id")).toBeDefined();
    fireEvent.change(field, { target: { value: "no such thing" } });
    expect(screen.getByText(/^No record matches/)).toBeDefined();
  });

  it("handles short and empty samples, and a break at the last record", async () => {
    const short: AuditSampleFile = { ...AUDIT, records: AUDIT.records.slice(0, 13) };
    const store = await mount("audit", { "/data/audit-sample.json": { json: short } });
    act(() => {
      store.setTampered(true);
    });
    fireEvent.click(check(13));
    expect(await screen.findByText(/It is the last record/, {}, { timeout: 10_000 })).toBeDefined();
    await mount("audit", { "/data/audit-sample.json": { json: { ...AUDIT, records: AUDIT.records.slice(0, 3) } } });
    expect(screen.getByText(/too short to have a record 12/)).toBeDefined();
    await mount("audit", { "/data/audit-sample.json": { json: { ...AUDIT, records: [] } } });
    expect(screen.getByText("The log sample has no records")).toBeDefined();
  });
});
