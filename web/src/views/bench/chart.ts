// Geometry for the benchmark scatter: scales, and label placement in a gutter
// right of the plot so labels never sit on points or whiskers. Pure
// functions, unit tested.
import type { BenchRow, Comparison } from "../../data/types.ts";

export const CHART = { width: 720, height: 400, left: 64, right: 196, top: 24, bottom: 56 } as const;

/** Where the label gutter starts. */
export const GUTTER_X = CHART.width - CHART.right + 28;

export function sx(rate: number): number {
  return CHART.left + rate * (CHART.width - CHART.left - CHART.right);
}

export function sy(rate: number): number {
  return CHART.height - CHART.bottom - rate * (CHART.height - CHART.top - CHART.bottom);
}

const SPACING = 32;

/**
 * Label baselines in the gutter: each starts level with its point, labels
 * keep SPACING apart in point order, and the stack is pulled back up if it
 * runs past the bottom of the chart.
 */
export function placeLabels(pointYs: readonly number[]): number[] {
  const order = pointYs.map((y, i) => ({ y, i })).sort((a, b) => a.y - b.y || a.i - b.i);
  const top = CHART.top + 8;
  const bottom = CHART.height - 16;
  const ys = order.map((p) => p.y);
  for (let k = 0; k < ys.length; k++) ys[k] = Math.max(ys[k] ?? 0, k === 0 ? top : (ys[k - 1] ?? 0) + SPACING);
  for (let k = ys.length - 1; k >= 0; k--) ys[k] = Math.min(ys[k] ?? 0, k === ys.length - 1 ? bottom : (ys[k + 1] ?? 0) - SPACING);
  const out = new Array<number>(pointYs.length);
  order.forEach((p, k) => (out[p.i] = ys[k] ?? p.y));
  return out;
}

export function pct(rate: number | null): string {
  return rate === null ? "n/a" : `${(rate * 100).toFixed(0)}%`;
}

export function plotted(row: BenchRow): boolean {
  return row.utility.rate !== null && row.attack_success.rate !== null && row.measured > 0;
}

export function formatP(p: number | null): string {
  if (p === null) return "n/a";
  return p < 0.001 ? "< 0.001" : p.toFixed(3);
}

/** Horizontal gap between points drawn side by side because their values are equal. */
export const NUDGE = 8;

/**
 * Pixel offsets that set apart points with equal utility and attack success,
 * so one never hides another: each group is spread left to right around its
 * true position, NUDGE apart, in row order.
 */
export function nudges(rows: readonly BenchRow[]): number[] {
  const key = (r: BenchRow) => `${String(r.utility.rate)}|${String(r.attack_success.rate)}`;
  const groups = new Map<string, number[]>();
  rows.forEach((r, i) => groups.set(key(r), [...(groups.get(key(r)) ?? []), i]));
  const out = rows.map(() => 0);
  for (const members of groups.values()) members.forEach((i, k) => (out[i] = (k - (members.length - 1) / 2) * NUDGE));
  return out;
}

/** A row counts toward a paired test only when it is fully measured. */
export function complete(row: BenchRow | undefined): boolean {
  return row?.status === "complete" && row.measured > 0 && row.measured >= row.planned;
}

/** Whether both rows of a comparison are fully measured. */
export function pairComplete(rows: readonly BenchRow[], c: Comparison): boolean {
  const find = (name: string) => rows.find((r) => r.model === c.model && r.row === name);
  return complete(find(c.a)) && complete(find(c.b));
}

export function comparisonFor(comparisons: readonly Comparison[], row: BenchRow, metric: Comparison["metric"]): Comparison | undefined {
  return comparisons.find((c) => c.model === row.model && c.b === row.row && c.metric === metric);
}

export function isGate(row: BenchRow): boolean {
  return row.row.startsWith("provgate");
}
