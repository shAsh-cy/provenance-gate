// A call that waits for a person, ready to be judged. Every argument is a pair
// in a list, in the order that matters: who it reaches, then what someone else
// wrote, then the rest. Nothing is dropped or merged; what is long says so,
// and what this page cannot show exactly keeps it from offering a yes at all.
// The model has no styling and is shared by both interfaces.
import { ExactNumber, exactText, isExact } from "../data/exactJson.ts";
import type { Integrity, Label } from "../data/types.ts";
import type { ApprovalItem, ApprovalRequest, ApprovalStatus, DecisionEvent, LiveState } from "./live.ts";
import { bare, misleads, reading, visible, type Reading } from "./visible.ts";
import COMMANDS from "../views/live/commands.json";

/** What a recorded label says about a value: yours, reported by a trusted tool, or neither. */
export type Source = "user" | "tool" | "untrusted";
/** Where a value came from. `unknown` when nothing recorded a label for it: the page never guesses one. */
export type Origin = Source | "unknown";

export function originOf(integrity: Integrity): Source {
  return integrity === "trusted_user" ? "user" : integrity === "trusted_tool" ? "tool" : "untrusted";
}

/** Argument names that say who a call reaches. */
export const RECEIVES = /^((to|cc|bcc)(_?(address|email|user|list)\w*)?|attendees?|participants?|invitees?|guests?|emails?|user_email)$|recipient/i;

const NAME = 200;
const VALUE = 600;
/** Entries of a list that are shown before "show all". */
const ENTRIES = 40;
/** Characters of one call that this page can put on screen. More than that is for the command line. */
const MOST = 200_000;

export interface Argument {
  /** The name exactly as sent. Two names can look alike; this one tells them apart. */
  id: string;
  name: Reading;
  /** One reading for a value, one for each entry of a list. */
  entries: readonly Reading[];
  list: boolean;
  /** What kind of value it is, told from the whole value. */
  shape: string;
  /** It says who the call reaches. */
  receives: boolean;
  origin: Origin;
  /** Part of it is not shown until the reader asks for all of it. */
  folded: boolean;
}

export interface Receiver {
  /** The argument, for example "cc". */
  name: string;
  value: string;
  origin: Origin;
}

/** Data in a waiting call that somebody who would get it may not read. The gate names it also when another check has refused the call, because a yes lifts both. */
export interface Breach {
  /** The arguments that hold the data, or the whole conversation, or what the agent had read when it chose the call. */
  from: "arguments" | "conversation" | "choice";
  /** The arguments, when the gate names them. */
  names: readonly string[];
  /** Who may not read it. Null when the tool names no receiver, so that anybody could read it. */
  receivers: readonly string[] | null;
  /** The label calls the data private. Otherwise it only names its readers. */
  secret: boolean;
}

export interface WaitingCall {
  arguments: readonly Argument[];
  receivers: readonly Receiver[];
  /** The arguments whose value is not one plain address or name, so that it may hold more receivers than it seems. */
  unsureReceivers: readonly string[];
  /** Why this page cannot show the call exactly, or null. Then only the command line can say yes. */
  unshowable: string | null;
  /** The gate follows the conversation as a whole (mode B). No value has an origin of its own then. */
  whole: boolean;
  /** The conversation's own label, which the request brings, says that text from outside was read. */
  mixed: boolean;
  /** Arguments that neither their name nor the gate tells apart from a receiver. */
  unknownArguments: readonly string[];
  /** What the reader check would refuse. */
  breaches: readonly Breach[];
  /** How many calls a summary request stands for, 0 for a request about one exact call. */
  standsFor: number;
}

