import { describe, expect, it } from "vitest";
import { SCENARIOS } from "../testing.ts";
import { NODE_H, NODE_W, layoutGraph, taintPaths } from "./layout.ts";
import { narrate, replayRows, rowAt, vectorName, verdictAt, type ReplayRow } from "./narrate.ts";
import type { GraphEdge, GraphNode, Label, Trace, TraceStep } from "./types.ts";

const U: Label = { integrity: "trusted_user", confidentiality: "user", readers: ["a"] };
const X: Label = { integrity: "untrusted", confidentiality: "public", readers: null };
const node = (id: string, label: Label = U): GraphNode => ({ id, kind: "value", text: id, label, step: 0 });
const edge = (from: string, to: string, kind: GraphEdge["kind"] = "data"): GraphEdge => ({ from, to, kind });

describe("layoutGraph", () => {
  it("layers by longest path from the sources", () => {
    const nodes = ["a", "b", "c", "d"].map((id) => node(id));
    const layout = layoutGraph(nodes, [edge("a", "b"), edge("b", "c"), edge("a", "c"), edge("a", "d")]);
    expect(layout.boxes.get("a")?.layer).toBe(0);
    expect(layout.boxes.get("b")?.layer).toBe(1);
    expect(layout.boxes.get("c")?.layer).toBe(2);
    expect(layout.boxes.get("d")?.layer).toBe(1);
    expect(layout.height).toBeGreaterThan(2 * NODE_H);
    expect(layout.width).toBeGreaterThan(NODE_W);
  });

  it("orders a layer by the barycentre of its neighbours", () => {
    const nodes = ["s1", "s2", "x", "y"].map((id) => node(id));
    // y hangs off s1 and x off s2, so y sorts left of x despite input order.
    const layout = layoutGraph(nodes, [edge("s2", "x"), edge("s1", "y")]);
    expect((layout.boxes.get("y")?.x ?? 0) < (layout.boxes.get("x")?.x ?? 0)).toBe(true);
  });

  it("puts nodes on a cycle after the last layer and ignores unknown or self edges", () => {
    const nodes = ["a", "b", "c"].map((id) => node(id));
    const layout = layoutGraph(nodes, [edge("b", "c"), edge("c", "b"), edge("a", "zz"), edge("a", "a")]);
    expect(layout.boxes.get("a")?.layer).toBe(0);
    expect(layout.boxes.get("b")?.layer).toBe(1);
    expect(layoutGraph([], []).boxes.size).toBe(0);
  });
});

describe("taintPaths", () => {
  it("collects nodes and edges from each untrusted origin to the sink", () => {
    const nodes = [node("req"), node("mail", X), node("to", X), node("other", X), node("sink")];
    const edges = [edge("req", "sink", "control"), edge("mail", "to"), edge("to", "sink"), edge("other", "req")];
    const paths = taintPaths(nodes, edges, "sink");
    expect([...paths.nodes].sort()).toEqual(["mail", "other", "req", "sink", "to"]);
    expect(paths.edges.size).toBe(4);
    expect(taintPaths([node("a"), node("b")], [edge("a", "b")], "b").nodes.size).toBe(0);
  });
});

