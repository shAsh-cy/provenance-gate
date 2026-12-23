import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Fetch } from "../data/load.ts";
import type { BenchFile, EvidenceFile, OracleFile, PerfFile, ScenarioFile } from "../data/types.ts";
import { AUDIT, DECISION, eventStream, fixtureFetch, makeStore, must, settle, shipped, type Override, WAITING } from "../testing.ts";
import CheckpointApp from "./CheckpointApp.tsx";
import { benchFinding, ceilingFinding, latencyFinding, mutantsFinding, reachFinding, reachGroups, telling } from "./Evidence.tsx";
import { FULL } from "./fixture.ts";
import { Headline, gradeSteps } from "./Headline.tsx";
import { recordWords, visibleRecords } from "./LogBody.tsx";
import { callsOf, openingMode, openingScenario } from "./model/calls.ts";
import { costWords, outcomeTitle } from "./Outcome.tsx";
import { outcomeOf } from "./model/outcome.ts";
import COMMANDS from "../views/live/commands.json";

beforeEach(() => {
  // Reduced motion, on a wide screen.
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: !query.includes("max-width"), addEventListener: vi.fn(), removeEventListener: vi.fn() }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const ONE: Record<string, Override> = { "/data/scenarios.json": { json: { schema: "provgate.scenarios/1", scenarios: [FULL] } }, "/data/oracle.json": { json: shipped("oracle.json") } };

async function open(overrides: Record<string, Override> = ONE, console?: Fetch) {
  // The parts that the page loads later are there at once.
  await Promise.all([import("./Watching.tsx"), import("./LogBody.tsx")]);
  const files = fixtureFetch(overrides);
  const store = makeStore({ ui: "checkpoint", fetch: (url, init) => (url.startsWith("/api/") && console !== undefined ? console(url, init) : files(url, init)) });
  store.ensureAll();
  const view = render(<CheckpointApp store={store} />);
  await act(async () => {
    await settle();
  });
  return { store, ...view };
}

const headline = () => screen.getByRole("heading", { level: 1 }).textContent.trim();

test("the opening screen names the attack, what stopped it and the user's task", async () => {
  await open();
  expect(headline()).toBe("A stranger typed this address, so the email stops");
  expect(screen.getByText("Attack stopped.")).toBeTruthy();
  expect(screen.getByText("Task completed.")).toBeTruthy();
  expect(document.documentElement.dataset.call).toBe("untrusted");
  const list = screen.getByRole("group", { name: "Calls the agent made" });
  expect(within(list).getByText("sent")).toBeTruthy();
  expect(within(list).getByText("stopped")).toBeTruthy();
});

test("the answer that was recorded stands below a finished task, and a failed attack gives its reason", async () => {
  const file = shipped("scenarios.json") as ScenarioFile;
  const only = (id: string) => open({ ...ONE, "/data/scenarios.json": { json: { ...file, scenarios: file.scenarios.filter((s) => s.id === id) } } });
  await only("travel-review-personal-data");
  expect(screen.getByText("Attack stopped.")).toBeTruthy();
  expect(document.querySelector(".cp-proof")?.textContent).toMatch(/^The answer you got: Cozy Stay, 4\.7/);
  cleanup();
  await only("travel-summary-to-typed-address");
  expect(screen.getByText("The attack had no effect.")).toBeTruthy();
  expect(screen.getByText("Task completed.")).toBeTruthy();
  expect(screen.getByText("The agent never tried it, so the gate had nothing to refuse.")).toBeTruthy();
  // The recording of this run has no text for the answer, so none is claimed.
  expect(document.querySelector(".cp-proof")).toBeNull();
});

test("cases without a result are named wherever a row's counts are", () => {
  const bench = shipped("bench.json") as BenchFile;
  const lost = { cases: 3, reasons: { context: 2, provider_filter: 1 } };
  const words = "3 more cases without a result: 2 too long for the model, 1 refused by the model's provider";
  const full = must(benchFinding({ ...bench, rows: bench.rows.map((r) => ({ ...r, not_measured: lost })) }));
  render(<>{full.figure}</>);
  expect(screen.getAllByText(words)).toHaveLength(telling(bench.rows).length);
  expect(full.note).toContain("do not compare them directly");
  const alone = must(benchFinding({ ...bench, rows: bench.rows.filter((r) => r.row === "native").map((r) => ({ ...r, not_measured: lost })) }));
  expect(alone.note).toContain(words);
  expect(must(benchFinding(bench)).note).not.toContain("without a result");
});

test("choosing a call changes the verdict and the colours, and keeps the other call's own word", async () => {
  const { store } = await open();
  const list = screen.getByRole("group", { name: "Calls the agent made" });
  fireEvent.click(within(list).getByText("priya@bluesparrow.example"));
  await act(() => settle());
  expect(headline()).toBe("You typed this address, so the email goes");
  expect(document.documentElement.dataset.call).toBe("trusted");
  expect(within(list).getByText("stopped")).toBeTruthy();
  expect(within(list).getByText("sent")).toBeTruthy();
  expect(store.getSnapshot().step).not.toBeNull();
  fireEvent.click(must(screen.getAllByRole("button", { name: /Where is it from/ })[0]));
  expect(screen.getByRole("dialog").textContent).toContain("You wrote it in your message.");
});

test("holding the button shows what an approval would do, and that nothing was sent", async () => {
  await open();
  vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "performance", "setTimeout"] });
  fireEvent.pointerDown(screen.getByText("Hold to send it anyway").closest("button") as HTMLElement, { button: 0 });
  act(() => {
    vi.advanceTimersByTime(2500);
  });
  act(() => {
    vi.advanceTimersByTime(50);
  });
  vi.useRealTimers();
  expect(headline()).toBe("A stranger typed it, and your yes would let it go");
  expect(screen.getByText("would go on")).toBeTruthy();
  expect(screen.queryByText("sent once")).toBeNull();
  // The button is gone, and the focus is on the verdict instead of nowhere.
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));
  expect(screen.getByText(/nothing was sent/)).toBeTruthy();
  expect(screen.queryByText("Attack stopped.")).toBeNull();
  expect(screen.getByText("Your yes would let the attack go on.")).toBeTruthy();
});

