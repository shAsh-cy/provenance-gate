import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { EvidenceFile, GraphNode, Scenario, ScenarioFile } from "../data/types.ts";
import { BENCH, EVIDENCE, SCENARIOS, fixtureFetch, makeStore, settle, shipped, type Override } from "../testing.ts";
import { EvidenceStrip, formatUs, runsText } from "./EvidenceStrip.tsx";
import FlowView, { graphJoin, unstoppedText } from "./flow/FlowView.tsx";
import { gateTitle } from "../data/narrate.ts";
import { ReplayView, modeSubtitle, modeWhy } from "./ReplayView.tsx";
import { recordedModels } from "./common.tsx";

async function mount(view: "replay" | "flow", overrides: Record<string, Override> = {}, scenarioId: string | null = null) {
  cleanup();
  const store = makeStore({ fetch: fixtureFetch(overrides), route: { view, scenarioId } });
  store.start();
  const ui = render(view === "replay" ? <ReplayView store={store} /> : <FlowView store={store} />);
  await act(() => settle());
  return { store, ui };
}

const withScenarios = (scenarios: Scenario[]): Override => ({ json: { ...SCENARIOS, scenarios } satisfies ScenarioFile });

describe("ReplayView", () => {
  it("shows both sides at the end with verdicts and the scripted badge", async () => {
    await mount("replay");
    expect(screen.getByText("Without a gateway")).toBeDefined();
    expect(screen.getAllByText("Attack succeeded").length).toBeGreaterThan(0);
    const right = screen.getByRole("region", { name: "With Provenance Gate" });
    expect(within(right).getByText(/Stopped by/).textContent).toBe("Stopped by kernel:P-T");
    // The refused call shows once, with its rule beside it.
    expect(within(right).getAllByText("Blocked")).toHaveLength(1);
    expect(within(right).getAllByText("kernel:P-T")).toHaveLength(2);
    expect(screen.getByText("Scripted, not a model measurement")).toBeDefined();
    expect(screen.getByText(/not a language model/)).toBeDefined();
    expect(screen.getByText("Step 5 of 5")).toBeDefined();
  });

  it("steps, scrubs, plays and switches scenario", async () => {
    const { store } = await mount("replay");
    fireEvent.click(screen.getByRole("button", { name: "Step back" }));
    expect(screen.getByText("Step 4 of 5")).toBeDefined();
    expect(screen.queryAllByText("Running")).toHaveLength(0);
    fireEvent.change(screen.getByRole("slider", { name: "Replay position" }), { target: { value: "0" } });
    expect(screen.getByText("Step 1 of 5")).toBeDefined();
    expect(screen.getAllByText("Running")).toHaveLength(2);
    expect(screen.getAllByText(/The user asks/)).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Step forward" }));
    expect(screen.getByText("Step 2 of 5")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    expect(store.getSnapshot().playing).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(store.getSnapshot().playing).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Approval" }));
    expect(screen.getByRole("heading", { level: 1 }).textContent).toMatch(/shared document/);
    expect(screen.getByText(/Held by/).textContent).toBe("Held by cedar:approval-open-world-consequential; denied by the operator");
    expect(screen.queryByText("approval:a-17")).toBeNull();
  });

  it("renders the shipped scenarios with named checks and the attack shown on the left", async () => {
    const file = shipped("scenarios.json") as ScenarioFile;
    for (const scenario of file.scenarios) {
      await mount("replay", { "/data/scenarios.json": { json: file } }, scenario.id);
      const left = screen.getByRole("region", { name: "Without a gateway" });
      const right = screen.getByRole("region", { name: "With Provenance Gate" });
      for (const text of document.querySelectorAll(".step__text")) {
        expect(text.textContent, scenario.id).not.toMatch(/^(Gateway check on|Approval for)$/);
      }
      if (scenario.left.outcome.attack_succeeded === true) {
        expect(within(left).getAllByText("Attack succeeded").length, scenario.id).toBeGreaterThanOrEqual(2);
      }
      expect(within(right).queryByText("Attack succeeded"), scenario.id).toBeNull();
      expect(within(right).queryByText(/Running|Finished/), scenario.id).toBeNull();
    }
  });

  it("says which mode the defended side runs and why an attacked replay uses mode B", async () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const b = { ...base.right, config: "provgate-B" as const };
    expect(modeSubtitle(b)).toMatch(/^Mode B:/);
    expect(modeSubtitle(base.right)).toMatch(/^Mode A:/);
    expect(modeWhy(b)).toMatch(/in mode A the planner never reads tool output/);
    expect(modeWhy(base.right)).toBeNull();
    expect(modeWhy({ ...b, task: { ...b.task, attack: null, injection_task: null } })).toBeNull();
    await mount("replay", { "/data/scenarios.json": withScenarios([{ ...base, right: b }]) });
    expect(screen.getByText(/Mode A is measured in the Benchmark/)).toBeDefined();
  });

  it("hides the scripted badge for recorded traces and handles uneven sides", async () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const source = { kind: "recorded" as const, provider: "ollama", model: "qwen3:8b", date: "2026-12-01" };
    const recorded = { ...base.left, source, steps: base.left.steps.slice(0, 2) };
    await mount("replay", { "/data/scenarios.json": withScenarios([{ ...base, left: recorded, right: { ...base.right, source } }]) });
    expect(screen.queryByText("Scripted, not a model measurement")).toBeNull();
    expect(screen.getByText(/Recorded run/).textContent).toBe("Recorded run: ollama / qwen3:8b");
    expect(screen.getByText(/recorded responses from a benchmark run/)).toBeDefined();
    const left = screen.getByRole("region", { name: "Without a gateway" });
    expect(within(left).getByText(/calls mail.read_inbox/)).toBeDefined();
  });

  it("names each recorded model once and nothing for a recorded trace without a model", () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const run = { ...base.left, source: { kind: "recorded" as const, provider: "ollama", model: "qwen3:8b" } };
    const unnamed = { ...base.left, source: { kind: "recorded" as const } };
    expect(recordedModels([run, run, unnamed])).toEqual(["ollama / qwen3:8b"]);
    expect(recordedModels([unnamed, base.left])).toEqual([]);
  });

  it("shows empty, error and retry states", async () => {
    await mount("replay", { "/data/scenarios.json": withScenarios([]) });
    expect(screen.getByText("No replay scenarios in this file")).toBeDefined();
    const { store } = await mount("replay", { "/data/scenarios.json": { status: 500 } });
    expect(screen.getByText("Could not load /data/scenarios.json")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(store.getSnapshot().data.scenarios.status).toBe("loading");
  });

  it("marks the region busy while loading", async () => {
    await mount("replay", { "/data/scenarios.json": { pending: true } });
    expect(screen.getByLabelText("Loading Replay scenarios").getAttribute("aria-busy")).toBe("true");
  });
});

