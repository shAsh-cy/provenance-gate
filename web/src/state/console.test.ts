import { expect, test } from "vitest";
import type { Fetch } from "../data/load.ts";
import { DECISION, eventStream, memoryStorage, must, settle, WAITING } from "../testing.ts";
import { answerWords } from "./approvals.ts";
import { ConsoleClient, type ConsoleState } from "./console.ts";
import { PAGE_KEY, PageKey, type Keys } from "./pageKey.ts";

const LINK = { state: "connected", url: "http://127.0.0.1:8787" } as const;
const SESSION = { schema: "provgate.console/1", console_version: "0.1.0", csrf: "t0k", gateway: LINK };
const KEY = "page-key-0123456789";
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

/** A stub console that follows schemas/console.schema.json. */
function stub(routes: Record<string, (key: string | undefined) => Response | Promise<Response>>, keys: Keys = new PageKey(memoryStorage({ [PAGE_KEY]: KEY }))) {
  const calls: { url: string; init: RequestInit | undefined }[] = [];
  const states: ConsoleState[] = [];
  const waits: number[] = [];
  const fetcher: Fetch = (url, init) => {
    calls.push({ url, init });
    const route = routes[url];
    return route === undefined ? Promise.resolve(json({ error: "not_found" }, 404)) : Promise.resolve(route((init?.headers as Record<string, string>)["X-Provgate-Key"]));
  };
  const slept = { seconds: 0 };
  const client = new ConsoleClient(
    fetcher,
    (s) => states.push(s),
    keys,
    (ms) => {
      waits.push(ms);
      return waits.length > 3 ? new Promise(() => undefined) : Promise.resolve();
    },
    () => performance.now() / 1000 + slept.seconds,
  );
  return { slept, client, calls, waits, now: () => states.at(-1) };
}

test("a static host has no console", async () => {
  for (const answer of [
    () => json({}, 404),
    () => new Response("<!doctype html>", { status: 200, headers: { "content-type": "text/html" } }),
    () => json({ schema: "other" }),
    () => new Response("not json", { status: 200 }),
    () => Promise.reject(new TypeError("network")),
  ]) {
    const s = stub({ "/api/session": answer });
    await s.client.start();
    expect(s.now()?.phase).toBe("absent");
  }
});

test("a browser without a session is locked out", async () => {
  const s = stub({ "/api/session": () => json({ error: "no_session" }, 401) });
  await s.client.start();
  expect(s.now()?.phase).toBe("locked");
});

test("it lists waiting requests, follows events and sends the CSRF token, never a bearer token", async () => {
  const stream = eventStream();
  const s = stub({
    "/api/session": () => json(SESSION),
    "/api/approvals": () => json({ approvals: [WAITING, { ...WAITING, approval_id: "old", status: "denied" }] }),
    "/api/events": () => stream.response,
    "/api/approvals/a1/approve": () => json({ approval_id: "a1", status: "approved" }),
  });
  void s.client.start();
  await settle();
  expect(s.now()?.phase).toBe("ready");
  expect(s.now()?.live.approvals.map((a) => [a.request.approval_id, a.status])).toEqual([["a1", "pending"]]);
  stream.send(DECISION);
  stream.send({ type: "link", ts: 1, gateway: { ...LINK, state: "unreachable", retry_in_s: 4 } });
  await settle();
  expect(s.now()?.live.decisions).toHaveLength(1);
  expect(s.now()?.link?.state).toBe("unreachable");
  await s.client.resolve("a1", "approve");
  expect(s.now()?.live.approvals[0]?.status).toBe("approved");
  const post = s.calls.find((c) => c.url.endsWith("/approve"));
  expect(post?.init?.headers).toEqual({ "X-Provgate-CSRF": "t0k", "X-Provgate-Key": KEY });
  for (const call of s.calls) {
    expect((call.init?.headers as Record<string, string>)["X-Provgate-Key"]).toBe(KEY);
    expect(call.url).not.toContain(KEY);
  }
  expect(JSON.stringify(s.calls)).not.toMatch(/authorization|bearer/i);
  s.client.stop();
});

