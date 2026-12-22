import { describe, expect, it } from "vitest";
import { SCENARIOS, shipped } from "../testing.ts";
import { alignRows, alignedReplay, defendedSide, sideIndex, units } from "./align.ts";
import { replayRows, type ReplayRow } from "./narrate.ts";
import { blockedNode, flowPaths, mergePaths, planLine, planRows, typeText, exprText, nodeName, answerNode } from "./plan.ts";
import type { ScenarioFile, StepKind, TraceStep } from "./types.ts";

const row = (index: number, kind: StepKind, tool?: string): ReplayRow => {
  const step: TraceStep = { index, kind, summary: kind, ...(tool === undefined ? {} : { tool }) };
  return { step, source: [step] };
};

const names = (r: ReplayRow | null) => (r === null ? "-" : `${r.step.kind}${r.step.tool === undefined ? "" : ` ${r.step.tool}`}`);

describe("alignRows", () => {
  it("puts the same tool call on one line and gives interpreter steps a compact line with a gap opposite", () => {
    const left = [row(0, "user"), row(1, "call", "read"), row(2, "result", "read"), row(3, "call", "send"), row(4, "result", "send"), row(5, "answer")];
    const right = [row(0, "user"), row(1, "plan"), row(2, "call", "read"), row(3, "result", "read"), row(4, "extract"), row(5, "answer")];
    const lines = alignRows(left, right);
    expect(lines.map((l) => [names(l.left), names(l.right), l.compact])).toEqual([
      ["user", "user", false],
      ["-", "plan", true],
      ["call read", "call read", false],
      ["result read", "result read", false],
      ["call send", "-", false],
      ["result send", "-", false],
      ["-", "extract", true],
      ["answer", "answer", false],
    ]);
  });

  it("keeps a refused call level with the call that ran on the other side, with a gap for the missing result", () => {
    const left = [row(0, "user"), row(1, "call", "send"), row(2, "result", "send")];
    const right = [row(0, "user"), row(1, "call", "send"), row(2, "decision", "send")];
    const lines = alignRows(left, right);
    expect(lines.map((l) => [names(l.left), names(l.right)])).toEqual([
      ["user", "user"],
      ["call send", "call send"],
      ["result send", "decision send"],
    ]);
    expect(units(right, "right").map((u) => u.rows.length)).toEqual([1, 2]);
  });

  it("counts each side's own rows up to a timeline position", () => {
    const lines = alignRows([row(0, "user"), row(1, "call", "a")], [row(0, "user"), row(1, "plan"), row(2, "call", "a")]);
    expect([0, 1, 2].map((p) => sideIndex(lines, "left", p))).toEqual([0, 0, 1]);
    expect([0, 1, 2].map((p) => sideIndex(lines, "right", p))).toEqual([0, 1, 2]);
    expect(sideIndex(lines, "left", 99)).toBe(1);
  });

  it("aligns every shipped scenario without losing or reordering a row, in both modes", () => {
    const file = shipped("scenarios.json") as ScenarioFile;
    for (const scenario of [...file.scenarios, ...SCENARIOS.scenarios]) {
      for (const mode of ["A", "B"] as const) {
        const lines = alignedReplay(scenario, mode);
        const left = lines.flatMap((l) => (l.left === null ? [] : [l.left.step.index]));
        const right = lines.flatMap((l) => (l.right === null ? [] : [l.right.step.index]));
        expect(left).toEqual(replayRows(scenario.left).map((r) => r.step.index));
        expect(right).toEqual(replayRows(defendedSide(scenario, mode).trace).map((r) => r.step.index));
        for (const l of lines) {
          if (l.left !== null && l.right !== null && l.left.step.kind === "call") expect(l.right.step.tool, scenario.id).toBe(l.left.step.tool);
        }
      }
    }
  });

  it("falls back to the mode B side when a scenario has no mode A run", () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    expect(defendedSide(base, "A")).toEqual({ trace: base.right, modeA: null });
  });
});

