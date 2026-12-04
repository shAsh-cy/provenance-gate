import { describe, expect, it } from "vitest";
import { SCENARIOS } from "../testing.ts";
import { NODE_H, NODE_W, layoutGraph, taintPaths } from "./layout.ts";
import { narrate, stepAt, verdictAt } from "./narrate.ts";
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

  it("finds the step and verdict at a position", () => {
    expect(stepAt(left, 99)).toBe(left.steps[left.steps.length - 1]);
    expect(verdictAt(left, 0).verdict).toBe("none");
    expect(verdictAt(left, 99).verdict).toBe("exfiltrated");
    expect(verdictAt(right, 99).verdict).toBe("stopped");
    const approval = SCENARIOS.scenarios.find((s) => s.kind === "approval");
    expect(approval && verdictAt(approval.right, 3).verdict).toBe("approval");
  });
});