/** A console with one waiting call, whose list and answers the test controls. */
async function waiting(more: Record<string, () => Response | Promise<Response>> = {}) {
  const stream = eventStream();
  const at = { answer: () => json({ error: "gateway_unavailable" }, 503) as Response | Promise<Response>, list: [WAITING] as unknown[], dropped: 0 };
  const s = stub({
    "/api/session": () => json(SESSION),
    "/api/approvals": () => json({ approvals: at.list, dropped: at.dropped }),
    "/api/events": () => stream.response,
    "/api/approvals/a1/approve": () => at.answer(),
    "/api/approvals/a1/deny": () => at.answer(),
    ...more,
  });
  void s.client.start();
  await settle();
  const seen = () => ({ status: s.now()?.live.approvals[0]?.status, says: s.now()?.failures.a1 });
  return { ...s, stream, at, seen, posts: () => s.calls.filter((c) => c.init?.method === "POST").length };
}
const resolved = (status: string) => ({ type: "approval_resolved", ts: 3, seq: 9, approval_id: "a1", status });
const late = () => json({ error: "approval_not_pending" }, 409);
const lost = () => Promise.reject(new TypeError("network"));

test.each([
  ["busy", 503, "still stopped"],
  ["bad_origin", 403, "not on the console's own address"],
])("an answer the console refused with %s leaves the call waiting, and says why", async (error, status, words) => {
  const s = await waiting();
  s.at.answer = () => json({ error }, status);
  await s.client.resolve("a1", "approve");
  expect(s.seen()).toEqual({ status: "pending", says: expect.stringContaining(words) as string });
  s.client.stop();
});

test.each([
  ["the network fails", lost],
  ["the gateway gives no answer", () => json({ error: "gateway_unavailable" }, 503)],
  ["the answer is not the console's", () => new Response("oops", { status: 500 })],
  ["a 200 that nobody can read", () => new Response("<html>", { status: 200 })],
  ["a 200 without a status", () => json({})],
])("a lost answer: %s. The gate's own list decides, and without it the page cannot tell", async (_, answer) => {
  for (const verdict of ["approve", "deny"] as const) {
    const s = await waiting();
    s.at.answer = answer;
    // Still in the list: the answer did not arrive.
    await s.client.resolve("a1", verdict);
    expect(s.seen()).toEqual({ status: "pending", says: expect.stringContaining("did not arrive") as string });
    // Gone from the list: it was answered, but nobody said how.
    s.at.list = [];
    await s.client.resolve("a1", verdict);
    expect(s.seen()).toEqual({ status: "unclear", says: expect.stringContaining("cannot tell whether your answer counted") as string });
    // An unclear call takes no second answer, and the gate can still settle it.
    await s.client.resolve("a1", verdict);
    expect(s.posts()).toBe(2);
    s.stream.send(resolved("approved"));
    await settle();
    expect(s.seen().status).toBe("approved");
    s.client.stop();
  }
});

test("a call runs out by the time of the gate, not by the clock of the browser", async () => {
  for (const [told, status] of [[1796000299, "pending"], [1796000300, "expired"]] as const) {
    const s = await waiting({ "/api/session": () => json({ ...SESSION, now: told }) });
    expect(s.now()?.live.approvals[0]).toMatchObject({ status, ...(status === "expired" ? { by: "clock" } : {}) });
    s.client.stop();
  }
  // Any later time moves it on: the list, a link message or an event. An older one does not turn it back.
  const s = await waiting();
  s.stream.send({ type: "link", ts: 1796000200, gateway: LINK });
  s.stream.send({ ...DECISION, ts: 1796000100 });
  await settle();
  expect(s.seen().status).toBe("pending");
  s.stream.send({ ...DECISION, ts: 1796000400 });
  await settle();
  expect(s.seen().status).toBe("expired");
  await s.client.resolve("a1", "approve");
  expect(s.posts()).toBe(0);
  // What the gate itself says then replaces the page's own sum.
  s.stream.send(resolved("denied"));
  await settle();
  expect(s.now()?.live.approvals[0]).toEqual(expect.not.objectContaining({ by: "clock" }));
  expect(s.seen().status).toBe("denied");
  s.client.stop();
});

test("time passes without a message", async () => {
  const s = await waiting({ "/api/session": () => json({ ...SESSION, now: 1796000299.8 }) });
  expect(s.seen().status).toBe("pending");
  await new Promise((r) => setTimeout(r, 500));
  expect(s.seen().status).toBe("expired");
  s.client.stop();
});

