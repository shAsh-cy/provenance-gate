import { expect, test } from "vitest";
import { ExactNumber, exactText, isExact, parseExact } from "./exactJson.ts";

test("a number keeps its digits when JavaScript would round it", () => {
  const read = parseExact('{"amount":12345678901234567890123,"pi":3.14159265358979323846,"ok":[1,-2.50,1.0,0],"text":"9007199254740993, \\"1e999\\"","big":1e999}') as Record<string, unknown>;
  expect(read.amount).toEqual(new ExactNumber("12345678901234567890123"));
  expect(exactText(read)).toBe('{"amount": 12345678901234567890123, "pi": 3.14159265358979323846, "ok": [1, -2.5, 1, 0], "text": "9007199254740993, \\"1e999\\"", "big": 1e999}');
  expect([isExact(read), isExact(2 ** 53 + 2), isExact([{ a: 2 ** 53 }]), isExact(0.1), isExact(null)]).toEqual([true, false, false, true, true]);
});

test("a string of the document never passes for a number, and broken text still throws", () => {
  expect(parseExact('{"a":"number:7","b":7}')).toEqual({ a: "number:7", b: 7 });
  expect(exactText(undefined)).toBe("");
  expect(() => parseExact("{oops")).toThrow();
});
