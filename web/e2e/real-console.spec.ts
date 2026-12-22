// The page with the real provgate-console (ADR 0078) in front of a stand-in
// gateway: the one-time link, the session, the stream, an approval, a lost
// answer and a new start at a new address. The stub in console-stub.ts follows
// the console's schema; this test is where the two are held together.
import { expect, test, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { SAMPLE_EVENTS } from "./support.ts";

const ROOT = join(import.meta.dirname, "..", "..");
const CONSOLE = process.env.PROVGATE_CONSOLE ?? join(ROOT, ".venv", "bin", "provgate-console");
const TOKEN = "pgt_e2e-only-0123456789-0123456789";

test.describe.configure({ timeout: 120_000 });
test.skip(!existsSync(CONSOLE), "provgate-console is not installed here; `uv sync` installs it");

/** The operator API of the gateway, as far as the console uses it. */
async function startGateway() {
  // The console refuses a request with any field outside its schema, so the event's own three go.
  const asked = Object.fromEntries(Object.entries(SAMPLE_EVENTS.approval).filter(([name]) => !["type", "ts", "seq"].includes(name))) as Omit<typeof SAMPLE_EVENTS.approval, "type" | "ts" | "seq">;
  // The console tells the page the real time, so these calls have real time left.
  const now = Math.floor(Date.now() / 1000);
  const request = { ...asked, created_at: now, expires_at: now + 600, status: "pending", batched: 0 };
  let waiting = [request, { ...request, approval_id: "b-18", call_hash: "h18", arguments: { to: "second@bluesparrow.example" }, expires_at: request.expires_at + 60 }];
  const streams = new Set<http.ServerResponse>();
  const answers: string[] = [];
  let lose = false;
  const server = http.createServer((req, res) => {
    const json = (status: number, body: unknown) => res.writeHead(status, { "Content-Type": "application/json" }).end(JSON.stringify(body));
    if (req.headers.authorization !== `Bearer ${TOKEN}`) return json(401, { error: "bad_token" });
    if (req.url === "/events") {
      res.writeHead(200, { "Content-Type": "text/event-stream" }).write(`data: ${JSON.stringify(SAMPLE_EVENTS.hello)}\n\n`);
      streams.add(res);
      req.on("close", () => streams.delete(res));
      return res;
    }
    if (req.url === "/approvals") return json(200, { approvals: waiting });
    const [, , id = "", verdict] = (req.url ?? "").split("/");
    const found = waiting.find((w) => w.approval_id === id);
    if (found === undefined) return json(409, { error: "approval_not_pending" });
    answers.push(`${id} ${verdict ?? ""}`);
    waiting = waiting.filter((w) => w !== found);
    if (lose) {
      req.socket.destroy();
      return res;
    }
    return json(200, { ...found, status: verdict === "approve" ? "approved" : "denied" });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${String((server.address() as AddressInfo).port)}`,
    answers,
    lose: () => {
      lose = true;
    },
    send: (event: unknown) => {
      for (const s of streams) s.write(`data: ${JSON.stringify(event)}\n\n`);
    },
    close: () => {
      server.closeAllConnections();
      server.close();
    },
  };
}

/** Start the console and wait for the link it prints. */
async function startReal(gateway: string): Promise<{ login: string; stop: () => Promise<void> }> {
  const child: ChildProcess = spawn(CONSOLE, ["serve", "--gateway", gateway, "--port", "0", "--web-dir", join(import.meta.dirname, "..", "dist")], { env: { ...process.env, PROVGATE_TOKEN: TOKEN, PYTHONUNBUFFERED: "1" }, stdio: ["ignore", "pipe", "pipe"] });
  const gone = new Promise<void>((resolve) => child.once("exit", () => {
      resolve();
    }));
  const login = await new Promise<string>((resolve, reject) => {
    let said = "";
    const read = (chunk: Buffer) => {
      said += chunk.toString();
      const link = /https?:\/\/\S+\/login\?code=\S+/.exec(said)?.[0];
      if (link !== undefined) resolve(link);
    };
    child.stdout?.on("data", read);
    child.stderr?.on("data", read);
    child.once("exit", () => {
      reject(new Error(`the console ended: ${said.replace(/code=\S+/g, "code=…")}`));
    });
  });
  return {
    login,
    stop: async () => {
      child.kill("SIGINT");
      await gone;
    },
  };
}

const live = (page: Page) => page.locator("#cp-live ~ .cp-live-body");
async function toLive(page: Page, url: string): Promise<void> {
  await page.goto(url);
  await page.locator("#cp-live").scrollIntoViewIfNeeded();
}

test("the real console: sign in by its link, refuse, lose an answer, and start again", async ({ page, context }) => {
  const gateway = await startGateway();
  let real = await startReal(gateway.url);
  try {
    await toLive(page, real.login);
    expect(page.url()).not.toMatch(/code=|key=/);
    await expect(live(page)).toContainText("2 calls wait, the soonest to run out at the top");
    await expect(live(page).locator(".cp-given__tool")).toContainText(SAMPLE_EVENTS.approval.tool);
    await page.getByRole("button", { name: "Refuse it" }).click();
    await expect(live(page)).toContainText("It was answered: refused.");
    expect(gateway.answers).toEqual([`${SAMPLE_EVENTS.approval.approval_id} deny`]);
    // The gateway carries the next answer out, but its reply is lost on the way.
    gateway.lose();
    await live(page).getByRole("button", { name: "Go to the next one" }).click();
    await expect(live(page).locator(".cp-given")).toContainText("second@bluesparrow.example");
    await page.getByRole("button", { name: "Refuse it" }).click();
    await expect(live(page)).toContainText("We cannot tell how this ended.");
    gateway.send({ type: "approval_resolved", ts: 1796000100, seq: 90, approval_id: "b-18", status: "denied" });
    await expect(live(page)).toContainText("It was answered: refused.");
    expect(gateway.answers).toHaveLength(2);
    // A new start is a new address with a new link.
    const old = new URL(real.login).origin;
    await real.stop();
    await expect(live(page)).toContainText("stopped answering", { timeout: 15_000 });
    real = await startReal(gateway.url);
    expect(new URL(real.login).origin).not.toBe(old);
    const next = await context.newPage();
    await toLive(next, real.login);
    await expect(live(next)).toContainText("Connected.");
  } finally {
    await real.stop();
    gateway.close();
  }
});