test("a computer that slept past the end of a call sends no answer to it", async () => {
  const s = await waiting({ "/api/session": () => json({ ...SESSION, now: 1796000200 }) });
  expect(s.seen().status).toBe("pending");
  // No timer ran and no message came while it slept.
  s.slept.seconds = 3600;
  await s.client.resolve("a1", "approve");
  expect([s.seen().status, s.posts()]).toEqual(["expired", 0]);
  s.client.stop();
});

test("the list of the gate is right when it names a call whose time is over here", async () => {
  const s = await waiting();
  s.at.list = [];
  s.stream.send({ ...DECISION, ts: 1796000400 });
  await settle();
  expect(s.seen().status).toBe("expired");
  s.at.list = [WAITING];
  await s.client.recheck();
  expect(s.now()?.live.approvals[0]).toEqual(expect.not.objectContaining({ by: "clock" }));
  expect(s.seen().status).toBe("pending");
  // Another message does not close it again, and an answer goes out.
  s.stream.send({ ...DECISION, seq: 12, ts: 1796000500 });
  await settle();
  s.at.answer = () => json({ approval_id: "a1", status: "approved" });
  await s.client.resolve("a1", "approve");
  expect([s.seen().status, s.posts()]).toEqual(["approved", 1]);
  s.client.stop();
});

test("nobody is said to have been silent when an answer may have passed this page by", async () => {
  const words = "We do not know if somebody answered.";
  const away = { type: "link", ts: 5, gateway: { ...LINK, state: "unreachable" } };
  for (const list of [[], [{ ...WAITING, status: "expired" }]]) {
    const s = await waiting();
    s.stream.send(away);
    s.at.list = list;
    s.stream.send({ type: "link", ts: 6, gateway: LINK });
    await settle();
    s.stream.send({ ...resolved("expired"), ts: 1796000300 });
    await settle();
    expect(answerWords(must(s.now()?.live.approvals[0]))).toEqual({ title: "It has run out", detail: words });
    s.client.stop();
  }
  // Without the list the page only knows that it was away for a time.
  const t = await waiting();
  t.stream.send(away);
  t.stream.send({ ...resolved("expired"), ts: 1796000300 });
  await settle();
  expect(answerWords(must(t.now()?.live.approvals[0]))?.detail).toBe(words);
  t.client.stop();
  // The list named it as waiting after the gap, so its silence until the end was seen.
  const u = await waiting();
  u.stream.send(away);
  u.stream.send({ type: "link", ts: 6, gateway: LINK });
  await settle();
  u.stream.send({ ...resolved("expired"), ts: 1796000300 });
  await settle();
  expect(answerWords(must(u.now()?.live.approvals[0]))?.detail).toContain("Nobody answered in time");
  u.client.stop();
});

test("every call on screen is held against the list when the gateway comes back", async () => {
  const back = async (list: unknown[], dropped = 0) => {
    const s = await waiting();
    Object.assign(s.at, { list, dropped });
    s.stream.send({ type: "link", ts: 5, gateway: { ...LINK, state: "unreachable" } });
    s.stream.send({ type: "link", ts: 6, gateway: LINK });
    await settle();
    s.client.stop();
    return s.seen();
  };
  expect(await back([])).toEqual({ status: "unclear", says: expect.stringContaining("nobody told this page how it ended") as string });
  expect(await back([{ ...WAITING, status: "used" }])).toMatchObject({ status: "used" });
  expect(await back([WAITING])).toEqual({ status: "pending", says: undefined });
  // A list with a gap in it proves nothing.
  expect(await back([], 1)).toMatchObject({ status: "pending" });
});

test("a request that arrives while the list is on its way is not taken for gone, and a changed one is replaced", async () => {
  const s = await waiting();
  let finish: (r: Response) => void = () => undefined;
  const list = new Promise<Response>((r) => (finish = r));
  const t = await waiting({ "/api/approvals": () => list });
  t.stream.send({ ...WAITING, type: "approval_requested", ts: 2, seq: 3 });
  await settle();
  finish(json({ approvals: [], dropped: 0 }));
  await settle();
  expect(t.seen().status).toBe("pending");
  t.client.stop();
  s.at.list = [{ ...WAITING, arguments: { to: "other@x.example" } }];
  await s.client.recheck();
  expect(s.now()?.live.approvals[0]?.request).toMatchObject({ again: 1, sent: [["to", "other@x.example"]] });
  s.client.stop();
});

