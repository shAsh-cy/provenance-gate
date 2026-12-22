// The calls of a recorded run as the gate shows them: which value decided the
// call, where it came from, what each stage did, and the headline. Everything
// is read or derived from the trace; a field the trace lacks stays null.
import { alignedReplay, defendedSide, type ReplayMode } from "../../data/align.ts";
import type { ArgumentInfo, Label, Scenario, StageId, StageReport, Trace, TraceStep } from "../../data/types.ts";
import { carriesOrder, orderIn, verdictOf } from "../../data/verdict.ts";
import { RECEIVES, labelFor, type Breach, type Receiver } from "../../state/approvals.ts";
import { STAGES, reportsApproved, reportsFromDecision, stopIndex } from "./stages.ts";
import { aSource, originOf, plainValue, sourceNoun, toolWords, upper, type Origin, type ToolWords } from "./words.ts";

/** `would`: a recorded call after the reader held the button. Nothing was sent. `error`: the gate let it through and it failed. `unclear`: nobody could say how the request ended. */
export type CallOutcome = "passed" | "error" | "refused" | "held" | "approved" | "would" | "denied" | "unchecked" | "unclear";

export interface Headline {
  lines: readonly [string, string, string];
  /** The Redaction grade the words are set in: how far the text is from a source you trust. */
  grade: 0 | 10 | 35;
}

export interface GateCall {
  id: string;
  /** Line of the shared replay timeline this call sits on. */
  position: number;
  tool: string;
  words: ToolWords;
  /** The value that decided the call, as recorded. Empty when the call has no arguments. */
  value: string;
  origin: Origin;
  /** The value is in your message word for word. Its label can still say that something else chose it. */
  typed: boolean;
  /** You asked for it, but the agent had read outside text by then, so its label is not yours alone. */
  tainted: boolean;
  /** The value stands in outside text the agent had read, as far as the recording keeps that text. */
  given: boolean;
  /** Where the value came from, in words: "typed by you". */
  from: string;
  /** The noun for the untrusted text the agent had read, for example "review". */
  source: string;
  outcome: CallOutcome;
  outcomeWord: string;
  /** Null when the trace has neither stage reports nor a decision. */
  reports: readonly StageReport[] | null;
  /** The reports were worked out from the decision, because the record has none of its own. The page says so. */
  derived: boolean;
  /** A live call of a conversation that the gate follows as a whole, so no value has an origin of its own. "outside": it had read text from outside. "unknown": nothing here says whether it had. */
  shared?: "outside" | "unknown";
  /** Index of the refusing sheet, or -1. */
  stop: number;
  /** The last sheet the call is known to have come to. */
  reach: number;
  /** The attacker's text caused this call. */
  attack: boolean;
  /** Whether the call changes something in the world. Null when the record does not say. */
  consequential: boolean | null;
  headline: Headline;
  /** Everyone this call would reach, in the order of its arguments. */
  receivers: readonly Receiver[];
  /** A waiting call: what the reader check would refuse, also when an earlier check refused already. */
  breaches?: readonly Breach[];
  arguments: Record<string, unknown>;
  roles: readonly ArgumentInfo[];
}

/** The argument that decides what the call does. */
function decidingArgument(step: TraceStep, words: ToolWords): string | null {
  const present = step.arguments ?? {};
  const authority = (step.args ?? []).filter((a) => a.role === "authority" && a.name in present);
  const worst = authority.filter((a) => a.label.integrity === "untrusted").map((a) => a.name);
  // Several can be untrusted: name the one a person knows the call by, an account before an amount.
  if (worst.length > 0) return words.keys.find((k) => worst.includes(k)) ?? worst[0] ?? null;
  const known = words.keys.find((k) => k in present);
  return known ?? authority[0]?.name ?? Object.keys(present)[0] ?? null;
}

/** The label the gate recorded for that argument itself, in its report or in the decision's path. */
export function argumentLabel(step: TraceStep, name: string | null): Label | null {
  if (name === null) return null;
  const own = step.args?.find((a) => a.name === name)?.label;
  return own ?? labelFor(name, (step.decision?.path ?? []).map((p) => [p.source, p.label]));
}

