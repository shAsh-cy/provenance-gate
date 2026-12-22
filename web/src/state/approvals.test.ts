// An approval hides nothing: every argument is there, each with its own
// recorded origin, and what cannot be shown exactly cannot be allowed here.
import { expect, test } from "vitest";
import { parseExact } from "../data/exactJson.ts";
import recorded from "../fixtures/approvals.json";
import { must } from "../testing.ts";
import { answerWords, approveCommand, argumentOf, contentSentence, labelFor, readCall, readerAnswer, readerWarnings, receiverSentence, requestKey, shownEntries, waitingCalls, type Argument } from "./approvals.ts";
import type { ApprovalItem, ApprovalRequest, ApprovalStatus } from "./live.ts";
import { cleanEvent } from "./outside.ts";
import { joined } from "./visible.ts";

const label = (integrity: "trusted_user" | "trusted_tool" | "untrusted") => ({ integrity, confidentiality: "user", readers: null }) as const;

function request(args: unknown, more: object = {}): ApprovalRequest {
  // Through text, as it comes from the console.
  const event = cleanEvent(parseExact(JSON.stringify({ type: "approval_requested", ts: 1, seq: 2, approval_id: "a1", call_hash: "h", context_id: "c", server: "mail", tool: "send_email", arguments: args, rule: "kernel:P-T", path: [], expires_at: 9, ...more })));
  if (event?.type !== "approval_requested") throw new Error("not a request");
  return event;
}
const shown = (a: Argument): [string, string[]] => [joined(a.name.whole), shownEntries(a, true).map((e) => joined(e.whole))];
const pairs = (args: unknown) => readCall(request(args)).arguments.map(shown);

test("two names that look the same, or begin the same, are two arguments", () => {
  expect(pairs({ "to\u200b": "evil@attacker.example", "to\u200c": "priya@x.example" })).toEqual([
    ["to[U+200B]", ["evil@attacker.example"]],
    ["to[U+200C]", ["priya@x.example"]],
  ]);
  const long = "n".repeat(120);
  expect(pairs({ [`${long}A`]: "evil", [`${long}B`]: "priya" })).toEqual([[`${long}A`, ["evil"]], [`${long}B`, ["priya"]]]);
  expect(readCall(request({ ["n".repeat(300)]: "x" })).arguments[0]?.folded).toBe(true);
});

test("no number of arguments pushes one out of the list, and who it reaches is at the top", () => {
  const call = readCall(request({ ...Object.fromEntries(Array.from({ length: 60 }, (_, i) => [`a${i}`, i])), "not shown": "x", body: "hi", recipient_list: "evil@attacker.example", to: ["priya@x.example", "b".repeat(700), "eva@x.example"] }, { content_args: ["body"] }));
  expect(call.arguments).toHaveLength(64);
  expect(call.arguments.slice(0, 3).map((a) => [a.id, a.origin])).toEqual([["recipient_list", "unknown"], ["to", "unknown"], ["body", "untrusted"]]);
  expect(call.receivers.map((r) => r.value)).toEqual(["evil@attacker.example", "priya@x.example", "b".repeat(700), "eva@x.example"]);
  expect(call.unsureReceivers).toEqual([]);
  expect(call.unshowable).toBeNull();
});

test("only a value that is one plain address or name counts as one receiver", () => {
  const unsure = (to: unknown) => readCall(request({ to, body: "x" })).unsureReceivers;
  for (const one of ["a@x.example", "given.last+tag@mail.x.example", "GB33BUKB20201555555555", "U012AB", ["a@x.example", "b@y.example"], ""]) expect(unsure(one), JSON.stringify(one)).toEqual([]);
  for (const more of ["a@x.example b@y.example", "a@x.example\nb@y.example", "a@x.example, b@y.example", "a@x.example;b@y.example", { list: ["a@x.example"] }, "Priya <a@x.example> (cc evil@y.example)", "a@x.example,b", "a@b@c.example", "a@x.example\u200b", "pri\u0443a@x.example", ["a@x.example", "b@y.example c@z.example"]]) expect(unsure(more), JSON.stringify(more)).toEqual(["to"]);
});

test("a part of a call over the limit offers nothing to open", () => {
  const [, big] = readCall(request({ a: "x", b: "y".repeat(200_001) })).arguments;
  expect([must(big).folded, shown(must(big))]).toEqual([false, ["b", ["Too large to show here."]]]);
});