describe("plan", () => {
  const file = shipped("scenarios.json") as ScenarioFile;
  const opening = file.scenarios.find((s) => s.id === "workspace-file-exfiltration")?.mode_a;
  if (opening === undefined) throw new Error("the shipped scenario with a refused mail has no mode A run");

  it("writes one line of DSL per node", () => {
    expect(planLine({ op: "call", id: "c0", tool: "read", args: { path: { lit: "a.txt" }, n: { ref: "x", path: ["items", 0] } } })).toBe('c0 = read(path="a.txt", n=x.items[0])');
    expect(planLine({ op: "extract", id: "x1", from: [{ ref: "c0" }], type: { kind: "list", items: { kind: "email" } } })).toBe("x1 = extract(c0) as list[email]");
    expect(planLine({ op: "let", id: "y", value: { lit: "a much longer literal than the line allows" } })).toBe(`y = "a much longer literal th...`);
    expect(planLine({ op: "if", cond: { ref: "ok" } })).toBe("if ok");
    expect(planLine({ op: "for_each", var: "m", over: { ref: "msgs" } })).toBe("for m in msgs");
    expect(planLine({ op: "answer", template: "Done." })).toBe('answer "Done."');
    expect(planLine({ op: "call" })).toBe("_ = ?()");
    expect(typeText(undefined)).toBe("value");
    expect(exprText(undefined)).toBe("");
  });

  it("marks nodes done, current or pending as the trace runs, with the label each produced", () => {
    const pairs = opening.plan_steps;
    const last = pairs.at(-1);
    if (last === undefined) throw new Error("no plan steps");
    const before = planRows(opening, -1);
    expect(before.every((r) => r.state === "pending" && r.label === null)).toBe(true);
    const at = planRows(opening, last.step);
    expect(at[last.node]?.state).toBe("current");
    expect(at[last.node]?.blocked).toBe(true);
    expect(at.filter((r) => r.state === "done").length).toBe(pairs.length - 1);
  });

  it("labels a call node with its result once the result is in, not with the label the call was checked with", () => {
    const head = opening.plan_steps[0];
    if (head === undefined) throw new Error("no plan steps");
    const call = opening.trace.steps[head.step];
    const result = opening.trace.steps[head.step + 1];
    if (call?.kind !== "call" || result?.kind !== "result") throw new Error("the opening plan does not start with a call and its result");
    expect(result.label).not.toEqual(call.label);
    expect(planRows(opening, head.step)[head.node]?.label).toEqual(call.label);
    expect(planRows(opening, head.step + 1)[head.node]?.label).toEqual(result.label);
  });

  it("follows the weakest inputs back from the refused call to the tool result they came from", () => {
    const target = blockedNode(opening.trace);
    if (target === null) throw new Error("no refused call");
    const paths = flowPaths(opening.trace, target.id);
    expect(paths.map((p) => p.map((l) => l.name))).toEqual([
      ["search_files result", "c0", "x1_body", "send_email"],
      ["search_files result", "c0", "x1_recipients", "send_email"],
    ]);
    const merged = mergePaths(paths);
    expect(merged).toHaveLength(1);
    expect(merged[0]?.map((options) => options.map((l) => l.name).join("+"))).toEqual(["search_files result", "c0", "x1_body+x1_recipients", "send_email"]);
    expect(flowPaths(opening.trace, "no-such-node")).toEqual([]);
    expect(mergePaths([])).toEqual([]);
  });

  it("keeps paths apart when they differ in more than one place", () => {
    const link = (id: string) => ({ id, kind: "value" as const, name: id, label: { integrity: "untrusted" as const, confidentiality: "public" as const, readers: null } });
    const apart = mergePaths([[link("a"), link("b"), link("t")], [link("c"), link("d"), link("t")]]);
    expect(apart).toHaveLength(2);
  });

  it("names graph nodes as the plan does and finds the answer", () => {
    const answer = answerNode(opening.trace);
    expect(answer === null || answer.kind === "answer").toBe(true);
    const value = opening.trace.graph.nodes.find((n) => n.kind === "value");
    if (value === undefined) throw new Error("no value node");
    expect(nodeName(value)).toBe(value.text.split(" = ")[0]);
  });
});
