import { expect, test } from "vitest";
import { APPROVAL, DECISION } from "../testing.ts";
import { parseExact } from "../data/exactJson.ts";
import { cleanEvent, cleanLink } from "./outside.ts";

test("good events pass with their fields", () => {
  expect(cleanEvent(DECISION)).toMatchObject({ type: "decision", tool: "send_email", allowed: false, rule: "kernel:P-T", arg_labels: { to: { integrity: "untrusted" } } });
  expect(cleanEvent(APPROVAL)).toMatchObject({ type: "approval_requested", approval_id: "a1", sent: [["to", "bob@corp.example"], ["cc", ["mark@inbox-archive.example"]]] });
  expect(cleanEvent({ type: "hello", schema_version: 1, mode: "A" })).toMatchObject({ type: "hello", mode: "A" });
  expect(cleanEvent({ type: "approval_resolved", approval_id: "a1", status: "approved" })).toMatchObject({ status: "approved" });
});

test("missing, wrong and unknown fields never count as permission or trust", () => {
  const bare = cleanEvent({ type: "decision", decision_id: "d", allowed: "yes", arg_labels: { to: { integrity: "very trusted" }, x: 3 }, stages: [{ stage: "pin", outcome: "maybe" }, 4, { stage: "label", outcome: "passed", us: "fast" }], path: [1, {}] });
  expect(bare).toMatchObject({ allowed: false, tool: "", ts: 0, stages: [{ stage: "label", outcome: "passed", us: null }], arg_labels: { to: { integrity: "untrusted" }, x: { integrity: "untrusted" } } });
  expect(cleanEvent({ type: "approval_resolved", approval_id: "a1", status: "sure" })).toMatchObject({ status: "unclear" });
  for (const junk of [null, 3, [], { type: "decision" }, { type: "approval_requested", approval_id: "../x" }, { type: "approval_resolved" }, { type: "new_kind" }]) expect(cleanEvent(junk)).toBeNull();
});

test("the arguments of a request are kept pair by pair as sent, and a long name says that it was cut", () => {
  const args = { "to\u200b": "a", "to\u200c": "b", ...Object.fromEntries(Array.from({ length: 50 }, (_, i) => [`a${i}`, i])) };
  const event = cleanEvent({ ...APPROVAL, tool: "t\u202e", arguments: args });
  expect(event).toMatchObject({ tool: "t[U+202E]", sent: Object.entries(args) });
  expect(event).not.toHaveProperty("cut");
  expect(event).not.toHaveProperty("arguments");
  expect(cleanEvent({ ...APPROVAL, tool: "t".repeat(2001) })).toMatchObject({ tool: `${"t".repeat(2000)}…`, cut: true });
  expect(cleanEvent({ ...DECISION, tool: "t".repeat(900) })).toMatchObject({ tool: `${"t".repeat(120)}…` });
  // The console sends times as decimals, some of them with a zero at the end.
  expect(cleanEvent(parseExact('{"type":"approval_requested","approval_id":"a1","expires_at":1796000300.0,"ts":1796000300.123456789}'))).toMatchObject({ expires_at: 1796000300, ts: 1796000300.1234567 });
});

test("a link keeps a whole command or none", () => {
  const link = { state: "token_missing", url: "http://127.0.0.1:8787", fix: "provgate client add x --operator" };
  expect(cleanLink(link)?.fix).toBe(link.fix);
  expect(cleanLink({ ...link, fix: "x".repeat(2001), retry_in_s: -1, dropped: "3" })).toMatchObject({ fix: null, retry_in_s: null, dropped: 0 });
  expect(cleanLink({ ...link, fix: "a\u202eb", message: "It\u202e stopped.", next_step: "n".repeat(900), dropped: 3 })).toMatchObject({ fix: null, message: "It[U+202E] stopped.", next_step: `${"n".repeat(600)}…`, dropped: 3 });
  expect(cleanLink({ state: "sleeping" })?.state).toBe("unknown");
  expect(cleanLink({})).toBeNull();
});