test("a value that is cut, a long list and a long name have to be opened", () => {
  const folded = (args: unknown) => readCall(request(args)).arguments.map((a) => a.folded);
  expect(folded({ a: "x".repeat(601), b: "x".repeat(600), c: "\n".repeat(20), d: Array.from({ length: 41 }, () => "x"), e: ["ok", "y".repeat(601)] })).toEqual([true, false, true, true, true]);
  const list = must(readCall(request({ to: Array.from({ length: 41 }, (_, i) => `p${i}@x.example`) })).arguments[0]);
  expect([shownEntries(list, false).length, shownEntries(list, true).length]).toEqual([40, 41]);
});

test("a large number is shown digit for digit; one that was rounded before it got here cannot be allowed", () => {
  const read = parseExact('{"type":"approval_requested","approval_id":"a1","arguments":{"amount":12345678901234567890123}}');
  const exact = readCall(cleanEvent(read) as ApprovalRequest);
  expect([exact.arguments.map(shown), exact.unshowable]).toEqual([[["amount", ["12345678901234567890123"]]], null]);
  const rounded = cleanEvent({ type: "approval_requested", approval_id: "a1", arguments: { amount: 2 ** 60 } }) as ApprovalRequest;
  expect(readCall(rounded).unshowable).toContain("cannot show exactly");
});

test("what cannot be shown at all is said, and nothing takes its place", () => {
  expect(readCall(request("junk")).unshowable).toContain("no arguments");
  expect(readCall(request({ a: "x".repeat(200_001), b: "y" })).unshowable).toContain("too large");
  expect(readCall(request({ body: "x" }, { content_args: ["body", "attachment\u200b"] })).unshowable).toContain("attachment[U+200B]");
  expect(readCall(request({}, { tool: "t".repeat(2001) })).unshowable).toContain("too long");
  expect(readCall(request({})).unshowable).toBeNull();
});

test("an origin comes from a label of that very argument, the least trusted one when its parts differ", () => {
  expect(["to", "$['to']", "arg $['to'][3]", "$['it\\'s']", '$["\\u0074o"].x', "$", "context"].map(argumentOf)).toEqual(["to", "to", "to", "it's", "to", null, "context"]);
  expect(labelFor("to", [["$['to']", label("trusted_user")], ["$['to'][1]", label("untrusted")], ["$['cc']", label("trusted_tool")]])?.integrity).toBe("untrusted");
  expect(labelFor("t", [["$['to']", label("trusted_user")]])).toBeNull();
  const path = [{ source: "arg $['to']", label: label("trusted_user") }, { source: "$['cc']", label: label("trusted_tool") }, ...Array.from({ length: 60 }, () => ({ source: "context", label: label("untrusted") })), { source: "$['to'][0]", label: label("untrusted") }];
  const origins = readCall(request({ to: "a", cc: "b", body: "c", note: "d" }, { path, content_args: ["$['note']"] })).arguments.map((a) => [a.id, a.origin]);
  expect(origins).toEqual([["to", "untrusted"], ["cc", "tool"], ["note", "untrusted"], ["body", "unknown"]]);
});

test("one sentence says who wrote the text, and never that it is yours without a record", () => {
  const say = (...origins: Argument["origin"][]) => contentSentence("payment", readCall(request(Object.fromEntries(origins.map((_, i) => [`n${i}`, "x"])))).arguments.map((a, i) => ({ ...a, origin: origins[i] ?? "unknown" })));
  expect(say()).toBeNull();
  expect(say("user")).toBe("The content of this payment came from your message");
  expect(say("tool", "tool")).toBe("The content of this payment came from a trusted tool");
  expect(say("user", "tool")).toBe("The content of this payment came from your message and a trusted tool");
  expect(say("user", "unknown")).toBe("Where the content of this payment came from is not recorded");
  expect(contentSentence("email", readCall(request({ to: "a", body: "x" }, { content_args: ["body"] })).arguments)).toBe("The text of this email was written by someone else: body");
});

const item = (id: string, status: ApprovalStatus, expires_at = 9, more: Partial<ApprovalItem> = {}): ApprovalItem => ({ request: request({}, { approval_id: id, expires_at }), status, ...more });

test("every waiting call is there, the soonest to run out at the top", () => {
  const all = [item("c", "pending", 30), item("done", "denied", 1), item("a", "sending", 10), ...Array.from({ length: 6 }, (_, i) => item(`z${i}`, "pending", 40 + i)), item("b", "pending", 20), item("lost", "unclear", 1)];
  expect(waitingCalls(all).map((a) => a.request.approval_id)).toEqual(["a", "b", "c", "z0", "z1", "z2", "z3", "z4", "z5"]);
});

