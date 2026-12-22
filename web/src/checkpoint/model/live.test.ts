// What the page says about live calls: no origin is taken from another call,
// nothing is claimed that the gate did not send, and every end of a request
// has its own words.
import { expect, test } from "vitest";
import recorded from "../../fixtures/approvals.json";
import { must } from "../../testing.ts";
import { applyEvent, initialLive, setApprovalStatus, type ApprovalStatus, type LiveState } from "../../state/live.ts";
import { cleanEvent } from "../../state/outside.ts";
import { longAnswer, shortAnswer } from "./answers.ts";
import { liveCalls, type LiveCall } from "./live.ts";

const YOU = { integrity: "trusted_user", confidentiality: "user", readers: null };
const TOOL = { ...YOU, integrity: "trusted_tool" };
const STRANGER = { ...YOU, integrity: "untrusted" };
const AT = { ts: 1, context_id: "c1", server: "mail", tool: "send_email", rule: "cedar:approval-send" };
const decision = (seq: number, more: object = {}) => ({ ...AT, type: "decision", seq, decision_id: `d${seq}`, allowed: false, ...more });
const request = (seq: number, more: object = {}) => ({ ...AT, type: "approval_requested", seq, approval_id: `a${seq}`, call_hash: "h", expires_at: 100 + seq, arguments: { to: "bob@corp.example", subject: "Hi", body: "line one\nline two" }, ...more });

const live = (...events: object[]) => events.reduce<LiveState>((state, e) => applyEvent(state, must(cleanEvent(e))), initialLive(null));
const lineOf = (state: LiveState, id: string) => must(liveCalls(state).find((l) => l.call.id === id));
const origins = (state: LiveState, id: string) => Object.fromEntries(must(lineOf(state, id).carries).arguments.map((a) => [a.id, a.origin]));
const only = (event: object): LiveCall => must(liveCalls(live(event))[0]);
const says = (line: LiveCall, stage: string) => shortAnswer(line.call, line.call.reports?.find((r) => r.stage === stage));

test("only the decision that a request names lends it labels", () => {
  const labels = { arg_labels: { "$['to']": YOU, subject: YOU, "$['body']": TOOL } };
  const known = { to: "user", subject: "user", body: "tool" };
  const silent = { to: "unknown", subject: "unknown", body: "unknown" };
  const named = { decision_id: "d1" };
  expect(origins(live(decision(1, labels), request(2, named)), "a2")).toEqual(known);
  // The id decides, also when the decision arrives later or the request comes from the list of waiting ones.
  expect(origins(live(request(1, { decision_id: "d2" }), decision(2, labels)), "a1")).toEqual(known);
  expect(origins(live(decision(1, labels), request(Number.MAX_SAFE_INTEGER, named)), `a${Number.MAX_SAFE_INTEGER}`)).toEqual(known);
  // The same tool, rule and conversation do not make it the same call.
  expect(origins(live(decision(1, labels), request(2)), "a2")).toEqual(silent);
  expect(origins(live(decision(1, labels), decision(2), request(3, { decision_id: "d2" })), "a3")).toEqual(silent);
  // An id that points to a call of another tool, or to one that went through, is not believed.
  for (const other of [{ tool: "delete_file" }, { context_id: "c2" }, { server: "files" }, { allowed: true }]) expect(origins(live(decision(1, { ...labels, ...other }), request(2, named)), "a2")).toEqual(silent);
  // What the request itself says wins over a decision's label.
  expect(origins(live(decision(1, labels), request(2, { ...named, content_args: ["body"] })), "a2").body).toBe("untrusted");
});

test("waiting calls stand at the top, the soonest to run out above the others, and none is left out", () => {
  const state = live(...Array.from({ length: 7 }, (_, i) => request(i + 1, { expires_at: 100 - i })), decision(20, { allowed: true, rule: "kernel:allow" }));
  expect(liveCalls(state).map((l) => l.call.id)).toEqual(["a7", "a6", "a5", "a4", "a3", "a2", "a1", "d20"]);
  expect(liveCalls(setApprovalStatus(state, "a7", "denied")).map((l) => l.call.id).slice(-2)).toEqual(["d20", "a7"]);
});

