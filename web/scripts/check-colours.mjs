// Checks the colours of src/styles/palette.css, which both interfaces use.
// Every text colour must reach WCAG AA (4.5 to 1) on the page, on a surface,
// on each tint text sits on, and at the strongest point of every background
// glow. The three origin colours must stay apart for people with deuteranopia
// and protanopia. Run: node scripts/check-colours.mjs
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const PALETTE = join(dirname(fileURLToPath(import.meta.url)), "../src/styles/palette.css");
const AA = 4.5;
/**
 * Smallest OKLab distance between two origin colours: 2.5 times the 0.02 an eye can just tell apart.
 * The closest pair of the brief's palette is violet and pink in the dark theme (0.06 with
 * protanopia), so colour alone is never enough there: every origin also has a shape and a word.
 */
const APART = 0.05;
const TEXT = ["text", "text-2", "user", "tool", "untrusted", "done"];
const FIELDS = ["trusted-a", "trusted-b", "untrusted-a", "untrusted-b"];
/** Tints made with color-mix in the stylesheets: a colour, its share, what is under it. */
const TINTS = [
  ["user", 0.09, "surface"],
  ["untrusted", 0.08, "base"],
];
const ORIGINS = ["user", "tool", "untrusted"];
/** Machado, Oliveira and Fernandes 2009, severity 1, for linear RGB. */
const SIGHT = {
  "full colour": [1, 0, 0, 0, 1, 0, 0, 0, 1],
  protanopia: [0.152286, 1.052583, -0.204868, 0.114503, 0.786281, 0.099216, -0.003882, -0.048116, 1.051998],
  deuteranopia: [0.367322, 0.860646, -0.227968, 0.280085, 0.672501, 0.047413, -0.01182, 0.04294, 0.968881],
};

const hex = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
const linear = (rgb) => rgb.map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
const luminance = ([r, g, b]) => 0.2126 * r + 0.7152 * g + 0.0722 * b;

function oklab([r, g, b]) {
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s, 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s];
}

function fromOklab([L, a, b]) {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s, -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s];
}

const mix = (top, share, under) => {
  const a = oklab(top);
  const b = oklab(under);
  return fromOklab(a.map((v, i) => v * share + b[i] * (1 - share)));
};

export function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/** The two themes of the palette as linear colours. */
export function themes(css) {
  const read = (block) => Object.fromEntries([...block.matchAll(/--pg-([\w-]+):\s*(#[0-9a-f]{6})/g)].map(([, name, value]) => [name, linear(hex(value))]));
  const at = css.indexOf(':root[data-theme="dark"]');
  const light = read(css.slice(0, at));
  return { light, dark: { ...light, ...read(css.slice(at)) } };
}

/** Every pair that is measured, with its value and its limit. */
export function measure(css) {
  const rows = [];
  for (const [theme, c] of Object.entries(themes(css))) {
    const grounds = Object.fromEntries(["base", "surface", ...FIELDS].map((name) => [name, c[name]]));
    for (const [top, share, under] of TINTS) grounds[`${under} with ${share * 100}% ${top}`] = mix(c[top], share, c[under]);
    for (const text of TEXT) {
      for (const [ground, colour] of Object.entries(grounds)) rows.push({ what: `${theme}: ${text} on ${ground}`, value: contrast(c[text], colour), least: AA });
    }
    for (const [sight, m] of Object.entries(SIGHT)) {
      const seen = (name) => oklab([0, 3, 6].map((r) => Math.max(0, m[r] * c[name][0] + m[r + 1] * c[name][1] + m[r + 2] * c[name][2])));
      for (const [a, b] of [[0, 1], [0, 2], [1, 2]].map((p) => p.map((i) => ORIGINS[i]))) {
        const [p, q] = [seen(a), seen(b)];
        rows.push({ what: `${theme}: ${a} against ${b}, ${sight}`, value: Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]), least: APART });
      }
    }
  }
  return rows;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const rows = measure(readFileSync(PALETTE, "utf-8"));
  const failed = rows.filter((r) => r.value < r.least);
  for (const r of rows.toSorted((a, b) => a.value / a.least - b.value / b.least).slice(0, 12)) console.log(`${r.value < r.least ? "FAIL" : "ok  "} ${r.what}: ${r.value.toFixed(2)} (at least ${r.least})`);
  console.log(`${rows.length} pairs checked, ${failed.length} below the limit; the 12 closest to it are listed.`);
  if (failed.length > 0) process.exit(1);
}
