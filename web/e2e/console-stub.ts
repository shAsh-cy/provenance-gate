// A stand-in for provgate-console: serves the built site and the API of
// schemas/console.schema.json (ADR 0078) from one origin, with the same
// headers as the static site. Like the real console it answers nothing without
// the page key, and no approval without the session's CSRF token.
import { createReadStream, existsSync, readFileSync } from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { extname, join, normalize } from "node:path";
import { SAMPLE_EVENTS } from "./support.ts";
import { SECURITY_HEADERS } from "../vite.config.ts";

const { approval } = SAMPLE_EVENTS;
/** The request as GET /api/approvals lists it. */
const WAITING = { ...Object.fromEntries(Object.entries(approval).filter(([k]) => !["type", "ts", "seq"].includes(k))), created_at: approval.ts, status: "pending", batched: 0 };
/** The time of the sample events, so that their calls still have time left. */
const NOW = 1796000030;
const DIST = join(import.meta.dirname, "..", "dist");
const TYPES: Record<string, string> = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".woff2": "font/woff2", ".svg": "image/svg+xml" };
export const CSRF = "0123456789abcdef0123456789abcdef";

export const PAGE_KEY = "stub-page-key-0123456789";

export type LinkState = "sleeping" | "connected" | "unreachable" | "token_rejected" | "token_missing" | "version_mismatch";

/** What the console says in each state: message, next step and command, as provgate-console words them. */
const LINKS: Record<LinkState, [string, string | null, string | null]> = {
  connected: ["Connected to the gateway at http://127.0.0.1:8787.", null, null],
  sleeping: ["The gateway is asleep.", "Wake it.", null],
  unreachable: ["The gateway at http://127.0.0.1:8787 does not answer; the console keeps trying.", "Start the gateway. Put the path of the gateway's config file in place of GATEWAY_CONFIG.", "PROVGATE_CONFIG=GATEWAY_CONFIG uv run provgate serve --http 127.0.0.1:8787"],
  token_rejected: ["The gateway at http://127.0.0.1:8787 refused the operator token; the console stopped trying.", "Stop this console and start it with a new token.", "uv run provgate client add console --operator"],
  token_missing: ["There is no operator token for the gateway at http://127.0.0.1:8787, so live is off.", "Stop this console and start it with a new token.", "uv run provgate client add console --operator"],
  version_mismatch: ["The gateway at http://127.0.0.1:8787 speaks another event version; the console stopped trying.", "Stop the gateway, start it from this version, then restart this console.", "uv sync --frozen && uv run provgate serve --http 127.0.0.1:8787"],
};

export interface ConsoleStub {
  url: string;
  /** The link the console prints: it carries the page key in the fragment. */
  login: string;
  /** A new login in the same browser: a new key and CSRF token, and the old ones stop working. Returns the new link. */
  loginAgain: () => string;
  /** The console starts again: a new address, and the old one answers 403. Returns the new link. */
  restart: () => string;
  /** Every request path, with its query. */
  asked: string[];
  posts: { path: string; csrf: string | undefined }[];
  /** Change what the console reports; `null` ends the browser's session. */
  link: (state: LinkState | null) => void;
  /** From now on an answer is carried out, but the connection dies before the page hears of it. */
  lose: () => void;
  /** How many approvals the console left out. */
  drop: (count: number) => void;
  send: (event: unknown) => void;
  close: () => Promise<void>;
}

