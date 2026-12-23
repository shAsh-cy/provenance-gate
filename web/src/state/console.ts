// The console's API as the page uses it (ADR 0078): the session, the event
// stream and approvals, all on the page's own origin. Every request carries
// the page key in a header, which EventSource cannot do, so the stream is read
// with fetch. The console keeps the operator token; nothing here ever sees
// one. On a static host there is no console, and the state says so.
import { parseExact } from "../data/exactJson.ts";
import type { Fetch } from "../data/load.ts";
import { SseParser } from "../data/sse.ts";
import type { GatewayLink } from "../data/types.ts";
import { applyEvent, cutOff, initialLive, sameRequest, setApprovalStatus, stillWaits, type ApprovalItem, type ApprovalStatus, type LiveState } from "./live.ts";
import { RESOLUTIONS, cleanEvent, cleanLink, count, fields, known, number as secondsIn } from "./outside.ts";
import type { Keys } from "./pageKey.ts";

/**
 * idle: not looked yet. checking: asking for the session. absent: this page
 * has no console behind it. locked: there is a console, but this browser has
 * not opened its one-time link. ready: connected to the console. lost: the
 * console stopped answering; the page tries again by itself. recorded: a
 * public copy of the site plays a recording and asks no console.
 */
export type ConsolePhase = "idle" | "checking" | "absent" | "locked" | "ready" | "lost" | "recorded";

export interface ConsoleState {
  phase: ConsolePhase;
  link: GatewayLink | null;
  live: LiveState;
  /** Why the console is lost, when it said so. */
  reason: string | null;
  /** Waiting requests that are not in the list: how many, or "unread" when the list did not come. */
  missing: number | "unread";
  /** The gate's time in Unix seconds minus this page's own seconds since it opened, or null while nobody has told the time. The browser's clock is never asked. */
  clock: number | null;
  /** The requests that the latest list of the console named as waiting. */
  listed: readonly string[];
  /** Why the last approve or deny did not go through, in words, by approval id. */
  failures: Readonly<Record<string, string>>;
}

export const INITIAL_CONSOLE: ConsoleState = { phase: "idle", link: null, live: initialLive(), reason: null, missing: 0, clock: null, listed: [], failures: {} };

/** Longest pause a browser timer can take. */
const LONGEST = 2 ** 31 - 1;

/** A `link` message carries the connection in `gateway`. */
function linkFrom(message: unknown): GatewayLink | null {
  const from = fields(message);
  return from?.type === "link" ? cleanLink(from.gateway) : null;
}

/** Requests shown at most; the rest stay stopped at the gateway. */
const MAX_WAITING = 200;

/** An answer is sent once. When nothing readable comes back, the page cannot know what became of it. */
const UNSURE = "No clear answer came back from the console, so this page cannot tell whether yours counted.";
const NOT_ARRIVED = "Your answer did not arrive. The gate still holds this call, so you can answer again.";
const GONE = "The gate no longer holds this call, but this page cannot tell whether your answer counted.";
const VANISHED = "The gate no longer holds this call, and nobody told this page how it ended.";
const ANSWERED = "Your answer came too late: this call was answered already, here or somewhere else, or its time ran out.";

const REASONS: Record<string, string> = {
  too_many_tabs: "Too many tabs of this console are open. Close one of them.",
  busy: "The console is busy right now.",
};

/** The words for a code. Codes come from outside, so only the names listed here count. */
const wordsFor = (words: Record<string, string>, code: string): string | undefined => (Object.hasOwn(words, code) ? words[code] : undefined);

/** The console refused before it passed the answer on, so the call is where it was. */
const FAILURES: Record<string, string> = {
  old_address: "The console was started again at a new address, so your answer did not arrive. Open the new link from its terminal.",
  no_session: "This page was signed out. The call is still stopped.",
  bad_csrf: "You signed in again elsewhere, so this page had to start over. The call is still stopped; try again.",
  bad_origin: "This page is not on the console's own address.",
  busy: "The console is busy. The call is still stopped; try again in a moment.",
};

