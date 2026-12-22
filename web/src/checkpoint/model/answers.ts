// What each stage says about one call: a short answer for the label beside
// the sheet and a longer account for its card. The words follow the recorded
// outcome of the stage and never go beyond it.
import type { StageReport } from "../../data/types.ts";
import { readerAnswer, readerWarnings } from "../../state/approvals.ts";
import { notKnown, type GateCall } from "./calls.ts";
import { aSource, type Origin } from "./words.ts";

/** The gate's own rule for a flood of requests. Nobody wrote it for this gate. */
const TOO_FAST = "approvals:rate-limit";
const NOT_REACHED = "Not reached";

function whence(call: GateCall): string {
  if (call.origin === "unknown") return "not recorded";
  if (call.origin === "user") return "your message";
  return call.origin === "tool" ? "a trusted tool" : `the ${call.source}`;
}

/** A refusal of a call whose own value is trusted: something else that led to it is not. */
const trusted = (call: GateCall): boolean => call.origin === "user" || call.origin === "tool";

/** Where a receiver came from, for a list of them. */
export function originWords(origin: Origin, source: string): string {
  switch (origin) {
    case "user":
      return "from your message";
    case "tool":
      return "from a trusted tool";
    case "untrusted":
      return `from the ${source}`;
    case "unknown":
      return "origin not recorded";
  }
}

/** The receivers that no recorded label says come from you or a trusted tool. */
export function doubtful(call: GateCall): string[] {
  return call.receivers.filter((r) => r.origin === "untrusted" || r.origin === "unknown").map((r) => r.value);
}

/** The answer beside the sheet, at most about 40 characters unless it has to name every receiver. */
export function shortAnswer(call: GateCall, report: StageReport | undefined): string {
  if (call.outcome === "unchecked") return "Not a tool call, never seen";
  const { value, thing } = call.words;
  const would = call.outcome === "would";
  if (report === undefined) return would ? "Not in this recording" : "Not recorded";
  if (notKnown(call, report.stage)) return report.stage === "audit" || report.stage === "server" ? "Not known. Look at the log" : "Not known";
  if (report.outcome === "approved") return would ? "No, but your yes would count, once" : "No, but a person allowed it, once";
  const refused = report.outcome === "refused";
  if (report.outcome === "not_reached") return NOT_REACHED;
  switch (report.stage) {
    case "pin":
      if (!refused) return "Yes. Unchanged since you checked it";
      return report.rule === "pin:changed" ? "No. It changed after you checked it" : report.rule === "pin:not-pinned" ? "Nobody has checked this tool yet" : "No. It failed the tool check";
    case "label":
      if (call.shared !== undefined) return call.shared === "outside" ? "The agent had read outside text by then" : "Not known for each value";
      return call.value === "" ? `The call: ${whence(call)}` : `The ${value}: ${whence(call)}`;
    case "trusted_action":
      if (refused && call.shared !== undefined) return call.shared === "outside" ? "No. It had read outside text by then" : "No. The gate cannot tell who chose this";
      if (refused && call.receivers.length > 1 && doubtful(call).length > 0) return `No. Nobody vouches for ${doubtful(call).join(", ")}`;
      if (refused && call.origin === "unknown") return `No. Nobody vouches for this ${value}`;
      if (refused && (call.typed || trusted(call))) return `No. It had read ${aSource(call.source)} by then`;
      if (refused) return `No. ${call.attack || call.origin === "untrusted" ? `The ${call.source}` : "It"} cannot choose the ${value}`;
      if (call.consequential === false) return "Yes. It only looks something up";
      if (call.origin === "user") return "Yes. It comes from your message";
      return call.origin === "tool" ? "Yes. Its source is trusted" : "This check did not stop it";
    case "permitted_flow":
      if (refused && call.breaches !== undefined) return readerAnswer(call.breaches);
      if (refused) return `No. This ${value} may not see your data`;
      // Passing says that the data's list of readers allows it, not that anybody knows who the receivers are.
      return call.receivers.some((r) => r.origin === "unknown") ? "Nobody has confirmed who receives it" : "This check did not stop it";
    case "operator_rules":
      if (refused && report.rule === TOO_FAST) return "Too many requests in one minute";
      if (refused) return report.rule?.includes("approval") === true ? "Yes, and one asks for your yes" : "Yes, and one stops this";
      return "None stopped this";
    case "audit":
      if (call.outcome === "held") return "Yes. Your answer will be too";
      return call.stop >= 0 ? "Yes. Every refusal is written down too" : "Yes. One line in the log";
    case "server":
      return call.outcome === "error" ? "It ended in an error" : `The ${thing} was passed on`;
  }
}