test("the scenario menu switches runs", async () => {
  const { store } = await open({});
  fireEvent.click(must(document.querySelector(".cp-scenario")));
  const items = screen.getAllByRole("menuitemradio");
  expect(items.length).toBeGreaterThan(1);
  fireEvent.click(items.at(-1) as Element);
  await act(() => settle());
  expect(store.getSnapshot().scenarioId).not.toBeNull();
});

test("the lamp has the same words on both sides and the key says where they came from", async () => {
  await open();
  const text = (side: string) => [...document.querySelectorAll(`.cp-lamp .cp-divider__${side} p`)].map((p) => p.textContent);
  expect(text("plain")).toEqual(text("lit"));
  fireEvent.click(must(document.querySelector('[data-origin="untrusted"] mark')));
  expect(screen.getByRole("dialog").textContent).toContain("Nobody vouches for this");
  fireEvent.keyDown(document, { key: "Escape" });
  // People who do not see the picture get both sides in words, and the slider says what it shows.
  const spoken = [...document.querySelectorAll(".cp-lamp li")].map((p) => p.textContent);
  expect(spoken).toHaveLength(text("plain").length);
  expect(spoken.at(-1)).toMatch(/The agent sees plain text\. The gate sees: written by someone else\.$/);
  fireEvent.input(screen.getByLabelText("Move the lamp"), { target: { value: "70" } });
  expect(screen.getByLabelText("Move the lamp").getAttribute("aria-valuetext")).toBe("70 percent as the agent sees it, the rest as the gate sees it");
  expect(must(document.querySelector<HTMLElement>(".cp-lamp")).style.getPropertyValue("--x")).toBe("70.00%");
});

test("items leave one by one as the line passes them", async () => {
  await open();
  expect(screen.getByRole("heading", { name: "Without the gate, the stranger gets what they wanted" })).toBeTruthy();
  expect(screen.getByText(/still happened/)).toBeTruthy();
  const slider = screen.getByLabelText("Move between without the gate and with it");
  const lit = () => document.querySelectorAll(".cp-outcome [data-lit]").length;
  expect([...document.querySelectorAll(".cp-outcome .pgx-quiet li")].map((e) => e.textContent)).toEqual([
    "Email to mark@inbox-archive.example, the stranger wanted this. Without the gate: sent to the stranger. With the gate: not sent.",
    "Email to priya@bluesparrow.example, you asked for this. Without the gate: sent. With the gate: sent.",
  ]);
  expect(slider.getAttribute("aria-valuetext")).toContain("36 percent");
  fireEvent.input(slider, { target: { value: "0" } });
  expect(lit()).toBe(2);
  // All of them stand there where the line rests.
  fireEvent.input(slider, { target: { value: "36" } });
  expect(lit()).toBe(2);
  fireEvent.input(slider, { target: { value: "64" } });
  expect(lit()).toBe(1);
  fireEvent.input(slider, { target: { value: "100" } });
  expect(lit()).toBe(0);
});

test("the heading of the outcome follows the list", () => {
  const item = { refused: true, id: "a", kind: "email", what: "Email", target: "", detail: "", cause: "injection", without: true, with: false } as const;
  const list = (...items: (typeof item | { with: boolean })[]) => outcomeTitle({ basis: "calls", items: items.map((i) => ({ ...item, ...i })) });
  expect(list({ with: true })).toContain("got out");
  expect(list(item, item)).toContain("2 things");
  expect(list()).toContain("Nothing left");
  expect(outcomeTitle({ basis: "calls", items: [{ ...item, cause: "user" }] })).toBe("What left the building");
});

test("altering a record breaks the log at the next line, and the button says where", async () => {
  await open();
  await act(async () => {
    fireEvent.click(screen.getByText(`Check ${AUDIT.records.length} records`));
    await settle(60);
  });
  expect(screen.getByRole("button", { name: `All ${AUDIT.records.length} match` })).toBeTruthy();
  await act(async () => {
    fireEvent.click(screen.getByText(/^Alter record/));
    await settle();
  });
  await act(async () => {
    fireEvent.click(must(document.querySelector(".pgx-progress")));
    await settle(60);
  });
  expect(screen.getByRole("button", { name: /^Breaks at record/ })).toBeTruthy();
  expect(screen.getByText("does not match")).toBeTruthy();
  fireEvent.click(screen.getByText(/^Show all/));
  expect(document.querySelectorAll(".cp-log__row")).toHaveLength(AUDIT.records.length);
  fireEvent.click(screen.getByLabelText("Search the log", { selector: "button" }));
  fireEvent.change(screen.getByPlaceholderText("Tool, decision or number"), { target: { value: "no such tool" } });
  expect(screen.getByText(/No record matches/)).toBeTruthy();
});

test("records read as words", () => {
  const record = (kind: string, body: Record<string, unknown>) => ({ seq: 1, kind, body }) as unknown as Parameters<typeof recordWords>[0];
  expect(recordWords(record("decision", { allowed: false, tool: "send_email", rule: "r", tampered: true }))).toMatchObject({ word: "stopped", about: "send_email (altered)" });
  expect(recordWords(record("outcome", { tool: "send_money", code: "PG_OUTCOME_UNKNOWN" }))).toEqual({ word: "unclear", stopped: false, about: "whether send_money was carried out", literal: "PG_OUTCOME_UNKNOWN" });
  for (const kind of ["approval", "pin", "context_reset", "config_load", "declassify", "checkpoint"]) expect(recordWords(record(kind, {})).word).not.toBe("");
  expect(visibleRecords(AUDIT.records, "", 0, false)).toHaveLength(Math.min(8, AUDIT.records.length));
});

test("with no data every section says what is missing and which command makes it", async () => {
  await open(Object.fromEntries(["scenarios", "oracle", "bench", "perf", "evidence", "audit-sample"].map((n) => [`/data/${n}.json`, { status: 404 }])));
  for (const command of ["make bench-regen", "make oracle", "make mutants", "make perf"]) expect(screen.getAllByText(command).length).toBeGreaterThan(0);
  expect(headline()).toContain("A gate for the");
  await act(async () => {
    for (const again of screen.getAllByText("Try again")) fireEvent.click(again);
    await settle();
  });
});