async function errorCode(response: Response): Promise<string> {
  // The console refuses its earlier address with one line of plain text, on every route.
  if (response.status === 403 && (response.headers.get("content-type") ?? "").startsWith("text/plain")) return "old_address";
  try {
    const body: unknown = await response.json();
    const code = fields(body)?.error;
    return typeof code === "string" ? code : "";
  } catch {
    return "";
  }
}

export class ConsoleClient {
  private readonly fetch: Fetch;
  private readonly publish: (state: ConsoleState) => void;
  private readonly wait: (ms: number) => Promise<void>;
  private readonly keys: Keys | null;
  /** Seconds since the page opened. It does not jump when someone sets the clock of the computer. */
  private readonly elapsed: () => number;
  private alarm: ReturnType<typeof setTimeout> | undefined;
  private state = INITIAL_CONSOLE;
  private csrf = "";
  /** A console answered since the page opened. One that is silent afterwards has gone; it was not missing. */
  private met = false;
  private run: AbortController | null = null;
  /** Requests for which an answer of this page went out and nothing readable came back. */
  private readonly unsure = new Set<string>();
  /** Requests that the gate's list named as waiting after their time was over here. The gate knows its time better than this page. */
  private readonly overruled = new Set<string>();

  constructor(fetcher: Fetch, publish: (state: ConsoleState) => void, keys: Keys | null = null, wait: (ms: number) => Promise<void> = (ms) => new Promise((r) => setTimeout(r, ms)), elapsed: () => number = () => performance.now() / 1000) {
    this.keys = keys;
    this.fetch = fetcher;
    this.publish = publish;
    this.wait = wait;
    this.elapsed = elapsed;
  }

  private set(patch: Partial<ConsoleState>): void {
    this.state = { ...this.state, ...patch };
    if (patch.live !== undefined || patch.clock !== undefined) this.runOut();
    this.publish(this.state);
  }

  /** Every time that arrives was written earlier, so the latest one of all is the nearest to the truth. */
  private heard(seconds: unknown): void {
    const now = secondsIn(seconds);
    if (now <= 0) return;
    const clock = now - this.elapsed();
    if (this.state.clock === null || clock > this.state.clock) this.set({ clock });
  }

  /** Close the calls whose time is over, and wake up for the next one. */
  private runOut(): void {
    clearTimeout(this.alarm);
    const { clock } = this.state;
    if (clock === null) return;
    const now = clock + this.elapsed();
    let next = Infinity;
    for (const { status, request } of this.state.live.approvals) {
      if (status !== "pending" || request.expires_at <= 0 || this.overruled.has(request.approval_id)) continue;
      if (request.expires_at > now) next = Math.min(next, request.expires_at);
      else this.state = { ...this.state, live: setApprovalStatus(this.state.live, request.approval_id, "expired", "clock") };
    }
    if (next < Infinity)
      this.alarm = setTimeout(() => {
        this.set({ live: this.state.live });
      }, Math.min((next - now) * 1000 + 50, LONGEST));
  }

  /** One request to the console, with the page key when there is one. The browser adds Origin itself. */
  private request(path: string, init: RequestInit = {}, headers: Record<string, string> = {}, key = this.keys?.current() ?? null): Promise<Response> {
    return this.fetch(path, { ...init, cache: "no-store", headers: { ...headers, ...(key === null ? {} : { "X-Provgate-Key": key }) } });
  }

  /** Look for a console and follow it until stopped. Reconnects with growing pauses. */
  async start(): Promise<void> {
    this.stop();
    const run = new AbortController();
    this.run = run;
    this.set({ phase: "checking" });
    const ended = () => run.signal.aborted;
    let pause = 1000;
    let refused = 0;
    for (let fresh = true; !ended(); fresh = false) {
      const found = await this.session(run.signal, fresh);
      if (ended() || found === "absent" || found === "locked") return;
      if (found === "ready") {
        const { opened, signedOut, reason } = await this.follow(run.signal);
        if (ended()) return;
        // Another tab may have signed in between the two requests, so look for its key once.
        refused = signedOut ? refused + 1 : 0;
        if (refused > 1) {
          this.set({ phase: "locked" });
          return;
        }
        if (opened) pause = 1000;
        this.set({ phase: "lost", reason });
      }
      await this.wait(pause);
      pause = Math.min(pause * 2, 15_000);
    }
  }

