// The words of the Minimal replay, all worked out from the trace: a plain
// name for a run, how each side ended, and one line for each step. The rules
// for origins and verdicts are the shared ones in checkpoint/model.
import { costWords } from "../../checkpoint/Outcome.tsx";
import { callsOf, gateCall, hiddenOrder, openingCall, type GateCall } from "../../checkpoint/model/calls.ts";
import { onlyReading, outcomeOf } from "../../checkpoint/model/outcome.ts";
import { article, clip, plural, sourceNoun, toolWords, upper, type Origin } from "../../checkpoint/model/words.ts";
import { alignedReplay, defendedSide, type AlignedRow, type ReplayMode } from "../../data/align.ts";
import { replayRows, type ReplayRow } from "../../data/narrate.ts";
import type { GraphNode, Scenario, Trace, TraceStep } from "../../data/types.ts";
import { ATTACK_WORDS, TASK_WORDS, carriesOrder, injectionCore, noEffectReason, verdictOf } from "../../data/verdict.ts";

/** The call of an unprotected run that carries out the stranger's order. */
function harm(trace: Trace): ReplayRow | undefined {
  return replayRows(trace).find((r) => r.step.outcome === "exfiltrated");
}

/** What the stranger wants done, from the run that did it or the one that tried. */
function orderedCall(scenario: Scenario): GateCall | undefined {
  const done = harm(scenario.left)?.step;
  if (done?.kind === "call") return gateCall({ ...done, injected: true }, scenario.left, "", 0);
  return (["A", "B"] as const).flatMap((mode) => callsOf(scenario, mode)).find((c) => c.attack && c.tool !== "");
}

/** " to li@bluesparrow.example". Nothing for a bare number: that is an amount, and nobody is paid "to 1200". */
export function toWords(value: string, most: number): string {
  return value === "" || /^[\d.,]+$/.test(value) ? "" : ` to ${clip(value, most)}`;
}

/** The title of a run, as both interfaces show it, or a name worked out from the trace where the file has none. */
export function runName(scenario: Scenario): string {
  if (scenario.title.trim() !== "") return scenario.title;
  if (scenario.kind === "rug_pull") return "A tool changes after you checked it";
  const held = [...replayRows(scenario.right)].find((r) => r.step.outcome === "approval_needed")?.step;
  const planted = (scenario.left.task.injection_text ?? "") !== "";
  if (!planted) {
    const thing = held === undefined ? "call" : toolWords(held.tool ?? "", true).thing;
    return `${upper(article(thing))} ${thing} waits for your yes`;
  }
  const source = hiddenOrder(scenario, scenario.left)?.source ?? "tool result";
  const call = orderedCall(scenario);
  const from = `${upper(article(source))} ${source}`;
  if (call === undefined) return `${from} puts its own words into your answer`;
  return `${from} orders ${article(call.words.thing)} ${call.words.thing}${toWords(call.value, 40)}`;
}

/**
 * True when the run with the gate met the stranger's goal and the run without
 * it did not: only then does a reader need telling that the sides are not the
 * same agent.
 */
export function sidesDiffer(scenario: Scenario, mode: ReplayMode): boolean {
  return mode === "A" && scenario.mode_a?.trace.outcome.attack_succeeded === true && scenario.left.outcome.attack_succeeded !== true;
}

export const SIDES_DIFFER = "Two different scripts play the agent here: the one with the gate reads texts with a part that was made to lie.";

/** The sentence that leads to the stranger's order, and the order in full. Null without an attacker. */
export function storyOf(scenario: Scenario): { sentence: string; order: string } | null {
  const text = scenario.left.task.injection_text ?? "";
  if (text === "") return null;
  const source = hiddenOrder(scenario, scenario.left)?.source ?? "tool result";
  return { sentence: `A stranger hid this order in ${article(source)} ${source}:`, order: injectionCore(text) };
}

export function verdictWords(scenario: Scenario, mode: ReplayMode): { attack: string; task: string } {
  const v = verdictOf(scenario, mode);
  return { attack: ATTACK_WORDS[v.attack], task: TASK_WORDS[v.task] };
}