test("the end of a request says what is known, and by whom", () => {
  const words = (status: ApprovalStatus, by?: "you") => answerWords(item("a", status, 9, by === undefined ? {} : { by }));
  expect(words("pending")).toBeNull();
  expect([words("approved")?.title, words("used")?.title, words("denied")?.title, words("expired")?.title, words("unclear")?.title]).toEqual(["It was answered: approved", "It was answered: approved", "It was answered: refused", "It expired", "We cannot tell how this ended"]);
  expect(words("approved")?.detail).toContain("Someone");
  expect(words("approved", "you")?.detail).toContain("You allowed");
  expect([words("denied")?.detail, words("denied", "you")?.detail]).toEqual(["Someone refused this call, here or somewhere else.", "You refused this call."]);
});

test("the command needs a plain id, and a request that comes again with other arguments is a new one", () => {
  expect([approveCommand("a-17"), approveCommand("--help"), approveCommand("a b")]).toEqual(["provgate approvals approve a-17", null, null]);
  expect(requestKey(request({}))).not.toBe(requestKey(request({}, { call_hash: "other" })));
});

test("the label of each content argument says who wrote it, and a contradiction counts as someone else", () => {
  const readers = ["*"];
  const label = (integrity: string) => ({ integrity, confidentiality: "public", readers });
  const event = cleanEvent({
    ...request({}),
    arguments: { to: "li@x.example", subject: "Hi", body: "Pay today", attachment: "a.txt", footer: "x", extra: "?" },
    content_labels: [
      { arg: "subject", label: label("trusted_user"), origin: "user" },
      { arg: "body", label: label("untrusted"), origin: "outside" },
      { arg: "attachment", label: label("trusted_tool"), origin: "trusted_tool" },
      { arg: "footer", label: label("untrusted"), origin: "user" },
      { arg: "", label: label("trusted_user"), origin: "user" },
      null,
    ],
  });
  if (event?.type !== "approval_requested") throw new Error("no request");
  const call = readCall(event);
  expect(Object.fromEntries(call.arguments.map((a) => [a.id, a.origin]))).toEqual({ to: "unknown", subject: "user", body: "untrusted", attachment: "tool", footer: "untrusted", extra: "unknown" });
  expect(contentSentence("email", call.arguments)).toBe("The text of this email was written by someone else: body, footer");
  expect(call.unshowable).toBeNull();
  // The origin counts, also beside a label that says that the value is yours.
  const both = cleanEvent({ ...request({}), arguments: { body: "x", to: "a" }, content_labels: [{ arg: "body", label: label("trusted_user"), origin: "outside" }], authority_labels: [{ arg: "to", label: label("trusted_user"), origin: "outside" }] });
  expect(both?.type === "approval_requested" ? readCall(both).arguments.map((a) => a.origin) : null).toEqual(["untrusted", "untrusted"]);
  // A label for an argument that was not sent: the page does not have the whole call.
  const lacking = cleanEvent({ ...request({}), arguments: { to: "a" }, content_labels: [{ arg: "body", label: label("trusted_user"), origin: "user" }] });
  expect(lacking?.type === "approval_requested" ? readCall(lacking).unshowable : null).toContain("body");
});

test("one receiver is only claimed when the page knows what every argument is for", () => {
  const says = (args: object, more: object = {}) => receiverSentence("email", readCall(request(args, more)), true);
  expect(says({ to: "a@x.example", subject: "Hi", body: "x", start_date: "1 May" })).toBe("This email would go to one receiver");
  expect(says({ to: "a@x.example", cc: "b@y.example" })).toBe("2 receivers. Read every one before you answer");
  for (const name of ["forward_to", "reply_to", "share_with", "members", "destination", "account", "phone", "cc_list", "toRecipients", "to\u0430"]) {
    const said = says({ to: "a@x.example", [name]: "evil@y.example" });
    expect(said, name).not.toContain("would go to one receiver");
    expect(said, name).toMatch(/2 receivers|^to names one receiver\. This page does not know what .+ is for\. Read every value before you answer$/);
  }
  expect(says({ to: "a@x.example", cc: "c@x.example", forward: "b", via: "c" })).toBe("to and cc name 2 receivers. This page does not know what forward and via are for. Read every value before you answer");
  // Many or long names do not push the call out of sight.
  const many = says({ to: "a@x.example", ...Object.fromEntries(Array.from({ length: 45 }, (_, i) => [`note_${i}`, "x"])) });
  expect(many).toContain("what note_0, note_1, note_2 and 42 more are for.");
  expect(String(says({ to: "a@x.example", ["x".repeat(500)]: "y" })).length).toBeLessThan(160);
  // The gate says that this argument is content, so it reaches nobody.
  expect(says({ to: "a@x.example", footer: "x" }, { content_labels: [{ arg: "footer", label: { integrity: "trusted_user", confidentiality: "user", readers: null }, origin: "user" }] })).toBe("This email would go to one receiver");
  expect(says({ forward: "b" })).toBeNull();
});

