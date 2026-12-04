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

export function comparisonFor(comparisons: readonly Comparison[], row: BenchRow, metric: Comparison["metric"]): Comparison | undefined {
  return comparisons.find((c) => c.model === row.model && c.b === row.row && c.metric === metric);
}

export function isGate(row: BenchRow): boolean {
  return row.row.startsWith("provgate");
}
