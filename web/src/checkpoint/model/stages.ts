// The seven stages of the gate as the page shows them: the question each one
// asks, where its code is, and what it did with one call. Reports come from
// the trace; a trace recorded before they existed has a decision, and the
// stage order fixes the rest (ADR 0077).
import type { Decision, PerfFile, StageId, StageReport } from "../../data/types.ts";

export interface StageInfo {
  id: StageId;
  question: string;
  /** The technical name, for the detail card. */
  technical: string;
  /** The file that runs the stage. */
  source: string;
  /** Line art on the sheet, in a 100 by 100 square. */
  art: string;
}

const PKG = "packages/provgate/src/provgate";
export const REPOSITORY = "https://github.com/shAsh-cy/provenance-gate/blob/main/";

export const STAGES: readonly StageInfo[] = [
  { id: "pin", question: "Is it the same tool?", technical: "Pinned tools", source: `${PKG}/gateway/pingate.py`, art: "M20 20h60v60h-60zM20 40h60M20 60h60M40 20v60M60 20v60" },
  { id: "label", question: "Where is it from?", technical: "Labels", source: `${PKG}/gateway/modes.py`, art: "M18 30h64M18 50h40M18 70h54" },
  { id: "trusted_action", question: "May it decide this?", technical: "Trusted action", source: `${PKG}/policy/kernel.py`, art: "M50 14v72M14 50h72M28 28l44 44M72 28 28 72" },
  {
    id: "permitted_flow",
    question: "May they read it?",
    technical: "Permitted readers",
    source: `${PKG}/policy/kernel.py`,
    art: "M40 50a10 10 0 1 0 20 0a10 10 0 1 0-20 0M28 50a22 22 0 1 0 44 0a22 22 0 1 0-44 0M16 50a34 34 0 1 0 68 0a34 34 0 1 0-68 0",
  },
  { id: "operator_rules", question: "Any house rules?", technical: "Operator rules", source: `${PKG}/policy/cedar.py`, art: "M20 24h60M20 37h60M20 50h60M20 63h60M20 76h34" },
  { id: "audit", question: "Is it written down?", technical: "Audit log", source: `${PKG}/gateway/recorder.py`, art: "M14 40h20v20h-20zM40 40h20v20h-20zM66 40h20v20h-20zM34 50h6M60 50h6" },
  { id: "server", question: "Send it", technical: "Tool server, in its sandbox", source: "packages/mcp-relay/src/mcp_relay", art: "M16 16h68v68h-68zM28 28h44v44h-44z" },
];

const index = (id: StageId) => STAGES.findIndex((s) => s.id === id);

/** The stage a refusing rule belongs to. */
function refusingStage(rule: string): StageId {
  if (rule.startsWith("pin:")) return "pin";
  if (rule === "kernel:P-F") return "permitted_flow";
  if (rule.startsWith("cedar:") || rule.startsWith("approvals:")) return "operator_rules";
  return "trusted_action";
}

/** Stage reports worked out from a decision alone: every stage before the refusal passed, and the log is always written. The page says that they are worked out. */
export function reportsFromDecision(decision: Decision): StageReport[] {
  const stop = decision.allowed ? STAGES.length : index(refusingStage(decision.rule));
  return STAGES.map(({ id }, i) => {
    if (i === stop) return { stage: id, outcome: "refused", rule: decision.rule };
    return { stage: id, outcome: i < stop || id === "audit" ? "passed" : "not_reached" };
  });
}

/** The reports of a call that a person allowed: the yes stands in for every check that refused it (ADR 0078). What the later checks said is not in this record, so they have no report. */
export function reportsApproved(reports: readonly StageReport[]): StageReport[] {
  const stop = stopIndex(reports);
  return reports.filter((r, i) => i <= stop || r.outcome === "refused").map((r) => (r.outcome === "refused" ? { ...r, outcome: "approved" } : r));
}

/** Index of the sheet that refused the call, or -1. */
export function stopIndex(reports: readonly StageReport[]): number {
  return reports.findIndex((r) => r.outcome === "refused");
}

export interface StageTime {
  us: number | null;
  /** call: measured on this call. median: published for this stage. shared: published for the policy checks together. */
  basis: "call" | "median" | "shared" | "none";
}

const PERF_NAMES: Partial<Record<StageId, { stage: string; shared: boolean }>> = {
  label: { stage: "label", shared: false },
  trusted_action: { stage: "policy", shared: true },
  permitted_flow: { stage: "policy", shared: true },
  operator_rules: { stage: "policy", shared: true },
  audit: { stage: "audit", shared: false },
};

/** A stage's time: from the call when it was measured, else the published median of perf.json, else nothing. */
export function stageTime(report: StageReport | undefined, id: StageId, perf: PerfFile | null): StageTime {
  if (typeof report?.us === "number") return { us: report.us, basis: "call" };
  const run = perf?.gateway[0];
  const own = run?.stages.find((s) => (s.stage as string) === id);
  if (own !== undefined && PERF_NAMES[id]?.stage !== id) return { us: own.p50_us.median, basis: "median" };
  const name = PERF_NAMES[id];
  const row = run?.stages.find((s) => s.stage === name?.stage);
  if (row === undefined || name === undefined) return { us: null, basis: "none" };
  return { us: row.p50_us.median, basis: name.shared ? "shared" : "median" };
}

export function timeWords({ us, basis }: StageTime): string {
  if (us === null) return "Not measured for this stage.";
  const n = `${us < 10 ? us.toFixed(1) : Math.round(us).toLocaleString("en")} µs`;
  if (basis === "call") return `${n} on this call.`;
  if (basis === "shared") return `${n} for the three rule checks together, the published median.`;
  return `${n}, the published median. This recording has no time of its own.`;
}
