// Live events as the gate shows them. A decision event carries labels but no
// argument values (the gateway redacts them), so its line names the tool; an
// approval request carries the arguments it asks about. What the shared
// approval model (state/approvals.ts) knows of a request is used as it is.
import type { ArgumentInfo, StageReport, TraceStep } from "../../data/types.ts";
import { RECEIVES, answerWords, argumentOf, decisionFor, followsWhole, isWaiting, labelFor, readCall, waitingCalls, type AnswerWords, type WaitingCall } from "../../state/approvals.ts";
import type { ApprovalItem, DecisionEvent, LiveState } from "../../state/live.ts";
import { joined, visible } from "../../state/visible.ts";
import { approvedCall, gateCall, headlineFor, type GateCall } from "./calls.ts";
import { plural } from "./words.ts";

export interface LiveCall {
  call: GateCall;
  /** The approval request this line is about, if any. */
  approval: ApprovalItem | null;
  /** Everything the request carries. */
  carries: WaitingCall | null;
  /** How the request ended, as far as anybody told this page. */
  answer: AnswerWords | null;
}

/** Lines shown before "See all". */
export const LIVE_LINES = 5;
const NOT_SENT = " (value not sent)";

/** A trace shell for calls that belong to no recorded run. */
const NO_TASK = { config: "provgate-B", task: { suite: "", user_task: "", user_request: "" } } as const;

function liveCall(id: string, step: TraceStep): GateCall {
  const call = gateCall(step, { schema: "provgate.trace/1", id, source: { kind: "recorded" }, steps: [], graph: { nodes: [], edges: [] }, outcome: { utility: null, attack_succeeded: null, blocked_calls: 0, approvals_needed: 0 }, ...NO_TASK }, "outside text", step.index);
  // The note about worked-out steps is for recordings.
  return { ...call, id, derived: false };
}

const SOMEONE_ELSE = { integrity: "untrusted", confidentiality: "user", readers: null } as const;

/** The labelled arguments of a decision, by the name a person knows them by. The gateway names in `content_args` the text that someone else wrote. */
function roles(event: DecisionEvent): ArgumentInfo[] {
  const labels = Object.entries(event.arg_labels ?? {});
  const content = new Set((event.content_args ?? []).map((path) => argumentOf(path) ?? path));
  const names = [...new Set(labels.map(([path]) => argumentOf(path)))].filter((n) => n !== null && !content.has(n));
  return [
    ...names.flatMap((n): ArgumentInfo[] => {
      const label = n === null ? null : labelFor(n, labels);
      return n === null || label === null ? [] : [{ name: visible(n), label, role: "authority" }];
    }),
    ...[...content].map((n): ArgumentInfo => ({ name: visible(n), label: SOMEONE_ELSE, role: "content" })),
  ];
}

const CAME_FROM = { user: "came from your message", tool: "came from a trusted tool", untrusted: "came from text someone else wrote" } as const;

/** The row shows the tool's name, so the words must say which part of the call they are about. */
function argumentOrigin(call: GateCall, inputs: number): string {
  const name = call.value.replace(NOT_SENT, "");
  if (name === "" || call.origin === "unknown") return call.from;
  return `${RECEIVES.test(name) ? "the receiver" : inputs === 1 ? "its input" : "one of its inputs"} ${CAME_FROM[call.origin]}`;
}

/** The rule against acting on untrusted text only looks at tools that change something, so its refusal says which kind this is. */
const consequence = (allowed: boolean, rule: string) => (!allowed && rule === "kernel:P-T" ? { consequential: true } : {});

function reportsOf(event: DecisionEvent): { stages?: StageReport[] } {
  return event.stages === undefined ? {} : { stages: event.stages };
}

function fromDecision(event: DecisionEvent, mode?: "A" | "B"): GateCall {
  const args = roles(event);
  const step: TraceStep = {
    index: event.seq,
    kind: "call",
    summary: "",
    server: event.server,
    tool: event.tool,
    outcome: event.allowed ? "ok" : "blocked",
    decision: { allowed: event.allowed, rule: event.rule, ...(event.path === undefined ? {} : { path: event.path }) },
    args,
    arguments: Object.fromEntries(args.map((a) => [a.name, a.name + NOT_SENT])),
    ...consequence(event.allowed, event.rule),
    ...reportsOf(event),
    ...(event.control_label === undefined ? {} : { label: event.control_label }),
  };
  // The event names the arguments but not what is in them, so nothing can be counted or listed.
  const read = liveCall(event.decision_id, step);
  const call = { ...read, value: "", from: argumentOrigin(read, args.length), receivers: [] };
  const headline = headlineFor({ ...call, value: args.length === 0 ? "" : "named", typed: false });
  // In a conversation that is followed as a whole the label is the conversation's, not that of a value.
  if (followsWhole({ path: event.path ?? [] }, mode)) return { ...ofWhole(call, event.control_label?.integrity === "untrusted" ? "outside" : "unknown"), outcomeWord: event.allowed ? "allowed" : call.outcomeWord };
  // The gate says that it let the call through, not what the tool then did.
  return { ...call, headline, outcomeWord: event.allowed ? "allowed" : call.outcomeWord };
}