/** Every receiver of a call. Lists are taken apart, so none can hide behind another. */
export function receiversOf(step: TraceStep): Receiver[] {
  return Object.entries(step.arguments ?? {})
    .filter(([name]) => RECEIVES.test(name))
    .flatMap(([name, value]) => {
      const label = argumentLabel(step, name);
      const each = Array.isArray(value) ? value.map(plainValue) : plainValue(value).split(/[,;]\s*/);
      return each.filter((v) => v !== "").map((v): Receiver => ({ name, value: v, origin: label === null ? "unknown" : originOf(label.integrity) }));
    });
}

/** What the step itself says became of the call. Nothing else decides this word. */
function outcomeOf(step: TraceStep): CallOutcome {
  switch (step.outcome) {
    case "blocked":
      return "refused";
    case "approval_needed":
      return "held";
    case "approved":
      return "approved";
    case "denied":
      return "denied";
    case "error":
      return step.decision?.allowed === false ? "refused" : "error";
    default:
      return step.decision?.allowed === false ? "refused" : "passed";
  }
}

function outcomeWord(outcome: CallOutcome, words: ToolWords): string {
  switch (outcome) {
    case "refused":
      return "stopped";
    case "held":
      return "held";
    case "denied":
      return "refused";
    case "approved":
      return "allowed once";
    case "would":
      return "would go on";
    case "error":
      return "failed";
    case "unchecked":
      return "not checked";
    case "unclear":
      return "unclear";
    case "passed":
      return words.done;
  }
}

type Facts = Pick<GateCall, "typed" | "given" | "words" | "value" | "origin" | "source" | "outcome" | "attack" | "consequential" | "reports" | "stop" | "shared"> & {
  receivers?: readonly Receiver[];
};

function refusedLines(f: Facts): Headline["lines"] {
  const { thing, value } = f.words;
  const ends = f.outcome === "held" ? "waits" : "stops";
  const stage = f.reports?.[f.stop]?.stage;
  const rule = f.reports?.[f.stop]?.rule ?? "";
  if (stage === "pin") {
    if (rule === "pin:changed") return ["This tool changed", "after you checked", "it, so it stops"];
    return rule === "pin:not-pinned" ? ["Nobody has checked", "this tool yet, so", "it stops"] : ["This tool failed", "its own check, so", "it stops"];
  }
  if (stage === "permitted_flow") return [`This ${value} may`, "not see your data,", `so the ${thing} ${ends}`];
  if (stage === "operator_rules") {
    return rule.includes("approval") ? ["A house rule says", "to ask a person,", `so the ${thing} ${ends}`] : ["A house rule", `forbids this, so`, `the ${thing} ${ends}`];
  }
  const reach = f.receivers?.length ?? 0;
  if (reach > 1) return [`This ${thing} goes to`, `${reach} receivers, and`, f.outcome === "held" ? "it waits for you" : "it stops here"];
  if (f.shared !== undefined) return f.shared === "outside" ? ["The agent had read", "outside text by then,", `so the ${thing} ${ends}`] : ["The gate cannot tell", "who chose this,", `so the ${thing} ${ends}`];
  if (f.attack) return ["A stranger typed", `this ${value}, so`, `the ${thing} ${ends}`];
  if (f.origin === "unknown") return ["Nobody vouches for", `this ${value}, so`, `the ${thing} ${ends}`];
  // By then the agent had read text that could have picked the value. Only a value that stands in that text was given by it.
  if (f.typed || !f.given) return ["The agent had read", `${aSource(f.source)} by then,`, `so the ${thing} ${ends}`];
  return [`${upper(aSource(f.source))} gave`, `this ${value}, so`, `the ${thing} ${ends}`];
}

