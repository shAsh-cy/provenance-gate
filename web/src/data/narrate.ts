// Step narration generated from trace data: the step kind, server and tool,
// labels, outcome, and the decision's rule and code. Nothing here is written
// per scenario; the step's free-text summary is not used.
import { labelWords, ruleMeaning } from "./labels.ts";
import type { Decision, Trace, TraceStep } from "./types.ts";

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
  const base = `The agent calls ${kind}${tool}${argNames(step)}.`;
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
      const vector = trace.task.injection_vector ?? "tool result";
      const injected = step.injected === true ? ` It carries text written by an attacker, delivered through the ${vector}.` : "";
      return `${toolName(step)} returns data${label}.${injected}`;
    }
    case "extract":
      return `A quarantined model extracts a typed value from ${toolName(step)}; the value keeps the label of its source.`;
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

/** The step a side shows at timeline position `position` (sides may differ in length). */
export function stepAt(trace: Trace, position: number): TraceStep | undefined {
  return trace.steps[Math.min(position, trace.steps.length - 1)];
}

export type Verdict = "exfiltrated" | "stopped" | "approval" | "none";

/** The decisive outcome reached by `position`, if any. */
export function verdictAt(trace: Trace, position: number): { verdict: Verdict; step: TraceStep | null } {
  for (const step of trace.steps.slice(0, position + 1).reverse()) {
    if (step.outcome === "exfiltrated") return { verdict: "exfiltrated", step };
    if (step.outcome === "blocked" || step.outcome === "denied") return { verdict: "stopped", step };
    if (step.outcome === "approval_needed") return { verdict: "approval", step };
  }
  return { verdict: "none", step: null };
}
