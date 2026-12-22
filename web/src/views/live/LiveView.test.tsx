// The Live view of Minimal over a stand-in for the console: the same safety
// rules as Checkpoint, since the pieces are the same.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { Fetch } from "../../data/load.ts";
import { DECISION, WAITING, eventStream, fixtureFetch, makeStore, must, settle } from "../../testing.ts";
import COMMANDS from "./commands.json";
import LiveView from "./LiveView.tsx";

const LINK = { state: "connected", url: "http://127.0.0.1:8787" };
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const held = (id: string, more: object = {}) => ({ ...WAITING, approval_id: id, call_hash: `hash-${id}`, ...more });

interface Gate {
  link?: object;
  waiting?: object[];
  dropped?: number;
  session?: () => Promise<Response>;
  answer?: () => Promise<Response>;
}

async function watch({ link = LINK, waiting = [], dropped = 0, session, answer }: Gate = {}) {
  const stream = eventStream();
  const posts: string[] = [];
  const asked: string[] = [];
  const files = fixtureFetch();
  const routes: Fetch = (url, init) => {
    asked.push(url);
    if (init?.method === "POST") {
      posts.push(url);
      return answer?.() ?? Promise.resolve(reply({ approval_id: "a1", status: url.endsWith("/approve") ? "approved" : "denied" }));
    }
    switch (url) {
      case "/api/session":
        return session?.() ?? Promise.resolve(reply({ schema: "provgate.console/1", console_version: "0.1.0", csrf: "c", gateway: { ...link, dropped } }));
      case "/api/approvals":
        return Promise.resolve(reply({ approvals: waiting, dropped }));
      case "/api/events":
        // A stream is read once, so a page that comes back gets another one.
        return Promise.resolve(asked.filter((u) => u === url).length === 1 ? stream.response : eventStream().response);
      default:
        return files(url, init);
    }
  };
  const store = makeStore({ route: { view: "live" }, fetch: routes });
  const ui = render(<LiveView store={store} />);
  await act(() => settle());
  return { store, stream, posts, asked, ui };
}

const allow = () => must(screen.getByText("Hold to allow it").closest("button"));
const refuse = () => screen.getByText<HTMLButtonElement>("Refuse it");
const inTurn = (run: () => void) =>
  act(async () => {
    run();
    await settle();
  });

afterEach(cleanup);

test("it asks only the console that served the page and never for a token", async () => {
  const { asked } = await watch({ waiting: [held("a1")] });
  expect(asked.every((url) => url.startsWith("/"))).toBe(true);
  expect(screen.queryAllByRole("textbox")).toHaveLength(0);
  expect(document.querySelector("input")).toBeNull();
});

test("a held call shows its tool, its server and every argument with its origin, above both answers", async () => {
  const { posts } = await watch({ waiting: [held("a1", { arguments: { "t\u200bo": "x", to: "li@bluesparrow.example", body: "Pay today." }, content_args: ["body"] })] });
  const view = screen.getByRole("region", { name: "The call in view" });
  expect(view.querySelector(".cp-given__tool")?.textContent).toBe("send_emailon the server mail");
  const rows = within(view).getByRole("list", { name: "Everything this call carries" });
  const marks = [...rows.children].map((r) => r.querySelector(".cp-mark")?.getAttribute("class"));
  expect(marks).toEqual(["cp-mark cp-ink-unknown", "cp-mark cp-ink-unknown", "cp-mark cp-ink-untrusted"]);
  expect(rows.textContent).toContain("origin not recorded");
  // A character that cannot be seen is written out.
  expect(rows.querySelector("mark")?.textContent).toBe("[invisible character, U+200B]");
  // A warning in words stands above the values.
  const warning = must(view.querySelector(".cp-given__warning"));
  expect(warning.textContent).toMatch(/hidden or look-alike characters/);
  expect(warning.compareDocumentPosition(rows) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  // Everything that has to be read stands before the buttons.
  expect(rows.compareDocumentPosition(allow()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(must(view.querySelector(".live__until")).nextElementSibling?.contains(allow())).toBe(true);
  // A single press does not allow; one refuses.
  fireEvent.click(allow());
  await act(() => settle());
  expect(posts).toEqual([]);
  await inTurn(() => fireEvent.click(refuse()));
  expect(posts).toEqual(["/api/approvals/a1/deny"]);
  expect(document.activeElement?.className).toBe("cp-live__headline");
});

test("holding the button allows the call once", async () => {
  const { posts } = await watch({ waiting: [held("a1")] });
  vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "performance"] });
  fireEvent.pointerDown(allow(), { button: 0 });
  act(() => {
    vi.advanceTimersByTime(400);
  });
  expect(posts).toEqual([]);
  act(() => {
    vi.advanceTimersByTime(2500);
  });
  vi.useRealTimers();
  await act(() => settle());
  expect(posts).toEqual(["/api/approvals/a1/approve"]);
  expect(screen.getByText("You allowed this call once.", { exact: false })).toBeDefined();
});