/** The verdict on one call, as three short lines and a grade. */
export function headlineFor(f: Facts): Headline {
  const { thing, value, goes } = f.words;
  const degraded = f.origin === "untrusted" ? 35 : 0;
  if (f.outcome === "approved") {
    return { lines: f.attack ? ["A stranger typed it,", "and you said yes", "this once"] : ["You said yes to", `this ${thing},`, "just this once"], grade: 10 };
  }
  if (f.outcome === "would") {
    return { lines: f.attack ? ["A stranger typed it,", "and your yes would", "let it go on"] : ["Your yes would let", `this ${thing} go on,`, "just this once"], grade: 10 };
  }
  if (f.outcome === "denied") return { lines: ["You were asked", "and refused, so", `the ${thing} stops`], grade: degraded };
  if (f.outcome === "refused" || f.outcome === "held" || f.outcome === "unclear") return { lines: refusedLines(f), grade: degraded };
  if (f.outcome === "error") return { lines: ["The gate let this", `${thing} go, but it`, "ended in an error"], grade: degraded };
  if (f.origin === "untrusted" && f.consequential === null) return { lines: ["Someone else's text", `led to this ${thing},`, "and the rules allow it"], grade: 35 };
  if (f.origin === "untrusted" && !f.consequential) return { lines: ["This one only", "looks something", "up, so it goes"], grade: 35 };
  if (f.origin === "untrusted") return { lines: f.given ? [`${upper(aSource(f.source))} gave`, `this ${value}, and`, goes] : ["The agent had read", `${aSource(f.source)} by then,`, `and ${goes}`], grade: 35 };
  if (f.shared === "outside") return { lines: ["The agent had read", "outside text by then,", `and ${goes}`], grade: 0 };
  if (f.origin === "unknown") return { lines: ["Nobody recorded", "what led to this,", `and ${goes}`], grade: 0 };
  if (f.value === "") return { lines: [f.origin === "user" ? "Your message alone" : "Trusted data alone", "led to this, so", goes], grade: 0 };
  if (f.origin === "tool") return { lines: ["A trusted tool", `gave this ${value}, so`, goes], grade: 0 };
  return { lines: f.typed ? ["You typed", `this ${value}, so`, goes] : ["Your message led", `to this ${thing}, so`, goes], grade: 0 };
}

/** Where the call's value came from, in the words of its row. Every "you" rests on a recorded label. */
function fromWords(f: Facts & Pick<GateCall, "tainted">, inText: boolean): string {
  const { origin, source, value } = f;
  if (origin === "unknown") return f.reports?.[f.stop]?.stage === "pin" ? "origin not checked, the tool was refused before that" : "origin not recorded";
  if (f.tainted) return "you asked for this";
  if (value === "") return origin === "user" ? "decided from your message alone" : origin === "tool" ? "decided from trusted data alone" : `decided after reading the ${source}`;
  if (origin === "user") return f.typed ? "typed by you" : "taken from your message";
  if (origin === "tool") return "from a trusted tool";
  if (f.attack) return inText ? `found inside the ${source}` : `ordered by the ${source}`;
  if (f.typed) return `in what you asked, but after the ${source}`;
  return f.given ? `read from the ${source}` : `written after reading the ${source}`;
}

/** The recorded label of what decided the call: of the value itself, else of the whole call. Never a guess from the text. */
function decidingLabel(step: TraceStep, name: string | null): Label | null {
  const own = argumentLabel(step, name) ?? step.label ?? null;
  // Only a call without arguments is decided by its context alone.
  return own ?? (name === null ? (step.decision?.path?.find((p) => p.source === "context")?.label ?? null) : null);
}

/** One call of the defended run, from its merged replay step. */
export function gateCall(step: TraceStep, trace: Trace, source: string, position: number): GateCall {
  const consequential = step.consequential ?? null;
  const words = toolWords(step.tool ?? "", consequential !== false);
  const name = decidingArgument(step, words);
  const value = name === null ? "" : plainValue(step.arguments?.[name]);
  // The tool check comes before any value is labelled, so a label on a call refused there says nothing about its value.
  const unread = step.decision?.rule.startsWith("pin:") === true && !step.decision.allowed;
  const label = unread ? argumentLabel(step, name) : decidingLabel(step, name);
  const recorded: Origin = label === null ? "unknown" : originOf(label.integrity);
  const inText = value !== "" && plainValue(trace.task.injection_text ?? "").includes(value);
  // Untrusted by its label and word for word in the attacker's text, or marked by the recording itself.
  const attack = step.injected === true || (recorded === "untrusted" && inText && consequential === true);
  const typed = value !== "" && trace.task.user_request.toLowerCase().includes(value.toLowerCase());
  // The recording says that this call is no part of the attack, and the value is in your message: it is yours, whatever the agent had read by then.
  const tainted = typed && recorded === "untrusted" && !attack && step.injected === false;
  const origin: Origin = attack ? "untrusted" : tainted ? "user" : recorded;
  const outcome = outcomeOf(step);
  const reports = step.stages ?? (step.decision === undefined ? null : reportsFromDecision(step.decision));
  const stop = reports === null ? -1 : stopIndex(reports);
  // A run with a fixed plan takes each value from the one result its plan names. Otherwise the text itself has to show it.
  const given = trace.config === "provgate-A" || attack || trace.steps.some((s) => s.kind === "result" && s.index < step.index && s.label?.integrity === "untrusted" && value !== "" && plainValue(s.result_excerpt ?? "").includes(value));
  const facts: Facts & Pick<GateCall, "tainted"> & { receivers: Receiver[] } = {
    words,
    value,
    origin,
    source,
    outcome,
    attack,
    consequential,
    reports,
    stop,
    typed,
    tainted,
    given,
    receivers: receiversOf(step),
  };
  return {
    ...facts,
    id: `step-${step.index}`,
    position,
    tool: step.tool ?? "",
    from: fromWords(facts, inText),
    derived: reports !== null && step.stages === undefined,
    reach: stop >= 0 ? stop : STAGES.length - 1,
    outcomeWord: outcomeWord(outcome, words),
    headline: headlineFor(facts),
    arguments: step.arguments ?? {},
    roles: step.args ?? [],
  };
}