test("a message that the console left out is told at once, and the list is read again", async () => {
  const s = await waiting();
  const reads = () => s.calls.filter((c) => c.url === "/api/approvals").length;
  const before = reads();
  s.at.dropped = 1;
  s.stream.send({ type: "link", ts: 5, gateway: { ...LINK, dropped: 1 } });
  await settle();
  expect([s.now()?.link?.dropped, s.now()?.missing, reads()]).toEqual([1, 1, before + 1]);
  s.stream.send({ type: "link", ts: 6, gateway: { ...LINK, dropped: 1 } });
  await settle();
  expect(reads()).toBe(before + 1);
  s.client.stop();
});

test("a gateway that says hello again has its list read again", async () => {
  const s = await waiting();
  s.at.list = [];
  s.stream.send({ type: "hello", ts: 5, seq: 0, gateway_version: "0.1.0", schema_version: 1, mode: "B" });
  await settle();
  expect(s.seen()).toEqual({ status: "unclear", says: expect.stringContaining("nobody told this page") as string });
  s.client.stop();
});

test("an allowed call that was not made in time was not sent, unless a use was recorded", async () => {
  const ends = async (...events: [string, number][]) => {
    const s = await waiting();
    s.at.answer = () => json({ approval_id: "a1", status: "approved" });
    if (events[0]?.[0] !== "expired") await s.client.resolve("a1", "approve");
    for (const [status, ts] of events) s.stream.send({ ...resolved(status), ts });
    await settle();
    s.client.stop();
    return answerWords(must(s.now()?.live.approvals[0]))?.detail;
  };
  expect(await ends(["approved", 1796000010], ["expired", 1796000301])).toBe("You allowed this call, but it was not made in time. Nothing was sent.");
  expect(await ends(["approved", 1796000010], ["used", 1796000011], ["expired", 1796000301])).toBe("The call was allowed once, and the agent has used that.");
  // The gate has a limit for open requests and gives up the oldest one.
  expect(await ends(["expired", 1796000050])).toContain("before its time was over");
  expect(await ends(["expired", 1796000300])).toContain("Nobody answered in time");
});

test("a list that names the end of a lost answer settles it", async () => {
  const s = await waiting();
  s.at.answer = lost;
  s.at.list = [{ ...WAITING, status: "approved" }];
  await s.client.resolve("a1", "approve");
  expect(s.seen().status).toBe("approved");
  s.client.stop();
});

test("a list that is not whole never says that a call is gone, and asking again settles it", async () => {
  const s = await waiting();
  s.at.answer = lost;
  Object.assign(s.at, { list: [], dropped: 1 });
  await s.client.resolve("a1", "approve");
  expect(s.seen()).toEqual({ status: "unclear", says: expect.stringContaining("cannot tell whether yours counted") as string });
  Object.assign(s.at, { list: [WAITING], dropped: 0 });
  await s.client.recheck();
  expect(s.seen().status).toBe("pending");
  s.client.stop();
  await s.client.recheck();
});

test("a 409 never brings the call back to waiting", async () => {
  const s = await waiting();
  s.at.answer = late;
  await s.client.resolve("a1", "approve");
  expect(s.seen()).toEqual({ status: "unclear", says: expect.stringContaining("too late") as string });
  s.stream.send(resolved("expired"));
  await settle();
  expect(s.seen().status).toBe("expired");
  s.client.stop();
});

test("what the gate says while an answer is on its way wins over the late refusal of that answer", async () => {
  for (const status of ["approved", "denied"]) {
    const s = await waiting();
    let finish: (r: Response) => void = () => undefined;
    s.at.answer = () => new Promise((r) => (finish = r));
    const sent = s.client.resolve("a1", "deny");
    await settle();
    expect(s.seen().status).toBe("sending");
    // A second press while one is on its way sends nothing.
    await s.client.resolve("a1", "approve");
    expect(s.posts()).toBe(1);
    s.stream.send(resolved(status));
    await settle();
    finish(late());
    await sent;
    expect(s.seen().status).toBe(status);
    s.client.stop();
  }
});

test("the console's own word for the end counts, and the page knows that it was its answer", async () => {
  const s = await waiting();
  s.at.answer = () => json({ approval_id: "a1", status: "denied" });
  await s.client.resolve("a1", "approve");
  expect(s.now()?.live.approvals[0]).toMatchObject({ status: "denied", by: "you" });
  s.client.stop();
});