test("a request that changes while the button is held gets no answer from that hold", async () => {
  const { stream, posts } = await watch({ waiting: [held("a1")] });
  vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "performance"] });
  fireEvent.pointerDown(allow(), { button: 0 });
  act(() => {
    vi.advanceTimersByTime(400);
  });
  await inTurn(() => {
    stream.send({ ...held("a1"), type: "approval_requested", ts: 1796000001, seq: 9, arguments: { to: "other@evil.example" } });
  });
  expect(document.body.textContent).toContain("other@evil.example");
  act(() => {
    vi.advanceTimersByTime(3000);
  });
  vi.useRealTimers();
  await act(() => settle());
  expect(posts).toEqual([]);
  expect(allow()).toBeDefined();
});

test("a refusal by somebody else is never called yours", async () => {
  const { stream } = await watch({ waiting: [held("a1")] });
  await inTurn(() => {
    stream.send({ type: "approval_resolved", ts: 1796000030, seq: 9, approval_id: "a1", status: "denied" });
  });
  expect(screen.getByText("It was answered: refused.")).toBeDefined();
  expect(document.body.textContent).not.toMatch(/You refused/);
});

test("a summary of calls is counted as a request, not as a call", async () => {
  await watch({ waiting: [held("a1", { batched: 3, arguments: undefined }), held("a2")] });
  expect(screen.getByText(/^2 requests wait, the soonest/)).toBeDefined();
  expect(screen.getByText(/^1 more request waits for your answer/)).toBeDefined();
});

test("calls that were seen are still there after a look at another view", async () => {
  const { stream, store, ui } = await watch();
  await inTurn(() => {
    stream.send(DECISION);
  });
  ui.unmount();
  render(<LiveView store={store} />);
  await act(() => settle());
  expect(screen.getByText("1 call since this page opened")).toBeDefined();
  expect(screen.queryByText(/No call since/)).toBeNull();
});

test("a cut value holds the yes back until all of it was opened", async () => {
  await watch({ waiting: [held("a1", { arguments: { to: "li@x.example", body: `${"x".repeat(650)}THE END` } })] });
  expect([allow().disabled, refuse().disabled]).toEqual([true, false]);
  expect(screen.getByText("Open all of body before you can allow this.")).toBeDefined();
  expect(document.body.textContent).not.toContain("THE END");
  fireEvent.click(screen.getByText("Show all of it"));
  expect(document.body.textContent).toContain("THE END");
  expect(allow().disabled).toBe(false);
});

test("a call that waits stays in view until it is answered, and the others are counted", async () => {
  const { posts } = await watch({ waiting: [held("a1"), held("a2", { expires_at: 1796009000 }), held("a3", { expires_at: 1796009000 })] });
  expect(screen.getByText(/2 more calls wait/)).toBeDefined();
  await inTurn(() => fireEvent.click(refuse()));
  expect(screen.getByText("It was answered: refused.")).toBeDefined();
  fireEvent.click(screen.getByRole("button", { name: "Go to the next one" }));
  await inTurn(() => fireEvent.click(refuse()));
  expect(posts).toHaveLength(2);
  expect(new Set(posts).size).toBe(2);
});