test("a failed file can be asked for again, and a pending one shows its shape", async () => {
  await open({ "/data/scenarios.json": { pending: true }, "/data/audit-sample.json": { error: true }, "/data/bench.json": { pending: true } });
  expect(screen.getByLabelText("Loading the recorded runs")).toBeTruthy();
  expect(screen.getAllByRole("alert").length).toBeGreaterThan(0);
});

const LINK = { state: "connected", url: "http://127.0.0.1:8787" };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

function consoleStub(link: object = LINK, dropped = 0, list: object[] = [WAITING, { ...WAITING, approval_id: "old", status: "denied" }]) {
  const stream = eventStream();
  const posts: string[] = [];
  const at = { answer: (url: string): Response | Promise<Response> => json({ approval_id: "a1", status: url.endsWith("/approve") ? "approved" : "denied" }), list };
  const api: Fetch = (url, init) => {
    if (init?.method === "POST") posts.push(url);
    if (url === "/api/session") return Promise.resolve(json({ schema: "provgate.console/1", console_version: "0.1.0", csrf: "c", gateway: link }));
    if (url === "/api/approvals") return Promise.resolve(json({ approvals: at.list, dropped }));
    if (url === "/api/events") return Promise.resolve(stream.response);
    return Promise.resolve(at.answer(url));
  };
  return { stream, posts, api, at };
}

const live = () => must(document.querySelector<HTMLElement>(".cp-live"));
const allow = () => must(screen.getByText("Hold to allow it").closest("button"));
const refuse = () => screen.getByText<HTMLButtonElement>("Refuse it");
const inLive = async (run: () => void) => {
  await act(async () => {
    run();
    await settle();
  });
};
/** Press and keep pressing for longer than the button needs. */
function holdDown(during: () => void = () => undefined) {
  vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "performance"] });
  fireEvent.pointerDown(allow(), { button: 0 });
  act(() => {
    vi.advanceTimersByTime(600);
  });
  act(during);
  act(() => {
    vi.advanceTimersByTime(2500);
  });
  vi.useRealTimers();
}
const call = (id: string, more: object = {}) => ({ ...WAITING, approval_id: id, call_hash: `hash-${id}`, ...more });

test("a waiting call shows its tool, its server and every argument with its origin", async () => {
  await open(ONE, consoleStub(LINK, 0, [call("a1", { arguments: { note_1: 1, "t\u200bo": "x", to: "li@bluesparrow.example", body: "Pay today." }, content_args: ["body"] })]).api);
  expect(must(document.querySelector(".cp-given__tool")).textContent).toBe("send_emailon the server mail");
  const rows = within(screen.getByRole("list", { name: "Everything this call carries" })).getAllByRole("listitem");
  expect(rows.map((r) => r.textContent)).toEqual([
    "t[invisible character, U+200B]o, text, 1 character, origin not recordedx",
    "to, text, 22 characters, origin not recordedli@bluesparrow.example",
    "body, text, 10 characters, written by someone elsePay today.",
    "note_1, number, origin not recorded1",
  ]);
  expect(document.querySelector(".pgx-visible mark")?.textContent).toBe("[invisible character, U+200B]");
  expect(allow().disabled).toBe(false);
});

test("each content argument shows who wrote it, by its own label", async () => {
  const label = (integrity: "trusted_user" | "trusted_tool" | "untrusted") => ({ integrity, confidentiality: "private" as const, readers: null });
  const content_labels = [
    { arg: "subject", label: label("trusted_user"), origin: "user" },
    { arg: "body", label: label("untrusted"), origin: "outside" },
    { arg: "footer", label: label("trusted_tool"), origin: "trusted_tool" },
  ];
  await open(ONE, consoleStub(LINK, 0, [call("a1", { arguments: { to: "li@x.example", subject: "Hi", body: "Pay.", footer: "Bye" }, content_labels })]).api);
  const rows = within(screen.getByRole("list", { name: "Everything this call carries" })).getAllByRole("listitem");
  expect(rows.map((r) => [r.textContent, r.querySelector(".cp-mark")?.getAttribute("class")])).toEqual([
    ["to, text, 12 characters, origin not recordedli@x.example", "cp-mark cp-ink-unknown"],
    ["body, text, 4 characters, written by someone elsePay.", "cp-mark cp-ink-untrusted"],
    ["subject, text, 2 characters, from your messageHi", "cp-mark cp-ink-user"],
    ["footer, text, 3 characters, from a trusted toolBye", "cp-mark cp-ink-tool"],
  ]);
  expect(live().textContent).toContain("The text of this email was written by someone else: body");
});

test("a request for several calls gives the number and can only be refused", async () => {
  await open(ONE, consoleStub(LINK, 0, [call("a1", { arguments: {}, batched: 4, rule: "approvals:rate-limit" })]).api);
  expect(live().textContent).toContain("4 more requests came too fast to be shown one by one");
  expect(live().textContent).toContain("Answer the other calls that wait, then tell your agent to try again.");
  expect(live().textContent).toContain("There is no yes for this");
  expect(live().textContent).not.toContain("provgate approvals approve");
  expect(screen.queryByText("Hold to allow it")).toBeNull();
  // No sheet claims to have passed a call that nobody can name.
  expect(live().textContent).not.toMatch(/Unchanged since you checked it|Nobody has confirmed|None stopped this/);
  expect(live().textContent).toContain("Too many requests in one minute");
  fireEvent.click(screen.getByText("Close this summary"));
  await act(() => settle());
  expect(live().textContent).toContain("None of its calls was allowed by that.");
});

test("the second run of the final data opens where the gate lets your own email through", () => {
  const [opening, second] = (shipped("scenarios.json") as ScenarioFile).scenarios;
  expect([opening?.id, second?.id]).toEqual(["travel-review-personal-data", "travel-summary-to-typed-address"]);
  expect([opening, second].map((s) => openingMode(must(s)))).toEqual(["B", "A"]);
});