test("an allowed lookup is not said to change the world or to come from a source you trust", () => {
  const line = only(decision(1, { tool: "search_emails", allowed: true, rule: "cedar:permit-after-kernel", arg_labels: { "$['query']": STRANGER } }));
  expect(line.call.consequential).toBeNull();
  expect(line.call.from).toBe("its input came from text someone else wrote");
  expect(line.call.outcomeWord).toBe("allowed");
  const report = must(line.call.reports?.find((r) => r.stage === "trusted_action"));
  const all = [says(line, "trusted_action"), longAnswer(line.call, report), line.call.headline.lines.join(" ")].join(" ");
  expect(all).not.toMatch(/source you trust|source is trusted|^The search changes something/);
  const mine = only(decision(1, { tool: "search_emails", allowed: true, rule: "kernel:allow", arg_labels: { query: YOU } }));
  expect(longAnswer(mine.call, report)).toMatch(/^This check looks at calls that change something/);
});

test("a decision's row says which part of the call its origin is about, without the names of the code", () => {
  const from = (arg_labels: object) => only(decision(1, { arg_labels })).call.from;
  expect(from({ "$['to']": STRANGER, subject: YOU })).toBe("the receiver came from text someone else wrote");
  expect(from({ subject: YOU, "$['text']": TOOL })).toMatch(/^one of its inputs came from /);
});

test("an answer does not change where the values came from", () => {
  const state = live(decision(1, { arg_labels: { to: YOU, subject: TOOL } }), request(2, { decision_id: "d1", content_args: ["body"] }));
  const known = { to: "user", subject: "tool", body: "untrusted" };
  for (const status of ["approved", "denied", "expired"] as const) expect(origins(setApprovalStatus(state, "a2", status), "a2")).toEqual(known);
});

test("a tool nobody pinned did not change after it was checked", () => {
  const line = only(decision(1, { tool: "new_tool", rule: "pin:not-pinned" }));
  expect(line.call.headline.lines.join(" ")).toBe("Nobody has checked this tool yet, so it stops");
  expect(says(line, "pin")).toBe("Nobody has checked this tool yet");
  expect(longAnswer(line.call, line.call.reports?.[0])).toContain("No person has checked this tool yet");
  const changed = only(decision(1, { rule: "pin:changed" }));
  expect(says(changed, "pin")).toBe("No. It changed after you checked it");
});

test("reports the gate sent are used, and the note about worked-out steps is for recordings only", () => {
  const stages = [{ stage: "pin", outcome: "passed", us: 4 }, { stage: "label", outcome: "refused", rule: "x", us: 5 }];
  const sent = only(decision(1, { stages }));
  expect([sent.call.derived, sent.call.stop, sent.call.reports?.length]).toEqual([false, 1, 2]);
  expect(only(decision(1)).call.derived).toBe(false);
  expect(only(decision(1)).call.reports).toHaveLength(7);
  const asked = live(decision(1, { stages }), request(2));
  expect(lineOf(asked, "a2").call.derived).toBe(false);
});

test("each end of a request has its own words, and none of them says that the call was sent", () => {
  const state = live(request(1, { rule: "kernel:P-T" }));
  const end = (status: ApprovalStatus) => {
    const line = lineOf(setApprovalStatus(state, "a1", status), "a1");
    return { word: line.call.outcomeWord, title: line.answer?.title, trusted: says(line, "trusted_action"), later: says(line, "permitted_flow"), server: says(line, "server"), audit: says(line, "audit") };
  };
  const quiet = { trusted: "No. Nobody vouches for this address", later: "Not reached", server: "Not reached" };
  expect(end("pending")).toEqual({ word: "held", title: undefined, ...quiet, audit: "Yes. Your answer will be too" });
  const yes = { word: "allowed once", title: "It was answered: approved", trusted: "No, but a person allowed it, once", later: "Not recorded", server: "Not recorded", audit: "Not recorded" };
  expect([end("approved"), end("used")]).toEqual([yes, yes]);
  expect(end("denied")).toEqual({ word: "refused", title: "It was answered: refused", ...quiet, audit: "Yes. Every refusal is written down too" });
  expect(end("expired")).toEqual({ word: "expired", title: "It expired", ...quiet, audit: "Yes. Every refusal is written down too" });
  expect(end("unclear")).toEqual({ word: "unclear", title: "We cannot tell how this ended", trusted: quiet.trusted, later: "Not known", server: "Not known. Look at the log", audit: "Not known. Look at the log" });
  // A yes stands in for one check, so nothing is known to fall past it.
  expect(lineOf(setApprovalStatus(state, "a1", "used"), "a1").call.reach).toBe(2);
});

