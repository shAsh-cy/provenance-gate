// Where the sheets of the exploded gate are for a stage of a given size, how
// far it is open and which sheet the reader is looking at. Pure arithmetic in
// CSS pixels, so it can be tested without a browser.

export const SHEETS = 7;
/** Height of the isometric square against its width. */
export const FLATTEN = 0.36;
export const THICKNESS = 9;
/** Room under the open stack for the button that keeps it open. On a phone its hint and the note go below it. */
const FOOT = 74;
const NARROW_FOOT = 102;
/** Half the height of the mark that lies on the refusing sheet, with its ring. */
export const MARK = 10;

export interface Stage {
  width: number;
  height: number;
  /** Side of a sheet before projection. */
  side: number;
  /** Centre line of the stack. */
  cx: number;
  /** Height of the stack from the top sheet to the last, closed and open. */
  closed: number;
  opened: number;
  /** Centre height of the top sheet, closed and open. */
  closedTop: number;
  openedTop: number;
  /** How far above the top sheet a call enters. */
  entry: number;
  /** Left edge of the labels. */
  labelX: number;
  narrow: boolean;
}

/** `step` is the least distance between two sheets: on a phone the label of the refusing one has to fit. */
export function stageFor(width: number, height: number, step = 0): Stage {
  const narrow = width < 560;
  const scale = Math.max(0.7, Math.min(1.12, width / 780, height / 660));
  // The narrowest phones give the room to the words.
  const side = narrow ? width * (width <= 348 ? 0.28 : 0.34) : 236 * scale;
  const half = side * Math.SQRT1_2;
  const cx = narrow ? half + 4 : half + Math.min(80, width * 0.09);
  const flat = half * FLATTEN;
  const top = narrow ? flat + 22 : flat + 32;
  const space = height - top - flat - THICKNESS - (narrow ? NARROW_FOOT : FOOT);
  const closed = Math.min(space, (SHEETS - 1) * Math.max(step, narrow ? 50 : 36 * scale));
  const opened = Math.max(closed, Math.min(space, narrow ? 440 : 500 * scale));
  // A phone shows the gate under the text, so its top sheet stays at the top. Elsewhere the stack opens from its middle.
  const openedTop = narrow ? top : top + (space - opened) / 2;
  const closedTop = narrow ? top : openedTop + (opened - closed) / 2;
  return { width, height, side, cx, closed, opened, closedTop, openedTop, entry: narrow ? 26 : 78, labelX: cx + half + (narrow ? 12 : 34), narrow };
}

/** Centre height of each sheet. `open` is 0 (closed, even steps) to 1 (open); the gaps around `focus` are the widest. */
export function sheetCentres(stage: Stage, open: number, focus: number, out: number[]): void {
  const weights = out;
  let sum = 0;
  for (let i = 0; i < SHEETS - 1; i++) {
    const d = i + 0.5 - focus;
    const w = 1 + Math.max(0, open) * 1.5 * Math.exp((-d * d) / 0.9);
    weights[i] = w;
    sum += w;
  }
  const height = stage.closed + (stage.opened - stage.closed) * open;
  let y = stage.closedTop + (stage.openedTop - stage.closedTop) * open;
  let previous = weights[0] ?? 0;
  out[0] = y;
  for (let i = 1; i < SHEETS; i++) {
    const next = weights[i] ?? 0;
    y += (previous / sum) * height;
    out[i] = y;
    previous = next;
  }
}

/** Give the gap under sheet `stop` at least `need` pixels and take them from the other gaps, so the stack keeps its height. */
export function keepRoom(centres: number[], stop: number, need: number): void {
  const [top, here, next, bottom] = [centres[0] ?? 0, centres[stop] ?? 0, centres[stop + 1] ?? 0, centres[SHEETS - 1] ?? 0];
  const others = bottom - top - (next - here);
  if (stop < 0 || stop >= SHEETS - 1 || next - here >= need || others <= 0) return;
  const share = Math.max(0, bottom - top - need) / others;
  for (let i = 0; i <= stop; i++) centres[i] = top + ((centres[i] ?? 0) - top) * share;
  for (let i = stop + 1; i < SHEETS; i++) centres[i] = bottom - (bottom - (centres[i] ?? 0)) * share;
}

/** Spread the stack at sheet `stop` until the gap under it is `need` pixels, for the buttons of a waiting call. `up` is the share that goes upwards. */
export function makeRoom(centres: number[], stop: number, need: number, up: number): void {
  const extra = need - ((centres[stop + 1] ?? 0) - (centres[stop] ?? 0));
  if (stop < 0 || stop >= SHEETS - 1 || extra <= 0) return;
  for (let i = 0; i < SHEETS; i++) centres[i] = (centres[i] ?? 0) + (i <= stop ? -up : 1 - up) * extra;
}

/**
 * Where a call passes through the sheets, as a share of the way from a
 * sheet's centre (0) to its front corner (1). `front` is the height of that
 * corner under the centre. A nearly closed stack hides the centres, so the
 * line moves forward to the strip that every sheet still shows.
 */
export function passage(centres: readonly number[], end: number, front: number): number {
  let least = Infinity;
  for (let i = 1; i <= end; i++) least = Math.min(least, (centres[i] ?? 0) - (centres[i - 1] ?? 0));
  const down = Math.min(front - MARK, front + THICKNESS + MARK - least);
  return Math.max(0, down / front);
}

/** The sheet under a pointer at `y`: mapped to the stage's height, not to the moving sheets, so it cannot jitter. */
export function focusAt(stage: Stage, y: number): number {
  return Math.max(0, Math.min(SHEETS - 1, ((y - stage.openedTop) / stage.opened) * (SHEETS - 1)));
}

/** Turn of the stack in degrees for a pointer at `x`, at most 17 either way. */
export function turnAt(stage: Stage, x: number): number {
  return Math.max(-17, Math.min(17, (x / stage.width - 0.4) * 34));
}

/**
 * Give the gap under every sheet at least its own need. The room comes from
 * the gaps that have more than they need; when that is not enough, the stack
 * grows downwards.
 */
export function giveRooms(centres: number[], needs: readonly number[]): void {
  const gaps = centres.slice(0, -1).map((y, i) => (centres[i + 1] ?? y) - y);
  const lack = gaps.reduce((sum, gap, i) => sum + Math.max(0, (needs[i] ?? 0) - gap), 0);
  const spare = gaps.reduce((sum, gap, i) => sum + Math.max(0, gap - (needs[i] ?? 0)), 0);
  if (lack <= 0) return;
  const left = Math.max(0, 1 - lack / Math.max(spare, 1e-6));
  gaps.forEach((gap, i) => {
    const need = needs[i] ?? 0;
    centres[i + 1] = (centres[i] ?? 0) + need + Math.max(0, gap - need) * left;
  });
}