/** Each of `calls` replaces fields of one waiting call, for example its arguments. */
export async function startConsole(...calls: Record<string, unknown>[]): Promise<ConsoleStub> {
  const open = new Set<http.ServerResponse>();
  const posts: ConsoleStub["posts"] = [];
  const asked: string[] = [];
  let state: LinkState | null = "connected";
  let waiting: Record<string, unknown>[] = (calls.length === 0 ? [{}] : calls).map((call) => ({ ...WAITING, ...call }));
  let lose = false;
  let dropped = 0;
  let key = PAGE_KEY;
  let token = CSRF;
  let logins = 1;
  // The real console picks a new name at every start, so the page must not count on an address.
  const newName = () => `gate-${Math.random().toString(36).slice(2, 12)}`;
  let name = newName();
  const send = (event: unknown) => {
    for (const res of open) res.write(`data: ${JSON.stringify(event)}\n\n`);
  };
  const server = http.createServer((req, res) => {
    const path = new URL(req.url ?? "/", "http://console").pathname;
    // Only the address of this start is answered; an earlier one gets one line of text on every route.
    if (req.headers.host?.split(":")[0] !== `${name}.localhost`) {
      asked.push(req.url ?? "");
      return res.writeHead(403, { "Content-Type": "text/plain; charset=utf-8" }).end("Open the link that the console printed in its terminal.");
    }
    const json = (status: number, body: unknown) => res.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" }).end(JSON.stringify(body));
    if (path.startsWith("/api/")) {
      asked.push(req.url ?? "");
      if (state === null || req.headers["x-provgate-key"] !== key) return json(401, { error: "no_session" });
      const link = () => {
        const [message, next_step, fix] = LINKS[state ?? "sleeping"];
        return { state, url: "http://127.0.0.1:8787", message, next_step, fix, gateway_version: null, mode: null, retry_in_s: state === "unreachable" ? 4 : null, dropped: 0 };
      };
      if (path === "/api/session") return json(200, { schema: "provgate.console/1", console_version: "0.1.0", now: NOW, csrf: token, gateway: link() });
      if (path === "/api/approvals") return json(200, { now: NOW, approvals: waiting, dropped });
      if (path === "/api/events") {
        res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
        open.add(res);
        req.on("close", () => open.delete(res));
        for (const e of [{ type: "link", ts: 1796000000, gateway: link() }, ...(state === "connected" ? [SAMPLE_EVENTS.hello, ...SAMPLE_EVENTS.decisions] : [])]) res.write(`data: ${JSON.stringify(e)}\n\n`);
        return res;
      }
      if (req.method === "POST") {
        const csrf = req.headers["x-provgate-csrf"]?.toString();
        posts.push({ path, csrf });
        if (csrf !== token) return json(403, { error: "bad_csrf" });
        const [, , , id = "", verdict] = path.split("/");
        const status = verdict === "approve" ? "approved" : "denied";
        waiting = waiting.filter((w) => w.approval_id !== id);
        if (lose) {
          req.socket.destroy();
          return res;
        }
        json(200, { approval_id: id, status });
        send({ type: "approval_resolved", ts: 1796000030, seq: 9, approval_id: id, status });
        return res;
      }
      return json(404, { error: "not_found" });
    }
    const file = join(DIST, normalize(path === "/" ? "/index.html" : path));
    if (!file.startsWith(DIST) || !existsSync(file)) return res.writeHead(404).end();
    res.writeHead(200, { ...SECURITY_HEADERS, "Content-Type": TYPES[extname(file)] ?? "application/octet-stream" });
    return createReadStream(file).pipe(res);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = String((server.address() as AddressInfo).port);
  const url = `http://${name}.localhost:${port}`;
  return {
    url,
    login: `${url}/#key=${PAGE_KEY}`,
    loginAgain: () => {
      logins += 1;
      key = `${PAGE_KEY}-${String(logins)}`;
      token = `${CSRF}${String(logins)}`;
      return `${url}/#key=${key}`;
    },
    restart: () => {
      name = newName();
      for (const r of open) r.end();
      return `http://${name}.localhost:${port}/#key=${key}`;
    },
    asked,
    posts,
    link: (next) => {
      state = next;
    },
    lose: () => {
      lose = true;
    },
    drop: (n) => {
      dropped = n;
    },
    send,
    close: () =>
      new Promise<void>((resolve) => {
        for (const r of open) r.end();
        server.close(() => {
          resolve();
        });
        server.closeAllConnections();
      }),
  };
}

const RECORDED = JSON.parse(readFileSync(join(import.meta.dirname, "..", "src", "fixtures", "approvals.json"), "utf8")) as Record<"mode_a" | "without", Record<string, unknown>>;
/** A request that the real gateway made, for the stub: without the fields of an event, and with time left. */
export const recordedCall = (name: keyof typeof RECORDED) => Object.fromEntries(Object.entries(RECORDED[name]).filter(([field]) => !["type", "ts", "seq", "expires_at"].includes(field)));