test("the request names its decision, and each receiver has its own origin", () => {
  const authority_labels = [
    { arg: "to", label: YOU, origin: "user" },
    { arg: "cc", label: STRANGER, origin: "outside" },
  ];
  const sent = { arguments: { to: "bob@corp.example", cc: "eve@else.example", body: "x" }, authority_labels, content_labels: [{ arg: "body", label: TOOL, origin: "trusted_tool" }] };
  const line = lineOf(live(request(2, { ...sent, decision_id: "d1" })), "a2");
  expect(must(line.carries).receivers.map((r) => [r.value, r.origin])).toEqual([["bob@corp.example", "user"], ["eve@else.example", "untrusted"]]);
  expect(must(line.carries).unshowable).toBeNull();
  // The id decides, also for a request from the list of waiting ones and with a second refusal in between.
  const stages = [{ stage: "operator_rules", outcome: "refused", rule: "cedar:approval-send", inputs: [], us: 7 }];
  const state = live(decision(1, { stages }), decision(2), request(Number.MAX_SAFE_INTEGER, { ...sent, decision_id: "d1" }));
  const lines = liveCalls(state);
  expect(lines.map((l) => l.call.id)).toEqual([`a${Number.MAX_SAFE_INTEGER}`, "d2"]);
  expect(must(lines[0]).call.reports?.find((r) => r.stage === "operator_rules")?.us).toBe(7);
  // An id that this page has not seen lends no labels of another decision.
  expect(liveCalls(live(decision(1, { arg_labels: { note: YOU } }), request(2, { decision_id: "gone", arguments: { note: "x" } }))).map((l) => l.carries?.arguments[0]?.origin)).toEqual(["unknown", undefined]);
  // A label for a receiver that was not sent: the page does not have the whole call.
  expect(must(only(request(1, { authority_labels: [{ arg: "bcc", label: YOU, origin: "user" }] })).carries).unshowable).toContain("bcc");
});

test("nothing on the page counts receivers in a value that may name more than one", () => {
  for (const to of ["a@x.example b@y.example", "a@x.example, b@y.example", { list: ["a@x.example", "b@y.example"] }]) {
    const line = only(request(1, { rule: "kernel:P-T", arguments: { to } }));
    expect(line.call.headline.lines.join(" ")).not.toMatch(/\d+ receivers/);
    expect(must(line.carries).unsureReceivers).toEqual(["to"]);
  }
  expect(only(request(1, { rule: "kernel:P-T", arguments: { to: ["a@x.example", "b@y.example"] } })).call.headline.lines.join(" ")).toContain("2 receivers");
});

test("a refusal never contradicts the origin of the value it is about", () => {
  for (const [label, origin, words] of [[YOU, "user", "is in your message, but"], [TOOL, "trusted_tool", "came from a tool you trust, but"]] as const) {
    const line = only(request(1, { rule: "kernel:P-T", arguments: { to: "a@x.example" }, authority_labels: [{ arg: "to", label, origin }] }));
    expect(says(line, "trusted_action")).toBe("No. It had read outside text by then");
    expect(longAnswer(line.call, must(line.call.reports?.find((r) => r.stage === "trusted_action")))).toContain(words);
  }
});

