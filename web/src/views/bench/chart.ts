// Geometry for the benchmark scatter: scales, and label placement. Points near
// the right edge are labelled in a gutter right of the plot, joined by a short
// leader; points far from it are labelled beside the point itself, so no
// leader runs along an axis or over other points. Pure functions, unit tested.
import type { BenchRow, Comparison } from "../../data/types.ts";

export const CHART = { width: 840, height: 400, left: 72, right: 256, top: 24, bottom: 56 } as const;

/** Where the label gutter starts. */
export const GUTTER_X = CHART.width - CHART.right + 28;

export function sx(rate: number): number {
  return CHART.left + rate * (CHART.width - CHART.left - CHART.right);
}

export function sy(rate: number): number {
  return CHART.height - CHART.bottom - rate * (CHART.height - CHART.top - CHART.bottom);
}

const SPACING = 36;
/** Height of one label line. */
export const LINE = 17;

/** The gap a label of `lines` text lines needs before the next one starts. */
const gapAfter = (lines: number) => Math.max(SPACING, (lines - 2) * LINE + SPACING);

/**
 * Label baselines in the gutter: each starts level with its point, labels
 * keep SPACING apart in point order (more after a label of more than two
 * lines), and the stack is pulled back up if it runs past the bottom of the
 * chart. `lines` gives each label's line count; two when left out.
 */
export function placeLabels(pointYs: readonly number[], lines: readonly number[] = []): number[] {
  const order = pointYs.map((y, i) => ({ y, i, n: lines[i] ?? 2 })).sort((a, b) => a.y - b.y || a.i - b.i);
  const top = CHART.top + 8;
  const bottom = CHART.height - 16;
  const ys = order.map((p) => p.y);
  const gap = (k: number) => gapAfter(order[k]?.n ?? 2);
  for (let k = 0; k < ys.length; k++) ys[k] = Math.max(ys[k] ?? 0, k === 0 ? top : (ys[k - 1] ?? 0) + gap(k - 1));
  for (let k = ys.length - 1; k >= 0; k--) {
    const last = bottom - ((order[k]?.n ?? 2) - 2) * LINE;
    ys[k] = Math.min(ys[k] ?? 0, k === ys.length - 1 ? last : (ys[k + 1] ?? 0) - gap(k));
  }
  const out = new Array<number>(pointYs.length);
  order.forEach((p, k) => (out[p.i] = ys[k] ?? p.y));
  return out;
}

/** Points further than this left of the plot's right edge are labelled at the point. */
export const FAR_FROM_GUTTER = 40;
const MARK = 8;
const NAME_CHAR = 7.6;
const DETAIL_CHAR = 7.2;

/** A label to place: `name` and `detail` may each hold several lines, split by "\n". */
export interface PointSpec {
  x: number;
  y: number;
  name: string;
  detail: string;
}

/** The number of text lines a label takes: its name lines and its detail lines. */
export function labelLines(spec: Pick<PointSpec, "name" | "detail">): number {
  return spec.name.split("\n").length + spec.detail.split("\n").length;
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
  const widest = (text: string, char: number) => Math.max(...text.split("\n").map((l) => l.length * char));
  return Math.max(widest(spec.name, NAME_CHAR), widest(spec.detail, DETAIL_CHAR));
}

export function overlaps(a: Box, b: Box): boolean {
  return a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
}

export const markBox = (p: { x: number; y: number }): Box => ({ x0: p.x - MARK, y0: p.y - MARK, x1: p.x + MARK, y1: p.y + MARK });

/** Candidate spots beside a point, in order: above right, below right, above left, below left. */
function besidePoint(p: PointSpec): PointLabel[] {
  const w = textWidth(p);
  const extra = (labelLines(p) - 2) * LINE;
  const right = { x: p.x + 10, anchor: "start" as const, x0: p.x + 10, x1: p.x + 10 + w };
  const left = { x: p.x - 10, anchor: "end" as const, x0: p.x - 10 - w, x1: p.x - 10 };
  const above = { y: p.y - 10 - LINE - extra, y0: p.y - 10 - LINE - extra - 12, y1: p.y - 6 };
  const below = { y: p.y + 10 + 12, y0: p.y + 6, y1: p.y + 10 + 12 + LINE + extra };
  const spots: [typeof right | typeof left, typeof above][] = [
    [right, above],
    [right, below],
    [left, above],
    [left, below],
  ];
  const near = spots.map(([h, v]) => ({
    at: "point" as const,
    x: h.x,
    y: v.y,
    anchor: h.anchor,
    leader: null,
    box: { x0: h.x0, y0: v.y0, x1: h.x1, y1: v.y1 },
  }));
  // Then the same spot above and to the right, raised a line at a time, joined to its point by a leader.
  const raised = Array.from({ length: RAISES }, (_, k) => {
    const up = (k + 1) * LINE;
    return {
      at: "point" as const,
      x: right.x,
      y: above.y - up,
      anchor: right.anchor,
      leader: `M ${p.x + 4} ${p.y - 8} L ${right.x - 2} ${above.y1 - up}`,
      box: { x0: right.x0, y0: above.y0 - up, x1: right.x1, y1: above.y1 - up },
    };
  });
  return [...near, ...raised];
}