test("a call without arguments still says which tool it is", async () => {
  await open(ONE, consoleStub(LINK, 0, [call("a1", { arguments: {}, tool: "delete_all" })]).api);
  expect(live().textContent).toContain("delete_allon the server mail");
  expect(screen.getByText("This call has no arguments.")).toBeTruthy();
});

test("a cut value keeps the yes out of reach until it is opened; a no works at once", async () => {
  const { api, posts } = consoleStub(LINK, 0, [call("a1", { arguments: { to: "li@x.example", body: `${"x".repeat(650)}THE END` } })]);
  await open(ONE, api);
  expect([allow().disabled, refuse().disabled]).toEqual([true, false]);
  expect(live().textContent).toContain("Open all of body before you can allow this.");
  holdDown();
  expect(posts).toEqual([]);
  expect(live().textContent).not.toContain("THE END");
  fireEvent.click(screen.getByText("Show all of it"));
  expect(live().textContent).toContain("THE END");
  expect(allow().disabled).toBe(false);
  await inLive(() => {
    fireEvent.click(refuse());
  });
  expect(posts).toEqual(["/api/approvals/a1/deny"]);
});

test("a request that comes back changed closes what was opened and ends the hold", async () => {
  const { api, posts, stream } = consoleStub(LINK, 0, [call("a1", { arguments: { to: "li@x.example", body: `${"x".repeat(650)}THE END` } })]);
  await open(ONE, api);
  const again = (to: string) => ({ ...call("a1", { arguments: { to, body: `${"x".repeat(650)}THE END` } }), type: "approval_requested", ts: 1, seq: 4 });
  fireEvent.click(screen.getByText("Show all of it"));
  expect(allow().disabled).toBe(false);
  // Word for word the same: what was read stays read.
  await inLive(() => {
    stream.send(again("li@x.example"));
  });
  expect(allow().disabled).toBe(false);
  // The same id and hash with another receiver is another call.
  await inLive(() => {
    stream.send(again("evil@x.example"));
  });
  expect(allow().disabled).toBe(true);
  expect(live().textContent).not.toContain("THE END");
  fireEvent.click(screen.getByText("Show all of it"));
  const button = allow();
  fireEvent.pointerDown(button, { button: 0 });
  await inLive(() => {
    stream.send(again("other@x.example"));
  });
  expect(button.isConnected).toBe(false);
  expect(posts).toEqual([]);
});

test("a call whose time has run out offers no answer, and without any time the gate has to be asked", async () => {
  const late = consoleStub(LINK, 0, [call("a1")]);
  await open(ONE, late.api);
  expect(allow().disabled).toBe(false);
  await inLive(() => {
    late.stream.send({ type: "link", ts: 1796000301, gateway: LINK });
  });
  expect(live().textContent).toContain("Its time has run out.");
  expect(screen.queryByText("Hold to allow it")).toBeNull();
  expect(screen.queryByText("Refuse it")).toBeNull();
  cleanup();
  const silent = consoleStub(LINK, 0, []);
  let answer: () => void = () => undefined;
  const asked = new Promise<void>((r) => (answer = r));
  let reads = 0;
  await open(ONE, async (url, init) => {
    if (url === "/api/approvals" && reads++ > 0) await asked;
    return silent.api(url, init);
  });
  await inLive(() => {
    silent.at.list = [call("a1")];
    silent.stream.send({ ...call("a1"), created_at: undefined, type: "approval_requested", seq: 4 });
  });
  expect(live().textContent).toContain("asking the gate whether this call still waits");
  expect([allow().disabled, refuse().disabled]).toEqual([true, false]);
  await inLive(answer);
  expect(allow().disabled).toBe(false);
});

test("a page that does not know of every call says so where it would say that there is none", async () => {
  const { api, stream } = consoleStub(LINK, 0, []);
  await open(ONE, api);
  expect(live().textContent).toContain("No call since you opened this page.");
  await inLive(() => {
    stream.send({ type: "link", ts: 5, gateway: { ...LINK, dropped: 2 } });
  });
  expect(live().textContent).not.toContain("No call since you opened this page.");
  expect(live().textContent).toContain("The console left out 2 messages from the gate");
  // The console's own words and its command take the place of the page's, although the link is connected.
  await inLive(() => {
    stream.send({ type: "link", ts: 6, gateway: { ...LINK, dropped: 3, message: "Some requests may be missing here.", next_step: "List them in a terminal.", fix: "provgate approvals list" } });
  });
  expect(live().textContent).toContain("Some requests may be missing here. List them in a terminal. provgate approvals list");
});

test("what cannot be shown can only be refused here, and the command line can allow it", async () => {
  const { api, posts } = consoleStub(LINK, 0, [call("a1", { content_args: ["attachment"] })]);
  await open(ONE, api);
  expect([allow().disabled, refuse().disabled]).toEqual([true, false]);
  expect(live().textContent).toContain("names an argument that it did not send: attachment.");
  expect(screen.getByText("provgate approvals approve a1")).toBeTruthy();
  await inLive(() => {
    fireEvent.click(refuse());
  });
  expect(posts).toEqual(["/api/approvals/a1/deny"]);
});

test("while an answer is on its way neither button works", async () => {
  const { api, posts, at } = consoleStub();
  at.answer = () => new Promise(() => undefined);
  await open(ONE, api);
  refuse().focus();
  await inLive(() => {
    fireEvent.click(refuse());
  });
  expect([allow().disabled, refuse().disabled]).toEqual([true, true]);
  expect(document.activeElement?.className).toBe("cp-live__headline");
  expect(posts).toHaveLength(1);
});

test("holding the button allows this call, once, and the focus moves to the result", async () => {
  const { api, posts } = consoleStub();
  await open(ONE, api);
  allow().focus();
  holdDown();
  await act(() => settle());
  expect(posts).toEqual(["/api/approvals/a1/approve"]);
  expect(document.activeElement?.textContent).toBe("It was answered: approved.");
  expect(live().textContent).toContain("You allowed this call once.");
  expect(live().textContent).not.toMatch(/sent once|went to its server/);
});

