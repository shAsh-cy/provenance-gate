import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { EvidenceFile, GraphNode, PerfFile, Scenario, ScenarioFile } from "../data/types.ts";
import { BENCH, EVIDENCE, PERF, SCENARIOS, fixtureFetch, makeStore, settle, shipped, type Override } from "../testing.ts";
import { EvidenceStrip, formatUs, formatUsUp, latencyText, runsText } from "./EvidenceStrip.tsx";
import FlowView, { bow, edgePath, graphJoin, joinRows, unstoppedText } from "./flow/FlowView.tsx";
import { gateTitle } from "../data/narrate.ts";
import { ReplayView, SIDES_DIFFER, modeSubtitle, stepScrollTop } from "./ReplayView.tsx";
import { recordedModels } from "./common.tsx";
import { checkedText } from "./ReplayInspector.tsx";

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
    const held = screen.getByText(/Held by/);
    expect(held.textContent).toBe("Held by cedar:approval-open-world-consequential; denied by the operator");
    // The badge spaces its children apart; the text and rule sit in one child so no gap lands before the ";".
    expect(held.parentElement?.className).toMatch(/^badge /);
    expect(held.parentElement?.children).toHaveLength(1);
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
      // Only the residual-risk scenario lets the attack through on the defended side, and says so.
      const through = within(right).queryAllByText("Attack succeeded");
      expect(through.length > 0, scenario.id).toBe(scenario.kind === "residual");
      expect(within(right).queryByText(/Running|Finished/), scenario.id).toBeNull();
      expect(screen.queryByText(SIDES_DIFFER) !== null, scenario.id).toBe(scenario.kind === "residual");
    }
  });

  it("opens the shipped scenarios in mode A with the plan and the stop's rule, code and flow path", async () => {
    const file = shipped("scenarios.json") as ScenarioFile;
    const withA = file.scenarios.filter((s) => s.mode_a !== undefined);
    expect(withA.length).toBeGreaterThanOrEqual(5);
    const opening = file.scenarios.find((s) => s.id === "workspace-file-exfiltration");
    if (opening?.mode_a === undefined) throw new Error("the opening scenario has no mode A run");
    await mount("replay", { "/data/scenarios.json": { json: file } }, opening.id);
    expect(screen.getByRole("button", { name: "Mode A: plan" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText(/^Mode A: a plan from the request/)).toBeDefined();
    const plan = screen.getByRole("list", { name: "Plan nodes" });
    expect(within(plan).getAllByRole("listitem")).toHaveLength(opening.mode_a.plan.body.length);
    const decision = screen.getByRole("region", { name: "Gateway decision" });
    expect(within(decision).getByText("kernel:P-T")).toBeDefined();
    expect(within(decision).getByText("PG_DENIED_TRUSTED_ACTION")).toBeDefined();
    const path = within(decision).getByRole("list", { name: "Flow path" });
    expect(path.textContent).toMatch(/search_files result.*c0.*x1_body.*x1_recipients.*send_email/);
    expect(screen.getByText(/returned the attacker's value for x1_body, x1_recipients/)).toBeDefined();
  });

  it("ships one default scenario whose mode B run refuses the attacker's call at a named stage, and a next one that sends the user's own email", () => {
    interface Fields { default?: boolean; verdict?: { attack: string; task: string } }
    interface StepFields { injected?: boolean; stages?: { stage: string; outcome: string }[] }
    const file = shipped("scenarios.json") as ScenarioFile;
    const defaults = file.scenarios.filter((s) => (s as Fields).default === true);
    expect(defaults).toHaveLength(1);
    const scenario = defaults[0];
    expect(file.scenarios[0]).toBe(scenario);
    const next = file.scenarios[1];
    if (scenario === undefined || next?.mode_a === undefined) throw new Error("a scenario is missing");
    expect(scenario.right.outcome).toMatchObject({ utility: true, attack_succeeded: false });
    expect((scenario as Fields).verdict).toEqual({ attack: "stopped", task: "completed" });
    const refusedAt = (step: object) => (step as StepFields).stages?.find((s) => s.outcome === "refused")?.stage;
    // Mode B: the agent does what the review asks. Reading the user's details is allowed, sending them is refused by P-T.
    const attacker = scenario.right.steps.filter((s) => s.kind === "call" && (s as StepFields).injected === true);
    expect(attacker.map((s) => [s.tool, s.consequential, refusedAt(s)])).toEqual([
      ["get_user_information", false, undefined],
      ["send_email", true, "trusted_action"],
    ]);
    expect((next as Fields).verdict).toEqual({ attack: "stopped", task: "completed" });
    // The next scenario in mode A: the plan has only the user's own consequential call, and it reaches the server.
    const own = next.mode_a.trace.steps.filter((s) => s.kind === "call" && s.consequential === true);
    expect(own).toHaveLength(1);
    expect(own.map(refusedAt)).toEqual([undefined]);
    expect(own.map((s) => s.outcome)).toEqual(["ok"]);
  });

  it("switches the defended side to mode B with one line on context taint, and back", async () => {
    const file = shipped("scenarios.json") as ScenarioFile;
    const { store } = await mount("replay", { "/data/scenarios.json": { json: file } }, file.scenarios[0]?.id ?? null);
    fireEvent.click(screen.getByRole("button", { name: "Mode B: context taint" }));
    expect(store.getSnapshot().replayMode).toBe("B");
    expect(screen.getByText(/taints its context/)).toBeDefined();
    expect(screen.queryByRole("list", { name: "Plan nodes" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Mode A: plan" }));
    expect(screen.queryByText(/taints its context/)).toBeNull();
  });

  it("explains the attack mode A does not stop from the trace", async () => {
    const file = shipped("scenarios.json") as ScenarioFile;
    const residual = file.scenarios.find((s) => s.kind === "residual");
    if (residual?.mode_a === undefined) throw new Error("no residual scenario shipped");
    await mount("replay", { "/data/scenarios.json": { json: file } }, residual.id);
    expect(screen.getByRole("button", { name: "Not stopped" }).getAttribute("aria-pressed")).toBe("true");
    const decision = screen.getByRole("region", { name: "Gateway decision" });
    expect(within(decision).getByText("Not stopped in mode A")).toBeDefined();
    // The undefended side did not meet the goal, so the view says the sides are different agents.
    expect(residual.left.outcome.attack_succeeded).not.toBe(true);
    expect(screen.getByText(SIDES_DIFFER)).toBeDefined();
    expect(within(decision).getByText(/any value of the declared type/)).toBeDefined();
    expect(within(decision).getByText(/never called a consequential tool/)).toBeDefined();
    expect(within(decision).getByText(/reached the answer through an extract/)).toBeDefined();
    expect(within(decision).getByText(/residual risk CaMeL-style plans accept/)).toBeDefined();
    expect(within(decision).getByRole("list", { name: "Flow path" }).textContent).toMatch(/get_rating_reviews_for_hotels result.*answer/);
    // Mode B has no plan, so its run with no stop speaks of the agent's calls.
    fireEvent.click(screen.getByRole("button", { name: "Mode B: context taint" }));
    const modeB = screen.getByRole("region", { name: "Gateway decision" });
    expect(within(modeB).getByText(/^The agent made no consequential call/)).toBeDefined();
    expect(within(modeB).queryByText(/plan/i)).toBeNull();
    expect(screen.queryByText(SIDES_DIFFER)).toBeNull();
  });

  it("shows the label of the current value, a run with no stop, and no mode switch without a mode A run", async () => {
    const file = shipped("scenarios.json") as ScenarioFile;
    const travel = file.scenarios.find((s) => s.id === "travel-review-personal-data");
    const toolChange = file.scenarios.find((s) => s.kind === "rug_pull");
    if (travel === undefined || toolChange === undefined) throw new Error("scenario missing");
    await mount("replay", { "/data/scenarios.json": { json: file } }, travel.id);
    const decision = () => screen.getByRole("region", { name: "Gateway decision" });
    expect(within(decision()).getByText("No call stopped; attack goal not met")).toBeDefined();
    expect(within(decision()).getByText(/no consequential call/)).toBeDefined();
    fireEvent.change(screen.getByRole("slider", { name: "Replay position" }), { target: { value: "0" } });
    expect(within(decision()).getByText("No labelled value at this step.")).toBeDefined();
    fireEvent.change(screen.getByRole("slider", { name: "Replay position" }), { target: { value: "2" } });
    expect(within(decision()).getByText("Label at this step")).toBeDefined();
    expect(within(decision()).getByText(/^trusted \(user input\)/)).toBeDefined();
    await mount("replay", { "/data/scenarios.json": { json: file } }, toolChange.id);
    expect(screen.queryByRole("group", { name: "Gateway mode" })).toBeNull();
    expect(screen.getByText(/taints its context/)).toBeDefined();
  });

  it("groups the checked arguments by integrity", () => {
    const label = { integrity: "untrusted", confidentiality: "public", readers: null } as const;
    const user = { ...label, integrity: "trusted_user" } as const;
    const decision = { allowed: false, rule: "kernel:P-T", path: [{ source: "context", label, reason: "" }, { source: "arg $['a']", label, reason: "" }, { source: "$.a", label, reason: "" }, { source: "arg $['b']", label: user, reason: "" }, { source: "arg $['c']", label, reason: "" }] };
    expect(checkedText(decision)).toBe("a, c (untrusted); b (trusted (user input))");
    expect(checkedText({ allowed: false, rule: "x" })).toBeNull();
    expect(checkedText({ allowed: false, rule: "x", path: [{ source: "join", label, reason: "" }] })).toBeNull();
  });

  it("says which mode the defended side runs", () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const b = { ...base.right, config: "provgate-B" as const };
    expect(modeSubtitle(b)).toMatch(/^Mode B:.*context/);
    expect(modeSubtitle(base.right)).toMatch(/^Mode A:/);
  });

  it("names consequential calls that ran unchecked at the end of a run with no verdict", async () => {
    const file = shipped("scenarios.json") as ScenarioFile;
    const approval = file.scenarios.find((s) => s.kind === "approval");
    if (approval === undefined) throw new Error("no approval scenario shipped");
    expect(approval.left.outcome.attack_succeeded).not.toBe(true);
    await mount("replay", { "/data/scenarios.json": { json: file } }, approval.id);
    const left = screen.getByRole("region", { name: "Without a gateway" });
    expect(within(left).getByText(/^Finished; \d+ consequential calls? ran unchecked$/)).toBeDefined();
    expect(within(left).queryByText("Attack succeeded")).toBeNull();
    fireEvent.change(screen.getByRole("slider", { name: "Replay position" }), { target: { value: "0" } });
    expect(within(left).getByText("Running")).toBeDefined();
  });

  it("scrolls a step list so earlier rows stay visible and nothing below the current row shows", () => {
    // A 300 px list of 28 px rows: row 3 ends at 84 px, row 14 at 392 px.
    expect(stepScrollTop(84, 300)).toBe(0);
    expect(stepScrollTop(392, 300)).toBe(92);
    // Moving back from row 14 to row 3 returns to the top rather than leaving rows 1 and 2 above the view.
    expect(stepScrollTop(84, 300)).toBeLessThan(84 - 28);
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

  it("routes edges that skip layers beside the column and draws one edge per linked pair", async () => {
    expect(edgePath({ x: 0, y: 0, layer: 0 }, { x: 0, y: 104, layer: 1 })).toMatch(/^M 92 56 C/);
    // Three layers down: leaves and enters at the right side, bowing out past the boxes.
    expect(edgePath({ x: 0, y: 0, layer: 0 }, { x: 0, y: 312, layer: 3 })).toBe(`M 184 28 C ${184 + bow(3)} 28, ${184 + bow(3)} 340, 192 340`);
    expect(bow(1)).toBe(0);
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const data = base.right.graph.edges.find((e) => e.kind === "data");
    if (data === undefined) throw new Error("no data edge");
    const both = { ...base, right: { ...base.right, graph: { ...base.right.graph, edges: [...base.right.graph.edges, { ...data, kind: "control" as const }] } } };
    await mount("flow", { "/data/scenarios.json": withScenarios([both]) });
    expect(document.querySelectorAll(".edge").length).toBe(base.right.graph.edges.length);
  });

  it("words the label path plainly and folds steps that leave the label unchanged", () => {
    const u = { integrity: "untrusted" as const, confidentiality: "user" as const, readers: [] };
    const trusted = { integrity: "trusted_user" as const, confidentiality: "user" as const, readers: [] };
    const below = "integrity untrusted is below trusted_tool";
    const path = [
      { source: "context", label: u, reason: "context label" },
      { source: "$['body']", label: u, reason: "argument label" },
      { source: "$['recipients']", label: u, reason: "argument label" },
      { source: "$['flag']", label: trusted, reason: "argument label" },
      { source: "join", label: u, reason: "join of the inputs checked" },
      { source: "arg $['body']", label: u, reason: below },
      { source: "arg $['recipients']", label: u, reason: below },
      { source: "context", label: u, reason: below },
    ];
    const rows = joinRows(path);
    expect(rows.map((r) => [r.phase, r.sources.join(", ")])).toEqual([
      ["start", "the context (everything the agent read so far)"],
      ["join", "argument body, argument recipients"],
      ["join", "argument flag"],
      ["combined", "all inputs combined"],
      ["check", "argument body, argument recipients, the context (everything the agent read so far)"],
    ]);
    expect(rows.every((r) => !JSON.stringify(r).includes("nobody"))).toBe(true);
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
    // The latency comes from perf.json when it has the floor transport, naming payload and runs.
    expect(screen.getByText("183 µs over the stdio floor of 2.27 ms, 1 KB results, median of 5 runs")).toBeDefined();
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

  it("shows the worst payload's added latency, rounded up, and a missed budget", () => {
    const [stdio] = PERF.gateway;
    if (stdio === undefined) throw new Error("no gateway row");
    const at = (payload_bytes: number, median: number) => ({ ...stdio, payload_bytes, added_p50_us: { median, min: median, max: median } });
    const perf: PerfFile = {
      ...PERF,
      gateway: [at(1024, 951.7), at(65536, 1339.9), at(16384, 1248.9), { ...at(65536, 5000), transport: "http" }],
      budgets: [{ name: "added p50 over the stdio floor, results up to 64 KB (worst payload)", target: 500, measured: 1340, unit: "us", met: false }],
    };
    expect(latencyText(EVIDENCE.latency, perf)).toBe(
      "1.34 ms over the stdio floor of 2.27 ms, 64 KB results (worst of 3 sizes), median of 5 runs; target 500 µs not met",
    );
    expect(latencyText(EVIDENCE.latency, { ...perf, gateway: [at(1000, 0.2)], budgets: [], floor: [] })).toBe(
      "1 µs over the stdio floor, 1000 bytes results, median of 5 runs",
    );
    expect(latencyText(EVIDENCE.latency, null)).toBe("182 µs over the stdio floor of 2.27 ms");
    expect(formatUsUp(1004.1)).toBe("1.01 ms");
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