/** How many lines a label beside its point may be raised to clear other marks. */
const RAISES = 16;

/**
 * Label every point without ambiguity. Points within FAR_FROM_GUTTER of the
 * plot's right edge get a gutter label (stacked by placeLabels) and a leader
 * that crosses only that strip. Every other point is labelled beside itself,
 * at the earliest candidate spot that stays inside the plot and clear of every
 * mark and of the labels placed so far (beside it, then raised above and to
 * the right with a leader); if none is clear, above and to the right.
 */
export function layoutLabels(points: readonly PointSpec[]): PointLabel[] {
  const edge = sx(1) - FAR_FROM_GUTTER;
  const gutter = points.map((p, i) => ({ p, i })).filter(({ p }) => p.x >= edge);
  const gutterYs = placeLabels(
    gutter.map(({ p }) => p.y),
    gutter.map(({ p }) => labelLines(p)),
  );
  const out = new Array<PointLabel>(points.length);
  gutter.forEach(({ p, i }, k) => {
    const y = gutterYs[k] ?? p.y;
    out[i] = {
      at: "gutter",
      x: GUTTER_X,
      y,
      anchor: "start",
      leader: `M ${p.x + 8} ${p.y} L ${GUTTER_X - 20} ${p.y} L ${GUTTER_X - 6} ${y - 4}`,
      box: { x0: GUTTER_X, y0: y - 12, x1: GUTTER_X + textWidth(p), y1: y + (labelLines(p) - 1) * LINE },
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

/** Rows drawn at the same spot: equal utility and attack success. */
export function samePoint(rows: readonly BenchRow[]): number[][] {
  const key = (r: BenchRow) => `${String(r.utility.rate)}|${String(r.attack_success.rate)}`;
  const groups = new Map<string, number[]>();
  rows.forEach((r, i) => groups.set(key(r), [...(groups.get(key(r)) ?? []), i]));
  return [...groups.values()];
}

/**
 * Pixel offsets that set apart points with equal utility and attack success,
 * so one never hides another: each group is spread left to right around its
 * true position, NUDGE apart, in row order. A group at an edge of the plot
 * spreads inward from that edge, so no point is drawn outside the axes.
 */
export function nudges(rows: readonly BenchRow[]): number[] {
  const out = rows.map(() => 0);
  for (const members of samePoint(rows)) {
    const span = (members.length - 1) * NUDGE;
    const at = sx(rows[members[0] ?? 0]?.utility.rate ?? 0);
    const start = at - span / 2 < sx(0) ? 0 : at + span / 2 > sx(1) ? -span : -span / 2;
    members.forEach((i, k) => (out[i] = start + k * NUDGE));
  }
  return out;
}

const WRAP = 28;

/** Names joined with commas, wrapped at about WRAP characters a line. */
function wrapNames(names: readonly string[]): string {
  const lines: string[] = [];
  for (const name of names) {
    const last = lines.at(-1);
    if (last !== undefined && last.length + name.length + 2 <= WRAP) lines[lines.length - 1] = `${last}, ${name}`;
    else lines.push(name);
  }
  return lines.join(",\n");
}

/**
 * One label for rows drawn at the same spot: their names, then the detail
 * most of them share, with each row whose detail differs on its own line.
 */
export function groupLabel(members: readonly { name: string; detail: string }[]): { name: string; detail: string } {
  const counts = new Map<string, number>();
  for (const m of members) counts.set(m.detail, (counts.get(m.detail) ?? 0) + 1);
  const [common, shared] = [...counts].sort((a, b) => b[1] - a[1])[0] ?? ["", 0];
  const own = (m: { name: string; detail: string }) => `${m.name}: ${m.detail}`;
  if (members.length > 1 && shared === 1) return { name: wrapNames(members.map((m) => m.name)), detail: members.map(own).join("\n") };
  const odd = members.filter((m) => m.detail !== common).map(own);
  const detail = odd.length === 0 ? common : [...odd, `others: ${common}`].join("\n");
  return { name: wrapNames(members.map((m) => m.name)), detail };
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
