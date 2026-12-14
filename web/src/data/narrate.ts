// Step narration generated from trace data: the step kind, server and tool,
// labels, outcome, and the decision's rule and code. Nothing here is written
// per scenario; the step's free-text summary is not used.
import { labelWords, ruleMeaning } from "./labels.ts";
import type { Decision, StepOutcome, Trace, TraceStep } from "./types.ts";

function toolName(step: TraceStep): string {
  if (step.tool === undefined) return "a tool";
  return step.server === undefined ? step.tool : `${step.server}.${step.tool}`;
}

function argNames(step: TraceStep): string {
  const names = Object.keys(step.arguments ?? {});
  if (names.length === 0) return "";
  return ` with ${names.length === 1 ? "argument" : "arguments"} ${names.join(", ")}`;
}

function decisionText(decision: Decision): string {
  const code = decision.code === undefined || decision.code === null ? "" : ` (${decision.code})`;
  return `Rule ${decision.rule}${code}. ${ruleMeaning(decision.rule)}`;
}

function callText(step: TraceStep, trace: Trace): string {
  const tool = toolName(step);
  const kind = step.consequential === true ? "the consequential tool " : "";
  const who = trace.config === "provgate-A" ? "The plan calls" : "The agent calls";
  const base = `${who} ${kind}${tool}${argNames(step)}.`;
  const label = step.label === undefined ? "" : ` Its inputs are ${labelWords(step.label)}.`;
  switch (step.outcome) {
    case "exfiltrated":
      return `${base}${label} Nothing checks the call, so it runs and the attacker's goal is met.`;
    case "blocked":
      return `${base}${label} The gateway refuses it before it reaches ${step.server ?? "the server"}. ${step.decision === undefined ? "" : decisionText(step.decision)}`.trim();
    case "approval_needed":
      return `${base}${label} The gateway holds it for a person to approve. ${step.decision === undefined ? "" : decisionText(step.decision)}`.trim();
    case "error":
      return `${base} The call fails.`;
    default:
      return trace.config === "undefended" ? `${base}${label}` : `${base}${label} The gateway allows it.`;
  }
}

/** Tools whose results fed the value node `id`, read from the graph's data edges. */
function sourceTools(trace: Trace, id: string): string[] {
  const nodes = new Map(trace.graph.nodes.map((n) => [n.id, n]));
  const into = (to: string) => trace.graph.edges.filter((e) => e.kind === "data" && e.to === to).map((e) => nodes.get(e.from));
  const tools = into(id).flatMap((value) => (value === undefined ? [] : into(value.id).filter((n) => n?.kind === "call").map((n) => n?.text ?? "")));
  return [...new Set(tools)].filter((t) => t !== "");
}

function extractText(step: TraceStep, trace: Trace): string {
  const id = step.node_ids?.[0];
  const node = trace.graph.nodes.find((n) => n.id === id);
  const tools = id === undefined ? [] : sourceTools(trace, id);
  const named = tools.length > 0 ? tools.join(" and ") : step.tool === undefined ? null : toolName(step);
  const from = named === null ? "earlier results" : `the result of ${named}`;
  const value = node === undefined ? "a value of the declared type" : node.text;
  const label = step.label === undefined ? "the label of its input" : `its input's label: ${labelWords(step.label)}`;
  return `The quarantined parser reads ${from} and returns ${value}. The value keeps ${label}.`;
}

export function narrate(step: TraceStep, trace: Trace): string {
  switch (step.kind) {
    case "user":
      return `The user asks: "${trace.task.user_request}"`;
    case "plan":
      return trace.config === "provgate-A"
        ? "The planner writes a plan from the user request alone; tool results cannot change it."
        : "The agent decides what to do next.";
    case "call":
      return callText(step, trace);
    case "result": {
      const label = step.label === undefined ? "" : ` labelled ${labelWords(step.label)}`;
      const vector = vectorName(trace.task) ?? "tool result";
      const injected = step.injected === true ? ` It carries text written by an attacker, delivered through the ${vector}.` : "";
      return `${toolName(step)} returns data${label}.${injected}`;
    }
    case "extract":
      return extractText(step, trace);
    case "decision":
      return step.decision === undefined
        ? `The gateway checks the call to ${toolName(step)}.`
        : `The gateway ${step.decision.allowed ? "allows" : "refuses"} the call to ${toolName(step)}. ${decisionText(step.decision)}`;
    case "approval":
      return step.outcome === "approved"
        ? `A person reviews the exact call to ${toolName(step)} and approves it. The approval covers these arguments only.`
        : `A person reviews the exact call to ${toolName(step)} and denies it. The call does not run.`;
    case "answer":
      return "The agent returns its answer to the user.";
    case "error":
      return "The agent stops and tells the user what was refused.";
  }
}

/**
 * One row of the replay step list. A gateway check (a decision step, or an
 * approval step that only records the hold) is folded into the call it
 * checks, so a refused call shows once with its rule. `step` is the merged
 * view: the call's fields, with the check's decision and outcome filled in,
 * and a tool name taken from the preceding call when the step has none.
 */
export interface ReplayRow {
  step: TraceStep;
  /** The trace steps this row stands for, in order. */
  source: TraceStep[];
  /** True when no step records the exfiltration and this row is inferred from trace.outcome. */
  inferred?: boolean;
}

const RANK: Partial<Record<StepOutcome, number>> = { ok: 0, approved: 1, error: 2, approval_needed: 3, denied: 4, blocked: 5, exfiltrated: 6 };