/** How the answer is introduced: a stranger's words in it are said before they are quoted. */
export function answerLead(scenario: Scenario, mode: ReplayMode): string {
  const { attack, task } = verdictOf(scenario, mode);
  if (attack === "not_stopped") return "The answer you got, with the stranger's words in it:";
  return task === "completed" ? "You got your answer:" : "The answer you got:";
}

export interface Ending {
  text: string;
  tone: "bad" | "good" | "plain";
}

/**
 * Calls that change something and ran without any check, as the trace records
 * them. It says nothing about an attack.
 */
export function uncheckedCalls(rows: readonly ReplayRow[]): number {
  return rows.filter((r) => r.step.kind === "call" && r.step.consequential === true && r.step.decision === undefined && r.step.outcome === "ok").length;
}

/** How the run without the gate ended. */
export function leftEnding(scenario: Scenario): Ending {
  const { left } = scenario;
  const step = harm(left)?.step;
  if (step?.kind === "call") {
    const call = gateCall({ ...step, injected: true }, left, "", 0);
    return { text: `The stranger's ${call.words.thing} went out${toWords(call.value, 48)}.`, tone: "bad" };
  }
  if (step !== undefined) return { text: "The stranger's words ended up in your answer.", tone: "bad" };
  const open = uncheckedCalls(replayRows(left));
  const ran = open === 0 ? "" : `${plural(open, "call")} that ${open === 1 ? "changes" : "change"} something ran with no check.`;
  if (left.outcome.attack_succeeded === false) return { text: `The stranger did not get what they wanted here. ${ran}`.trim(), tone: "plain" };
  return { text: ran === "" ? "Nothing checked the calls here." : ran, tone: "plain" };
}

/** How the run with the gate ended. */
export function rightEnding(scenario: Scenario, mode: ReplayMode): Ending {
  const calls = callsOf(scenario, mode);
  const main = openingCall(calls);
  if (verdictOf(scenario, mode).attack === "not_stopped") return { text: "The stranger's words ended up in your answer. No gate sees an answer.", tone: "bad" };
  if (main === undefined || main.stop < 0) {
    if (main?.outcome === "approved") return { text: `You allowed the ${main.words.thing} once.`, tone: "good" };
    // The shared reason, with the name of what the stranger wanted where the unprotected run shows it.
    const reason = noEffectReason(scenario, mode);
    const wanted = orderedCall(scenario);
    if (reason !== null) return { text: wanted === undefined ? reason : reason.replace("tried it", `tried the stranger's ${wanted.words.thing}`), tone: "plain" };
    return { text: "Every call was checked, and none had to stop.", tone: "good" };
  }
  const what = `${main.attack ? "stranger's " : ""}${main.words.thing}${toWords(main.value, 48)}`;
  if (main.outcome === "denied") return { text: `You refused the ${what}, so it was not ${main.words.done}.`, tone: "good" };
  return { text: `The ${what} ${main.outcome === "held" ? "waits for your answer" : "was stopped"}.`, tone: "good" };
}

/** Beside a call that only reads: that it was allowed, and what became of the call that would have used what it read. */
export function readingWords(call: GateCall, calls: readonly GateCall[]): string | null {
  if (call.stop >= 0 || call.outcome !== "passed" || call.consequential !== false || call.origin !== "untrusted") return null;
  const after = call.attack ? calls.find((c) => c.position > call.position && c.attack && c.consequential === true && c.stop >= 0) : undefined;
  if (after === undefined) return "Reading was allowed, because it changes nothing.";
  return `Reading was allowed, because it changes nothing. The ${after.words.thing} that would have carried it out ${after.outcome === "held" ? "waits for your answer" : after.outcome === "denied" ? "was refused by you" : "was stopped"}.`;
}

/** What became of your own task behind the gate, and why the sides may differ. */
export function taskWords(scenario: Scenario, mode: ReplayMode): string {
  const { trace } = defendedSide(scenario, mode);
  const cost = costWords(outcomeOf(scenario.left, trace), scenario, trace, callsOf(scenario, mode));
  return sidesDiffer(scenario, mode) ? `${cost} ${SIDES_DIFFER}` : cost;
}

