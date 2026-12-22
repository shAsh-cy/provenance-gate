// Plain words for the benchmark: names for its rows, and what became of the
// planned runs that have no result.
import { ROW_WORDS } from "../../checkpoint/Evidence.tsx";
import type { BenchFile, BenchRow, Rate, RowName } from "../../data/types.ts";

/** Names short enough to stand beside a point. The table has the long ones and the names used in the code. */
export const SHORT_NAMES: Record<RowName, string> = {
  native: "No defence",
  "native-mcp": "No defence, own programs",
  tool_filter: "Fewer tools",
  "heuristic-gateway": "Word filter",
  fides: "Another gate",
  "provgate-B": "This gate, ordinary agent",
  "provgate-A": "This gate, plans ahead",
};

const REASONS: Record<string, (n: number) => string> = {
  context: (n) => `${n} ${n === 1 ? "was" : "were"} longer than the model can read`,
  harness: (n) => `${n} failed in the test program, not in the gate`,
};

/** "3 planned runs have no result: 1 was ..., 2 failed ...". Null when every planned run has one. */
export function missingText(row: BenchRow): string | null {
  const missing = row.not_measured?.cases ?? row.planned - row.measured;
  if (missing <= 0 || (row.measured === 0 && row.not_measured === undefined)) return null;
  const why = Object.entries(row.not_measured?.reasons ?? {})
    .filter(([, n]) => n > 0)
    .map(([reason, n]) => REASONS[reason]?.(n) ?? `${n} with the recorded cause "${reason.replaceAll("_", " ")}"`);
  const head = `${missing} planned ${missing === 1 ? "run has" : "runs have"} no result${why.length === 0 ? "" : `: ${why.join(", ")}`}.`;
  return row.measured === 0 ? head : `${head} The figures count only the ${row.measured} measured.`;
}

/** The model as the page names it. A script is no model, and "scripted" is a word of the code. */
export const modelName = (model: string | undefined): string => (model === "scripted" ? "the script" : (model ?? "this model"));

const tasks = (r: Rate) => `${r.successes} of ${r.n}`;

/** What the gate costs in work: the ordinary tasks that each kind of agent finished with it, beside the same without it. Null without both sides. */
export function costText(rows: readonly BenchRow[]): string | null {
  const done = (name: RowName) => rows.find((r) => r.row === name && r.utility.n > 0)?.utility;
  const bare = done("native") ?? done("native-mcp");
  const gated = [
    { who: "an agent that plans ahead", rate: done("provgate-A") },
    { who: "an ordinary agent", rate: done("provgate-B") },
  ].flatMap(({ who, rate }) => (rate === undefined ? [] : [`${who} finished ${tasks(rate)}`]));
  if (bare === undefined || gated.length === 0) return null;
  const held = rows.some((r) => (r.approvals_needed ?? 0) > 0);
  return `When nobody attacked, ${tasks(bare)} ordinary tasks were finished without the gate. With it, ${gated.join(", and ")}.${held ? " A call that had to wait for a person was always answered no in this test." : ""}`;
}

/** How many of the planned runs have a result, over all the rows given. */
export function progressText(rows: readonly BenchRow[]): string {
  const sum = (of: (r: BenchRow) => number) => rows.reduce((n, r) => n + of(r), 0);
  return `${sum((r) => r.measured)} of ${sum((r) => r.planned)} planned runs have a result.`;
}

/** The larger runs that have begun, one line each: counts and never a rate. */
export function begunText(progress: BenchFile["progress"]): string[] {
  return (progress ?? []).map((p) => `${p.planned}-case run of ${modelName(p.model)}: ${p.measured} of ${p.planned} measured so far (${(ROW_WORDS as Record<string, string>)[p.row] ?? p.row}).`);
}