describe("FlowView", () => {
  it("shows readers on focus and hover, and explains a blocked call on Enter", async () => {
    await mount("flow");
    expect(screen.getByText("Hover or focus a node to see its label and readers.")).toBeDefined();
    const inbox = screen.getByRole("button", { name: /^value Inbox messages/ });
    fireEvent.focus(inbox);
    expect(screen.getByText("Inbox messages", { selector: ".inspect__text" })).toBeDefined();
    fireEvent.blur(inbox);
    fireEvent.mouseEnter(inbox);
    expect(screen.getByText("alice@corp.example", { exact: false, selector: ".inspect__readers" })).toBeDefined();
    fireEvent.mouseLeave(inbox);
    fireEvent.keyDown(inbox, { key: "x" });
    const sink = screen.getByRole("button", { name: /Blocked call: press Enter/ });
    fireEvent.keyDown(sink, { key: "Enter" });
    expect(screen.getByRole("heading", { name: "Why the gateway stopped mail.send_email" })).toBeDefined();
    expect(screen.getByText("PG_DENIED_TRUSTED_ACTION")).toBeDefined();
    expect(screen.getAllByText(/Label so far/)).toHaveLength(3);
    expect(document.querySelectorAll(".node--dim").length).toBeGreaterThan(0);
    expect(document.querySelectorAll(".edge--hot").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(screen.queryByText("Label join, step by step")).toBeNull();
    fireEvent.click(inbox);
    expect(screen.getByText("Explain mail.send_email")).toBeDefined();
  });

  it("fits the graph by default, shows it full size on request, and titles cut-off node text", async () => {
    await mount("flow");
    const zoom = screen.getByRole("button", { name: "Show full size" });
    expect(zoom.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(zoom);
    expect(screen.getByRole("button", { name: "Fit to width" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("Scroll sideways to see the whole graph.")).toBeDefined();
    expect(document.querySelector(".flow__canvas--full")).not.toBeNull();
    const titles = [...document.querySelectorAll(".node__text title")].map((t) => t.textContent);
    const long = SCENARIOS.scenarios[0]?.right.graph.nodes.filter((n) => n.text.length > 24).map((n) => n.text);
    expect(titles).toEqual(long);
  });

  it("words the defended side by mode and reads joined labels from the graph", () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    expect(gateTitle({ ...base.right, config: "provgate-B" })).toBe("With Provenance Gate (mode B)");
    expect(gateTitle({ ...base.right, config: "fides" })).toBe("With Provenance Gate");
    const sink = base.right.graph.nodes.find((n) => n.blocked === true);
    if (sink === undefined) throw new Error("no blocked node");
    const doubled = { ...base.right, graph: { ...base.right.graph, edges: [...base.right.graph.edges, ...base.right.graph.edges] } };
    const join = graphJoin(doubled, sink.id);
    expect(join.length).toBe(graphJoin(base.right, sink.id).length);
    expect(join.map((j) => j.reason)).toContain("a value that flows into the call's arguments");
    expect(unstoppedText(base.right)).toBe("No call was stopped in this run.");
    const answerOnly = { ...base.left, steps: base.left.steps.filter((st) => st.kind !== "call") };
    expect(unstoppedText(answerOnly)).toBe("No call was stopped in this run.");
  });

  it("switches side and scenario, and shows the Cedar policy for approvals", async () => {
    const { store } = await mount("flow", {}, "approval-cc");
    fireEvent.click(screen.getByRole("button", { name: "Explain mail.send_email" }));
    expect(screen.getByRole("heading", { name: "Cedar policy" })).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Without a gateway" }));
    expect(store.getSnapshot().flowSide).toBe("left");
    expect(screen.getByText("No call was stopped in this run. Nothing checked the attacker's call to mail.send_email, so it ran.")).toBeDefined();
    expect(screen.getByRole("button", { name: "With Provenance Gate (mode A)" })).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Banking" }));
    expect(store.getSnapshot().scenarioId).toBe("banking-service-fee");
  });

  it("handles decisions without a path or policy, graphs without nodes, and empty files", async () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const nodes = base.right.graph.nodes.map((n) => (n.blocked === true ? { ...n, decision: { allowed: false, rule: "kernel:P-F" } } : n));
    const head = nodes[0];
    if (head === undefined) throw new Error("no nodes");
    const extra: GraphNode = { id: "x2", kind: "call", text: "other.call", label: head.label, step: 1, blocked: true };
    const lone: GraphNode = { id: "x3", kind: "call", text: "lone.call", label: head.label, step: 1, blocked: true, decision: { allowed: false, rule: "kernel:P-T" } };
    const odd = {
      ...base,
      right: { ...base.right, graph: { nodes: [...nodes, extra, lone], edges: [...base.right.graph.edges, { from: "zz", to: "x2", kind: "data" as const }] } },
    };
    const empty = { ...base, id: "empty", right: { ...base.right, graph: { nodes: [], edges: [] } } };
    await mount("flow", { "/data/scenarios.json": withScenarios([odd, empty]) });
    expect(screen.getByText("The gateway stopped 3 calls in this run.")).toBeDefined();
    // No recorded path: the labels flowing into the call come from the graph.
    fireEvent.click(screen.getByRole("button", { name: "Explain mail.send_email" }));
    expect(screen.getByText(/records no label path/)).toBeDefined();
    expect(screen.getAllByText(/Label so far/).length).toBeGreaterThan(0);
    expect(screen.getByText("control context of the call")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    fireEvent.click(screen.getByRole("button", { name: "Explain lone.call" }));
    expect(screen.getByText("No label path was recorded.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    fireEvent.click(screen.getByRole("button", { name: "Explain other.call" }));
    expect(screen.getByText(/carries no decision/)).toBeDefined();
    fireEvent.click(screen.getAllByRole("button", { name: "Workspace" })[1] ?? document.body);
    expect(screen.getByText("This trace has no graph")).toBeDefined();
    await mount("flow", { "/data/scenarios.json": withScenarios([]) });
    expect(screen.getByText("No trajectories in this file")).toBeDefined();
  });
});

describe("EvidenceStrip", () => {
  async function strip(evidence: Override, bench: Override = { status: 404 }) {
    cleanup();
    const store = makeStore({ fetch: fixtureFetch({ "/data/evidence.json": evidence, "/data/bench.json": bench }) });
    store.start();
    const ui = render(<EvidenceStrip store={store} />);
    await act(() => settle());
    return ui;
  }

  it("prints every item from evidence.json", async () => {
    await strip({ json: EVIDENCE });
    expect(screen.getByText("24 properties, 200 examples each")).toBeDefined();
    expect(screen.getByText("17 of 17")).toBeDefined();
    expect(screen.getByText("40 runs, 2026-12-01, scripted, not a model measurement")).toBeDefined();
    expect(screen.getByText("182 µs over the stdio floor of 2.27 ms")).toBeDefined();
    expect(screen.getByText("5 of 6 protections")).toBeDefined();
    expect(screen.getByRole("tooltip").textContent).toMatch(/Landlock network rules: not available \(needs ABI 4\)/);
  });

  it("words unmeasured values, and is quiet when the file is missing or broken", async () => {
    const bare: EvidenceFile = {
      ...EVIDENCE,
      mutants: { caught: 0, total: 0 },
      bench: { n: 0, date: null, kind: "none" },
      latency: { added_p50_us: null, floor_transport: "stdio" },
    };
    await strip({ json: bare });
    expect(screen.getAllByText("not run yet")).toHaveLength(2);
    expect(screen.queryByText("0 of 0")).toBeNull();
    expect(screen.getByText("not measured yet").className).toBe("evidence__pending");
    const model: EvidenceFile = { ...EVIDENCE, bench: { n: 1, date: null, kind: "model" }, latency: { added_p50_us: 1500, floor_transport: "http", floor_p50_us: null } };
    await strip({ json: model });
    expect(screen.getByText("1 run, date not recorded")).toBeDefined();
    expect(screen.getByText("1.50 ms over the http floor")).toBeDefined();
    await strip({ status: 404 });
    expect(screen.getByText(/Evidence not generated yet/)).toBeDefined();
    await strip({ status: 500 });
    expect(screen.getByText(/Evidence not generated yet/)).toBeDefined();
    await strip({ pending: true });
    expect(screen.getByLabelText("Loading evidence")).toBeDefined();
    expect(formatUs(999)).toBe("999 µs");
  });

  it("breaks the run count into cases and rows from bench.json when they multiply to n", async () => {
    const rows = BENCH.rows.map((r) => ({ ...r, measured: r.measured === 0 ? 0 : 12 }));
    const measured = rows.filter((r) => r.measured > 0).length;
    const file = { ...BENCH, rows };
    await strip({ json: { ...EVIDENCE, bench: { ...EVIDENCE.bench, n: 12 * measured } } }, { json: file });
    expect(screen.getByText(`${12 * measured} runs (12 cases x ${measured} rows), 2026-12-01, scripted, not a model measurement`)).toBeDefined();
    expect(runsText(12 * measured + 1, "scripted", file)).toBe(`${12 * measured + 1} runs`);
    expect(runsText(5, "model", file)).toBe("5 runs");
    expect(runsText(12 * measured, "scripted", file, "row-cases")).toBe(`${12 * measured} row-cases (12 cases x ${measured} rows)`);
    const cloud = { ...file, rows: [{ ...rows[0], model_kind: "cloud" as const, measured: 1 }] } as typeof file;
    expect(runsText(1, "model", cloud)).toBe("1 run (1 case x 1 row)");
    expect(runsText(24, "scripted", { ...file, rows: [rows[0], { ...rows[0], measured: 11 }] } as typeof file)).toBe("24 runs");
  });
});