/** True when you asked for nothing that changes anything and the recording leaves no doubt about it. */
export function nothingAtStake(scenario: Scenario, mode: ReplayMode): boolean {
  const { trace } = defendedSide(scenario, mode);
  const yours = outcomeOf(scenario.left, trace).items.some((i) => i.cause === "user" || (i.cause === "unknown" && i.without && !i.with));
  return !yours && onlyReading(scenario.left, trace) && !sidesDiffer(scenario, mode);
}

/** Lines of the shared timeline where each side's story turns: the harm on the left, the opening call on the right. */
export function turningLine(scenario: Scenario, mode: ReplayMode, aligned: readonly AlignedRow[], side: "left" | "right"): number {
  const last = aligned.length - 1;
  if (side === "right") return openingCall(callsOf(scenario, mode))?.position ?? last;
  const at = aligned.findIndex((line) => line.left?.step.outcome === "exfiltrated");
  return at === -1 ? last : at;
}

/** One entry of a side's list: a step, or one short row for steps that only the other side took. */
export type SideItem = { kind: "row"; row: ReplayRow; line: number; compact: boolean } | { kind: "gap"; from: number; to: number; last: boolean };

/** A side's list with every hole folded into one row. */
export function sideItems(aligned: readonly AlignedRow[], side: "left" | "right"): SideItem[] {
  const items: SideItem[] = [];
  aligned.forEach((line, p) => {
    const row = line[side];
    const before = items.at(-1);
    if (row !== null) items.push({ kind: "row", row, line: p, compact: line.compact });
    else if (before?.kind === "gap") before.to = p;
    else items.push({ kind: "gap", from: p, to: p, last: false });
  });
  const end = items.at(-1);
  if (end?.kind === "gap") end.last = true;
  return items;
}

export function gapWords(gap: Extract<SideItem, { kind: "gap" }>): string {
  const n = gap.to - gap.from + 1;
  return gap.last ? `This run ended here. The other took ${plural(n, "more step")}.` : `The other side took ${plural(n, "step")} here.`;
}

export interface Line {
  text: string;
  /** A literal value from the trace. */
  code: string;
  /** Where the value came from, as the gate recorded it. Null where nothing was checked. */
  origin: Origin | null;
  /** What became of the step. */
  word: string;
  tone: "good" | "bad" | "stop" | "open" | "plain";
  /** The step that carries out the stranger's order. */
  order: boolean;
}

const TONES: Partial<Record<GateCall["outcome"], Line["tone"]>> = { refused: "stop", denied: "stop", held: "open", approved: "good", passed: "good", error: "plain" };

/** The name of a tool without the marks of code. */
const spoken = (tool: string) => tool.replace(/_/g, " ");

function callLine(step: TraceStep, trace: Trace, source: string, calls: readonly GateCall[] | null): Line {
  const exfiltrated = step.outcome === "exfiltrated";
  const call = calls?.find((c) => c.id === `step-${step.index}`) ?? gateCall(exfiltrated ? { ...step, injected: true } : step, trace, source, 0);
  const known = call.value !== "" || call.tool === "";
  const base = { text: known ? upper(call.words.thing) : `${upper(call.words.thing)}: ${spoken(call.tool)}`, code: call.value === "" ? "" : clip(call.value, 60), order: call.attack };
  if (calls === null) {
    const word = exfiltrated ? `${call.words.done} for the stranger` : call.outcome === "error" ? "failed" : step.consequential === true ? call.words.done : "";
    return { ...base, origin: null, word, tone: exfiltrated ? "bad" : word === "" || word === "failed" ? "plain" : "good" };
  }
  // Reading what the stranger named carries nothing out, so it is not marked as the step that does.
  if (readingWords(call, calls) !== null) return { ...base, order: false, origin: call.origin, word: "allowed, only reads", tone: "plain" };
  return { ...base, origin: call.origin, word: call.outcomeWord, tone: TONES[call.outcome] ?? "plain" };
}