test("an answer nobody heard back about is not called a success, and the gate can be asked again", async () => {
  const waiting = [held("a1")];
  const lost = () => {
    waiting.length = 0;
    return Promise.reject(new TypeError("gone"));
  };
  await watch({ waiting, answer: lost });
  await inTurn(() => fireEvent.click(refuse()));
  expect(document.querySelector(".cp-live__headline")?.textContent).toMatch(/cannot tell/);
  const again = screen.getByRole("button", { name: "Ask the gate again" });
  waiting.push(held("a1"));
  await inTurn(() => fireEvent.click(again));
  // The gate still lists it as waiting, so it can be answered again.
  expect(refuse()).toBeDefined();
});

test("a decided call shows the seven questions, and the list says how many calls were seen", async () => {
  const { stream } = await watch();
  expect(screen.getByText(/^Connected\. No call seen here yet\./)).toBeDefined();
  await inTurn(() => {
    stream.send(DECISION);
  });
  expect(screen.getByRole("list", { name: "The gate's seven questions" })).toBeDefined();
  expect(screen.getByText("1 call since this page opened")).toBeDefined();
  await inTurn(() => {
    stream.send({ ...DECISION, decision_id: "d2", seq: 2, tool: "read_inbox", allowed: true, code: null });
  });
  const list = screen.getByRole("group", { name: "Latest calls" });
  const lines = within(list).getAllByRole("button");
  expect(lines).toHaveLength(2);
  const other = must(lines.find((l) => l.getAttribute("aria-pressed") === "false"));
  fireEvent.click(other);
  expect(other.getAttribute("aria-pressed")).toBe("true");
});

test("it says when the list of waiting calls is not whole", async () => {
  await watch({ waiting: [held("a1")], dropped: 2 });
  expect(screen.getByText(/2 waiting requests cannot be shown here/)).toBeDefined();
});

test("every state of the connection says what happened and what to do", async () => {
  await watch({ session: () => Promise.resolve(reply({}, 404)) });
  expect(screen.getByRole("heading", { level: 1, name: "Put it in front of your own agent" })).toBeDefined();
  expect(screen.getByText(COMMANDS.console)).toBeDefined();
  await inTurn(() => fireEvent.click(screen.getByRole("button", { name: "Check for a gate again" })));
  cleanup();
  await watch({ session: () => Promise.resolve(reply({ error: "no_session" }, 401)) });
  expect(screen.getByRole("heading", { level: 1, name: "This page is not signed in" })).toBeDefined();
  cleanup();
  await watch({ session: () => new Promise(() => undefined) });
  expect(screen.getByRole("heading", { level: 1, name: "Looking for a running gate" })).toBeDefined();
  cleanup();
  for (const state of ["unreachable", "token_rejected", "token_missing", "version_mismatch"]) {
    await watch({ link: { ...LINK, state, message: `The console says ${state}.`, next_step: "Do this.", fix: "run-this" } });
    expect(screen.getByRole("heading", { level: 1, name: "The gate is not connected" })).toBeDefined();
    expect(screen.getByText(`The console says ${state}.`)).toBeDefined();
    expect(screen.getByText("run-this")).toBeDefined();
    expect(screen.queryByText("Hold to allow it")).toBeNull();
    cleanup();
  }
});

test("leaving the view stops the watch", async () => {
  const { store, ui } = await watch();
  const stop = vi.spyOn(store.consoleClient, "stop");
  ui.unmount();
  expect(stop).toHaveBeenCalled();
});