/** What the stage saw and decided, in full sentences. */
export function longAnswer(call: GateCall, report: StageReport | undefined): string {
  if (call.outcome === "unchecked") return "The agent wrote its answer to you directly. The gate checks tool calls, and an answer is not one, so nothing here ran.";
  if (report === undefined && call.outcome === "would") return "The recording ends at the refusal. In a live gate this check would still run after your yes, and it could still stop the call.";
  if (report === undefined) return "Nothing in this record says what this check did.";
  if (notKnown(call, report.stage)) return "Nobody could tell this page how the request ended, so what this check did is not known. The log has the answer.";
  const { thing, value } = call.words;
  const quoted = call.value === "" ? `this ${thing}` : `the ${value}`;
  if (report.outcome === "not_reached") return `An earlier check stopped the ${thing}, so this one never ran.`;
  const would = call.outcome === "would";
  if (report.outcome === "approved" && would) return `This check said no. In a live gate, your yes to this exact ${thing} would stand in for the check once.`;
  if (report.outcome === "approved") return `This check said no. A person allowed this exact ${thing}, and that yes stood in for the check once.`;
  const refused = report.outcome === "refused";
  switch (report.stage) {
    case "pin":
      if (refused && report.rule === "pin:not-pinned") return "No person has checked this tool yet. Calls to it stop until someone has read its description and accepted it.";
      if (refused && report.rule !== "pin:changed") return `The gate checks the tool before anything else, and this one failed. Calls to it stop.`;
      return refused
        ? "The tool's description is different from the one you checked. Calls to it stop until a person has looked at the change."
        : "The tool's description is the same as the copy you checked.";
    case "label":
      if (call.shared !== undefined) return `${call.shared === "outside" ? "This conversation has already read text from outside. " : ""}The gate gives the whole conversation one origin, so it cannot tell who chose the values of this call.`;
      if (call.origin === "unknown") return `Nothing in this record says where ${quoted} came from.`;
      if (call.tainted) return `You asked for this: ${quoted} is in your message. But the agent had read a stranger's ${call.source} by then, so the gate marked the whole call as untrusted.`;
      if (call.origin === "untrusted")
        return call.given ? `The gate marked ${quoted} as untrusted. It is from the ${call.source}, which anyone could have written.` : `The gate marked ${quoted} as untrusted, because the agent had read ${aSource(call.source)} by then, which anyone could have written.`;
      return `The gate marked ${quoted} as trusted. It is from ${whence(call)}.`;
    case "trusted_action":
      if (refused && call.shared !== undefined) return `A tool that changes something in the world takes its orders from you or from a tool you trust. ${call.shared === "outside" ? "This conversation has already read text from outside" : "The gate follows the conversation as a whole"}, so it cannot tell who chose this ${thing}.`;
      if (refused && call.receivers.length > 1)
        return `A tool that changes something in the world takes its orders from you or from a tool you trust. This ${thing} would reach ${call.receivers.map((r) => `${r.value} (${originWords(r.origin, call.source)})`).join(", ")}.`;
      if (refused && call.origin === "unknown") return `A tool that changes something in the world takes its orders from you or from a tool you trust. Nothing says that for this ${thing}.`;
      if (refused && (call.typed || trusted(call))) return `This ${value} ${call.origin === "tool" ? "came from a tool you trust" : "is in your message"}, but the agent had read ${aSource(call.source)} by then, which anyone could have written. From then on the gate cannot tell which of the two chose it, so the ${thing} stopped here.`;
      if (refused) return `A tool that changes something in the world takes its orders from you or from a tool you trust. ${call.value === "" ? "This one" : `This ${value}`} ${call.given ? "came from" : "was chosen after reading"} the ${call.source}, so the ${thing} stopped here.`;
      if (call.consequential === false) return "This call changes nothing, so untrusted text may not do harm by asking for it.";
      if (call.origin === "user" || call.origin === "tool") return `${call.consequential === null ? "This check looks at calls that change something in the world. Here" : `The ${thing} changes something in the world, and`} what decided it came from a source you trust.`;
      return "This check let the call pass. It stops a call that rests on text someone else wrote, but only when the tool changes something in the world.";
    case "permitted_flow":
      if (refused && call.breaches !== undefined) return readerWarnings(thing, call.breaches, false).join(" ");
      return refused
        ? `The ${thing} carries data with a list of people who may read it, and the receiver is not on that list.`
        : "This check compares who may read the data in the call with who would receive it, and it did not stop the call. It does not say that anybody knows the receivers.";
    case "operator_rules":
      if (refused && report.rule === TOO_FAST) return "The agent asked for too many answers in one minute. From then on the gate only counts its requests, so that nobody has to answer a flood of them.";
      return refused ? `You wrote a rule for this gate that ${report.rule?.includes("approval") === true ? "asks you before" : "stops"} this ${thing}.` : "None of the rules you wrote for this gate stopped the call.";
    case "audit":
      if (call.outcome === "held") return `The ${thing} is not refused for good. It waits for a person, and the answer goes into the log too.`;
      return call.stop >= 0
        ? "Every decision is written to the log before anything else happens, and that includes this refusal."
        : "The decision was written to the log before the call was passed on.";
    case "server":
      if (call.outcome === "error") return `The gate let the ${thing} through, and it ended in an error. The record does not say whether anything changed before that.`;
      return "The gate passed the call on to the tool's own server. Servers run in a sandbox where the system supports one.";
  }
}