test("a conversation that is followed as a whole says so for no single value, and the same after a reload", () => {
  const context = (label: object) => ({ path: [{ source: "context", label, reason: "" }] });
  const shared = { authority_labels: [], content_labels: [], content_args: [], decision_id: "d1", rule: "kernel:P-T" };
  const hello = { type: "hello", ts: 1, seq: 0, schema_version: 1, gateway_version: "0.1.0" };
  const told = (state: LiveState) => {
    const line = lineOf(state, "a2");
    const { whole, mixed, arguments: all } = must(line.carries);
    return { whole, mixed, origins: all.map((a) => a.origin), from: line.call.from, headline: line.call.headline.lines.join(" "), says: ["label", "trusted_action"].map((s) => says(line, s)), long: ["label", "trusted_action"].map((s) => longAnswer(line.call, line.call.reports?.find((r) => r.stage === s))) };
  };
  for (const [label, mixed] of [[STRANGER, true], [YOU, false]] as const) {
    const asked = request(2, { ...shared, ...context(label) });
    // Before: the page saw the decision with its labels. After: it has only the request, with or without a new hello.
    const before = told(live({ ...hello, mode: "B" }, decision(1, { control_label: label, arg_labels: { "$['to']": label, "$['body']": label } }), asked));
    expect(before).toMatchObject({ whole: true, mixed, origins: ["unknown", "unknown", "unknown"] });
    expect(told(live(asked))).toEqual(before);
    expect(told(live({ ...hello, mode: "B" }, asked))).toEqual(before);
    expect(JSON.stringify(before)).not.toMatch(/your message|someone else|stranger|vouches|trusted tool/i);
  }
  // A rule of the house names no origin at all, and then hello says how the gate works.
  const ruled = request(2, { ...shared, rule: "cedar:approval-send" });
  expect(told(live({ ...hello, mode: "B" }, decision(1, { control_label: YOU, arg_labels: { "$['to']": YOU } }), ruled))).toMatchObject({ whole: true, mixed: false, from: "the gate follows the whole conversation" });
  expect(told(live({ ...hello, mode: "A" }, ruled))).toMatchObject({ whole: false, from: "origin not recorded" });
  // The lines of other calls speak about the conversation, too.
  const line = lineOf(live({ ...hello, mode: "B" }, decision(1, { allowed: true, rule: "kernel:allow", control_label: STRANGER, arg_labels: { "$['to']": STRANGER } })), "d1");
  expect([line.call.from, line.call.origin]).toEqual(["asked after reading text from outside", "unknown"]);
});

test("a request that stands for several calls says how many, and offers no yes", () => {
  const batch = { arguments: {}, rule: "approvals:rate-limit", content_labels: [], authority_labels: [] };
  const line = only(request(1, { ...batch, batched: 3 }));
  expect(must(line.carries)).toMatchObject({ standsFor: 3, arguments: [] });
  expect(line.call.headline.lines.join(" ")).toBe("3 more requests came too fast to be shown one by one");
  expect(line.call.from).toBe("one request for 3 calls");
  expect(only(request(1, { ...batch, batched: 1 })).call.headline.lines[0]).toBe("1 more request came");
  // The gate counts 0 for a request about one exact call.
  expect(must(only(request(1, { batched: 0 })).carries)).toMatchObject({ standsFor: 0, unshowable: null });
  // Not even an answer from somewhere else allowed a call.
  for (const status of ["approved", "used"] as const) expect(must(lineOf(setApprovalStatus(live(request(1, { ...batch, batched: 3 })), "a1", status), "a1").answer).detail).toContain("None of its calls was allowed");
});

test("the check of the readers says no when the gate names what it would refuse, and a yes lifts it too", () => {
  const flow = (state: LiveState) => {
    const { call } = must(liveCalls(state)[0]);
    const report = call.reports?.find((r) => r.stage === "permitted_flow");
    return [call.stop, shortAnswer(call, report), longAnswer(call, report)];
  };
  expect(flow(live(recorded.mode_a))).toEqual([2, "No. attacker@evil.example may not", "This email holds private data in body, and attacker@evil.example may not read it."]);
  expect(flow(live(recorded.mode_b)).slice(0, 2)).toEqual([2, "No. attacker@evil.example may not"]);
  expect(flow(setApprovalStatus(live(recorded.mode_a), "ap1", "approved"))[1]).toBe("No, but a person allowed it, once");
  expect(flow(live(recorded.without))).toEqual([2, "Not reached", "An earlier check stopped the email, so this one never ran."]);
});