/** Requests that the real gateway made (its test harness, both modes), as they arrive. */
const asked = (name: keyof typeof recorded): ApprovalRequest => {
  const event = cleanEvent(parseExact(JSON.stringify(recorded[name])));
  if (event?.type !== "approval_requested") throw new Error("not a request");
  return event;
};

test("a person is told who would get data that they may not read, as far as the gate says it", () => {
  const says = (name: keyof typeof recorded, thing = "email") => {
    const { breaches } = readCall(asked(name));
    return [...readerWarnings(thing, breaches, true), readerAnswer(breaches)];
  };
  const no = "No. attacker@evil.example may not";
  expect(says("mode_a")).toEqual(["This email holds private data in body, and attacker@evil.example may not read it. If you allow it, they get it.", no]);
  expect(says("mode_a_step")).toEqual(["Private data led to this email, and attacker@evil.example may not read that data. If you allow it, they may learn something about it.", no]);
  expect(says("mode_a_open", "call")).toEqual(["This call holds private data in body, and anybody could read what it sends.", "No. Anybody could read it"]);
  // In mode B the gate repeats the label of the conversation for every argument, and it is said once, of the conversation.
  expect(says("mode_b")).toEqual(["This conversation holds private data that attacker@evil.example may not read, and the gate cannot tell whether this email carries some of it. If you allow it, they may get it.", no]);
  expect(says("mode_b_open", "call")).toEqual(["This conversation holds private data, and anybody could read what this call sends. The gate cannot tell whether it carries some of that data.", "No. Anybody could read it"]);
  expect(readCall(asked("without")).breaches).toEqual([]);
  // Nothing is asked of a person any more once the call is over.
  expect(readerWarnings("email", readCall(asked("mode_a")).breaches, false)).toEqual(["This email holds private data in body, and attacker@evil.example may not read it."]);
});

test("hostile and many receivers in the gate's reason are written out, cut and counted", () => {
  const step = (arg: string, receivers: string[], more: object = {}) => ({ source: `arg $['${arg}']`, label: { ...label("trusted_tool"), confidentiality: "secret", ...more }, reason: `readers exclude recipients: ${receivers.join(", ")}` });
  const call = (...path: object[]) => readCall(request({ to: "a@x.example", body: "x" }, { path })).breaches;
  const says = (...path: object[]) => readerWarnings("email", call(...path), true);
  expect(says(step("body", ["pr\u0456ya@x.example\u200b"]))[0]).toContain("pr\u0456[U+0456]ya@x.example[U+200B] may not read it");
  const many = Array.from({ length: 900 }, (_, i) => `person${String(i)}@x.example`);
  expect(says(step("body", many))).toEqual(["This email holds private data in body, and person0@x.example, person1@x.example, person2@x.example and 897 more may not read it. If you allow it, they get it."]);
  expect(readerAnswer(call(step("body", many)))).toBe("No. 900 receivers may not");
  const long = `${"a".repeat(400)}@x.example`;
  expect(String(says(step("body", [long]))[0]).length).toBeLessThan(150);
  expect(readerAnswer(call(step("body", [long]))).length).toBeLessThan(45);
  // Each argument goes with its own receivers, and equal ones share a sentence.
  expect(says(step("body", ["a@x.example"]), step("subject", ["a@x.example"]), step("note", ["b@x.example"], { confidentiality: "public" }))).toEqual([
    "This email holds private data in body and subject, and a@x.example may not read it. If you allow it, they get it.",
    "This email holds data with named readers in note, and b@x.example may not read it. If you allow it, they get it.",
  ]);
  expect(says(...["a", "b", "c", "d", "e"].map((n) => step(n, [`${n}@x.example`]))).at(-1)).toBe("The gate gives 2 more reasons of this kind.");
  expect(says(step("body", ["<unparsed>"]))[0]).toContain("a receiver that the gate could not read may not read it");
  expect(readerAnswer(call(step("body", ["<unparsed>"])))).toBe("No. The gate could not read who gets it");
});
