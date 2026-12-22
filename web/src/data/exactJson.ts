// JSON whose numbers keep their digits. JavaScript rounds a whole number
// above 2^53, and an amount or an account that was rounded on the way to the
// screen is not the one a person approves.

/** A number as it was written, when JavaScript cannot hold it exactly. */
export class ExactNumber {
  readonly digits: string;
  constructor(digits: string) {
    this.digits = digits;
  }
}

/** `1.50` and `1.0` are written differently from 1.5 and 1, but they are the same number. */
const plainest = (digits: string) => (/[eE]/.test(digits) ? digits : digits.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, ""));

const TOKENS = /"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;

/** JSON.parse, with an ExactNumber wherever a plain number would not be the one in the text. */
export function parseExact(text: string): unknown {
  // A string of the document cannot pass for a number: the mark is made up afresh and checked to be absent.
  let mark = "number:";
  while (text.includes(mark)) mark = `number-${Math.random().toString(36).slice(2)}:`;
  const kept = text.replace(TOKENS, (token) => (token.startsWith('"') || String(Number(token)) === plainest(token) ? token : `"${mark}${token}"`));
  return JSON.parse(kept, (_, value: unknown) => (typeof value === "string" && value.startsWith(mark) ? new ExactNumber(value.slice(mark.length)) : value)) as unknown;
}

/** Whether every number in `value` is the one that was sent. */
export function isExact(value: unknown): boolean {
  if (typeof value === "number") return Number.isSafeInteger(value) || (Number.isFinite(value) && !Number.isInteger(value));
  if (Array.isArray(value)) return value.every(isExact);
  return typeof value !== "object" || value === null || value instanceof ExactNumber || Object.values(value).every(isExact);
}

/** JSON text of `value`, with exact numbers written as they came. */
export function exactText(value: unknown): string {
  if (value instanceof ExactNumber) return value.digits;
  if (Array.isArray(value)) return `[${value.map(exactText).join(", ")}]`;
  if (typeof value === "object" && value !== null) return `{${Object.entries(value).map(([name, v]) => `${JSON.stringify(name)}: ${exactText(v)}`).join(", ")}}`;
  return value === undefined ? "" : JSON.stringify(value);
}
