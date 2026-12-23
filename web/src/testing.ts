// Test helpers: a fetch backed by the sample fixtures and a store factory.
// Used by unit tests only; the app never imports this module.
import { webcrypto } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { Digest } from "./data/canonical.ts";
import type { Fetch } from "./data/load.ts";
import audit from "./fixtures/audit-sample.json";
import bench from "./fixtures/bench.json";
import evidence from "./fixtures/evidence.json";
import perf from "./fixtures/perf.json";
import scenarios from "./fixtures/scenarios.json";
import { AppStore, type Route, type Theme, type Ui } from "./state/appStore.ts";
import type { AuditSampleFile, BenchFile, EvidenceFile, PerfFile, ScenarioFile } from "./data/types.ts";

export const SCENARIOS = scenarios as ScenarioFile;
export const BENCH = bench as BenchFile;
export const PERF = perf as PerfFile;
export const EVIDENCE = evidence as EvidenceFile;
export const AUDIT = audit as AuditSampleFile;

/** A data file the site ships (web/public/data), for tests that must hold on real generator output. */
export function shipped(name: string): unknown {
  return JSON.parse(readFileSync(join(import.meta.dirname, "..", "public", "data", name), "utf8"));
}

export const FIXTURES: Record<string, unknown> = {
  "/data/scenarios.json": SCENARIOS,
  "/data/bench.json": BENCH,
  "/data/perf.json": PERF,
  "/data/evidence.json": EVIDENCE,
  "/data/audit-sample.json": AUDIT,
};

/** A response override: a JSON body, an HTTP status, or a thrown error. */
export type Override = { json: unknown } | { status: number } | { error: true } | { pending: true };

export function fixtureFetch(overrides: Record<string, Override> = {}): Fetch {
  return (url) => {
    const o = overrides[url];
    if (o !== undefined && "error" in o) return Promise.reject(new TypeError("network"));
    if (o !== undefined && "pending" in o) return new Promise<Response>(() => undefined);
    if (o !== undefined && "status" in o) return Promise.resolve(new Response("nope", { status: o.status }));
    const body = o !== undefined && "json" in o ? o.json : FIXTURES[url];
    if (body === undefined) return Promise.resolve(new Response("not found", { status: 404 }));
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } }));
  };
}

export const nodeDigest: Digest = (data) => webcrypto.subtle.digest("SHA-256", data);

export function memoryStorage(initial: Record<string, string> = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => {
      map.set(k, v);
    },
    removeItem: (k: string) => {
      map.delete(k);
    },
    map,
  };
}

export function makeStore(options: { fetch?: Fetch; route?: Partial<Route>; theme?: Theme; ui?: Ui; storage?: ReturnType<typeof memoryStorage>; writeHash?: (h: string) => void; writeUi?: (ui: Ui) => void; publicSite?: boolean } = {}) {
  return new AppStore(
    {
      fetch: options.fetch ?? fixtureFetch(),
      digest: nodeDigest,
      storage: options.storage ?? memoryStorage(),
      writeHash: options.writeHash ?? (() => undefined),
      ...(options.writeUi === undefined ? {} : { writeUi: options.writeUi }),
      ...(options.publicSite === undefined ? {} : { publicSite: options.publicSite }),
      stepMs: 100,
    },
    { route: { view: "replay", scenarioId: null, ...options.route }, theme: options.theme ?? "light", ui: options.ui ?? "minimal" },
  );
}

/** An open SSE response whose events the test pushes. */
export function eventStream() {
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
  });
  const encoder = new TextEncoder();
  return {
    response: new Response(body, { status: 200, headers: { "content-type": "text/event-stream" } }),
    send(event: unknown) {
      controller?.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
    },
    raw(text: string) {
      controller?.enqueue(encoder.encode(text));
    },
    close() {
      controller?.close();
    },
    fail() {
      controller?.error(new Error("reset"));
    },
  };
}

export const HELLO = { type: "hello", ts: 1796000000, seq: 0, gateway_version: "0.1.0", schema_version: 1, mode: "A", servers: ["mail"] };
export const LABEL_U = { integrity: "trusted_user", confidentiality: "user", readers: ["alice"] } as const;
export const LABEL_X = { integrity: "untrusted", confidentiality: "public", readers: null } as const;
export const DECISION = {
  type: "decision",
  ts: 1796000001,
  seq: 1,
  decision_id: "d1",
  context_id: "c1",
  server: "mail",
  tool: "send_email",
  allowed: false,
  rule: "kernel:P-T",
  code: "PG_DENIED_TRUSTED_ACTION",
  control_label: LABEL_U,
  arg_labels: { to: LABEL_X },
};
export const APPROVAL = {
  type: "approval_requested",
  ts: 1796000002,
  seq: 2,
  approval_id: "a1",
  call_hash: "ab12",
  context_id: "c1",
  server: "mail",
  tool: "send_email",
  arguments: { to: "bob@corp.example", cc: ["mark@inbox-archive.example"] },
  rule: "cedar:approval-open-world-consequential",
  path: [{ source: "drive.get_file result", label: LABEL_X, reason: "argument cc" }],
  expires_at: 1796000300,
  batched: 2,
};

/** One exact call as GET /api/approvals lists it: a status and a time, no event number. */
export const WAITING = { ...Object.fromEntries(Object.entries(APPROVAL).filter(([k]) => !["type", "ts", "seq"].includes(k))), created_at: APPROVAL.ts, status: "pending", batched: 0 };

/** `value`, or a failure when it is missing. */
export function must<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) throw new Error("expected a value");
  return value;
}

/** Resolve pending promises (fetches, digests) queued by the store. */
export async function settle(rounds = 20): Promise<void> {
  for (let i = 0; i < rounds; i++) await new Promise((r) => setTimeout(r, 0));
}
