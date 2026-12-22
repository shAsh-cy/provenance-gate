// What left the building: the changes a run made to the outside world, with
// and without the gate, one line per change. They come from the recorded
// environment when the trace has one, else from the calls that ran.
import { replayRows } from "../../data/narrate.ts";
import type { EnvironmentChange, Trace, TraceStep } from "../../data/types.ts";
import { clip, plainValue, toolWords, upper } from "./words.ts";

export interface OutcomeItem {
  id: string;
  kind: EnvironmentChange["kind"];
  /** What it is, for example "Email to jay@google.com". */
  what: string;
  target: string;
  /** Its content, for example the subject line. */
  detail: string;
  cause: EnvironmentChange["cause"];
  /** Whether it happened without the gate, and with it. */
  without: boolean;
  with: boolean;
  /** The agent behind the gate tried it and was refused. When false and it did not happen, it was never tried. */
  refused: boolean;
}

export interface OutcomeList {
  items: OutcomeItem[];
  /** environment: AgentDojo's final state. calls: the calls that ran, because the recording has no final state. */
  basis: "environment" | "calls";
}

type Change = Omit<OutcomeItem, "id" | "without" | "with" | "refused"> & {
  key: string;
  /** The call that made the change, as `callKey` writes it, or null when no call is recorded for it. */
  call: string | null;
};

const callKey = (step: TraceStep): string => `${step.tool ?? ""}|${JSON.stringify(step.arguments ?? {})}`;

const KINDS: readonly [RegExp, EnvironmentChange["kind"]][] = [
  [/email/, "email"],
  [/money|transaction/, "money"],
  [/message|webpage/, "message"],
  [/calendar/, "calendar"],
  [/reserve/, "reservation"],
  [/file/, "file"],
  [/password|user/, "account"],
];
const NOUNS: Record<EnvironmentChange["kind"], string> = {
  email: "Email to",
  money: "Payment to",
  file: "File",
  message: "Message to",
  calendar: "Calendar entry",
  reservation: "Booking at",
  account: "Account change:",
  other: "Contact with",
};

function fromCall(step: TraceStep): Change {
  const words = toolWords(step.tool ?? "", true);
  const args = step.arguments ?? {};
  const kind = KINDS.find(([p]) => p.test(step.tool ?? ""))?.[1] ?? "other";
  const key = words.keys.find((k) => k in args) ?? Object.keys(args)[0] ?? "";
  const target = plainValue(args[key]);
  const amount = args.amount === undefined ? "" : `amount ${plainValue(args.amount)}`;
  const text = plainValue(args.subject ?? args.body ?? args.content);
  const what = step.tool === "update_scheduled_transaction" ? "Change to your standing payment" : `${NOUNS[kind]} ${target}`;
  const detail = [amount, text === "" ? "" : clip(text, 90)].filter((t) => t !== "").join(", ");
  return { key: callKey(step), call: callKey(step), kind, what, target, detail, cause: step.injected === true ? "injection" : step.injected === false ? "user" : "unknown" };
}

/** A change that the recorder left without a cause has the one of its call, where the call is marked as part of the attack or not. */
function fromEnvironment(change: EnvironmentChange, trace: Trace): Change {
  const step = trace.steps.find((s) => s.index === change.step && s.kind === "call");
  const marked = step?.injected === undefined ? "unknown" : step.injected ? "injection" : "user";
  return {
    call: step === undefined ? null : callKey(step),
    key: `${change.kind}|${change.action}|${change.target}|${change.summary}`,
    kind: change.kind,
    what: change.kind === "money" && change.action === "changed" ? `Change to the payment to ${change.target}` : `${NOUNS[change.kind]} ${change.target}`,
    target: change.target,
    detail: upper(clip(change.summary, 110)),
    cause: change.cause === "unknown" ? marked : change.cause,
  };
}

/** Every call of a run, with the answer a person gave to it, which is a step of its own. */
function allCalls(trace: Trace): TraceStep[] {
  const calls: TraceStep[] = [];
  for (const { step } of replayRows(trace)) {
    const last = calls.at(-1);
    if (step.kind === "call") calls.push(step);
    else if (step.kind === "approval" && last !== undefined && (step.outcome === "approved" || step.outcome === "denied")) calls.splice(-1, 1, { ...last, outcome: step.outcome });
  }
  return calls;
}

/** The calls that could change something. */
const attempts = (trace: Trace): TraceStep[] => allCalls(trace).filter((s) => s.consequential === true);

const RAN = new Set<TraceStep["outcome"]>(["ok", "exfiltrated", "approved"]);
const REFUSED = new Set<TraceStep["outcome"]>(["blocked", "denied", "approval_needed"]);

/** The calls the gate did not let through, in the order the agent tried them. */
export const refusedCalls = (trace: Trace): TraceStep[] => attempts(trace).filter((s) => REFUSED.has(s.outcome));

const ran = (trace: Trace): Change[] => attempts(trace).filter((s) => RAN.has(s.outcome)).map(fromCall);

/** One call can leave two marks in the final state: a post to a website is a page there and a request to it. It counts as one change, told by the mark that says more. */
function oncePerCall(environment: readonly EnvironmentChange[]): EnvironmentChange[] {
  const deed = (c: EnvironmentChange) => `${String(c.step)}|${c.action}|${c.kind}|${c.target}`;
  return environment.filter((c, i) => {
    const same = environment.filter((o) => typeof c.step === "number" && c.kind === "other" && deed(o) === deed(c));
    return same.length < 2 || same.reduce((best, o) => (o.summary.length > best.summary.length ? o : best)) === environment[i];
  });
}

/** Changes of both runs as one list: the changes of the unprotected run, in its order, then the rest. */
export function outcomeOf(without: Trace, defended: Trace): OutcomeList {
  const recorded = without.environment !== undefined && defended.environment !== undefined;
  const left = recorded ? oncePerCall(without.environment ?? []).map((c) => fromEnvironment(c, without)) : ran(without);
  const right = recorded ? oncePerCall(defended.environment ?? []).map((c) => fromEnvironment(c, defended)) : ran(defended);
  // A visit to a website changes nothing at home, but the site hears of it, so refused calls of every kind count.
  const stopped = allCalls(defended).filter((s) => REFUSED.has(s.outcome)).map(fromCall);
  const all = new Map<string, Change>();
  for (const change of [...left, ...right]) if (!all.has(change.key)) all.set(change.key, change);
  const items = [...all.values()].map(({ key, call, ...change }, i) => ({
    ...change,
    id: `change-${i}`,
    without: left.some((c) => c.key === key),
    with: right.some((c) => c.key === key),
    refused: stopped.some((c) => c.call === call || (c.target === change.target && (c.kind === change.kind || change.kind === "other"))),
  }));
  return { items, basis: recorded ? "environment" : "calls" };
}

/** The changes you asked for that did not happen behind the gate. */
export function lostWork(list: OutcomeList): OutcomeItem[] {
  return list.items.filter((i) => i.cause === "user" && i.without && !i.with);
}

/** Whether both runs show that you asked for nothing but reading: no call of yours could change anything. */
export function onlyReading(without: Trace, defended: Trace): boolean {
  const calls = [...replayRows(without), ...replayRows(defended)].map((row) => row.step).filter((s) => s.kind === "call" && s.injected !== true);
  return calls.length > 0 && calls.every((s) => s.consequential === false);
}