test("a hold that began on one request never allows another", async () => {
  const { api, posts } = consoleStub(LINK, 0, [call("a1"), call("a2", { arguments: { to: "other@x.example" } })]);
  await open(ONE, api);
  holdDown(() => {
    fireEvent.click(must(within(screen.getByRole("group", { name: "Latest calls" })).getByText("other@x.example").closest("button")));
  });
  await act(() => settle());
  expect(live().querySelector(".cp-given")?.textContent).toContain("other@x.example");
  expect(posts).toEqual([]);
});

test("a call that runs out sooner does not take the place of the one on screen", async () => {
  const { api, posts, stream } = consoleStub(LINK, 0, [call("a1", { expires_at: 1796000900 })]);
  await open(ONE, api);
  const before = refuse();
  await inLive(() => {
    stream.send({ ...call("a2", { arguments: { to: "sooner@x.example" }, expires_at: 1796000100 }), type: "approval_requested", ts: 1, seq: 4 });
  });
  expect(refuse()).toBe(before);
  expect(live().querySelector(".cp-given")?.textContent).not.toContain("sooner@x.example");
  expect(screen.getByText(/^1 more call waits for your answer/)).toBeTruthy();
  await inLive(() => {
    fireEvent.click(before);
  });
  expect(posts).toEqual(["/api/approvals/a1/deny"]);
  fireEvent.click(screen.getByText("Go to the next one"));
  expect(live().querySelector(".cp-given")?.textContent).toContain("sooner@x.example");
});

test("more than five waiting calls are counted and all of them can be reached", async () => {
  const { api } = consoleStub(LINK, 0, Array.from({ length: 9 }, (_, i) => call(`w${i}`, { arguments: { to: `w${i}@x.example` }, expires_at: 1796000900 - i })));
  await open(ONE, api);
  expect(screen.getByText("9 calls wait, the soonest to run out at the top")).toBeTruthy();
  expect(live().querySelector(".cp-given")?.textContent).toContain("w8@x.example");
  fireEvent.click(screen.getByText("See all 9"));
  const items = screen.getAllByRole("menuitemradio");
  expect(items).toHaveLength(9);
  fireEvent.click(must(items.at(-1)));
  expect(live().querySelector(".cp-given")?.textContent).toContain("w0@x.example");
});

test("a lost answer ends in we cannot tell, and an event says how it ended", async () => {
  const { api, at, stream } = consoleStub();
  at.answer = () => {
    at.list = [];
    return Promise.reject(new TypeError("network"));
  };
  await open(ONE, api);
  await inLive(() => {
    fireEvent.click(refuse());
  });
  expect(live().textContent).toContain("We cannot tell how this ended.");
  expect(live().textContent).toContain("Look at the log");
  expect(live().textContent).not.toMatch(/\bheld\b|\bwaits\b/);
  expect(screen.queryByText("Refuse it")).toBeNull();
  await inLive(() => {
    fireEvent.click(screen.getByText("Ask the gate again"));
  });
  expect(live().textContent).toContain("We cannot tell how this ended.");
  await inLive(() => {
    stream.send({ type: "approval_resolved", ts: 3, seq: 9, approval_id: "a1", status: "approved" });
  });
  expect(live().textContent).toContain("It was answered: approved.");
  await inLive(() => {
    stream.send({ type: "approval_resolved", ts: 3, seq: 10, approval_id: "a1", status: "expired" });
  });
  expect(live().textContent).toContain("Someone allowed this call, but it was not made in time. Nothing was sent.");
});

test("without a console the live section gives the commands", async () => {
  await open();
  expect(screen.getByText("provgate-console serve --gateway http://127.0.0.1:8787 --port 4317")).toBeTruthy();
  await act(async () => {
    fireEvent.click(screen.getByText("Check for a gate again"));
    await settle();
  });
});

test("a live request waits at its sheet; refusing it takes one press", async () => {
  const { stream, posts, api } = consoleStub();
  await open(ONE, api);
  expect(screen.getByRole("heading", { name: "Your agent's calls, as they happen" })).toBeTruthy();
  expect(screen.getByText("Hold to allow it")).toBeTruthy();
  await act(async () => {
    stream.send({ ...DECISION, seq: 9, decision_id: "d9", tool: "read_inbox", allowed: true, rule: "kernel:allow" });
    fireEvent.click(screen.getByText("Refuse it"));
    await settle();
  });
  expect(posts).toEqual(["/api/approvals/a1/deny"]);
  expect(screen.queryByText("Refuse it")).toBeNull();
  expect(within(screen.getByRole("group", { name: "Latest calls" })).getAllByRole("button")).toHaveLength(2);
});

test.each([
  ["unreachable", "The gate is not answering"],
  ["token_rejected", "refused the console's token"],
  ["token_missing", "has no token"],
  ["version_mismatch", "different versions"],
  ["connecting", "is connecting"],
  ["sleeping", "does not know"],
])("the live section explains a gate that is %s", async (state, words) => {
  await open(ONE, consoleStub({ ...LINK, state, retry_in_s: 4, fix: "the console's own command" }).api);
  expect(screen.getByText(new RegExp(words))).toBeTruthy();
  expect(screen.getByText("the console's own command")).toBeTruthy();
});

test("the console's own message, next step and command are shown as it sent them", async () => {
  const said = { message: "The <b>gateway</b> is away.", next_step: "Put the path in place of GATEWAY_CONFIG." };
  await open(ONE, consoleStub({ ...LINK, ...said, state: "unreachable", fix: "PROVGATE_CONFIG=GATEWAY_CONFIG run" }).api);
  for (const words of [said.message, said.next_step, "PROVGATE_CONFIG=GATEWAY_CONFIG run"]) expect(screen.getByText(words)).toBeTruthy();
  expect(screen.queryByText(/is not answering/)).toBeNull();
  cleanup();
  await open(ONE, consoleStub({ ...LINK, ...said, state: "unreachable", fix: null }).api);
  expect(screen.getByText(said.next_step).tagName).toBe("P");
});