  stop(): void {
    this.run?.abort();
    this.run = null;
    clearTimeout(this.alarm);
  }

  /**
   * Ask for the session with each key worth trying. A new login replaces the
   * browser's session, so a key that worked before can stop working here.
   */
  private async signIn(signal: AbortSignal | null = null): Promise<Response> {
    const found = this.keys?.candidates() ?? [];
    for (const [i, key] of (found.length > 0 ? found : [null]).entries()) {
      const response = await this.request("/api/session", { signal }, {}, key);
      if (response.status === 401) {
        if (key !== null) this.keys?.refuse(key);
        if (i < found.length - 1) continue;
      }
      // Only the console's own answer counts, not a page that some other server sends for every path.
      const body = response.ok ? fields(await response.clone().json().catch(() => null)) : null;
      if (body?.schema === "provgate.console/1") {
        this.csrf = typeof body.csrf === "string" ? body.csrf : "";
        if (key !== null) this.keys?.accept(key);
      }
      return response;
    }
    throw new Error("unreachable: at least one request is made");
  }

  /** Another tab stored a new key, so its login replaced the session this page has. */
  async keyStored(): Promise<void> {
    if (this.run === null) return;
    if (this.state.phase === "locked") await this.start();
    // The new session has its own CSRF token. The calls on screen stay as they are.
    else await this.signIn(this.run.signal).catch(() => undefined);
  }

  /** A key just arrived in the address. Have it judged now, so that a reload keeps it, and follow it where the page is live. */
  async newKey(): Promise<void> {
    if (this.run !== null) {
      await this.start();
      return;
    }
    // Without a console the key stays in memory and is judged when one is found.
    await this.signIn().catch(() => undefined);
  }

  private async session(signal: AbortSignal, fresh: boolean): Promise<ConsolePhase> {
    let response: Response;
    try {
      response = await this.signIn(signal);
    } catch {
      const phase = fresh && !this.met ? "absent" : "lost";
      if (!signal.aborted) this.set({ phase, reason: null });
      return phase;
    }
    if (signal.aborted) return "idle";
    if (response.status === 401 || response.status === 403) {
      this.set({ phase: "locked" });
      return "locked";
    }
    const answer = (response.headers.get("content-type") ?? "").includes("text/html") ? null : await response.json().then(fields, () => null);
    if (!response.ok || answer?.schema !== "provgate.console/1") {
      const reason = wordsFor(REASONS, typeof answer?.error === "string" ? answer.error : "") ?? null;
      // A console that says it is busy is there, so the page waits for it.
      const phase = fresh && !this.met && reason === null ? "absent" : "lost";
      this.set({ phase, reason });
      return phase;
    }
    this.met = true;
    // No call on screen may just vanish. The list says which of them still wait, and an allowed one may have been used unseen.
    const kept = this.state.live.approvals.map((a): ApprovalItem => (a.status === "sending" ? { ...a, status: "unclear" } : a.status === "approved" ? { ...a, gap: true } : a));
    this.set({ link: cleanLink(answer.gateway) ?? { state: "unknown", url: "" }, live: cutOff({ ...this.state.live, approvals: kept }), missing: 0, listed: [] });
    this.heard(answer.now);
    return "ready";
  }