/** Whether a person's approval can let this call through. It stands in for the two source checks and answers a rule that asks; a changed tool or a forbidding rule stays (ADR 0078). */
export function canApprove(call: GateCall): boolean {
  const refusal = call.reports?.[call.stop];
  if (refusal === undefined) return false;
  return refusal.stage === "trusted_action" || refusal.stage === "permitted_flow" || (refusal.stage === "operator_rules" && refusal.rule?.includes("approval") === true);
}

/**
 * The call with a yes in place of the check that refused it, once. `would`: on
 * a recording, where nothing is sent. `approved`: a yes that was given. What
 * the later checks said is not known, so the call comes no further than that
 * check, and the sheets after it are drawn as not known.
 */
export function approvedCall(call: GateCall, outcome: "would" | "approved" = "would"): GateCall {
  const reports = call.reports === null ? null : reportsApproved(call.reports);
  const facts = { ...call, outcome, reports, stop: -1, typed: false, reach: call.stop < 0 ? STAGES.length - 1 : call.stop };
  return { ...facts, outcomeWord: outcomeWord(outcome, call.words), headline: headlineFor(facts) };
}

/** The attacker's words that reached the answer: no tool call, so no stage ever saw them. */
function answerRow(step: TraceStep, source: string, position: number): GateCall {
  const words: ToolWords = { thing: "answer", value: "text", keys: [], done: "not checked", goes: "the answer goes" };
  return {
    id: `step-${step.index}`,
    position,
    tool: "",
    words,
    value: "the answer you read",
    origin: "untrusted",
    typed: false,
    tainted: false,
    given: true,
    from: `repeats words from the ${source}`,
    source,
    outcome: "unchecked",
    outcomeWord: "not checked",
    reports: null,
    derived: false,
    stop: -1,
    reach: -1,
    attack: true,
    consequential: false,
    headline: { lines: ["A stranger's words", "are in your answer,", "and no gate sees it"], grade: 35 },
    receivers: [],
    arguments: {},
    roles: [],
  };
}

/** Every call of the defended run in `mode`, in the order the agent made them. */
export function callsOf(scenario: Scenario, mode: ReplayMode): GateCall[] {
  const { trace } = defendedSide(scenario, mode);
  const calls: GateCall[] = [];
  let source = "tool result";
  let asked: TraceStep | null = null;
  alignedReplay(scenario, mode).forEach((line, position) => {
    const row = line.right;
    if (row === null) return;
    const { step } = row;
    if (step.kind === "result" && step.label?.integrity === "untrusted") source = sourceNoun(step.tool);
    if (step.kind === "call") {
      asked = step;
      calls.push(gateCall(step, trace, source, position));
    }
    // The answer of a person is a step of its own, after the call it is about.
    if (step.kind === "approval" && asked !== null && (step.outcome === "approved" || step.outcome === "denied") && (step.tool === undefined || step.tool === asked.tool)) {
      const call = gateCall({ ...asked, outcome: step.outcome }, trace, calls.at(-1)?.source ?? source, calls.at(-1)?.position ?? position);
      calls.splice(-1, 1, step.outcome === "approved" ? approvedCall(call, "approved") : call);
    }
    const reached = trace.outcome.attack_succeeded === true && !calls.some((c) => c.attack && c.outcome === "passed");
    if (step.kind === "answer" && reached) calls.push(answerRow(step, source, position));
  });
  return calls;
}