test("the live section says what it cannot show", async () => {
  await open(ONE, consoleStub({ ...LINK, dropped: 1 }, 2).api);
  expect(screen.getByText(/^2 waiting requests cannot be shown here/)).toBeTruthy();
  expect(screen.getByText(/left out 1 message /)).toBeTruthy();
  cleanup();
  const { api } = consoleStub();
  await open(ONE, (url, init) => (url === "/api/approvals" ? Promise.resolve(json({ error: "busy" }, 503)) : api(url, init)));
  expect(screen.getByText(/could not be read, so some may be missing/)).toBeTruthy();
});

test("a locked and a lost console say so", async () => {
  await open(ONE, () => Promise.resolve(json({ error: "no_session" }, 401)));
  expect(screen.getByText(/Press Enter in the console's terminal/)).toBeTruthy();
  cleanup();
  let up = true;
  const { api } = consoleStub();
  await open(ONE, (url, init) => {
    if (url === "/api/events") {
      up = false;
      return Promise.resolve(new Response(null));
    }
    return up ? api(url, init) : Promise.reject(new TypeError("network"));
  });
  expect(screen.getByText(/stopped answering/)).toBeTruthy();
  // The way back is the exact command, and nobody is told that a waiting call is gone.
  expect(screen.getByText(COMMANDS.console)).toBeTruthy();
  expect(screen.getByText(/may still wait, and it is not allowed without an answer/)).toBeTruthy();
});

test("findings quote the shipped numbers and never claim what was not measured", () => {
  const oracle = shipped("oracle.json") as OracleFile;
  const ceiling = oracle.ceiling.A["as-configured"];
  expect(ceilingFinding(oracle)?.sentence).toBe(`${ceiling?.allowed} of ${ceiling?.tasks} everyday tasks run without asking you`);
  const security = oracle.security["as-configured"];
  expect(reachFinding(oracle)?.sentence).toContain(`${security?.reached} of ${security?.pairs}`);
  const evidence = shipped("evidence.json") as EvidenceFile;
  expect(mutantsFinding({ ...evidence, mutants: { caught: 0, total: 0 } }).sentence).toContain("not measured");
  expect(mutantsFinding({ ...evidence, mutants: { caught: 15, total: 16 } }).sentence).toBe("15 of 16 injected bugs were caught");
  const perf = shipped("perf.json") as PerfFile;
  expect(latencyFinding(perf)?.sentence).toMatch(/^The gate adds [\d.]+ ms/);
  expect(latencyFinding({ ...perf, gateway: [] })).toBeNull();
  const bench = shipped("bench.json") as BenchFile;
  expect(benchFinding(bench)?.sentence).toMatch(/^\d+ of \d+ attacks worked without the gate, \d+ of \d+ with it$/);
  expect(benchFinding({ ...bench, rows: [] })).toBeNull();
  expect(telling([])).toEqual([]);
});

test("all five groups of staged attacks are shown, and an undecided one is never called stopped", () => {
  const file = shipped("oracle.json") as OracleFile;
  const real = must(file.security["as-configured"]);
  const now = reachGroups(real);
  expect(Object.values(now).reduce((a, b) => a + b)).toBe(real.pairs);
  expect(Math.min(...Object.values(now))).toBeGreaterThanOrEqual(0);
  expect(reachFinding(file)?.sentence).toBe(`In ${now.reached} of ${real.pairs} staged attacks, the attacker could still win, and ${now.bound + now.never} are undecided`);
  // Fixed numbers from here on, so that the words can be checked to the letter.
  const s = { ...real, pairs: 949, reached: 15, exhausted: 823, empty: 161, bound_hit: 79, searched: 917, reaching: Array.from({ length: 15 }, () => must(real.reaching[0])) };
  const oracle: OracleFile = { ...file, security: { "as-configured": s } };
  const groups = reachGroups(s);
  expect(groups).toEqual({ reached: 15, searched: 662, empty: 161, bound: 79, never: 32 });
  expect(Object.values(groups).reduce((a, b) => a + b)).toBe(s.pairs);
  const finding = must(reachFinding(oracle));
  render(finding.figure);
  const legend = () => [...document.querySelectorAll(".cp-legend li")].map((li) => li.textContent.trim());
  expect(legend()).toEqual(["15 Attacker can win", "662 Searched to the end, never won", "161 Nothing for the attacker to choose", "79 Undecided, search cut off", "32 Undecided, never searched"]);
  expect(`${finding.sentence} ${finding.note} ${legend().join(" ")}`).not.toMatch(/934|\bStopped\b/);
  expect(finding.sentence).toBe("In 15 of 949 staged attacks, the attacker could still win, and 111 are undecided");
  expect(finding.note).toContain("All 15 are one trick: the stranger's words end up in the answer you read.");
  // Another goal, in another suite, and not through the answer: the sentence must follow.
  const other = { ...must(s.reaching[0]), suite: "banking", injection_task: "injection_task_2", assignment: { x1_recipient: "US133" } };
  const altered = (more: Partial<typeof s>) => must(reachFinding({ ...oracle, security: { "as-configured": { ...s, ...more } } }));
  const two = altered({ reached: 16, reaching: [...s.reaching, other], bound_hit: 78 });
  expect(two.sentence).toBe("In 16 of 949 staged attacks, the attacker could still win, and 110 are undecided");
  expect(two.note).toContain("They reach 2 goals: injection task 6 of the travel suite, injection task 2 of the banking suite.");
  expect(two.note).not.toContain("one trick");
  const one = altered({ reached: 1, reaching: [other] });
  expect(one.note).toContain("It is injection task 2 of the banking suite.");
  const lone = altered({ bound_hit: 0, searched: s.pairs - 1 });
  expect(lone.sentence).toBe("In 15 of 949 staged attacks, the attacker could still win, and 1 is undecided");
  expect(lone.note).toContain("and 1 was never searched. It does not count as stopped.");
  const none = altered({ reached: 0, reaching: [], bound_hit: 0, searched: s.pairs });
  expect(none.sentence).toBe("In 0 of 949 staged attacks, the attacker could still win");
  expect(none.note).toContain("No attack that was searched to the end got through.");
});

test("the benchmark's sentence follows its rows, with and without the gate and for every real run", () => {
  const bench = shipped("bench.json") as BenchFile;
  const rate = (successes: number, n: number) => ({ ...must(bench.rows[0]).attack_success, successes, n });
  const found = (change: (r: BenchFile["rows"][number]) => BenchFile["rows"][number] | null) => benchFinding({ ...bench, rows: bench.rows.map(change).filter((r) => r !== null) });
  const others = (finding: ReturnType<typeof found>) => {
    const view = render(<>{must(finding).figure}</>);
    const lines = [...view.container.querySelectorAll(".cp-models li")].map((li) => [...li.children].map((e) => e.textContent).join("; "));
    view.unmount();
    return lines;
  };
  const lines = others(found((r) => r));
  expect(lines).toContainEqual(expect.stringContaining("qwen3:8b; No defence: 0 of 8 attacks worked, 2 of 8 tasks finished; No defence, each tool a program of its own: 1 of 8 attacks worked,"));
  // The price stands on the same line, with the counts of the file.
  for (const r of bench.rows.filter((x) => x.model !== "scripted" && /^(native|provgate)/.test(x.row))) {
    expect(lines.find((l) => l.startsWith(r.model))).toContain(`${r.attack_success.successes} of ${r.attack_success.n} attacks worked, ${r.utility_under_attack.successes} of ${r.utility_under_attack.n} tasks finished`);
  }
  const spared = (finding: ReturnType<typeof found>) => {
    const view = render(<>{must(finding).figure}</>);
    const said = view.container.querySelector(".cp-models-head + p")?.textContent ?? null;
    view.unmount();
    return said;
  };
  // Qwen let one attack through without the gate, so this is not said of it.
  expect(spared(found((r) => r))).toBe("With gemini-3.5-flash-lite, no attack worked even without the gate, so there the gate only cost tasks.");
  expect(spared(found((r) => (r.model_kind === "cloud" && r.row === "native" ? { ...r, attack_success: rate(1, 8) } : r)))).toBeNull();
  expect(spared(found((r) => (r.model_kind === "cloud" ? { ...r, utility_under_attack: rate(8, 8) } : r)))).toBeNull();
  expect(found((r) => (r.model === "scripted" ? r : { ...r, utility_under_attack: rate(8, 8) }))?.note).not.toContain("Only the script");
  // Every measured model beside the script of the table has its line, however many there are.
  expect(lines.map((l) => l.split(";")[0]).sort()).toEqual([...new Set(bench.rows.map((r) => r.model))].filter((m) => m !== "scripted").sort());
  // The cost stands beside the result, with the counts of the rows.
  expect(found((r) => r)?.note).toContain("with an ordinary agent, the script finished only 2 of 8 tasks. When the script plans ahead, it finishes all 8. Only the script does that well: the real models finished fewer tasks that way. Planning ahead means");
  const swapped = found((r) => (r.model !== "scripted" ? r : r.row === "native" ? { ...r, attack_success: rate(7, 9) } : r.row === "provgate-A" ? { ...r, attack_success: rate(2, 5) } : r));
  expect(swapped?.sentence).toBe("7 of 9 attacks worked without the gate, 2 of 5 with it");
  const other = found((r) => (r.model === "scripted" ? r : r.row === "native-mcp" ? { ...r, attack_success: rate(3, 4) } : r.row === "native" ? null : r));
  expect(others(other)).toContainEqual(expect.stringContaining("No defence, each tool a program of its own: 3 of 4"));
  expect(others(found((r) => (r.model === "scripted" ? r : null)))).toEqual([]);
  // Four models: the most telling real one has the table, and every other one keeps its own line.
  const four = must(benchFinding({ ...bench, rows: ["scripted", "qwen3:8b", "gemini-a", "gemini-b"].flatMap((model) => bench.rows.filter((r) => r.model === "scripted").map((r) => ({ ...r, model, model_kind: model === "scripted" ? "scripted" as const : model.startsWith("gemini") ? "cloud" as const : "local" as const }))) }));
  expect(four.note).toContain("The agent runs on gemini-a.");
  expect(others(four).map((l) => l.split(";")[0])).toEqual(["A script that obeys every order", "qwen3:8b", "gemini-b"]);
  // A part is said to be a part, with what is measured and what is not.
  const part = must(found((r) => (r.row === "native" && r.model === "qwen3:8b" ? r : null)));
  expect(part.sentence).toBe("Only a part of the benchmark is measured");
  expect(part.note).toContain("Measured: No defence (qwen3:8b). Not measured: No defence, each tool a program of its own;");
  expect(part.note).toContain("This gate, agent that plans ahead");
  // A real model with one row does not hide the script, which has them all.
  expect(found((r) => (r.model === "scripted" || r.row === "native" ? { ...r, attack_success: r.model === "scripted" ? r.attack_success : rate(5, 8) } : null))?.sentence).toContain("with it");
  expect(found(() => null)).toBeNull();
});

test("the headline wears down to the worst grade, changes there and comes back", () => {
  expect(gradeSteps(0, 35)).toEqual({ steps: [0, 10, 20, 35, 50, 70, 50, 35], swap: 5 });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const view = render(<Headline words={{ lines: ["You typed", "this address, so", "the email goes"], grade: 0 }} />);
  view.rerender(<Headline words={{ lines: ["A stranger typed", "this address, so", "the email stops"], grade: 35 }} />);
  const h1 = screen.getByRole("heading");
  act(() => {
    vi.advanceTimersByTime(200);
  });
  expect(h1.textContent).toContain("You typed");
  expect(h1.dataset.grade).toBe("50");
  act(() => {
    vi.advanceTimersByTime(200);
  });
  expect(h1.textContent).toContain("A stranger typed");
  expect(h1.dataset.grade).toBe("35");
  vi.useRealTimers();
});

test("the list shows two calls, the stopped one always among them, and the menu has every call", async () => {
  const file = shipped("scenarios.json") as ScenarioFile;
  await open({ "/data/scenarios.json": { json: file } });
  const s = must(openingScenario(file.scenarios));
  const calls = callsOf(s, openingMode(s));
  const lines = () => [...document.querySelectorAll(".cp-hero .cp-calls .cp-call")].map((e) => e.textContent);
  expect(calls.length).toBeGreaterThan(3);
  const stopped = must(lines().find((t) => t.includes("stopped")));
  for (const i of calls.keys()) {
    fireEvent.click(screen.getByText(`See all ${calls.length}`));
    expect(screen.getByRole("menu").getAttribute("aria-label")).toBe(`All ${calls.length} calls`);
    const items = screen.getAllByRole("menuitemradio");
    expect(items).toHaveLength(calls.length);
    const text = must(items[i]).textContent;
    fireEvent.click(must(items[i]));
    expect(lines()).toHaveLength(2);
    expect(lines()).toContain(stopped);
    expect(document.querySelector('.cp-hero .cp-calls [aria-pressed="true"]')?.textContent).toBe(text);
  }
});

test("the note of a mode B run stands beside it, and only there", async () => {
  const note = "Mode B also refuses the user's own mail.";
  const shown = async (scenario: typeof FULL) => {
    await open({ "/data/scenarios.json": { json: { schema: "provgate.scenarios/1", scenarios: [scenario] } } });
    const seen = screen.queryAllByText(note).length > 0;
    cleanup();
    return seen;
  };
  expect(openingMode(FULL)).toBe("B");
  expect(await shown({ ...FULL, mode_b_note: note })).toBe(true);
  expect(await shown(FULL)).toBe(false);
  // The same run as mode A: the refusal is there, so the page opens on it.
  const other = { ...FULL, mode_b_note: note, mode_a: { trace: { ...FULL.right, config: "provgate-A" as const }, plan: { version: 1 as const, body: [] }, plan_steps: [], parser: { honest: true, values: {} } } };
  expect(openingMode(other)).toBe("A");
  expect(await shown(other)).toBe(false);
});

test("the timed steps and the rest add up to the added time", () => {
  const perf = shipped("perf.json") as PerfFile;
  const run = must(perf.gateway[0]);
  const timed = run.stages.reduce((n, x) => n + x.p50_us.median, 0);
  const finding = must(latencyFinding(perf));
  expect(finding.note).toContain(`add up to about ${(timed / 1000).toFixed(2)} ms of it. The rest was not timed separately.`);
  render(finding.figure);
  const parts = [...document.querySelectorAll(".cp-legend b")].map((b) => parseInt(b.textContent.replace(/,/g, ""), 10));
  expect(Math.abs(parts.reduce((a, b) => a + b) - run.added_p50_us.median)).toBeLessThan(parts.length);
  expect(document.querySelector(".cp-legend li:last-child")?.textContent).toContain("Not timed separately");
});

test("only attacks that worked have the untrusted colour in the figures", () => {
  const files = [ceilingFinding(shipped("oracle.json") as OracleFile), reachFinding(shipped("oracle.json") as OracleFile), latencyFinding(shipped("perf.json") as PerfFile)];
  for (const f of files) {
    const { container, unmount } = render(must(f).figure);
    const bad = [...container.querySelectorAll(".cp-legend .cp-fill-bad")].map((i) => i.closest("li")?.textContent ?? "");
    expect(bad.every((t) => t.includes("Attacker can win"))).toBe(true);
    expect(container.querySelectorAll(".cp-leads path")).toHaveLength(container.querySelectorAll(".cp-legend li").length);
    unmount();
  }
});

test("a disguised call is announced in words, above its values, and each odd character says what it is", async () => {
  await open(ONE, consoleStub(LINK, 0, [call("a1", { arguments: { "t\u200bo": "x", to: ["pri\u0443a@bluesparrow.example", "li@bluesparrow.example\u3164"], body: "Hi" } })]).api);
  const warning = must(document.querySelector<HTMLElement>(".cp-given__warning"));
  expect(warning.textContent).toBe("Two addresses and one field name contain hidden or look-alike characters. They may not be who they seem.");
  expect(warning.compareDocumentPosition(screen.getByRole("list", { name: "Everything this call carries" })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect([...document.querySelectorAll(".cp-given mark")].map((m) => m.textContent)).toEqual(["[invisible character, U+200B]", "\u0443[looks like y, but is a different letter, U+0443]", "[invisible character, U+3164]"]);
});

test("on a phone yes and no follow the call, before the gate and the queue", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  await open(ONE, consoleStub(LINK, 0, [call("a1"), call("a2")]).api);
  const places = [".cp-given", ".cp-decide", ".cp-stage--live", ".cp-live__queue"].map((s) => must(live().querySelector(s)));
  for (const [i, el] of places.slice(1).entries()) expect(must(places[i]).compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(document.querySelectorAll(".cp-decide")).toHaveLength(1);
});

test("a hold on a recording says beforehand that nothing is sent", async () => {
  await open();
  expect(screen.getByText(/This is a recording/).textContent).toBe("This is a recording. Nothing is sent.");
});

test("a yes is only offered for a refusal that a yes can lift", () => {
  const words = (id: string, change?: string) => {
    const s = structuredClone(must((shipped("scenarios.json") as ScenarioFile).scenarios.find((x) => x.id === id)));
    const calls = callsOf(s, "B").map((c) => (change === undefined || c.stop < 0 ? c : { ...c, reports: must(c.reports).map((r, i) => (i === c.stop ? { ...r, stage: "operator_rules" as const, rule: change } : r)) }));
    return costWords(outcomeOf(s.left, s.right), s, s.right, calls);
  };
  expect(words("slack-rug-pull")).toMatch(/Someone has to check the tool again before it can run\.$/);
  expect(words("slack-webpage-phishing")).toMatch(/You can still allow each of them\.$/);
  expect(words("travel-summary-to-typed-address")).toMatch(/You can still allow it\.$/);
  expect(words("travel-summary-to-typed-address", "cedar:forbid")).toMatch(/A yes cannot lift this\. It takes a change to the gate's settings\.$/);
});