test("a call whose end is unknown stays on the page when the console comes back", async () => {
  let streams = 0;
  const before = eventStream();
  const s = await waiting({ "/api/events": () => (streams++ === 0 ? before.response : eventStream().response) });
  s.at.answer = lost;
  s.at.list = [];
  await s.client.resolve("a1", "approve");
  before.close();
  await settle();
  expect(streams).toBe(2);
  expect(s.seen().status).toBe("unclear");
  s.client.stop();
});

test("a request that cannot be read is counted, whatever is wrong with it", async () => {
  const s = await waiting();
  s.stream.raw('data: {"type":"approval_requested",\n\n');
  s.stream.send({ type: "approval_requested", approval_id: "../x" });
  s.stream.raw("data: {\n\n");
  s.stream.send({ type: "decision" });
  await settle();
  expect(s.now()?.missing).toBe(2);
  s.client.stop();
});

test("a lost console is reported and tried again with growing pauses", async () => {
  let up = true;
  const s = stub({
    "/api/session": () => (up ? json(SESSION) : json({}, 502)),
    "/api/events": () => {
      up = false;
      return new Response(null, { status: 200 });
    },
  });
  void s.client.start();
  await settle();
  expect(s.now()?.phase).toBe("lost");
  expect(s.waits.slice(0, 3)).toEqual([1000, 2000, 4000]);
  s.client.stop();
});

test("a new start keeps the calls and answers that this page has seen", async () => {
  let streams = 0;
  const before = eventStream();
  const after = eventStream();
  const s = await waiting({ "/api/events": () => (streams++ === 0 ? before.response : after.response) });
  before.send(DECISION);
  before.send({ type: "approval_resolved", ts: 2, seq: 3, approval_id: "a1", status: "approved" });
  await settle();
  s.client.stop();
  s.at.list = [];
  void s.client.start();
  await settle();
  expect(streams).toBe(2);
  expect(s.now()?.live).toMatchObject({ decisionsSeen: 1, decisions: [{ decision_id: DECISION.decision_id }] });
  expect(s.seen().status).toBe("approved");
  // It may have been used while nobody looked, so its end does not say that it was not.
  after.send({ type: "approval_resolved", ts: 3, seq: 4, approval_id: "a1", status: "expired" });
  await settle();
  expect(s.now()?.live.approvals[0]).toMatchObject({ status: "expired", end: "unknown" });
  s.client.stop();
});

test.each([
  ["silent", () => Promise.reject(new TypeError("network"))],
  ["replaced by another server", () => Promise.resolve(json({}, 404))],
])("a console that was there and is %s at the next start is lost, not absent, and is tried again", async (_, gone) => {
  let up = true;
  const s = stub({ "/api/session": () => (up ? json(SESSION) : gone()), "/api/events": () => eventStream().response });
  void s.client.start();
  await settle();
  expect(s.now()?.phase).toBe("ready");
  s.client.stop();
  up = false;
  void s.client.start();
  await settle();
  expect(s.now()?.phase).toBe("lost");
  expect(s.waits.slice(0, 3)).toEqual([1000, 2000, 4000]);
  s.client.stop();
});

test("a session that ends during the stream locks the page", async () => {
  const s = stub({ "/api/session": () => json(SESSION), "/api/events": () => json({ error: "no_session" }, 401) });
  await s.client.start();
  expect(s.now()?.phase).toBe("locked");
});

test("a page whose key was replaced uses the key another tab stored, else it is locked", async () => {
  for (const other of ["newer-key-0123456789", null]) {
    const storage = memoryStorage({ [PAGE_KEY]: KEY });
    let valid = KEY;
    const guarded = (ok: () => Response) => (key: string | undefined) => (key === valid ? ok() : json({ error: "no_session" }, 401));
    const s = stub(
      {
        "/api/session": guarded(() => json(SESSION)),
        "/api/approvals": guarded(() => json({ approvals: [WAITING] })),
        "/api/events": guarded(() => eventStream().response),
        "/api/approvals/a1/approve": guarded(() => json({ approval_id: "a1", status: "approved" })),
      },
      new PageKey(storage),
    );
    void s.client.start();
    await settle();
    expect(s.now()?.phase).toBe("ready");
    valid = "newer-key-0123456789";
    if (other !== null) storage.setItem(PAGE_KEY, other);
    await s.client.resolve("a1", "approve");
    await settle();
    expect(s.now()?.phase).toBe(other === null ? "locked" : "ready");
    if (other === null) expect(s.now()?.failures.a1).toContain("signed out");
    else expect(s.now()?.live.approvals[0]?.status).toBe("approved");
    s.client.stop();
  }
});

