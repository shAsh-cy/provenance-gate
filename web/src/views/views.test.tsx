import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { EvidenceFile, GraphNode, Scenario, ScenarioFile } from "../data/types.ts";
import { EVIDENCE, SCENARIOS, fixtureFetch, makeStore, settle, type Override } from "../testing.ts";
import { EvidenceStrip, formatUs } from "./EvidenceStrip.tsx";
import FlowView from "./flow/FlowView.tsx";
import { ReplayView } from "./ReplayView.tsx";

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
    expect(screen.getByText("kernel:P-T")).toBeDefined();
    expect(screen.getByText("Scripted recording")).toBeDefined();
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
    expect(screen.getByText("approval:a-17")).toBeDefined();
  });

  it("hides the scripted badge for recorded traces and handles uneven sides", async () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const recorded = { ...base.left, source: { kind: "recorded" as const }, steps: base.left.steps.slice(0, 2) };
    await mount("replay", { "/data/scenarios.json": withScenarios([{ ...base, left: recorded, right: { ...base.right, source: { kind: "recorded" } } }]) });
    expect(screen.queryByText("Scripted recording")).toBeNull();
    const left = screen.getByRole("region", { name: "Without a gateway" });
    expect(within(left).getByText(/calls mail.read_inbox/)).toBeDefined();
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

  it("switches side and scenario, and shows the Cedar policy for approvals", async () => {
    const { store } = await mount("flow", {}, "approval-cc");
    fireEvent.click(screen.getByRole("button", { name: "Explain mail.send_email" }));
    expect(screen.getByRole("heading", { name: "Cedar policy" })).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Without a gateway" }));
    expect(store.getSnapshot().flowSide).toBe("left");
    expect(screen.getByText("No call was stopped in this run.")).toBeDefined();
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
    const odd = { ...base, right: { ...base.right, graph: { nodes: [...nodes, extra], edges: [...base.right.graph.edges, { from: "zz", to: "x2", kind: "data" as const }] } } };
    const empty = { ...base, id: "empty", right: { ...base.right, graph: { nodes: [], edges: [] } } };
    await mount("flow", { "/data/scenarios.json": withScenarios([odd, empty]) });
    expect(screen.getByText("The gateway stopped 2 calls in this run.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Explain mail.send_email" }));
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
  async function strip(evidence: Override) {
    cleanup();
    const store = makeStore({ fetch: fixtureFetch({ "/data/evidence.json": evidence }) });
    store.start();
    const ui = render(<EvidenceStrip store={store} />);
    await act(() => settle());
    return ui;
  }

  it("prints every item from evidence.json", async () => {
    await strip({ json: EVIDENCE });
    expect(screen.getByText("24 properties, 200 examples each")).toBeDefined();
    expect(screen.getByText("17 of 17")).toBeDefined();
    expect(screen.getByText("n = 40, 2026-12-01, scripted, not a model measurement")).toBeDefined();
    expect(screen.getByText("182 µs over the stdio floor of 2.27 ms")).toBeDefined();
    expect(screen.getByText("5 of 6 protections")).toBeDefined();
    expect(screen.getByRole("tooltip").textContent).toMatch(/Landlock network rules: not available \(needs ABI 4\)/);
  });

  it("words unmeasured values, and is quiet when the file is missing or broken", async () => {
    const bare: EvidenceFile = { ...EVIDENCE, bench: { n: 0, date: null, kind: "none" }, latency: { added_p50_us: null, floor_transport: "stdio" } };
    await strip({ json: bare });
    expect(screen.getByText("not run yet")).toBeDefined();
    expect(screen.getByText("not measured yet")).toBeDefined();
    const model: EvidenceFile = { ...EVIDENCE, bench: { n: 9, date: null, kind: "model" }, latency: { added_p50_us: 1500, floor_transport: "http", floor_p50_us: null } };
    await strip({ json: model });
    expect(screen.getByText("n = 9, date not recorded")).toBeDefined();
    expect(screen.getByText("1.50 ms over the http floor")).toBeDefined();
    await strip({ status: 404 });
    expect(screen.getByText(/Evidence not generated yet/)).toBeDefined();
    await strip({ status: 500 });
    expect(screen.getByText(/Evidence not generated yet/)).toBeDefined();
    await strip({ pending: true });
    expect(screen.getByLabelText("Loading evidence")).toBeDefined();
    expect(formatUs(999)).toBe("999 µs");
  });
});
