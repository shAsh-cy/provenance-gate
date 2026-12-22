// Live view state and its pure reducer over gateway events. The connection
// itself (fetch, stream reading, approvals) lives in the app store; this file
// only decides what each event does to the visible state.
import { EVENTS_SCHEMA_VERSION, type GatewayEvent } from "../data/types.ts";

export type LivePhase = "unconfigured" | "connecting" | "connected" | "unauthorized" | "wrong_scope" | "unreachable" | "version_mismatch";

export type DecisionEvent = Extract<GatewayEvent, { type: "decision" }>;
export type HelloEvent = Extract<GatewayEvent, { type: "hello" }>;
export type ApprovalRequest = Extract<GatewayEvent, { type: "approval_requested" }>;

/** `unclear`: an answer may have arrived or not, and nothing has told this page which. */
export type ApprovalStatus = "pending" | "sending" | "approved" | "denied" | "expired" | "used" | "unclear" | "failed";

export interface ApprovalItem {
  request: ApprovalRequest;
  status: ApprovalStatus;
  /** "you": the console confirmed an answer that this page sent. "clock": the time ran out, and the gate has not said so itself. */
  by?: "you" | "clock";
  /** How an expired request came to its end: allowed but never used, given up by the gate before its time was over, or not known, because an answer may have passed this page by. */
  end?: "unused" | "early" | "unknown";
  /** The page was cut off from the gate while the call waited, so somebody may have answered it unseen. */
  gap?: true;
}

export interface LiveState {
  phase: LivePhase;
  port: string;
  rememberPort: boolean;
  detail: string | null;
  hello: HelloEvent | null;
  /** A schema_version the view does not understand, when phase is version_mismatch. */
  foreignVersion: unknown;
  decisions: DecisionEvent[];
  approvals: ApprovalItem[];
  events: number;
  /** Decision events received, including any no longer kept in `decisions`. */
  decisionsSeen: number;
}

export const MAX_DECISIONS = 200;
export const PORT_KEY = "provgate.live.port";

export function initialLive(port: string | null): LiveState {
  return {
    phase: "unconfigured",
    port: port ?? "",
    rememberPort: port !== null,
    detail: null,
    hello: null,
    foreignVersion: null,
    decisions: [],
    approvals: [],
    events: 0,
    decisionsSeen: 0,
  };
}

/** Parse one SSE data payload; null when it is not a gateway event object. */
export function parseEvent(data: string): GatewayEvent | null {
  try {
    const value: unknown = JSON.parse(data);
    if (typeof value === "object" && value !== null && typeof (value as { type?: unknown }).type === "string") return value as GatewayEvent;
  } catch {
    // fall through
  }
  return null;
}

/** Everything a person judges, as one text. Where it stands in the stream does not count. */
const facts = (request: ApprovalRequest): string => JSON.stringify({ ...request, ts: 0, seq: 0, again: 0 });
export const sameRequest = (a: ApprovalRequest, b: ApprovalRequest): boolean => facts(a) === facts(b);

function requested(state: LiveState, event: ApprovalRequest): ApprovalItem[] {
  const old = state.approvals.find((a) => a.request.approval_id === event.approval_id);
  const same = old !== undefined && sameRequest(old.request, event);
  const again = old === undefined ? 0 : (old.request.again ?? 0) + (same ? 0 : 1);
  // An answer on its way stays on its way when the same request is only repeated.
  const status = same && old.status === "sending" ? "sending" : "pending";
  return [...state.approvals.filter((a) => a !== old), { request: again === 0 ? event : { ...event, again }, status }];
}

/** Every call that waited while the gate was out of reach. */
export function cutOff(state: LiveState): LiveState {
  return { ...state, approvals: state.approvals.map((a) => (a.status === "pending" || a.by === "clock" ? { ...a, gap: true } : a)) };
}

/** The list of the gate names this call as waiting. That settles what the clock or a lost line left open. */
export function stillWaits(state: LiveState, id: string): LiveState {
  return { ...state, approvals: state.approvals.map((a) => (a.request.approval_id === id ? { request: a.request, status: "pending" } : a)) };
}

type Resolved = Extract<GatewayEvent, { type: "approval_resolved" }>;

function resolved(item: ApprovalItem, event: Resolved): ApprovalItem {
  const expired = event.status === "expired";
  // What was used is over, whatever happens to its entry afterwards.
  if (expired && item.status === "used") return item;
  const end = !expired ? undefined : item.status === "unclear" || item.gap === true ? "unknown" : item.status === "approved" ? "unused" : event.ts > 0 && event.ts < item.request.expires_at - 1 ? "early" : undefined;
  return { request: item.request, status: event.status, ...(item.by === "you" ? { by: item.by } : {}), ...(end === undefined ? {} : { end }) };
}

export function applyEvent(state: LiveState, event: GatewayEvent): LiveState {
  const next = { ...state, events: state.events + 1 };
  switch (event.type) {
    case "hello":
      if ((event.schema_version as unknown) !== EVENTS_SCHEMA_VERSION) {
        return { ...next, phase: "version_mismatch", foreignVersion: event.schema_version, hello: event };
      }
      return { ...next, phase: "connected", hello: event };
    case "decision":
      return { ...next, decisions: [event, ...state.decisions].slice(0, MAX_DECISIONS), decisionsSeen: state.decisionsSeen + 1 };
    case "approval_requested":
      return { ...next, approvals: requested(state, event) };
    case "approval_resolved":
      return {
        ...next,
        approvals: state.approvals.map((a) => (a.request.approval_id === event.approval_id ? resolved(a, event) : a)),
      };
    default:
      return next;
  }
}

export function setApprovalStatus(state: LiveState, id: string, status: ApprovalStatus, by?: ApprovalItem["by"]): LiveState {
  const unseen = (a: ApprovalItem) => status === "expired" && by === undefined && (a.status === "unclear" || a.gap === true);
  return { ...state, approvals: state.approvals.map((a) => (a.request.approval_id === id ? { ...a, status, ...(by === undefined ? {} : { by }), ...(unseen(a) ? { end: "unknown" as const } : {}) } : a)) };
}

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** "3 decisions, 1 other event": decisions apart from everything else the stream sent. */
export function eventCountText(state: Pick<LiveState, "events" | "decisionsSeen">): string {
  const other = state.events - state.decisionsSeen;
  return `${count(state.decisionsSeen, "decision", "decisions")}, ${count(other, "other event", "other events")}`;
}

export function validPort(port: string): boolean {
  return /^\d{1,5}$/.test(port) && Number(port) >= 1 && Number(port) <= 65535;
}

/** The screen for a refused connection: 401 is an unknown token, 403 wrong_token_scope a client token. */
export function refusalOf(status: number, body: string): Pick<LiveState, "phase" | "detail"> {
  if (status === 401) return { phase: "unauthorized", detail: null };
  if (status === 403 && body.includes('"wrong_token_scope"')) return { phase: "wrong_scope", detail: null };
  return { phase: "unreachable", detail: `The gateway answered HTTP ${status}.` };
}