test("a key stored by another tab is used from the next request on, and unlocks a locked page", async () => {
  const NEWER = "newer-key-0123456789";
  const storage = memoryStorage({ [PAGE_KEY]: KEY });
  let valid = KEY;
  const guarded = (ok: () => Response) => (key: string | undefined) => (key === valid ? ok() : json({ error: "no_session" }, 401));
  const s = stub(
    {
      "/api/session": guarded(() => json({ ...SESSION, csrf: `csrf of ${valid}` })),
      "/api/approvals": guarded(() => json({ approvals: [WAITING] })),
      "/api/events": guarded(() => eventStream().response),
      "/api/approvals/a1/deny": guarded(() => json({ approval_id: "a1", status: "denied" })),
    },
    new PageKey(storage),
  );
  await s.client.keyStored();
  expect(s.calls).toEqual([]);
  void s.client.start();
  await settle();
  valid = NEWER;
  storage.setItem(PAGE_KEY, NEWER);
  await s.client.keyStored();
  expect(s.now()?.phase).toBe("ready");
  await s.client.resolve("a1", "deny");
  expect(s.calls.at(-1)?.init?.headers).toEqual({ "X-Provgate-CSRF": `csrf of ${NEWER}`, "X-Provgate-Key": NEWER });
  expect(s.now()?.live.approvals[0]?.status).toBe("denied");
  valid = "third-key-0123456789";
  await s.client.start();
  expect(s.now()?.phase).toBe("locked");
  storage.setItem(PAGE_KEY, valid);
  void s.client.keyStored();
  await settle();
  expect(s.now()?.phase).toBe("ready");
  s.client.stop();
});

test("a new key is judged at once: a good one is stored, a made-up one leaves the old one in use", async () => {
  const good = "fresh-key-0123456789";
  for (const [arrived, kept] of [[good, good], ["made-up-key-0123456789", KEY]] as const) {
    const storage = memoryStorage({ [PAGE_KEY]: KEY });
    const keys = new PageKey(storage);
    keys.take({ hash: `#key=${arrived}`, pathname: "/", search: "" }, { replaceState: () => undefined });
    const s = stub({ "/api/session": (key) => (key === kept ? json(SESSION) : json({ error: "no_session" }, 401)), "/api/events": () => eventStream().response }, keys);
    await s.client.newKey();
    expect(storage.map.get(PAGE_KEY)).toBe(kept);
    expect(s.calls.every((c) => c.url === "/api/session")).toBe(true);
    void s.client.start();
    await settle();
    expect(s.calls.at(-1)?.init?.headers).toMatchObject({ "X-Provgate-Key": kept });
    s.client.stop();
  }
});

test("no answer but the console's own makes a key count", async () => {
  const storage = memoryStorage();
  const keys = new PageKey(storage);
  keys.take({ hash: `#key=${KEY}`, pathname: "/", search: "" }, { replaceState: () => undefined });
  const s = stub({ "/api/session": () => new Response("<!doctype html>", { headers: { "content-type": "text/html" } }) }, keys);
  await s.client.newKey();
  expect(storage.map.size).toBe(0);
  const off = stub({ "/api/session": () => Promise.reject(new TypeError("network")) }, keys);
  await off.client.newKey();
  expect(keys.candidates()).toEqual([KEY]);
});

test("a console that is busy or has too many tabs says so and is tried again", async () => {
  const busy = stub({ "/api/session": () => json({ error: "busy" }, 503) });
  void busy.client.start();
  await settle();
  expect(busy.now()).toMatchObject({ phase: "lost", reason: "The console is busy right now." });
  const full = stub({ "/api/session": () => json(SESSION), "/api/events": () => json({ error: "too_many_tabs" }, 503) });
  void full.client.start();
  await settle();
  expect(full.now()?.reason).toContain("Too many tabs");
  expect(full.waits).toEqual([1000, 2000, 4000, 8000]);
});