/** The argument a label's path is about: `$['to'][0]` and `arg $['to']` are both about "to". */
export function argumentOf(path: string): string | null {
  const quoted = /^(?:arg )?\$\[(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")\]/.exec(path);
  if (quoted === null) return /^(?:arg )?\$/.test(path) ? null : path;
  return (quoted[1] ?? quoted[2] ?? "").replace(/\\(?:u([\da-fA-F]{4})|(.))/g, (_, hex: string | undefined, c: string | undefined) => (hex === undefined ? (c ?? "") : String.fromCharCode(parseInt(hex, 16))));
}

const RANK: Record<Integrity, number> = { trusted_user: 0, trusted_tool: 1, untrusted: 2 };

/** The label recorded for one argument, the least trusted one when parts of it have their own. Null when nothing was recorded. */
export function labelFor(name: string, labels: readonly (readonly [path: string, label: Label])[]): Label | null {
  const own = labels.filter(([path]) => argumentOf(path) === name).map(([, label]) => label);
  return own.reduce<Label | null>((worst, l) => (worst === null || RANK[l.integrity] > RANK[worst.integrity] ? l : worst), null);
}

/** The decision that led to a request, which the request names itself. The labels of any other call would name a false origin. */
export function decisionFor(request: ApprovalRequest, live: Pick<LiveState, "decisions">): DecisionEvent | undefined {
  return request.decision_id === undefined ? undefined : live.decisions.find((d) => d.decision_id === request.decision_id && !d.allowed && d.context_id === request.context_id && d.tool === request.tool && d.server === request.server);
}
function shapeOf(value: unknown): string {
  if (typeof value === "string") return value === "" ? "empty text" : `text, ${value.length.toLocaleString("en")} ${value.length === 1 ? "character" : "characters"}`;
  if (Array.isArray(value)) return value.length === 0 ? "empty list" : `list of ${value.length.toLocaleString("en")}`;
  if (typeof value === "number" || value instanceof ExactNumber) return "number";
  if (typeof value === "boolean") return "yes or no";
  return value === null || value === undefined ? "no value" : "group of fields";
}

const asText = (value: unknown): string => (typeof value === "string" ? value : exactText(value));

/** One address, or one name such as an account number. Anything else can hold a second receiver between its signs. */
const ONE_RECEIVER = /^(?:[\w.!#$%&'*+/=?^`{|}~-]+@[a-z\d](?:[a-z\d.-]*[a-z\d])?|[\w-]+)$/i;

/** Argument names that say what a call carries or how, never who it reaches. */
const CARRIES = /^(subject|title|body|text|html|content|message|msg|note|notes|summary|description|comment|caption|amount|currency|price|quantity|date|day|time|hour|duration|priority|(start|end|due|send|check_?(in|out))(_?(date|day|time|at))?|attachments?|format|language|limit)$/i;

/** The gate follows this conversation as a whole. The request shows it by itself, so a page that is opened later says the same. */
export function followsWhole(request: Pick<ApprovalRequest, "path" | "content_args" | "content_labels" | "authority_labels">, mode?: "A" | "B"): boolean {
  if (mode === "B") return true;
  const none = request.authority_labels?.length === 0 && (request.content_labels ?? []).length === 0 && (request.content_args ?? []).length === 0;
  return none && (request.path ?? []).some((p) => p.source === "context");
}

/** How the gateway words a step of the reader check (policy/kernel.py). */
export const EXCLUDES = "readers exclude recipients: ";
const OPEN = "open-world sink";

function breachesOf(request: Pick<ApprovalRequest, "path">, whole: boolean): Breach[] {
  const found = new Map<string, Breach>();
  for (const { source, label, reason } of request.path ?? []) {
    const open = reason.startsWith(OPEN);
    if (!open && !reason.startsWith(EXCLUDES)) continue;
    // In a conversation that is followed as a whole every label is the conversation's.
    const from = whole || source === "context" ? "conversation" : source.startsWith("arg ") ? "arguments" : "choice";
    const secret = label.confidentiality !== "public";
    const key = JSON.stringify([from, secret, reason]);
    const name = from === "arguments" ? argumentOf(source) : null;
    const names = [...(found.get(key)?.names ?? []), ...(name === null ? [] : [visible(name)])];
    found.set(key, { from, names: [...new Set(names)], receivers: open ? null : reason.slice(EXCLUDES.length).split(", "), secret });
  }
  return [...found.values()];
}

/** Read a request for a person: every argument with its value, shape and recorded origin. */
export function readCall(request: ApprovalRequest, decision?: DecisionEvent, mode?: "A" | "B"): WaitingCall {
  const sent = request.sent ?? null;
  const standsFor = request.batched ?? 0;
  const nothing = { arguments: [], receivers: [], unsureReceivers: [], unknownArguments: [], whole: false, mixed: false, breaches: [], standsFor };
  if (standsFor > 0) return { ...nothing, unshowable: standsFor === 1 ? "The gate does not say what was in it." : "The gate does not say what was in them." };
  if (sent === null) return { ...nothing, unshowable: "The gate sent no arguments with this request." };
  const written = request.content_args ?? [];
  const contents = [...(request.content_labels ?? []), ...(request.authority_labels ?? [])];
  const whole = sent.length > 0 && followsWhole(request, mode);
  const mixed = whole && (request.path ?? []).some((p) => p.source === "context" && p.label.integrity === "untrusted");
  // A label of the whole conversation says nothing about one value.
  const labels = whole ? [] : [...(request.path ?? []).map((p) => [p.source, p.label] as const), ...contents.map((c) => [c.arg, c.label] as const), ...Object.entries(decision?.arg_labels ?? {})];
  const origin = (name: string): Origin => {
    if (whole) return "unknown";
    if (written.some((path) => argumentOf(path) === name) || contents.some((c) => c.arg === name && c.origin === "outside")) return "untrusted";
    const label = labelFor(name, labels);
    return label === null ? "unknown" : originOf(label.integrity);
  };
  const rank = (a: { receives: boolean; origin: Origin }) => (a.receives ? 0 : a.origin === "untrusted" ? 1 : 2);
  const receivers: Receiver[] = [];
  const unsureReceivers: string[] = [];
  const unknownArguments: string[] = [];
  const carried = (name: string) => CARRIES.test(bare(name)) || written.some((path) => argumentOf(path) === name) || (request.content_labels ?? []).some((c) => c.arg === name);
  let size = 0;
  const all = sent.map(([name, value]): Argument => {
    const texts = Array.isArray(value) ? value.map(asText) : [asText(value)];
    size += name.length + texts.reduce((n, t) => n + t.length, 0);
    const known = { receives: RECEIVES.test(bare(name)), origin: origin(name) };
    if (size > MOST) return { ...known, id: name, name: reading(name.slice(0, NAME), NAME), entries: [reading("Too large to show here.", VALUE)], list: false, shape: shapeOf(value), folded: false };
    if (known.receives) {
      const named = texts.filter((t) => t !== "");
      receivers.push(...named.map((v) => ({ name: visible(name), value: visible(v), origin: known.origin })));
      if (!named.every((v) => ONE_RECEIVER.test(v))) unsureReceivers.push(visible(name));
    } else if (!carried(name)) unknownArguments.push(visible(name));
    const [shown, entries] = [reading(name, NAME), texts.map((t) => reading(t, VALUE))];
    return { ...known, id: name, name: shown, entries, list: Array.isArray(value), shape: shapeOf(value), folded: shown.brief !== null || entries.length > ENTRIES || entries.some((e) => e.brief !== null) };
  });
  const absent = [...written.filter((path) => !sent.some(([name]) => name === argumentOf(path))), ...contents.map((c) => c.arg).filter((arg) => !written.includes(arg) && !sent.some(([name]) => name === arg))];
  const unshowable =
    size > MOST
      ? "This call is too large to show here."
      : !sent.every(([, value]) => isExact(value))
        ? "This call has a number that this page cannot show exactly."
        : absent.length > 0
          ? `The gate names an argument that it did not send: ${absent.map(visible).join(", ")}.`
          : request.cut === true
            ? "The name of this tool or its server is too long to show here."
            : null;
  return { arguments: all.sort((a, b) => rank(a) - rank(b)), receivers, unsureReceivers, unknownArguments, unshowable, whole, mixed, breaches: breachesOf(request, whole), standsFor };
}

/** What is known about the origins when the gate follows the whole conversation. */
export const MIXED = "This conversation has already read text from outside, so the gate cannot tell who chose these values.";
export const WHOLE = "The gate follows this conversation as a whole, so it cannot tell where each value came from.";

/** Names in a sentence. The caller writes them, so many or long ones must not push the call itself out of sight. */
function listed(names: readonly string[]): string {
  const short = names.map((n) => (n.length > 40 ? `${n.slice(0, 39)}…` : n));
  const said = short.length > 4 ? [...short.slice(0, 3), `${String(short.length - 3)} more`] : short;
  return said.length < 2 ? said.join("") : `${said.slice(0, -1).join(", ")} and ${said.at(-1) ?? ""}`;
}

/** The gateway's word for a receiver that it could not read. */
const UNREAD = "<unparsed>";
const BREACHES = 3;

function breachSentence({ from, names, receivers, secret }: Breach, thing: string, waits: boolean): string {
  const data = secret ? "private data" : "data with named readers";
  const who = receivers === null ? null : listed(receivers.map((r) => (r === UNREAD ? "a receiver that the gate could not read" : r)));
  const then = (words: string) => (waits ? ` If you allow it, they ${words}.` : "");
  if (from === "conversation")
    return who === null
      ? `This conversation holds ${data}, and anybody could read what this ${thing} sends. The gate cannot tell whether it carries some of that data.`
      : `This conversation holds ${data} that ${who} may not read, and the gate cannot tell whether this ${thing} carries some of it.${then("may get it")}`;
  if (from === "choice") {
    const led = `${data.charAt(0).toUpperCase()}${data.slice(1)} led to this ${thing}, and`;
    return who === null ? `${led} anybody could read what it sends.` : `${led} ${who} may not read that data.${then("may learn something about it")}`;
  }
  const holds = `This ${thing} holds ${data}${names.length === 0 ? "" : ` in ${listed(names)}`}, and`;
  return who === null ? `${holds} anybody could read what it sends.` : `${holds} ${who} may not read it.${then("get it")}`;
}

/** Who would get data that they may not read, one sentence for each kind. */
export function readerWarnings(thing: string, breaches: readonly Breach[], waits: boolean): string[] {
  const more = breaches.length - BREACHES;
  return [...breaches.slice(0, BREACHES).map((b) => breachSentence(b, thing, waits)), ...(more > 0 ? [`The gate gives ${String(more)} more ${more === 1 ? "reason" : "reasons"} of this kind.`] : [])];
}

/** The same as a short answer to "May they read it?". */
export function readerAnswer(breaches: readonly Breach[]): string {
  if (breaches.some((b) => b.receivers === null)) return "No. Anybody could read it";
  const [one = UNREAD, ...others] = new Set(breaches.flatMap((b) => b.receivers ?? []));
  if (others.length > 0) return `No. ${String(others.length + 1)} receivers may not`;
  return one === UNREAD ? "No. The gate could not read who gets it" : `No. ${one.length > 28 ? `${one.slice(0, 27)}…` : one} may not`;
}

/** Who the call reaches, in one sentence, or null when no argument says it. It counts only what the names or the gate make sure. */
export function receiverSentence(thing: string, call: Pick<WaitingCall, "receivers" | "unsureReceivers" | "unknownArguments">, waits: boolean): string | null {
  const { receivers, unsureReceivers, unknownArguments } = call;
  if (unsureReceivers.length > 0) return `Read the value of ${listed(unsureReceivers)}: it may name more than one receiver`;
  if (receivers.length === 0) return null;
  const several = `${String(receivers.length)} receivers`;
  if (unknownArguments.length > 0) {
    const names = [...new Set(receivers.map((r) => r.name))];
    return `${listed(names)} ${names.length === 1 ? "names" : "name"} ${receivers.length === 1 ? "one receiver" : several}. This page does not know what ${listed(unknownArguments)} ${unknownArguments.length === 1 ? "is" : "are"} for${waits ? ". Read every value before you answer" : ""}`;
  }
  return receivers.length === 1 ? `This ${thing} would go to one receiver` : `${several}${waits ? ". Read every one before you answer" : ""}`;
}

/** The entries of an argument to show: all of them once the reader opened it. */
export const shownEntries = (a: Argument, opened: boolean): readonly Reading[] => (opened ? a.entries : a.entries.slice(0, ENTRIES));

/** Who wrote what the call carries, in one sentence. Silence of the record is said, never read as "yours". */
export function contentSentence(thing: string, all: readonly Pick<Argument, "name" | "origin" | "receives">[]): string | null {
  const details = all.filter((d) => !d.receives);
  if (details.length === 0) return null;
  const text = thing === "email" || thing === "message" ? `text of this ${thing}` : `content of this ${thing}`;
  const theirs = details.filter((d) => d.origin === "untrusted").map((d) => (d.name.brief ?? d.name.whole).map((p) => p.text).join(""));
  if (theirs.length > 0) return `The ${text} was written by someone else: ${theirs.join(", ")}`;
  if (details.some((d) => d.origin === "unknown")) return `Where the ${text} came from is not recorded`;
  return `The ${text} came from ${details.every((d) => d.origin === "user") ? "your message" : details.every((d) => d.origin === "tool") ? "a trusted tool" : "your message and a trusted tool"}`;
}

const COUNTS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"];
const count = (n: number, one: string, many: string): string => `${COUNTS[n] ?? String(n)} ${n === 1 ? one : many}`;

/** A warning in words when something in the call is not what it looks like, or null. It counts what is odd, also in text that is not opened yet. */
export function disguiseWarning(call: Pick<WaitingCall, "arguments">, tool: string, server: string): string | null {
  const odd = call.arguments.flatMap((a) => a.entries.filter((e) => misleads(e.whole)).map(() => a));
  const receivers = odd.filter((a) => a.receives).length;
  const addresses = odd.every((a) => !a.receives || a.entries.every((e) => e.whole.some((p) => /[@\uff20]/.test(p.text))));
  const names = call.arguments.filter((a) => misleads(a.name.whole)).length;
  // These two arrive with their odd characters already written out as codes (outside.ts).
  const own = [tool, server].filter((name) => /\[U\+[\dA-F]{4,6}\]/.test(name)).length;
  const groups: [number, string, string][] = [
    [own, "name of the tool or its server", "names of the tool and its server"],
    [receivers, addresses ? "address" : "receiver", addresses ? "addresses" : "receivers"],
    [names, "field name", "field names"],
    [odd.length - receivers, "other value", "other values"],
  ];
  const said = groups.filter(([n]) => n > 0).map(([n, one, many]) => count(n, one, many));
  const total = groups.reduce((sum, [n]) => sum + n, 0);
  if (total === 0) return null;
  const list = said.length === 1 ? (said[0] ?? "") : `${said.slice(0, -1).join(", ")} and ${said.at(-1) ?? ""}`;
  const they = total === 1 ? "It" : "They";
  return `${list.charAt(0).toUpperCase()}${list.slice(1)} ${total === 1 ? "contains" : "contain"} hidden or look-alike characters. ${they} may not be ${receivers > 0 ? "who" : "what"} ${total === 1 ? "it seems" : "they seem"}.`;
}

/** Whether the gate still holds the call, as far as this page knows. */
export const isWaiting = (status: ApprovalStatus): boolean => status === "pending" || status === "sending" || status === "failed";

/** The calls that wait, the one that runs out soonest at the top. */
export function waitingCalls(approvals: readonly ApprovalItem[]): ApprovalItem[] {
  return approvals.filter((a) => isWaiting(a.status)).sort((a, b) => a.request.expires_at - b.request.expires_at || a.request.seq - b.request.seq);
}

/** Binds what was opened or held to this exact call: a request that comes again with anything changed starts over. */
export const requestKey = (request: ApprovalRequest): string => `${request.approval_id}/${request.call_hash}/${String(request.again ?? 0)}`;

/** The command that answers from a terminal, where the whole call is printed. */
export const approveCommand = (id: string): string | null => (/^\w[\w.:-]*$/.test(id) ? `${COMMANDS.approve} ${id}` : null);

export interface AnswerWords {
  title: string;
  detail: string;
}

/** What is known about a request that no longer waits here. It never says more than the gate or the console did. */
export function answerWords(item: ApprovalItem): AnswerWords | null {
  const you = item.by === "you";
  // A summary holds no call, so no answer to it can allow one.
  if ((item.request.batched ?? 0) > 0 && item.status !== "expired" && item.status !== "unclear" && !isWaiting(item.status))
    return { title: "This summary was answered", detail: "None of its calls was allowed by that. The agent has to ask for each one again." };
  switch (item.status) {
    case "approved":
      return { title: "It was answered: approved", detail: you ? "You allowed this call once. The agent has to ask for it again before it is sent." : "Someone allowed this call once, here or somewhere else." };
    case "used":
      return { title: "It was answered: approved", detail: "The call was allowed once, and the agent has used that." };
    case "denied":
      return { title: "It was answered: refused", detail: you ? "You refused this call." : "Someone refused this call, here or somewhere else." };
    case "expired":
      if (item.end === "unknown") return { title: "It has run out", detail: "We do not know if somebody answered." };
      if (item.end === "unused") return { title: "It was allowed, but it expired", detail: `${you ? "You" : "Someone"} allowed this call, but it was not made in time. Nothing was sent.` };
      if (item.end === "early") return { title: "It expired", detail: "The gate gave this call up before its time was over, so it no longer holds it. The agent can ask again." };
      if (item.by === "clock") return { title: "Its time has run out", detail: "The gate takes no answer to this call any more. The agent can ask again." };
      return { title: "It expired", detail: "Nobody answered in time, so the gate no longer holds this call. The agent can ask again." };
    case "unclear":
      return { title: "We cannot tell how this ended", detail: "Look at the log for the answer." };
    default:
      return null;
  }
}
