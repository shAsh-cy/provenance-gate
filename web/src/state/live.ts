// Live view state and its pure reducer over gateway events. The connection
// itself (fetch, stream reading, approvals) lives in the app store; this file
// only decides what each event does to the visible state.
import { EVENTS_SCHEMA_VERSION, type GatewayEvent } from "../data/types.ts";

export type LivePhase = "unconfigured" | "connecting" | "connected" | "unauthorized" | "unreachable" | "version_mismatch";

export type DecisionEvent = Extract<GatewayEvent, { type: "decision" }>;
export type HelloEvent = Extract<GatewayEvent, { type: "hello" }>;
export type ApprovalRequest = Extract<GatewayEvent, { type: "approval_requested" }>;

export type ApprovalStatus = "pending" | "sending" | "approved" | "denied" | "expired" | "used" | "failed";

export interface ApprovalItem {
  request: ApprovalRequest;
  status: ApprovalStatus;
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

export function applyEvent(state: LiveState, event: GatewayEvent): LiveState {
  const next = { ...state, events: state.events + 1 };
  switch (event.type) {
    case "hello":
      if ((event.schema_version as unknown) !== EVENTS_SCHEMA_VERSION) {
        return { ...next, phase: "version_mismatch", foreignVersion: event.schema_version, hello: event };
      }
      return { ...next, phase: "connected", hello: event };
    case "decision":
      return { ...next, decisions: [event, ...state.decisions].slice(0, MAX_DECISIONS) };
    case "approval_requested":
      return {
        ...next,
        approvals: [...state.approvals.filter((a) => a.request.approval_id !== event.approval_id), { request: event, status: "pending" }],
      };
    case "approval_resolved":
      return {
        ...next,
        approvals: state.approvals.map((a) => (a.request.approval_id === event.approval_id ? { ...a, status: event.status } : a)),
      };
    default:
      return next;
  }
}

export function setApprovalStatus(state: LiveState, id: string, status: ApprovalStatus): LiveState {
  return { ...state, approvals: state.approvals.map((a) => (a.request.approval_id === id ? { ...a, status } : a)) };
}

export function validPort(port: string): boolean {
  return /^\d{1,5}$/.test(port) && Number(port) >= 1 && Number(port) <= 65535;
}