test("requests the page cannot show are counted, and the list is read again when the gateway is back", async () => {
  const stream = eventStream();
  let list = () => json({ approvals: [WAITING, { ...WAITING, approval_id: "../x" }], dropped: 2 });
  const s = stub({ "/api/session": () => json(SESSION), "/api/approvals": () => list(), "/api/events": () => stream.response });
  void s.client.start();
  await settle();
  expect(s.now()?.missing).toBe(3);
  const link = async (state: string) => {
    stream.send({ type: "link", ts: 1, gateway: { ...LINK, state } });
    await settle();
  };
  for (const [answer, missing] of [
    [() => json({ error: "gateway_bad_answer" }, 502), "unread"],
    [() => json({ approvals: [WAITING, { ...WAITING, approval_id: "a2" }] }), 0],
    [() => new Response("oops"), "unread"],
  ] as const) {
    list = answer;
    await link("unreachable");
    await link("connected");
    expect(s.now()?.missing).toBe(missing);
  }
  expect(s.now()?.live.approvals.map((a) => a.request.approval_id)).toEqual(["a1", "a2"]);
  s.client.stop();
});

test("leaving the view cancels the stream", async () => {
  let cancelled = false;
  const body = new ReadableStream({
    cancel: () => {
      cancelled = true;
    },
  });
  const s = stub({ "/api/session": () => json(SESSION), "/api/events": () => new Response(body, { status: 200 }) });
  void s.client.start();
  await settle();
  s.client.stop();
  await settle();
  expect(cancelled).toBe(true);
});

test("the event of one's own answer may come before the reply; someone else's answer stays theirs", async () => {
  for (const [event, by] of [["approved", "you"], ["denied", undefined]] as const) {
    const s = await waiting();
    let finish: (r: Response) => void = () => undefined;
    s.at.answer = () => new Promise((r) => (finish = r));
    const sent = s.client.resolve("a1", "approve");
    await settle();
    s.stream.send(resolved(event));
    await settle();
    finish(json({ approval_id: "a1", status: "approved" }));
    await sent;
    expect(s.now()?.live.approvals[0]).toMatchObject({ status: event });
    expect(s.now()?.live.approvals[0]?.by).toBe(by);
    s.client.stop();
  }
});

test("without a key the header is left out", async () => {
  const seen: (RequestInit | undefined)[] = [];
  const client = new ConsoleClient(
    (_, init) => {
      seen.push(init);
      return Promise.resolve(json({ error: "no_session" }, 401));
    },
    () => undefined,
  );
  await client.start();
  expect(seen[0]?.headers).toEqual({});
});

test("a link state from a newer console is shown as unknown, and broken messages are skipped", async () => {
  const stream = eventStream();
  const s = stub({ "/api/session": () => json({ ...SESSION, gateway: "?" }), "/api/events": () => stream.response });
  void s.client.start();
  await settle();
  expect(s.now()?.link?.state).toBe("unknown");
  stream.raw("data: {\n\ndata: 3\n\n");
  stream.send({ type: "link", ts: 1, gateway: LINK });
  stream.send({ type: "link", ts: 2, gateway: { ...LINK, state: "sleeping" } });
  await settle();
  expect(s.now()?.link?.state).toBe("unknown");
  s.client.stop();
});

test("after the console restarts, its plain 403 is neither parsed nor asked for again and again", async () => {
  const refused = () => new Response("Use the link in the console's terminal.", { status: 403, headers: { "content-type": "text/plain" } });
  const old = stub({ "/api/session": refused });
  await old.client.start();
  expect(old.now()?.phase).toBe("locked");
  expect([old.calls.length, old.waits.length]).toEqual([1, 0]);

  let restarted = false;
  const guarded = (ok: () => Response) => () => (restarted ? refused() : ok());
  const s = stub({
    "/api/session": guarded(() => json(SESSION)),
    "/api/approvals": guarded(() => json({ approvals: [WAITING] })),
    "/api/events": guarded(() => eventStream().response),
    "/api/approvals/a1/approve": guarded(() => json({ approval_id: "a1", status: "approved" })),
  });
  void s.client.start();
  await settle();
  restarted = true;
  const before = s.calls.length;
  await s.client.resolve("a1", "approve");
  await settle();
  expect(s.now()?.phase).toBe("locked");
  expect(s.now()?.failures.a1).toContain("your answer did not arrive");
  expect(s.now()?.live.approvals.some((a) => a.status === "approved")).toBe(false);
  expect(s.calls.length - before).toBe(2);
});
