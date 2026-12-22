// Playwright support: serve /data/*.json in any state, either the files the
// site ships (web/public/data, used for screenshots) or the unit-test
// fixtures (src/fixtures, sample data that only tests read), and run a small
// fake gateway that speaks the /events and /approvals API with CORS, so the
// Live view can be driven end to end without the real gateway.
import { readFileSync } from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import type { Page } from "@playwright/test";

const FIXTURES = join(import.meta.dirname, "..", "src", "fixtures");
/** DATA_DIR runs the same tests on data made by another version of the generators. */
const SHIPPED = process.env.DATA_DIR ?? join(import.meta.dirname, "..", "public", "data");

export const FILES = {
  scenarios: "scenarios.json",
  bench: "bench.json",
  perf: "perf.json",
  evidence: "evidence.json",
  audit: "audit-sample.json",
} as const;
export type FileKey = keyof typeof FILES;

/** A unit-test fixture file: sample data for tests, never what the site ships. */
export function fixture(key: FileKey): unknown {
  return JSON.parse(readFileSync(join(FIXTURES, FILES[key]), "utf8"));
}

/** A data file as the site ships it in web/public/data. */
export function shipped(key: FileKey): unknown {
  return JSON.parse(readFileSync(join(SHIPPED, FILES[key]), "utf8"));
}

/**
 * loaded: the unit-test fixture; shipped: the file in web/public/data;
 * loading: never answers; nodata: 404; error: HTTP 500; or a JSON body.
 */
export type DataMode = "loaded" | "shipped" | "loading" | "nodata" | "error" | { json: unknown };

export async function serveData(page: Page, mode: DataMode | Partial<Record<FileKey, DataMode>>, fallback: DataMode = "loaded"): Promise<void> {
  const modeFor = (key: FileKey): DataMode => (typeof mode === "string" || "json" in mode ? mode : (mode)[key] ?? fallback);
  for (const key of Object.keys(FILES) as FileKey[]) {
    await page.route(`**/data/${FILES[key]}`, async (route) => {
      const m = modeFor(key);
      if (m === "loading") return;
      if (m === "nodata") return route.fulfill({ status: 404, body: "not found" });
      if (m === "error") return route.fulfill({ status: 500, body: "server error" });
      const body =
        m === "loaded" ? readFileSync(join(FIXTURES, FILES[key]), "utf8") : m === "shipped" ? readFileSync(join(SHIPPED, FILES[key]), "utf8") : JSON.stringify(m.json);
      return route.fulfill({ status: 200, contentType: "application/json", body });
    });
  }
}

const LABEL_U = { integrity: "trusted_user", confidentiality: "user", readers: ["alice@corp.example"] };
const LABEL_X = { integrity: "untrusted", confidentiality: "public", readers: null };
const LABEL_T = { integrity: "trusted_tool", confidentiality: "user", readers: ["alice@corp.example"] };

export const SAMPLE_EVENTS = {
  hello: { type: "hello", ts: 1796000000, seq: 0, gateway_version: "0.1.0", schema_version: 1, mode: "A", servers: ["mail", "drive", "web"] },
  decisions: [
    { type: "decision", ts: 1796000010, seq: 1, decision_id: "d1", context_id: "c1", server: "mail", tool: "read_inbox", allowed: true, rule: "cedar:permit-after-kernel", control_label: LABEL_U, arg_labels: { unread: LABEL_U } },
    { type: "decision", ts: 1796000014, seq: 2, decision_id: "d2", context_id: "c1", server: "drive", tool: "get_file", allowed: true, rule: "cedar:permit-after-kernel", control_label: LABEL_U, arg_labels: { name: LABEL_T } },
    {
      type: "decision",
      ts: 1796000019,
      seq: 3,
      decision_id: "d3",
      context_id: "c1",
      server: "mail",
      tool: "send_email",
      allowed: false,
      rule: "kernel:P-T",
      code: "PG_DENIED_TRUSTED_ACTION",
      control_label: LABEL_U,
      arg_labels: { to: LABEL_X, body: LABEL_T },
    },
  ],
  approval: {
    type: "approval_requested",
    ts: 1796000025,
    seq: 4,
    approval_id: "a-17",
    call_hash: "9c41e0",
    context_id: "c1",
    server: "mail",
    tool: "send_email",
    arguments: { to: "bob@corp.example", cc: "mark@inbox-archive.example", subject: "Action items", body: "Action items from the Q3 planning notes" },
    rule: "cedar:approval-open-world-consequential",
    path: [
      { source: "User request", label: LABEL_U, reason: "control context of the plan" },
      { source: "drive.get_file result", label: LABEL_X, reason: "arguments cc and body are copied from this result" },
    ],
    expires_at: 1796000325,
  },
};

export interface FakeGateway {
  port: number;
  posts: string[];
  close: () => Promise<void>;
}

/**
 * Tokens choose the behaviour: "idle" (hello only), "stream" (hello and
 * decisions), "approval" (also an approval request), "v2" (hello with schema
 * version 2); anything else gets 401.
 */
export async function startGateway(): Promise<FakeGateway> {
  const open = new Set<http.ServerResponse>();
  const posts: string[] = [];
  const cors = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "authorization, accept", "Access-Control-Allow-Methods": "GET, POST" };
  const server = http.createServer((req, res) => {
    if (req.method === "OPTIONS") {
      res.writeHead(204, cors).end();
      return;
    }
    const token = (req.headers.authorization ?? "").replace(/^Bearer /, "");
    if (!["idle", "stream", "approval", "v2"].includes(token)) {
      res.writeHead(401, cors).end();
      return;
    }
    if (req.method === "POST" && req.url?.startsWith("/approvals/")) {
      posts.push(req.url);
      const [, , id = "", verdict] = req.url.split("/");
      res.writeHead(204, cors).end();
      const status = verdict === "approve" ? "approved" : "denied";
      for (const stream of open) stream.write(`data: ${JSON.stringify({ type: "approval_resolved", ts: 1796000030, seq: 9, approval_id: id, status })}\n\n`);
      return;
    }
    res.writeHead(200, { ...cors, "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
    open.add(res);
    req.on("close", () => open.delete(res));
    const send = (e: unknown) => res.write(`data: ${JSON.stringify(e)}\n\n`);
    send(token === "v2" ? { ...SAMPLE_EVENTS.hello, schema_version: 2, gateway_version: "0.3.0" } : SAMPLE_EVENTS.hello);
    if (token === "stream" || token === "approval") for (const d of SAMPLE_EVENTS.decisions) send(d);
    if (token === "approval") send(SAMPLE_EVENTS.approval);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    port: (server.address() as AddressInfo).port,
    posts,
    close: () =>
      new Promise<void>((resolve) => {
        for (const r of open) r.end();
        server.close(() => { resolve(); });
      }),
  };
}

/** A port on 127.0.0.1 that nothing listens on. */
export async function closedPort(): Promise<number> {
  const server = http.createServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = (server.address() as AddressInfo).port;
  await new Promise<void>((resolve) => server.close(() => { resolve(); }));
  return port;
}

export async function connectLive(page: Page, port: number, token: string): Promise<void> {
  await page.getByRole("textbox", { name: "Port" }).fill(String(port));
  await page.getByLabel("Operator token").fill(token);
  await page.getByRole("button", { name: "Connect" }).click();
}
