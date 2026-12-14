// Geometry for the benchmark scatter: scales, and label placement. Points near
// the right edge are labelled in a gutter right of the plot, joined by a short
// leader; points far from it are labelled beside the point itself, so no
// leader runs along an axis or over other points. Pure functions, unit tested.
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

/** Points further than this left of the plot's right edge are labelled at the point. */
export const FAR_FROM_GUTTER = 40;
const MARK = 8;
const LINE = 14;
const NAME_CHAR = 7;
const DETAIL_CHAR = 6;

export interface PointSpec {
  x: number;
  y: number;
  name: string;
  detail: string;
}

export interface Box {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

/** Where a point's two label lines go: the name with its baseline at `y`, the detail line under it. */
export interface PointLabel {
  at: "gutter" | "point";
  x: number;
  y: number;
  anchor: "start" | "end";
  /** Dashed line from the point to a gutter label; null for labels at the point. */
  leader: string | null;
  box: Box;
}

function textWidth(spec: PointSpec): number {
  return Math.max(spec.name.length * NAME_CHAR, spec.detail.length * DETAIL_CHAR);
}

export function overlaps(a: Box, b: Box): boolean {
  return a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
}

export const markBox = (p: { x: number; y: number }): Box => ({ x0: p.x - MARK, y0: p.y - MARK, x1: p.x + MARK, y1: p.y + MARK });

/** Candidate spots beside a point, in order: above right, below right, above left, below left. */
function besidePoint(p: PointSpec): PointLabel[] {
  const w = textWidth(p);
  const right = { x: p.x + 10, anchor: "start" as const, x0: p.x + 10, x1: p.x + 10 + w };
  const left = { x: p.x - 10, anchor: "end" as const, x0: p.x - 10 - w, x1: p.x - 10 };
  const above = { y: p.y - 10 - LINE, y0: p.y - 10 - LINE - 12, y1: p.y - 6 };
  const below = { y: p.y + 10 + 12, y0: p.y + 6, y1: p.y + 10 + 12 + LINE };
  const spots: [typeof right | typeof left, typeof above][] = [
    [right, above],
    [right, below],
    [left, above],
    [left, below],
  ];
  return spots.map(([h, v]) => ({
    at: "point" as const,
    x: h.x,
    y: v.y,
    anchor: h.anchor,
    leader: null,
    box: { x0: h.x0, y0: v.y0, x1: h.x1, y1: v.y1 },
  }));
}

/**
 * Label every point without ambiguity. Points within FAR_FROM_GUTTER of the
 * plot's right edge get a gutter label (stacked by placeLabels) and a leader
 * that crosses only that strip. Every other point is labelled beside itself,
 * at the earliest candidate spot that stays inside the plot and clear of every
 * mark and of the labels placed so far; if none is clear, above and to the right.
 */
export function layoutLabels(points: readonly PointSpec[]): PointLabel[] {
  const edge = sx(1) - FAR_FROM_GUTTER;
  const gutter = points.map((p, i) => ({ p, i })).filter(({ p }) => p.x >= edge);
  const gutterYs = placeLabels(gutter.map(({ p }) => p.y));
  const out = new Array<PointLabel>(points.length);
  gutter.forEach(({ p, i }, k) => {
    const y = gutterYs[k] ?? p.y;
    out[i] = {
      at: "gutter",
      x: GUTTER_X,
      y,
      anchor: "start",
      leader: `M ${p.x + 8} ${p.y} L ${GUTTER_X - 20} ${p.y} L ${GUTTER_X - 6} ${y - 4}`,
      box: { x0: GUTTER_X, y0: y - 12, x1: GUTTER_X + textWidth(p), y1: y + LINE },
    };
  });
  const marks = points.map(markBox);
  const plot: Box = { x0: CHART.left, y0: CHART.top - 16, x1: GUTTER_X - 8, y1: CHART.height - CHART.bottom };
  const placed: Box[] = [];
  points.forEach((p, i) => {
    if (p.x >= edge) return;
    const spots = besidePoint(p);
    const inside = (b: Box) => b.x0 >= plot.x0 && b.x1 <= plot.x1 && b.y0 >= plot.y0 && b.y1 <= plot.y1;
    const clear = spots.find((s) => inside(s.box) && !marks.some((m) => overlaps(s.box, m)) && !placed.some((b) => overlaps(s.box, b)));
    const spot = clear ?? spots[0];
    if (spot === undefined) return;
    placed.push(spot.box);
    out[i] = spot;
  });
  return out;
}

export function pct(rate: number | null): string {
  return rate === null ? "n/a" : `${(rate * 100).toFixed(0)}%`;
}

// Interval bounds are rounded outward, never inward: the lower bound down, the upper bound up.
// The tolerance keeps a bound that is a whole percentage up to float error (0, 1) where it is.
const OUTWARD_TOLERANCE = 1e-9;

export function pctLow(bound: number | null): string {
  return bound === null ? "n/a" : `${Math.floor(bound * 100 + OUTWARD_TOLERANCE)}%`;
}

export function pctHigh(bound: number | null): string {
  return bound === null ? "n/a" : `${Math.ceil(bound * 100 - OUTWARD_TOLERANCE)}%`;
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