  /** Read which requests wait, and hold every request on screen against that list. */
  private async pending(signal: AbortSignal): Promise<void> {
    // What the page hears of while the list is on its way may be missing in it.
    const before = new Set(this.state.live.approvals.map((a) => a.request.approval_id));
    try {
      const response = await this.request("/api/approvals", { signal });
      const body = response.ok ? fields(parseExact(await response.text())) : null;
      if (signal.aborted) return;
      if (!Array.isArray(body?.approvals)) {
        this.set({ missing: "unread" });
        return;
      }
      this.heard(body.now);
      const items: unknown[] = body.approvals;
      let { live } = this.state;
      const here = new Set<string>();
      const over = new Map<string, ApprovalStatus>();
      let missing = count(body.dropped) + Math.max(0, items.length - MAX_WAITING);
      for (const item of items.slice(0, MAX_WAITING)) {
        const from = fields(item);
        const ended = known(RESOLUTIONS, from?.status);
        if (ended !== undefined && typeof from?.approval_id === "string") over.set(from.approval_id, ended);
        if (from?.status !== "pending") continue;
        // The list has no event number. These requests came after every refusal the page will be told of.
        const event = cleanEvent({ ...from, type: "approval_requested", ts: from.created_at, seq: Number.MAX_SAFE_INTEGER });
        if (event?.type !== "approval_requested") {
          missing += 1;
          continue;
        }
        here.add(event.approval_id);
        const old = live.approvals.find((a) => a.request.approval_id === event.approval_id);
        if (old === undefined) live = applyEvent(live, event);
        else if (old.status === "pending" && !sameRequest(old.request, event)) live = applyEvent(live, { ...event, ts: old.request.ts, seq: old.request.seq });
      }
      // The gate's own list settles every open call, but only a whole list says that one is gone.
      const failures = { ...this.state.failures };
      for (const { status, by, gap, request } of live.approvals) {
        const id = request.approval_id;
        const ended = over.get(id);
        const open = status === "unclear" || status === "pending";
        if ((open || by === "clock") && ended !== undefined) live = setApprovalStatus(live, id, ended);
        else if (status === "unclear" && here.has(id)) {
          live = setApprovalStatus(live, id, "pending");
          this.unsure.delete(id);
          if (failures[id] === VANISHED) Reflect.deleteProperty(failures, id);
          else failures[id] = NOT_ARRIVED;
        } else if (here.has(id) && (by === "clock" || gap === true)) {
          if (by === "clock") this.overruled.add(id);
          live = stillWaits(live, id);
        } else if (open && missing === 0 && before.has(id) && !here.has(id)) {
          live = setApprovalStatus(live, id, "unclear");
          failures[id] = status === "unclear" && failures[id] !== VANISHED ? GONE : VANISHED;
        }
      }
      this.set({ live, missing, failures, listed: [...here] });
    } catch {
      if (!signal.aborted) this.set({ missing: "unread" });
    }
  }

  /** Read the stream until it ends. `opened` is false when the console refused it, with the reason it gave. */
  private async follow(signal: AbortSignal): Promise<{ opened: boolean; signedOut: boolean; reason: string | null }> {
    let opened = false;
    try {
      const response = await this.request("/api/events", { signal }, { Accept: "text/event-stream" });
      if (!response.ok || response.body === null) return { opened, signedOut: response.status === 401 || response.status === 403, reason: wordsFor(REASONS, await errorCode(response)) ?? null };
      const reader = response.body.getReader();
      // Leaving the view ends the stream at once, also between two events.
      const leave = () => void reader.cancel().catch(() => undefined);
      signal.addEventListener("abort", leave, { once: true });
      if (signal.aborted) leave();
      else {
        opened = true;
        this.set({ phase: "ready", reason: null });
        // Read after the stream has opened, so that no request falls between the two.
        if (this.state.link?.state === "connected") void this.pending(signal);
      }
      const decoder = new TextDecoder();
      const parser = new SseParser();
      for (;;) {
        const { done, value } = await reader.read();
        if (done || signal.aborted) break;
        for (const { data } of parser.feed(decoder.decode(value, { stream: true }))) this.receive(data, signal);
      }
    } catch {
      // A reset stream ends like a closed one: the loop connects again.
    }
    return { opened, signedOut: false, reason: null };
  }