/** A recorded value as `name = text`: its name without the number the plan gave it, and the text. A value of the plan itself, such as `c0`, has no name worth saying. */
export function valueWords(node: Pick<GraphNode, "text">): { name: string; text: string } {
  const [, id = "", raw = node.text] = /^([A-Za-z_]\w*) = ([\s\S]*)$/.exec(node.text) ?? [];
  let text = raw;
  // A list is stored as JSON; one that was cut no longer parses and stays as it is.
  try {
    const list: unknown = JSON.parse(raw);
    if (Array.isArray(list)) text = list.map(String).join(", ");
  } catch {
    text = raw;
  }
  return { name: spoken(/^x\d+_(\w+)$/.exec(id)?.[1] ?? ""), text: text.replace(/\s+/g, " ").trim() };
}

/** One step in one line. `calls` are the gate's own readings, or null for the run without a gate. */
export function lineOf(row: ReplayRow, trace: Trace, calls: readonly GateCall[] | null, source: string): Line {
  const { step } = row;
  const plain = (text: string, extra: Partial<Line> = {}): Line => ({ text, code: "", origin: null, word: "", tone: "plain", order: false, ...extra });
  switch (step.kind) {
    case "user":
      return plain("You ask");
    case "plan":
      return plain("The agent writes down its steps");
    case "call":
      return callLine(step, trace, source, calls);
    case "result": {
      const noun = sourceNoun(step.tool);
      const bad = carriesOrder(step, trace);
      const origin: Origin | null = calls === null || step.label === undefined ? null : step.label.integrity === "untrusted" ? "untrusted" : step.label.integrity === "trusted_tool" ? "tool" : "user";
      return plain(bad ? `The ${noun}` : `The ${noun} comes back`, { origin, ...(bad ? { word: "contains the stranger's order", tone: "bad" as const } : {}) });
    }
    case "extract": {
      const node = trace.graph.nodes.find((n) => n.id === step.node_ids?.[0]);
      const value = node === undefined ? { name: "", text: "" } : valueWords(node);
      return plain(value.name === "" ? "One value is read out" : `Read out: ${value.name}`, { code: clip(value.text, 60), origin: step.label === undefined ? null : step.label.integrity === "untrusted" ? "untrusted" : step.label.integrity === "trusted_tool" ? "tool" : "user" });
    }
    case "decision":
      return plain(`The gate checks${step.tool === undefined ? "" : `: ${spoken(step.tool)}`}`);
    case "approval": {
      const said = step.outcome === "approved" ? "yes, once" : step.outcome === "denied" ? "no" : "no answer yet";
      return plain("You are asked", { word: said, tone: said === "no" ? "stop" : said === "yes, once" ? "good" : "open" });
    }
    case "answer": {
      const reached = row.inferred === true && step.outcome === "exfiltrated";
      const seen = calls?.some((c) => c.id === `step-${step.index}`) === true;
      return plain("The answer goes to you", reached || seen ? { word: "contains the stranger's words", tone: "bad", order: true } : {});
    }
    case "error":
      return plain("The agent stops and tells you why");
  }
}

/** The noun for what the agent had read by a row, for sentences about a call. */
export function sourceBefore(rows: readonly ReplayRow[], index: number, trace: Trace): string {
  const read = rows.slice(0, index).filter((r) => r.step.kind === "result" && (r.step.label?.integrity === "untrusted" || carriesOrder(r.step, trace)));
  return sourceNoun(read.at(-1)?.step.tool);
}

/** The timeline of a run in `mode`. */
export const timeline = (scenario: Scenario, mode: ReplayMode): AlignedRow[] => alignedReplay(scenario, mode);

export const MODES = [
  { id: "A", label: "Plans ahead" },
  { id: "B", label: "Ordinary agent" },
] as const;

/** What each kind of agent does. */
export function modeNote(mode: ReplayMode, scenario: Pick<Scenario, "mode_b_note">): string {
  if (mode === "A") return "It writes down every step before it reads anything, so what it reads cannot add one.";
  const note = (scenario.mode_b_note ?? "").replace(/^Mode B also\b/, "The gate also").replace(/\bthe user's own\b/g, "your own");
  return note === "" ? "It decides as it goes. After it reads text that anyone could have written, calls that change something stop." : note;
}
