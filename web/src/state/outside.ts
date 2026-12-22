// Events and links as they arrive from outside. Tool names, arguments and
// reasons are written by servers and models, so every field is checked, its
// length is bounded and a value this page does not know stays unknown. The
// result is only ever shown as text. The arguments of a waiting call are kept
// exactly as they came, for state/approvals.ts to read.
import { ExactNumber } from "../data/exactJson.ts";
import type { ContentLabel, FlowStep, GatewayEvent, GatewayLink, Label, StageId, StageOutcome, StageReport } from "../data/types.ts";
import { EXCLUDES } from "./approvals.ts";
import { hasHidden, visible } from "./visible.ts";

const NAME = 120;
const VALUE = 600;
/** The tool and the server of a waiting call are shown whole, up to this. */
const WHOLE_NAME = 2000;
/** A reason that lists receivers is kept whole, so that they can be counted. */
const RECEIVERS = 200_000;
const COMMAND = 2000;
const ITEMS = 40;
const ID = /^[\w.:-]{1,200}$/;

const LINK_STATES: readonly GatewayLink["state"][] = ["connecting", "connected", "unreachable", "token_rejected", "token_missing", "version_mismatch"];
const STAGE_IDS: readonly StageId[] = ["pin", "label", "trusted_action", "permitted_flow", "operator_rules", "audit", "server"];
const OUTCOMES: readonly StageOutcome[] = ["passed", "refused", "approved", "not_reached"];
const ORIGINS = ["user", "trusted_tool", "outside"] as const;
const WRITER = { trusted_user: "user", trusted_tool: "trusted_tool", untrusted: "outside" } as const;
export const RESOLUTIONS = ["approved", "denied", "expired", "used"] as const;

type Fields = Record<string, unknown>;

export function fields(value: unknown): Fields | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Fields) : null;
}

/** `value` when it is one of `all`. */
export const known = <T extends string>(all: readonly T[], value: unknown): T | undefined => all.find((v) => v === value);
/** A count from outside: a whole number above 0, or 0. */
export const count = (value: unknown): number => (typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : 0);
const list = (value: unknown): unknown[] => (Array.isArray(value) ? value.slice(0, ITEMS) : []);
export const number = (value: unknown): number => {
  const n = value instanceof ExactNumber ? Number(value.digits) : value;
  return typeof n === "number" && Number.isFinite(n) ? n : 0;
};
const text = (value: unknown, max = NAME): string => (typeof value !== "string" ? "" : visible(value.length <= max ? value : `${value.slice(0, max)}…`));
/** A path or an argument name, kept as sent: it is compared, and cleaned only when it is shown. */
const path = (value: unknown): string => (typeof value === "string" ? value : "");
const id = (value: unknown): string | null => (typeof value === "string" && ID.test(value) ? value : null);

/** A label. What is not clearly trusted counts as untrusted. */
function labelOf(value: unknown): Label {
  const from = fields(value);
  const readers = from?.readers;
  return {
    integrity: known(["trusted_user", "trusted_tool"] as const, from?.integrity) ?? "untrusted",
    confidentiality: known(["public", "user", "secret"] as const, from?.confidentiality) ?? "user",
    readers: Array.isArray(readers) ? list(readers).map((r) => text(r)) : null,
  };
}

function pathOf(value: unknown): FlowStep[] {
  return (Array.isArray(value) ? value : []).flatMap((step: unknown) => {
    const from = fields(step);
    return from === null ? [] : [{ source: path(from.source), label: labelOf(from.label), reason: text(from.reason, path(from.reason).startsWith(EXCLUDES) ? RECEIVERS : VALUE) }];
  });
}

function stagesOf(value: unknown): StageReport[] | undefined {
  if (!Array.isArray(value)) return undefined;
  return list(value).flatMap((item) => {
    const from = fields(item);
    const stage = known(STAGE_IDS, from?.stage);
    const outcome = known(OUTCOMES, from?.outcome);
    // An outcome this page does not know is left out, and the sheet says "Not recorded".
    if (from === null || stage === undefined || outcome === undefined) return [];
    return [{ stage, outcome, rule: text(from.rule), inputs: list(from.inputs).map((i) => text(i)), us: typeof from.us === "number" ? from.us : null }];
  });
}

