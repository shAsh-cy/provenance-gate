import { describe, expect, it } from "vitest";
import vectors from "../fixtures/canonical-vectors.json";
import { AUDIT, FIXTURES, nodeDigest, shipped } from "../testing.ts";
import { TAMPER_INDEX, recordHash, tamper, verifyChain } from "./audit.ts";
import { canonicalJson, pythonFloat, sha256Hex } from "./canonical.ts";
import { confidentialityWords, join, labelWords, readersWords, ruleMeaning, sourceWords } from "./labels.ts";
import { loadJson } from "./load.ts";
import { SseParser } from "./sse.ts";
import type { Label } from "./types.ts";

describe("canonicalJson", () => {
  it.each(vectors.map((v) => [v.canonical, v.value] as const))("matches Python for %s", (expected, value) => {
    expect(canonicalJson(value)).toBe(expected);
  });

  it("prints floats as Python's repr does", () => {
    expect(pythonFloat(1.5)).toBe("1.5");
    expect(pythonFloat(-0.25)).toBe("-0.25");
    expect(pythonFloat(0.0001)).toBe("0.0001");
    expect(pythonFloat(1e-5)).toBe("1e-05");
    expect(pythonFloat(1.5e-7)).toBe("1.5e-07");
    expect(pythonFloat(1.5e20)).toBe("1.5e+20");
    expect(pythonFloat(1e22)).toBe("1e+22");
    expect(pythonFloat(123.456)).toBe("123.456");
    expect(canonicalJson(2 ** 60)).toBe("1152921504606846976");
  });

  it("sorts keys by code point and rejects what JSON cannot hold", () => {
    expect(canonicalJson({ "\u{1F600}": 1, "！": 2, ab: 3, a: 4 })).toBe('{"a":4,"ab":3,"！":2,"\u{1F600}":1}');
    expect(canonicalJson({ ctrl: "\u0001" })).toBe('{"ctrl":"\\u0001"}');
    expect(() => canonicalJson(Number.NaN)).toThrow(/NaN/);
    expect(() => canonicalJson(undefined)).toThrow(/undefined/);
  });

  it("hashes with SHA-256", async () => {
    expect(await sha256Hex("", nodeDigest)).toBe("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
  });
});

describe("audit chain", () => {
  it("recomputes every hash in the Python sample", async () => {
    for (const record of AUDIT.records) expect(await recordHash(record, nodeDigest)).toBe(record.hash);
    const checks = await verifyChain(AUDIT.anchor, AUDIT.records, nodeDigest);
    expect(checks.every((c) => c.status === "verified")).toBe(true);
  });

  it("breaks at the tampered record and unchains every later one", async () => {
    const tampered = tamper(AUDIT.records, TAMPER_INDEX);
    expect(tampered[TAMPER_INDEX]?.body.status).toBe("approved");
    const checks = await verifyChain(AUDIT.anchor, tampered, nodeDigest);
    expect(checks.slice(0, TAMPER_INDEX).every((c) => c.status === "verified")).toBe(true);
    expect(checks[TAMPER_INDEX]?.status).toBe("hash_mismatch");
    expect(checks.slice(TAMPER_INDEX + 1).every((c) => c.status === "unchained")).toBe(true);
  });

  it("adds a field when the record has no status, and flags a wrong anchor", async () => {
    const other = tamper(AUDIT.records, 0);
    expect(other[0]?.body.tampered).toBe(true);
    const checks = await verifyChain("f".repeat(64), AUDIT.records.slice(0, 2), nodeDigest);
    expect(checks.map((c) => c.status)).toEqual(["unchained", "unchained"]);
  });
});

describe("labels", () => {
  const user: Label = { integrity: "trusted_user", confidentiality: "user", readers: ["a", "b"] };
  const web: Label = { integrity: "untrusted", confidentiality: "public", readers: null };
  const secret: Label = { integrity: "trusted_tool", confidentiality: "secret", readers: ["b"] };

  it("joins to the lower integrity, higher confidentiality and fewer readers", () => {
    expect(join(user, web)).toEqual({ integrity: "untrusted", confidentiality: "user", readers: ["a", "b"] });
    expect(join(web, user)).toEqual({ integrity: "untrusted", confidentiality: "user", readers: ["a", "b"] });
    expect(join(user, secret)).toEqual({ integrity: "trusted_tool", confidentiality: "secret", readers: ["b"] });
    expect(join(web, web).readers).toBeNull();
  });

  it("words labels and rules plainly", () => {
    expect(labelWords(user)).toBe("trusted (user input), private to a, b");
    expect(confidentialityWords(web)).toBe("public");
    expect(confidentialityWords({ ...secret, readers: [] })).toBe("secret, no reader named");
    expect(confidentialityWords({ ...secret, readers: null })).toBe("secret to any reader");
    expect(readersWords({ ...secret, readers: [] })).toBe("none named, so no recipient may receive it");
    expect(sourceWords("context")).toBe("the context (everything the agent read so far)");
    expect(sourceWords("join")).toBe("all inputs combined");
    expect(sourceWords("$['body']")).toBe("argument body");
    expect(sourceWords("arg $['to']['cc'][0]")).toBe("argument to.cc[0]");
    expect(sourceWords("$.a.b")).toBe("argument a.b");
    expect(sourceWords("$")).toBe("all arguments");
    expect(sourceWords("User request")).toBe("User request");
    expect(ruleMeaning("kernel:P-T")).toMatch(/consequential/);
    expect(ruleMeaning("kernel:P-F")).toMatch(/reader set/);
    expect(ruleMeaning("pin:changed")).toMatch(/pinned/);
    expect(ruleMeaning("cedar:limit")).toMatch(/policy limit/);
    expect(ruleMeaning("approval:a1")).toMatch(/person/);
    expect(ruleMeaning("other")).toBe("Rule other decided this call.");
  });
});

describe("loadJson", () => {
  const respond = (body: string, init: ResponseInit) => () => Promise.resolve(new Response(body, init));
  const json = { headers: { "content-type": "application/json" } };

  it("returns ready data for the right schema", async () => {
    const r = await loadJson(respond('{"schema":"x/1","v":1}', { status: 200, ...json }), "/x", "x/1");
    expect(r).toEqual({ status: "ready", data: { schema: "x/1", v: 1 }, error: null });
  });

  it("treats 404 and the HTML fallback as missing", async () => {
    expect((await loadJson(respond("", { status: 404 }), "/x", "x/1")).status).toBe("missing");
    expect((await loadJson(respond("<html>", { status: 200, headers: { "content-type": "text/html" } }), "/x", "x/1")).status).toBe("missing");
  });

  it("reports HTTP errors, bad JSON, wrong schema and network failures", async () => {
    expect((await loadJson(respond("", { status: 500 }), "/x", "x/1")).error).toMatch(/500/);
    expect((await loadJson(respond("{", { status: 200, ...json }), "/x", "x/1")).error).toMatch(/not valid JSON/);
    expect((await loadJson(respond('{"schema":"y/1"}', { status: 200, ...json }), "/x", "x/1")).error).toMatch(/x\/1/);
    expect((await loadJson(respond("null", { status: 200, ...json }), "/x", "x/1")).status).toBe("error");
    expect((await loadJson(() => Promise.reject(new Error("down")), "/x", "x/1")).error).toMatch(/failed/);
  });
});

describe("SseParser", () => {
  it("parses messages split across chunks and line endings", () => {
    const p = new SseParser();
    expect(p.feed("data: {\"a\"")).toEqual([]);
    expect(p.feed(":1}\n\n")).toEqual([{ event: "message", data: '{"a":1}' }]);
    expect(p.feed(": comment\r\nevent: hello\r\ndata: one\r\ndata:two\r\n\r\n")).toEqual([{ event: "hello", data: "one\ntwo" }]);
    expect(p.feed("data\r")).toEqual([]);
    expect(p.feed("\n\rdata: x\r\r")).toEqual([{ event: "message", data: "" }]);
    expect(p.feed("\n\nid: 4\nretry: 10\n\n")).toEqual([{ event: "message", data: "x" }]);
  });
});

describe("test fixtures and shipped data", () => {
  // Unit and Playwright tests read src/fixtures; the site and its screenshots
  // read web/public/data. The two must never be the same files.
  it.each(Object.keys(FIXTURES))("%s ships generated data, not the test fixture", (url) => {
    const name = url.replace("/data/", "");
    const real = shipped(name);
    expect(JSON.stringify(real)).not.toBe(JSON.stringify(FIXTURES[url]));
    expect(JSON.stringify(real)).not.toContain("Sample data for web tests");
  });

  it("marks the fixture bench as sample data", () => {
    expect((FIXTURES["/data/bench.json"] as { note?: string }).note).toBe("Sample data for web tests.");
  });
});