  private receive(data: string, signal: AbortSignal): void {
    let value: unknown;
    try {
      value = parseExact(data);
    } catch {
      this.lost(data);
      return;
    }
    const link = linkFrom(value);
    if (link !== null) {
      const before = this.state.link;
      this.set({ link, ...(link.state === "connected" ? {} : { live: cutOff(this.state.live) }) });
      this.heard(fields(value)?.ts);
      // While the gateway was away the list could not be read, and requests may have come. A message that the console left out may have been one, too.
      if (link.state === "connected" && (before?.state !== "connected" || (link.dropped ?? 0) > (before.dropped ?? 0))) void this.pending(signal);
      return;
    }
    const event = cleanEvent(value);
    if (event !== null) {
      this.heard(event.ts);
      this.set({ live: applyEvent(this.state.live, event) });
      // A gateway that says hello may be a new one, which knows none of the calls on screen.
      // And while nobody has told the time, only the list can say that a new call still waits.
      if (event.type === "hello" || (event.type === "approval_requested" && this.state.clock === null)) void this.pending(signal);
    } else if (fields(value)?.type === "approval_requested") this.lost(data);
  }

  /** A message that cannot be read. When it is a request, the reader must know that one more call waits. */
  private lost(data: string): void {
    const { missing } = this.state;
    if (data.includes('"approval_requested"') && missing !== "unread") this.set({ missing: missing + 1 });
  }

  /** What became of an answer. An event of the gate that arrived meanwhile knows better and stays. */
  private settle(id: string, status: ApprovalStatus, words: string | null, by?: "you"): void {
    const now = this.state.live.approvals.find((a) => a.request.approval_id === id)?.status;
    // The event of one's own answer can come before the reply to it.
    if (now !== "sending" && now !== "unclear" && !(by === "you" && now === status)) return;
    const failures = Object.fromEntries(Object.entries(this.state.failures).filter(([key]) => key !== id));
    this.set({ live: setApprovalStatus(this.state.live, id, status, by), failures: words === null ? failures : { ...failures, [id]: words } });
  }

  /** Send one answer. It ends in what the gate or the console said, or in "unclear", never in a guess. */
  async resolve(id: string, verdict: "approve" | "deny"): Promise<void> {
    const item = this.state.live.approvals.find((a) => a.request.approval_id === id);
    // One answer at a time: a second press while one is on its way does nothing.
    if (item?.status !== "pending") return;
    // A computer that slept wakes up later than its timers.
    this.runOut();
    if (this.state.live.approvals.some((a) => a.request.approval_id === id && a.status === "expired")) {
      this.publish(this.state);
      return;
    }
    this.set({ live: setApprovalStatus(this.state.live, id, "sending") });
    let code = "";
    try {
      const response = await this.request(`/api/approvals/${encodeURIComponent(id)}/${verdict}`, { method: "POST" }, { "X-Provgate-CSRF": this.csrf });
      if (response.ok) {
        const said = known(RESOLUTIONS, await response.json().then((body: unknown) => fields(body)?.status, () => null));
        if (said !== undefined) {
          this.settle(id, said, null, "you");
          return;
        }
        // Some other server can answer for the console. What it says is no answer.
      } else code = await errorCode(response);
    } catch {
      // Nothing came back.
    }
    const words = wordsFor(FAILURES, code);
    if (words !== undefined) {
      this.settle(id, this.unsure.has(id) ? "unclear" : "pending", words);
      // Another tab may have signed in again: start over with the key it stored, or say that the link has expired.
      if (code === "no_session" || code === "bad_csrf" || code === "old_address") void this.start();
      return;
    }
    if (code === "approval_not_pending" || code === "unknown_approval") {
      this.settle(id, "unclear", this.unsure.has(id) ? GONE : ANSWERED);
      return;
    }
    this.unsure.add(id);
    this.settle(id, "unclear", UNSURE);
    if (this.run !== null) await this.pending(this.run.signal);
  }

  /** Ask the gate again which calls wait: the way out of "we cannot tell". */
  async recheck(): Promise<void> {
    if (this.run !== null) await this.pending(this.run.signal);
  }
}