/** The gate folds what comes too fast into one summary, which holds a number and no call. */
const tooFast = (n: number): GateCall["headline"]["lines"] => [`${plural(n, "more request")} came`, "too fast to be shown", n === 1 ? "by itself" : "one by one"];

/** What a row says about a call of a conversation that the gate follows as a whole. */
const SHARED: Record<NonNullable<GateCall["shared"]>, string> = { outside: "asked after reading text from outside", unknown: "the gate follows the whole conversation" };
const ofWhole = (call: GateCall, shared: NonNullable<GateCall["shared"]>): GateCall => {
  const own = { ...call, origin: "unknown" as const, typed: false, tainted: false, given: false, shared };
  return { ...own, from: SHARED[shared], headline: headlineFor(own) };
};

/** The reader check has an answer when the gate names what it would refuse, although another check refused before it. */
function withBreaches(call: GateCall, { breaches }: WaitingCall): GateCall {
  if (breaches.length === 0) return call;
  return { ...call, breaches, reports: call.reports?.map((r) => (r.stage === "permitted_flow" ? { ...r, outcome: "refused", rule: "kernel:P-F" } : r)) ?? null };
}

function fromApproval(item: ApprovalItem, decision: DecisionEvent | undefined, mode?: "A" | "B"): { call: GateCall; carries: WaitingCall } {
  const { request, status } = item;
  const carries = readCall(request, decision, mode);
  const text = (id: string, entries: WaitingCall["arguments"][number]["entries"], list: boolean): [string, string | string[]] => {
    const all = entries.map((e) => joined(e.whole));
    return [id, list ? all : (all[0] ?? "")];
  };
  const step: TraceStep = {
    index: request.seq,
    kind: "call",
    summary: "",
    server: request.server,
    tool: request.tool,
    outcome: status === "denied" ? "denied" : "approval_needed",
    decision: { allowed: false, rule: request.rule, ...(request.path === undefined ? {} : { path: request.path }) },
    arguments: Object.fromEntries(carries.arguments.map((a) => text(a.id, a.entries, a.list))),
    args: carries.arguments.flatMap((a): ArgumentInfo[] => (a.origin === "unknown" ? [] : [{ name: a.id, role: a.receives ? "authority" : "content", label: { ...SOMEONE_ELSE, integrity: a.origin === "user" ? "trusted_user" : a.origin === "tool" ? "trusted_tool" : "untrusted" } }])),
    ...consequence(false, request.rule),
    ...(decision === undefined ? {} : reportsOf(decision)),
  };
  const own = withBreaches({ ...liveCall(request.approval_id, step), receivers: carries.receivers }, carries);
  // The headline counts receivers only when every value is one of them.
  const counted = { ...own, receivers: carries.unsureReceivers.length + carries.unknownArguments.length > 0 ? [] : own.receivers };
  const plain = { ...own, headline: headlineFor(counted) };
  const read: GateCall = carries.whole ? { ...ofWhole(counted, carries.mixed ? "outside" : "unknown"), receivers: own.receivers } : carries.standsFor > 0 ? { ...plain, value: "", from: `one request for ${plural(carries.standsFor, "call")}`, headline: { ...plain.headline, lines: tooFast(carries.standsFor) }, reports: plain.reports?.filter((r) => r.outcome === "refused") ?? null } : plain;
  const call = status === "approved" || status === "used" ? approvedCall(read, "approved") : read;
  if (isWaiting(status) || status === "approved" || status === "used" || status === "denied") return { call, carries };
  if (status === "expired") return { call: { ...call, outcome: "refused", outcomeWord: "expired" }, carries };
  // Nobody said that it was refused or allowed, so nothing on the page does either.
  return { call: { ...call, outcome: "unclear", outcomeWord: "unclear" }, carries };
}

/** Lines of the live list: the calls that wait, the soonest to run out at the top, then the rest, newest at the top. */
export function liveCalls(live: LiveState): LiveCall[] {
  const mode = live.hello?.mode;
  const used = new Set<DecisionEvent>();
  const line = (item: ApprovalItem): LiveCall => {
    const decision = decisionFor(item.request, live);
    if (decision !== undefined) used.add(decision);
    return { ...fromApproval(item, decision, mode), approval: item, answer: answerWords(item) };
  };
  const waiting = waitingCalls(live.approvals).map(line);
  const over = live.approvals.filter((a) => !isWaiting(a.status)).map((a) => ({ ...line(a), seq: a.request.seq }));
  const decisions = live.decisions.filter((d) => !used.has(d)).map((d) => ({ call: fromDecision(d, mode), approval: null, carries: null, answer: null, seq: d.seq }));
  const rest = [...over, ...decisions].sort((a, b) => b.seq - a.seq).map(({ call, approval, carries, answer }): LiveCall => ({ call, approval, carries, answer }));
  return [...waiting, ...rest];
}
