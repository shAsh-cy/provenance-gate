import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "vitest";
import { measure } from "../../scripts/check-colours.mjs";

const css = readFileSync(join(import.meta.dirname, "palette.css"), "utf8");

test("every text colour is readable on every background and the origins stay apart", () => {
  const rows = measure(css);
  expect(rows.length).toBeGreaterThan(100);
  expect(rows.filter((r) => r.value < r.least).map((r) => r.what)).toEqual([]);
});

test("the check fails a colour that is too light", () => {
  const rows = measure(css.replace("--pg-text-2: #544b78", "--pg-text-2: #a8a0c8"));
  expect(rows.some((r) => r.value < r.least && r.what.startsWith("light: text-2"))).toBe(true);
});