/** An origin this page does not know, or one that its own label contradicts, counts as someone else's text. */
function contentLabels(items: readonly unknown[]): ContentLabel[] {
  return items.flatMap((item) => {
    const from = fields(item);
    const arg = path(from?.arg);
    if (arg === "") return [];
    const label = labelOf(from?.label);
    const origin = known(ORIGINS, from?.origin);
    return [{ arg, label, origin: origin !== undefined && WRITER[label.integrity] === origin ? origin : "outside" }];
  });
}

/** A gateway event with checked fields, or null when it cannot be used. */
export function cleanEvent(value: unknown): GatewayEvent | null {
  const from = fields(value);
  if (from === null) return null;
  const at = { ts: number(from.ts), seq: number(from.seq) };
  const call = { context_id: text(from.context_id), server: text(from.server), tool: text(from.tool), rule: text(from.rule), path: pathOf(from.path) };
  switch (from.type) {
    case "hello":
      // The version is compared as it came; a different one is not read any further.
      return { type: "hello", ...at, gateway_version: text(from.gateway_version), schema_version: from.schema_version as 1, mode: from.mode === "A" ? "A" : "B" };
    case "decision": {
      const decision = id(from.decision_id);
      if (decision === null) return null;
      const stages = stagesOf(from.stages);
      const labels = Object.entries(fields(from.arg_labels) ?? {});
      return {
        type: "decision",
        ...at,
        ...call,
        decision_id: decision,
        allowed: from.allowed === true,
        control_label: labelOf(from.control_label),
        arg_labels: Object.fromEntries(labels.map(([name, label]) => [name, labelOf(label)])),
        content_args: list(from.content_args).map(path),
        ...(stages === undefined ? {} : { stages }),
      };
    }
    case "approval_requested": {
      const approval = id(from.approval_id);
      if (approval === null) return null;
      const content = Array.isArray(from.content_args) ? from.content_args.map(path).filter((a) => a !== "") : undefined;
      const labels = Array.isArray(from.content_labels) ? contentLabels(from.content_labels) : undefined;
      const authority = Array.isArray(from.authority_labels) ? contentLabels(from.authority_labels) : undefined;
      const asked = id(from.decision_id);
      const batched = number(from.batched);
      const sent = fields(from.arguments);
      const cut = [from.tool, from.server].some((n) => typeof n === "string" && n.length > WHOLE_NAME);
      return {
        type: "approval_requested",
        ...at,
        ...call,
        approval_id: approval,
        server: text(from.server, WHOLE_NAME),
        tool: text(from.tool, WHOLE_NAME),
        call_hash: text(from.call_hash),
        ...(sent === null ? {} : { sent: Object.entries(sent) }),
        ...(cut ? { cut } : {}),
        expires_at: number(from.expires_at),
        ...(content === undefined ? {} : { content_args: content }),
        ...(labels === undefined ? {} : { content_labels: labels }),
        ...(authority === undefined ? {} : { authority_labels: authority }),
        ...(asked === null ? {} : { decision_id: asked }),
        ...(batched > 0 ? { batched } : {}),
      };
    }
    case "approval_resolved": {
      const approval = id(from.approval_id);
      return approval === null ? null : { type: "approval_resolved", ...at, approval_id: approval, status: known(RESOLUTIONS, from.status) ?? "unclear" };
    }
    default:
      return null;
  }
}

/** The console's connection to the gateway. A state this page does not know becomes `unknown`. */
export function cleanLink(value: unknown): GatewayLink | null {
  const from = fields(value);
  if (from === null || typeof from.state !== "string") return null;
  return {
    state: known(LINK_STATES, from.state) ?? "unknown",
    url: text(from.url),
    retry_in_s: typeof from.retry_in_s === "number" && from.retry_in_s >= 0 ? from.retry_in_s : null,
    message: text(from.message, VALUE),
    next_step: typeof from.next_step === "string" ? text(from.next_step, VALUE) : null,
    // Half a command, or one that hides a character, must not be offered for copying.
    fix: typeof from.fix === "string" && from.fix.length <= COMMAND && !hasHidden(from.fix) ? from.fix : null,
    dropped: count(from.dropped),
  };
}