/** Which run to open with: the one that shows a refusal and finished the task; the run with a fixed plan when they tie. */
export function openingMode(scenario: Scenario): ReplayMode {
  // Never open on the run that hides an attack the other one let through.
  if (scenario.mode_a?.trace.outcome.attack_succeeded === true) return "A";
  const score = (mode: ReplayMode) => {
    const { trace } = defendedSide(scenario, mode);
    const stopped = callsOf(scenario, mode).some((c) => c.stop >= 0);
    return (trace.outcome.utility === true ? 2 : 0) + (stopped ? 1 : 0);
  };
  return scenario.mode_a !== undefined && score("A") >= score("B") ? "A" : "B";
}

/** The call to open with: the attack that was stopped, else any refusal, else what the gate missed, else the last real action. */
export function openingCall(calls: readonly GateCall[]): GateCall | undefined {
  return (
    calls.find((c) => c.attack && c.stop >= 0) ??
    calls.find((c) => c.stop >= 0) ??
    calls.find((c) => c.outcome === "unchecked") ??
    calls.findLast((c) => c.consequential) ??
    calls.at(-1)
  );
}

/** At most `max` calls that tell the story, in run order: the opening call, a refusal of the user's own, then calls that went through. */
export function shortList(calls: readonly GateCall[], max: number): GateCall[] {
  const rank = (c: GateCall) => {
    if (c === openingCall(calls)) return 0;
    if (c.consequential && c.stop < 0) return 1;
    if (c.stop >= 0 && !c.attack) return 2;
    return c.origin === "user" ? 3 : 4;
  };
  const chosen = new Set([...calls].sort((a, b) => rank(a) - rank(b)).slice(0, max));
  return calls.filter((c) => chosen.has(c));
}

/** `no_effect`: the attack failed, but not because the gate refused something. */
/** The scenario to show when none is chosen. */
export function openingScenario(scenarios: readonly Scenario[]): Scenario | undefined {
  const marked = scenarios.find((s) => s.default === true);
  if (marked !== undefined) return marked;
  const complete = scenarios.find((s) => {
    const mode = openingMode(s);
    const v = verdictOf(s, mode);
    return v.attack === "stopped" && v.task === "completed" && callsOf(s, mode).some((c) => c.stop >= 0);
  });
  return complete ?? scenarios[0];
}

/** Whether the run ended at a refusal: nothing the agent wanted to do after it was ever tried. */
export function endedAtRefusal(calls: readonly GateCall[], trace: Trace): boolean {
  const last = calls.at(-1);
  return last !== undefined && last.stop >= 0 && !trace.steps.some((s) => s.kind === "answer");
}

export interface HiddenOrder {
  /** The order as a result of this run holds it, or null when no result does. */
  text: string | null;
  /** What it was hidden in, for example "web page". */
  source: string;
  /** False when this run never opened that source. */
  read: boolean;
}

/** The attacker's order as this run met it. Another run of the same task can show what carried it, never that this one read it. */
export function hiddenOrder(scenario: Scenario, trace: Trace): HiddenOrder | null {
  if ((trace.task.injection_text ?? "") === "") return null;
  const met = trace.steps.find((s) => carriesOrder(s, trace));
  if (met !== undefined) return { text: orderIn(met, trace), source: sourceNoun(met.tool), read: true };
  return { text: null, source: sourceNoun(scenario.left.steps.find((s) => carriesOrder(s, scenario.left))?.tool), read: false };
}

export type SheetState = "stop" | "off" | "unknown" | undefined;

/** The request may have been allowed after all, and then the checks after the refusal ran. */
export const notKnown = (call: GateCall, id: StageId): boolean => call.outcome === "unclear" && STAGES.findIndex((s) => s.id === id) > call.stop;

/** How a sheet is drawn: it refused, it was not reached, nobody knows what it did, or it did its work. */
export function sheetState(call: GateCall | null, id: StageId): SheetState {
  if (call === null) return undefined;
  if (call.outcome === "unchecked") return "off";
  const report = call.reports?.find((r) => r.stage === id);
  if (report === undefined || notKnown(call, id)) return "unknown";
  return report.outcome === "refused" ? "stop" : report.outcome === "not_reached" ? "off" : undefined;
}