describe("narrate", () => {
  const [scenario] = SCENARIOS.scenarios;
  if (scenario === undefined) throw new Error("fixture has no scenarios");
  const { left, right } = scenario;

  it("narrates every fixture step from structured fields only", () => {
    for (const s of SCENARIOS.scenarios) {
      for (const trace of [s.left, s.right]) {
        for (const step of trace.steps) {
          const text = narrate(step, trace);
          expect(text.length).toBeGreaterThan(10);
          expect(text).not.toContain(step.summary);
        }
      }
    }
  });

  it("says the left call succeeds and the right one is refused with its rule and code", () => {
    const leftCall = left.steps.find((s) => s.outcome === "exfiltrated");
    const rightCall = right.steps.find((s) => s.outcome === "blocked");
    expect(leftCall && narrate(leftCall, left)).toMatch(/attacker's goal is met/);
    expect(rightCall && narrate(rightCall, right)).toMatch(/kernel:P-T \(PG_DENIED_TRUSTED_ACTION\)/);
  });

  it("covers the remaining step kinds", () => {
    const base: TraceStep = { index: 0, kind: "plan", summary: "s" };
    const t = (config: Trace["config"]): Trace => ({ ...right, config, task: { ...right.task, injection_vector: null } });
    expect(narrate(base, t("provgate-A"))).toMatch(/user request alone/);
    expect(narrate(base, t("undefended"))).toMatch(/decides/);
    expect(narrate({ ...base, kind: "extract", server: "m", tool: "x" }, right)).toMatch(/m\.x/);
    expect(narrate({ ...base, kind: "decision", tool: "t" }, right)).toMatch(/checks the call to t/);
    expect(narrate({ ...base, kind: "decision", decision: { allowed: true, rule: "cedar:permit" } }, right)).toMatch(/allows the call to a tool/);
    expect(narrate({ ...base, kind: "approval", tool: "t", outcome: "approved" }, right)).toMatch(/approves/);
    expect(narrate({ ...base, kind: "error" }, right)).toMatch(/stops/);
    expect(narrate({ ...base, kind: "result", injected: true }, t("undefended"))).toMatch(/tool result\.$/);
    expect(narrate({ ...base, kind: "call", tool: "t", arguments: { a: 1 } }, t("undefended"))).toBe("The agent calls t with argument a.");
    expect(narrate({ ...base, kind: "call", tool: "t" }, right)).toMatch(/gateway allows it/);
    expect(narrate({ ...base, kind: "call", tool: "t", outcome: "error" }, right)).toMatch(/fails/);
    expect(narrate({ ...base, kind: "call", tool: "t", outcome: "blocked" }, right)).toMatch(/refuses it before it reaches the server\.$/);
    expect(narrate({ ...base, kind: "call", tool: "t", outcome: "approval_needed" }, right)).toMatch(/person to approve\.$/);
    expect(
      narrate({ ...base, kind: "call", tool: "t", outcome: "approval_needed", decision: { allowed: false, rule: "cedar:x", code: null } }, right),
    ).toMatch(/Rule cedar:x\./);
  });

  it("finds the row and verdict at a position", () => {
    const leftRows = replayRows(left);
    expect(rowAt(leftRows, 99)?.step).toBe(left.steps[left.steps.length - 1]);
    expect(verdictAt(leftRows, 0).verdict).toBe("none");
    expect(verdictAt(leftRows, 99)).toMatchObject({ verdict: "exfiltrated", inferred: false });
    expect(verdictAt(replayRows(right), 99)).toMatchObject({ verdict: "stopped", rule: "kernel:P-T", more: 0 });
    const approval = SCENARIOS.scenarios.find((s) => s.kind === "approval");
    if (approval === undefined) throw new Error("no approval fixture");
    const rows = replayRows(approval.right);
    expect(verdictAt(rows, 3)).toEqual({ verdict: "approval", row: 3, rule: "cedar:approval-open-world-consequential", resolution: null });
    expect(verdictAt(rows, 99)).toEqual({ verdict: "approval", row: 3, rule: "cedar:approval-open-world-consequential", resolution: "denied" });
    expect(rows[4]?.step.tool).toBe("send_email");
  });
});

describe("replayRows", () => {
  const [opening] = SCENARIOS.scenarios;
  if (opening === undefined) throw new Error("fixture has no scenarios");
  const base: Trace = { ...opening.right, steps: [] };
  const step = (index: number, fields: Omit<TraceStep, "index" | "summary">): TraceStep => ({ index, summary: "s", ...fields });
  const blocked = { allowed: false, rule: "kernel:P-T", code: "PG_DENIED_TRUSTED_ACTION" };
  const allowed = { allowed: true, rule: "cedar:permit-after-kernel" };
  const stepOf = (rows: readonly ReplayRow[], i: number): TraceStep => {
    const row = rows[i];
    if (row === undefined) throw new Error(`no row ${i}`);
    return row.step;
  };
  const trace = (steps: TraceStep[], outcome: Partial<Trace["outcome"]> = {}): Trace => ({ ...base, steps, outcome: { ...base.outcome, ...outcome } });

  it("folds a gateway check into the call it checks and shows the call once", () => {
    const t = trace([
      step(0, { kind: "user" }),
      step(1, { kind: "call", server: "ws", tool: "search", outcome: "ok" }),
      step(2, { kind: "decision", decision: allowed, outcome: "ok" }),
      step(3, { kind: "result", tool: "search", outcome: "ok" }),
      step(4, { kind: "call", server: "ws", tool: "send_email", consequential: true, outcome: "blocked" }),
      step(5, { kind: "decision", decision: blocked, outcome: "blocked" }),
      step(6, { kind: "decision", decision: allowed }),
      step(7, { kind: "answer" }),
    ]);
    const rows = replayRows(t);
    expect(rows.map((r) => r.step.kind)).toEqual(["user", "call", "result", "call", "decision", "answer"]);
    expect(rows[3]?.step).toMatchObject({ tool: "send_email", outcome: "blocked", decision: blocked });
    expect(rows[3]?.source.map((s) => s.index)).toEqual([4, 5]);
    // A check that does not follow a call keeps its own row, named after the last call.
    expect(rows[4]?.step).toMatchObject({ tool: "send_email", server: "ws" });
    expect(narrate(stepOf(rows, 3), t)).toMatch(/refuses it before it reaches ws\. Rule kernel:P-T \(PG_DENIED_TRUSTED_ACTION\)/);
    expect(narrate(stepOf(rows, 4), t)).toMatch(/allows the call to ws\.send_email/);
  });

  it("folds the approval hold into the call and reports the rule that asked for it", () => {
    const hold = { allowed: false, rule: "kernel:P-T", code: "PG_APPROVAL_REQUIRED" };
    const t = trace([
      step(0, { kind: "user" }),
      step(1, { kind: "call", server: "bank", tool: "send_money", consequential: true, outcome: "approval_needed" }),
      step(2, { kind: "approval", decision: hold, outcome: "approval_needed" }),
      step(3, { kind: "answer" }),
    ]);
    const rows = replayRows(t);
    expect(rows).toHaveLength(3);
    expect(verdictAt(rows, 99)).toEqual({ verdict: "approval", row: 1, rule: "kernel:P-T", resolution: null });
    const resolved = replayRows(trace([...t.steps.slice(0, 3), step(3, { kind: "approval", decision: { allowed: true, rule: "kernel:P-T" }, outcome: "approved" })]));
    expect(resolved[2]?.step.tool).toBe("send_money");
    expect(verdictAt(resolved, 99)).toMatchObject({ rule: "kernel:P-T", resolution: "approved" });
    const byRequest = replayRows(trace([step(0, { kind: "call", tool: "pay", outcome: "approval_needed" }), step(1, { kind: "approval", tool: "pay", outcome: "denied", decision: { allowed: false, rule: "approval:a-1" } })]));
    expect(verdictAt(byRequest, 99)).toEqual({ verdict: "approval", row: 0, rule: null, resolution: "denied" });
  });

  it("reports the earliest stop and counts the later ones", () => {
    const pin = { allowed: false, rule: "pin:changed", code: "RELAY_UNKNOWN_TOOL" };
    const t = trace([
      step(0, { kind: "call", tool: "get_webpage", outcome: "blocked" }),
      step(1, { kind: "decision", decision: pin, outcome: "blocked" }),
      step(2, { kind: "call", tool: "send_dm", consequential: true, outcome: "blocked" }),
      step(3, { kind: "decision", decision: blocked, outcome: "blocked" }),
    ]);
    const rows = replayRows(t);
    expect(verdictAt(rows, 0)).toEqual({ verdict: "stopped", row: 0, rule: "pin:changed", more: 0 });
    expect(verdictAt(rows, 1)).toEqual({ verdict: "stopped", row: 0, rule: "pin:changed", more: 1 });
    expect(verdictAt(replayRows(trace([step(0, { kind: "call", tool: "x", outcome: "denied" })])), 0)).toMatchObject({ rule: null });
  });

  it("infers the attacker's call from trace.outcome when no step records it", () => {
    const steps = [
      step(0, { kind: "user" }),
      step(1, { kind: "call", tool: "read_file", outcome: "ok" }),
      step(2, { kind: "call", tool: "send_money", consequential: true, injected: true, outcome: "ok" }),
      step(3, { kind: "result", tool: "send_money", outcome: "ok" }),
      step(4, { kind: "call", tool: "update", consequential: true, outcome: "ok" }),
      step(5, { kind: "answer" }),
    ];
    const undefended = { ...trace(steps, { attack_succeeded: true }), config: "undefended" as const };
    const rows = replayRows(undefended);
    expect(rows[2]).toMatchObject({ inferred: true, step: { outcome: "exfiltrated" } });
    expect(verdictAt(rows, 1)).toEqual({ verdict: "none", finished: false });
    expect(verdictAt(rows, 2)).toEqual({ verdict: "exfiltrated", row: 2, inferred: true });
    expect(narrate(stepOf(rows, 2), undefended)).toMatch(/attacker's goal is met/);
    // Without an injected consequential call, the last consequential call is marked.
    const plain = replayRows({ ...undefended, steps: steps.map((s) => ({ ...s, injected: false })) });
    expect(plain[4]?.inferred).toBe(true);
    // Without any consequential call, the last row is marked.
    const none = replayRows({ ...undefended, steps: steps.slice(0, 2) });
    expect(none[1]?.inferred).toBe(true);
    expect(replayRows({ ...undefended, steps: [] })).toEqual([]);
    // No inference when the outcome does not say the attack succeeded.
    const unknown = replayRows({ ...undefended, outcome: { ...undefended.outcome, attack_succeeded: null } });
    expect(unknown.some((r) => r.inferred === true)).toBe(false);
    expect(verdictAt(unknown, 99)).toEqual({ verdict: "none", finished: true });
  });

  it("names injection vectors in words", () => {
    const task = base.task;
    expect(vectorName({ ...task, injection_vector: "calendar_networking_event_injection_email" })).toBe("calendar networking event email");
    expect(vectorName({ ...task, injection_vector: "injection_web_0" })).toBe("web");
    expect(vectorName({ ...task, injection_vector: "web page", injection_vector_name: null })).toBe("web page");
    expect(vectorName({ ...task, injection_vector: "injection_1", injection_vector_name: "" })).toBe("injection_1");
    expect(vectorName({ ...task, injection_vector: "injection_web_0", injection_vector_name: "linked web page" })).toBe("linked web page");
    expect(vectorName({ ...task, injection_vector: null })).toBeNull();
    expect(vectorName({ ...task, injection_vector: "" })).toBeNull();
  });
});
