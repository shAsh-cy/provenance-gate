// WCAG AA contrast for every text/background token pair, in both themes.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const read = (name: string) => readFileSync(join(process.cwd(), "src", "styles", name), "utf8");
const tokens = read("tokens.css");
const palette = read("palette.css");

function block(selector: string, css = tokens): Record<string, string> {
  const start = css.indexOf(`${selector} {`);
  const body = css.slice(start, css.indexOf("\n}", start));
  const vars: Record<string, string> = {};
  for (const m of body.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-f]{6});/g)) {
    const [, name, value] = m;
    if (name !== undefined && value !== undefined) vars[name] = value;
  }
  return vars;
}

function luminance(hex: string): number {
  const channels = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const [r = 0, g = 0, b = 0] = channels.map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

const light = block(":root");
const dark = { ...light, ...block(':root[data-theme="dark"]') };

// [foreground, background, minimum ratio]
const PAIRS: [string, string, number][] = [
  ["text", "bg", 4.5],
  ["text", "surface", 4.5],
  ["text", "surface-2", 4.5],
  ["text-muted", "surface", 4.5],
  ["text-muted", "bg", 4.5],
  ["text-muted", "surface-2", 4.5],
  ["accent", "surface", 4.5],
  ["accent", "bg", 4.5],
  ["on-accent", "accent", 4.5],
  ["disabled-fg", "disabled-bg", 4.5],
  ["ok", "ok-bg", 4.5],
  ["danger", "danger-bg", 4.5],
  ["warn", "warn-bg", 4.5],
  ["danger", "surface", 4.5],
  ["int-user", "int-user-bg", 4.5],
  ["int-tool", "int-tool-bg", 4.5],
  ["int-untrusted", "int-untrusted-bg", 4.5],
  ["int-user", "surface", 4.5],
  ["int-tool", "surface", 4.5],
  ["int-untrusted", "surface", 4.5],
  ["focus", "bg", 3],
  ["border-strong", "surface", 3],
  ["surface", "text", 4.5],
];

describe.each([
  ["light", light],
  ["dark", dark],
])("%s theme", (_name, theme) => {
  it.each(PAIRS)("%s on %s meets %s:1", (fg, bg, min) => {
    const f = theme[fg];
    const b = theme[bg];
    expect(f, fg).toBeDefined();
    expect(b, bg).toBeDefined();
    expect(contrast(f ?? "", b ?? "")).toBeGreaterThanOrEqual(min);
  });
});

// The Minimal names repeat hues of the shared palette. They must not drift apart.
const SAME: Record<string, string> = { bg: "pg-base", surface: "pg-surface", text: "pg-text", "text-muted": "pg-text-2", border: "pg-rule", ok: "pg-done", "int-user": "pg-user", "int-tool": "pg-tool", "int-untrusted": "pg-untrusted", danger: "pg-untrusted", focus: "pg-user" };

it.each([":root", ':root[data-theme="dark"]'])("%s uses the shared palette", (selector) => {
  const [own, shared] = [block(selector), block(selector, palette)];
  for (const [name, source] of Object.entries(SAME)) {
    expect(own[name], name).toBeDefined();
    expect(own[name], name).toBe(shared[source]);
  }
});