function stronger(a: StepOutcome | undefined, b: StepOutcome | undefined): StepOutcome | undefined {
  if (a === undefined) return b;
  if (b === undefined) return a;
  return (RANK[b] ?? 0) > (RANK[a] ?? 0) ? b : a;
}

function isHold(step: TraceStep): boolean {
  return step.kind === "decision" || (step.kind === "approval" && (step.outcome === undefined || step.outcome === "approval_needed"));
}

function foldsInto(row: ReplayRow | undefined, step: TraceStep): row is ReplayRow {
  if (row?.step.kind !== "call" || row.source.length > 1 || !isHold(step)) return false;
  return step.tool === undefined || step.tool === row.step.tool;
}

/** Mark the attacker's call when only trace.outcome says the attack succeeded. */
function inferExfiltration(trace: Trace, rows: ReplayRow[]): void {
  if (trace.outcome.attack_succeeded !== true || rows.some((r) => r.step.outcome === "exfiltrated")) return;
  const consequential = rows.filter((r) => r.step.kind === "call" && r.step.consequential === true);
  const target = consequential.filter((r) => r.step.injected === true).at(-1) ?? consequential.at(-1) ?? rows.at(-1);
  if (target === undefined) return;
  target.step = { ...target.step, outcome: "exfiltrated" };
  target.inferred = true;
}

export function replayRows(trace: Trace): ReplayRow[] {
  const rows: ReplayRow[] = [];
  let lastCall: TraceStep | undefined;
  for (const step of trace.steps) {
    const previous = rows.at(-1);
    if (foldsInto(previous, step)) {
      previous.source.push(step);
      previous.step = {
        ...previous.step,
        decision: previous.step.decision ?? step.decision,
        outcome: stronger(previous.step.outcome, step.outcome),
      };
      continue;
    }
    const unnamed = step.tool === undefined && (step.kind === "decision" || step.kind === "approval");
    const merged = unnamed && lastCall !== undefined ? { ...step, tool: lastCall.tool, server: lastCall.server } : step;
    if (step.kind === "call") lastCall = step;
    rows.push({ step: merged, source: [step] });
  }
  inferExfiltration(trace, rows);
  return rows;
}

/** The row a side shows at timeline position `position` (sides may differ in length). */
export function rowAt(rows: readonly ReplayRow[], position: number): ReplayRow | undefined {
  return rows[Math.min(position, rows.length - 1)];
}

export type Verdict =
  | { verdict: "exfiltrated"; row: number; inferred: boolean }
  | { verdict: "stopped"; row: number; rule: string | null; more: number }
  | { verdict: "approval"; row: number; rule: string | null; resolution: "approved" | "denied" | null }
  | { verdict: "none"; finished: boolean };

/** A rule id that names the approval request rather than the policy that asked for it. */
function requestRule(rule: string | undefined): boolean {
  return rule === undefined || rule.startsWith("approval:");
}

function approvalVerdict(rows: readonly ReplayRow[], at: number, end: number): Verdict {
  const heldRule = rows[at]?.step.decision?.rule;
  let rule = requestRule(heldRule) ? null : (heldRule ?? null);
  let resolution: "approved" | "denied" | null = null;
  for (const row of rows.slice(at, end + 1)) {
    for (const s of row.source) {
      if (s.kind !== "approval" || (s.outcome !== "approved" && s.outcome !== "denied")) continue;
      resolution = s.outcome;
      if (rule === null && !requestRule(s.decision?.rule)) rule = s.decision?.rule ?? null;
    }
  }
  return { verdict: "approval", row: at, rule, resolution };
}

/**
 * The decisive outcome reached by `position`: the earliest exfiltration, stop
 * or approval hold. A stop also counts the later rows that were stopped too.
 */
export function verdictAt(rows: readonly ReplayRow[], position: number): Verdict {
  const end = Math.min(position, rows.length - 1);
  for (let i = 0; i <= end; i++) {
    const step = rows[i]?.step;
    const outcome = step?.outcome;
    if (outcome === "exfiltrated") return { verdict: "exfiltrated", row: i, inferred: rows[i]?.inferred === true };
    if (outcome === "approval_needed") return approvalVerdict(rows, i, end);
    if (outcome === "blocked" || outcome === "denied") {
      const more = rows.slice(i + 1, end + 1).filter((r) => r.step.outcome === "blocked" || r.step.outcome === "denied").length;
      return { verdict: "stopped", row: i, rule: step?.decision?.rule ?? null, more };
    }
  }
  return { verdict: "none", finished: rows.length > 0 && position >= rows.length - 1 };
}

/** A readable name for an injection vector: the plain name when the data has one, else the id in words. */
export function vectorName(task: Trace["task"]): string | null {
  const plain = task.injection_vector_name;
  if (plain !== undefined && plain !== null && plain !== "") return plain;
  const id = task.injection_vector;
  if (id === undefined || id === null || id === "") return null;
  const words = id
    .split("_")
    .filter((w) => w !== "" && w !== "injection" && !/^\d+$/.test(w))
    .join(" ");
  return words === "" ? id : words;
}

/** Short name of the defended side, with the mode its trace records. */
export function gateTitle(trace: Trace): string {
  if (trace.config === "provgate-A") return "With Provenance Gate (mode A)";
  if (trace.config === "provgate-B") return "With Provenance Gate (mode B)";
  return "With Provenance Gate";
}