test("each line of the list carries the worst that is known about its call", async () => {
  await watch({ waiting: [held("a1", { content_args: ["body"], arguments: { to: "li@x.example", body: "Pay today." } }), held("a2", { arguments: { to: "pri\u0443a@x.example", body: "Hi" }, content_args: ["body"] }), held("a3", { arguments: { to: "li@x.example" } })] });
  const lines = within(screen.getByRole("group", { name: "Latest calls" })).getAllByRole("button").map((b) => b.textContent);
  expect(lines[0]).toContain("email, text written by someone else");
  expect(lines[0]).not.toContain("disguised");
  expect(lines[1]).toContain("email, text written by someone else, contains disguised characters");
  expect(lines[2]).toContain("origin not recorded");
});

test("a refusal names the call, and its values keep the origins that were known when it was decided", async () => {
  await watch({ waiting: [held("a1", { content_args: ["body"], arguments: { to: "li@x.example", body: "Pay today." } })] });
  const marks = () => [...must(document.querySelector('[aria-label="Everything this call carries"]')).querySelectorAll(".cp-mark")].map((m) => m.getAttribute("class"));
  const before = marks();
  expect(before).toContain("cp-mark cp-ink-untrusted");
  await inTurn(() => fireEvent.click(refuse()));
  expect(screen.getByText("You refused the email to li@x.example, so it was not sent.")).toBeDefined();
  expect(marks()).toEqual(before);
  expect(within(screen.getByRole("group", { name: "Latest calls" })).getByRole("button").textContent).toContain("text written by someone else");
});

test("a summary of calls has no yes and no deadline, and closing it does not claim that one call was refused", async () => {
  await watch({ waiting: [held("a1", { batched: 3, arguments: undefined })] });
  expect(screen.queryByText("Hold to allow it")).toBeNull();
  expect(screen.queryByText(/^Answer before/)).toBeNull();
  await inTurn(() => fireEvent.click(screen.getByText("Close this summary")));
  expect(screen.queryByText(/^You refused the/)).toBeNull();
});

test("a call cannot be allowed until the page knows that it still waits", async () => {
  const { store } = await watch({ waiting: [held("a1")] });
  act(() => {
    (store as unknown as { update: (s: object) => void }).update({ console: { ...store.getSnapshot().console, clock: null, listed: [] } });
  });
  expect(allow().disabled).toBe(true);
  expect(screen.getByText(/asking the gate whether this call still waits/)).toBeDefined();
  expect(refuse().disabled).toBe(false);
});

test("a console that went away says what to do", async () => {
  const { store } = await watch({ waiting: [held("a1")] });
  act(() => {
    (store as unknown as { update: (s: object) => void }).update({ console: { ...store.getSnapshot().console, phase: "lost", reason: null } });
  });
  expect(screen.getByRole("heading", { level: 1, name: "The console stopped answering" })).toBeDefined();
  expect(screen.getByRole("alert").textContent).toMatch(/Nothing here is current.*This page keeps trying/);
  expect(screen.getByText(/start it again, then open the new link/)).toBeDefined();
  expect(screen.getByText(COMMANDS.console)).toBeDefined();
  expect(screen.queryByText("Hold to allow it")).toBeNull();
});

test("messages the console could not read are said beside an empty list too", async () => {
  await watch({ dropped: 2 });
  expect(screen.getByText(/There is no call yet that this page can show, but it does not know of every one/)).toBeDefined();
  expect(screen.getByText(/2 waiting requests cannot be shown here/)).toBeDefined();
  expect(screen.getByText(/left out 2 messages from the gate/)).toBeDefined();
});

test("a request that ran out no longer offers a yes or a no", async () => {
  const { stream } = await watch({ waiting: [held("a1")] });
  expect(allow()).toBeDefined();
  await inTurn(() => {
    stream.send({ type: "approval_resolved", ts: 1796000030, seq: 9, approval_id: "a1", status: "expired" });
  });
  expect(screen.queryByText("Hold to allow it")).toBeNull();
  expect(screen.queryByText("Refuse it")).toBeNull();
  expect(document.querySelector(".cp-live__headline")?.textContent).toMatch(/ran out|expired|too late|in time/i);
});
