// deploy/cloudflare/_headers must serve exactly the headers vite preview serves.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { SECURITY_HEADERS } from "../vite.config.ts";

function parseHeaders(text: string): Record<string, Record<string, string>> {
  const out: Record<string, Record<string, string>> = {};
  let path = "";
  for (const line of text.split("\n")) {
    if (line.trim() === "") continue;
    if (!/^\s/.test(line)) {
      path = line.trim();
      out[path] = {};
      continue;
    }
    const i = line.indexOf(":");
    out[path] = { ...out[path], [line.slice(0, i).trim()]: line.slice(i + 1).trim() };
  }
  return out;
}

describe("Cloudflare _headers", () => {
  it("matches SECURITY_HEADERS in vite.config.ts for every path", () => {
    const text = readFileSync(join(process.cwd(), "..", "deploy", "cloudflare", "_headers"), "utf8");
    expect(parseHeaders(text)).toEqual({ "/*": SECURITY_HEADERS });
  });
});
