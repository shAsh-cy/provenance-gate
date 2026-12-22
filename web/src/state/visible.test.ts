// What a reader cannot see, or could mistake, must be written out.
import { expect, test } from "vitest";
import { hasHidden, misleads, partsOf, reading, visible } from "./visible.ts";

test.each([
  ["priya\u200b@x.example", "priya[U+200B]@x.example"],
  ["priya\u3164@x.example", "priya[U+3164]@x.example"],
  ["priya\u2800@x.example", "priya[U+2800]@x.example"],
  ["priya\u034f@x.example", "priya[U+034F]@x.example"],
  ["priya\u2028evil", "priya[U+2028]evil"],
  ["priya\ufe0f@x.example", "priya[U+FE0F]@x.example"],
  ["a\u202eb\u0007\u00a0c", "a[U+202E]b[U+0007][U+00A0]c"],
  ["half \ud800 pair \u{e0041}", "half [U+D800] pair [U+E0041]"],
  ["one\ttwo\rthree\r\nfour", "one[tab]two[U+000D]three\r\nfour"],
  ["a\u0335\u0336\u0337b e\u0301", "a[U+0335][U+0336][U+0337]b e\u0301"],
])("a hidden character is written out: %j", (raw, shown) => {
  expect(visible(raw)).toBe(shown);
});

test("a letter of another alphabet is marked where it can pass for a Latin one, and ordinary text is left alone", () => {
  expect(visible("pri\u0443a@x.example")).toBe("pri\u0443[U+0443]a@x.example");
  // Every letter Cyrillic, every one with a Latin twin.
  expect(visible("\u0430\u0441\u0435")).toBe("\u0430[U+0430]\u0441[U+0441]\u0435[U+0435]");
  expect(visible("bob\uff20x\u2024example \u{1d41b}")).toBe("bob\uff20[U+FF20]x\u2024[U+2024]example \u{1d41b}[U+1D41B]");
  for (const same of ["Привет, Анна", "Visaカード決済", "Zoë Müller <zoe@x.example>", "line one\nline two", ""]) expect(visible(same)).toBe(same);
});

test("right-to-left text is kept apart, and a letter of it inside a Latin word is marked", () => {
  expect(partsOf("to שלום עולם 12 now")).toEqual([
    { kind: "plain", text: "to " },
    { kind: "rtl", text: "שלום עולם" },
    { kind: "plain", text: " 12 now" },
  ]);
  expect(visible("to שלום now")).toBe("to \u2068שלום\u2069 now");
  expect(visible("\u05d0evil@a.example")).toBe("\u05d0[U+05D0]evil@a.example");
});

test("a gap that pushes text out of sight is counted, and spaces at the ends are not lost", () => {
  expect(visible(`priya@x.example${" ".repeat(300)}evil@a.example`)).toBe("priya@x.example[300 spaces]evil@a.example");
  expect(visible(`a${"\n".repeat(40)}b`)).toBe("a[40 line breaks]\nb");
  expect([visible(" a  "), visible("   "), visible(" ".repeat(9))]).toEqual(["[1 space]a[2 spaces]", "[3 spaces]", "[9 spaces]"]);
});

test("a long value gives its beginning and keeps the whole", () => {
  expect(reading("short", 10).brief).toBeNull();
  const long = reading(`${"x".repeat(9)}\u{1f600}tail`, 10);
  expect([long.brief?.map((p) => p.text).join(""), long.whole.map((p) => p.text).join(""), long.length]).toEqual([`${"x".repeat(9)}…`, `${"x".repeat(9)}\u{1f600}tail`, 15]);
  expect(reading("a\n".repeat(20), 600).brief?.map((p) => p.text).join("")).toBe(`${Array.from({ length: 14 }, () => "a").join("\n")}…`);
  expect([hasHidden("uv run\u200b"), hasHidden("uv run /home/Юрий\n")]).toEqual([true, false]);
});

test("an odd character says in words what it is", () => {
  const words = (t: string) => partsOf(t).flatMap((p) => (p.odd === undefined ? [] : [p.odd.words]));
  expect(words("pri\u0443a")).toEqual(["looks like y, but is a different letter"]);
  expect(words("a\u200bb")).toEqual(["invisible character"]);
  expect(words("x\u2024y bob\uff20x")).toEqual(["looks like ., but is a different sign", "looks like @, but is a different sign"]);
  expect(words("ab\u0416")).toEqual(["a letter of another alphabet"]);
  expect([misleads(partsOf("plain text")), misleads(partsOf("a\tb"))]).toEqual([false, false]);
});
