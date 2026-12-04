// Canonical JSON, a port of provgate.canonical.canonical_json: Python's
// json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
// allow_nan=False). Keys sort by Unicode code point, strings keep non-ASCII
// characters, floats print as Python's repr does. A JSON number with an
// integral value is printed as an integer: once parsed, JavaScript cannot tell
// 1.0 from 1, so records must not carry integral floats.

function compareCodePoints(a: string, b: string): number {
  const x = Array.from(a);
  const y = Array.from(b);
  const n = Math.min(x.length, y.length);
  for (let i = 0; i < n; i++) {
    const d = (x[i]?.codePointAt(0) ?? 0) - (y[i]?.codePointAt(0) ?? 0);
    if (d !== 0) return d;
  }
  return x.length - y.length;
}

/** Python's float repr from JavaScript's shortest round-trip digits. */
export function pythonFloat(value: number): string {
  const [mantissa = "", expText = "0"] = value.toExponential().split("e");
  const negative = mantissa.startsWith("-");
  const digits = mantissa.replace("-", "").replace(".", "");
  const exp = Number(expText);
  const sign = negative ? "-" : "";
  if (exp < -4 || exp >= 16) {
    const rest = digits.slice(1);
    const e = `${exp < 0 ? "-" : "+"}${String(Math.abs(exp)).padStart(2, "0")}`;
    return `${sign}${digits.slice(0, 1)}${rest === "" ? "" : `.${rest}`}e${e}`;
  }
  if (exp < 0) return `${sign}0.${"0".repeat(-exp - 1)}${digits}`;
  return `${sign}${digits.slice(0, exp + 1)}.${digits.slice(exp + 1)}`;
}

function number(value: number): string {
  if (!Number.isFinite(value)) throw new Error("canonical JSON cannot represent NaN or infinity");
  if (Number.isInteger(value)) return BigInt(value).toString();
  return pythonFloat(value);
}

export function canonicalJson(value: unknown): string {
  if (value === null) return "null";
  switch (typeof value) {
    case "boolean":
      return value ? "true" : "false";
    case "number":
      return number(value);
    case "string":
      return JSON.stringify(value);
    case "object": {
      if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
      const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) => compareCodePoints(a, b));
      return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonicalJson(v)}`).join(",")}}`;
    }
    default:
      throw new Error(`canonical JSON cannot represent a ${typeof value}`);
  }
}

export type Digest = (data: Uint8Array<ArrayBuffer>) => Promise<ArrayBuffer>;

export const webCryptoDigest: Digest = (data) => crypto.subtle.digest("SHA-256", data);

export async function sha256Hex(text: string, digest: Digest = webCryptoDigest): Promise<string> {
  const bytes = new TextEncoder().encode(text);
  const hash = new Uint8Array(await digest(bytes));
  return Array.from(hash, (b) => b.toString(16).padStart(2, "0")).join("");
}
