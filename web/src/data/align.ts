// Side-by-side alignment of the replay: rows for the same tool call on both
// sides share a line, and steps only the interpreter takes (plan, extract)
// get a compact line with a spacer on the other side. Also picks the defended
// side for the selected mode. Reads only trace data.
import { replayRows, type ReplayRow } from "./narrate.ts";
import type { ModeASide, Scenario, StepKind, Trace } from "./types.ts";

export type ReplayMode = "A" | "B";

/** Steps the reference interpreter takes without a tool call. */
const INTERPRETER: ReadonlySet<StepKind> = new Set(["plan", "extract"]);

export function interpreterOnly(row: ReplayRow): boolean {
  return INTERPRETER.has(row.step.kind);
}

/** The defended side shown for `mode`: mode A when the scenario has a mode A run and it is asked for. */
export function defendedSide(scenario: Scenario, mode: ReplayMode): { trace: Trace; modeA: ModeASide | null } {
  if (mode === "A" && scenario.mode_a !== undefined) return { trace: scenario.mode_a.trace, modeA: scenario.mode_a };
  return { trace: scenario.right, modeA: null };
}

interface Unit {
  key: string;
  rows: ReplayRow[];
}

/** The key two units must share to sit on the same lines; unique for rows that never pair. */
function unitKey(row: ReplayRow, unique: string): string {
  const { kind, tool } = row.step;
  if (kind === "user") return "user";
  if (kind === "answer" || kind === "error") return "end";
  if (kind === "call" || kind === "result") return `${kind}:${tool ?? ""}`;
  return unique;
}

/** Rows that belong to the call before them: its result, check or approval. */
const FOLLOWERS: ReadonlySet<StepKind> = new Set(["result", "decision", "approval"]);

/** Group a side's rows: a call with the result, check or approval rows that follow it. */
export function units(rows: readonly ReplayRow[], side: string): Unit[] {
  const out: Unit[] = [];
  rows.forEach((row, i) => {
    const last = out.at(-1);
    const head = last?.rows[0]?.step;
    const tool = row.step.tool;
    if (last !== undefined && head?.kind === "call" && FOLLOWERS.has(row.step.kind) && (tool === undefined || tool === head.tool)) {
      last.rows.push(row);
      return;
    }
    out.push({ key: unitKey(row, `only:${side}:${String(i)}`), rows: [row] });
  });
  return out;
}

/** Longest common subsequence of unit keys, as index pairs in order. */
function matches(a: readonly Unit[], b: readonly Unit[]): [number, number][] {
  const n = a.length;
  const m = b.length;
  const table: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      const row = table[i] ?? [];
      row[j] = a[i]?.key === b[j]?.key ? (table[i + 1]?.[j + 1] ?? 0) + 1 : Math.max(table[i + 1]?.[j] ?? 0, row[j + 1] ?? 0);
    }
  }
  const pairs: [number, number][] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i]?.key === b[j]?.key) {
      pairs.push([i, j]);
      i++;
      j++;
    } else if ((table[i + 1]?.[j] ?? 0) >= (table[i]?.[j + 1] ?? 0)) i++;
    else j++;
  }
  return pairs;
}

/** One line of the aligned replay: a row on either side or a spacer (null). */
export interface AlignedRow {
  left: ReplayRow | null;
  right: ReplayRow | null;
  /** An interpreter-only line: drawn compact on both sides. */
  compact: boolean;
}

function line(left: ReplayRow | null, right: ReplayRow | null): AlignedRow {
  const compact = (left === null || interpreterOnly(left)) && (right === null || interpreterOnly(right));
  return { left, right, compact };
}

function pushUnits(out: AlignedRow[], left: readonly Unit[], right: readonly Unit[]): void {
  for (const unit of left) for (const row of unit.rows) out.push(line(row, null));
  for (const unit of right) for (const row of unit.rows) out.push(line(null, row));
}

/** Align two row lists: matched calls share lines, everything else gets a spacer opposite. */
export function alignRows(left: readonly ReplayRow[], right: readonly ReplayRow[]): AlignedRow[] {
  const a = units(left, "left");
  const b = units(right, "right");
  const out: AlignedRow[] = [];
  let i = 0;
  let j = 0;
  for (const [mi, mj] of matches(a, b)) {
    pushUnits(out, a.slice(i, mi), b.slice(j, mj));
    const l = a[mi]?.rows ?? [];
    const r = b[mj]?.rows ?? [];
    for (let k = 0; k < Math.max(l.length, r.length); k++) out.push(line(l[k] ?? null, r[k] ?? null));
    i = mi + 1;
    j = mj + 1;
  }
  pushUnits(out, a.slice(i), b.slice(j));
  return out;
}

/** The aligned replay of a scenario in `mode`. */
export function alignedReplay(scenario: Scenario, mode: ReplayMode): AlignedRow[] {
  return alignRows(replayRows(scenario.left), replayRows(defendedSide(scenario, mode).trace));
}

/**
 * Index into a side's own rows of the row current at aligned position
 * `position`: the last real row at or before it, or -1 when the side has
 * none yet.
 */
export function sideIndex(aligned: readonly AlignedRow[], side: "left" | "right", position: number): number {
  let index = -1;
  for (let p = 0; p <= Math.min(position, aligned.length - 1); p++) if (aligned[p]?.[side] != null) index++;
  return index;
}
