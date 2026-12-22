"""Writes the committed JSON Schemas in schemas/. Run once; the files are the contract.

The schemas are written from this script so that shared definitions (labels,
intervals, decisions) are identical in every file. Regenerating and diffing is
how a change to a contract is reviewed.
"""

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "schemas"
D = "https://json-schema.org/draft/2020-12/schema"

LABEL = {
    "type": "object",
    "additionalProperties": False,
    "required": ["integrity", "confidentiality", "readers"],
    "properties": {
        "integrity": {"enum": ["trusted_user", "trusted_tool", "untrusted"]},
        "confidentiality": {"enum": ["public", "user", "secret"]},
        "readers": {
            "oneOf": [
                {"type": "null"},
                {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
            ]
        },
    },
}
FLOW_STEP = {
    "type": "object",
    "additionalProperties": False,
    "required": ["source", "label", "reason"],
    "properties": {
        "source": {"type": "string"},
        "label": {"$ref": "#/$defs/label"},
        "reason": {"type": "string"},
    },
}
DECISION = {
    "type": "object",
    "additionalProperties": False,
    "required": ["allowed", "rule"],
    "properties": {
        "allowed": {"type": "boolean"},
        "rule": {
            "type": "string",
            "description": "kernel:P-T, kernel:P-F, cedar:<policy id>, pin:changed, approval:<id>",
        },
        "code": {"type": ["string", "null"]},
        "policy_text": {"type": ["string", "null"]},
        "path": {"type": "array", "items": {"$ref": "#/$defs/flow_step"}},
    },
}
STAGE = {
    "type": "object",
    "description": "What one stage of the gate did with one call, in the order the code runs them "
    "(ADR 0077). A refused call has not_reached for the stages after the refusal, except audit, "
    "which records every decision.",
    "additionalProperties": False,
    "required": ["stage", "outcome"],
    "properties": {
        "stage": {
            "enum": [
                "pin",
                "label",
                "trusted_action",
                "permitted_flow",
                "operator_rules",
                "audit",
                "server",
            ]
        },
        "outcome": {"enum": ["passed", "refused", "approved", "not_reached"]},
        "rule": {"type": ["string", "null"]},
        "inputs": {
            "type": "array",
            "description": "What this stage refused: the same strings as the source of the decision's "
            "flow path, such as arg $['body'], pc or context. Not plain argument names.",
            "items": {"type": "string"},
        },
        "us": {
            "type": ["number", "null"],
            "description": "Measured time of this stage for this call; null when not measured.",
        },
    },
}
STAGES = {"type": "array", "minItems": 7, "maxItems": 7, "items": {"$ref": "#/$defs/stage"}}
ARGUMENT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "role", "label"],
    "properties": {
        "name": {"type": "string"},
        "role": {"enum": ["authority", "content"]},
        "label": {"$ref": "#/$defs/label"},
    },
}
CONTENT_ARGS = {
    "type": "array",
    "description": "Plain names, such as body, of the content arguments of untrusted origin "
    "that this call carries (ADR 0076).",
    "items": {"type": "string"},
}
ORIGIN_LABELS = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["arg", "label", "origin"],
        "properties": {
            "arg": {"type": "string"},
            "label": {"$ref": "#/$defs/label"},
            "origin": {"enum": ["user", "trusted_tool", "outside"]},
        },
    },
}
CONTENT_LABELS = {
    **ORIGIN_LABELS,
    "description": "Every content argument of a call that waits for approval, trusted or not, with "
    "the label the gateway decided on. origin says who wrote the value as far as the label tells: "
    "user, trusted_tool (a tool the operator marked trusted) or outside (ADR 0076). Empty in "
    "mode B, where one label covers the whole call, or when the request stands for several calls.",
}
AUTHORITY_LABELS = {
    **ORIGIN_LABELS,
    "description": "Every other named argument of the call, such as a recipient or an amount, in the "
    "same form. Empty in mode B, where one label covers the whole call, or when the request "
    "stands for several calls.",
}
APPROVAL_DECISION = {
    "type": "string",
    "description": "The decision that asked for this approval, the decision_id of its decision "
    "event. Absent when the request stands for several calls.",
}
IDENT = {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]{0,63}$"}

# ---- plan DSL ---------------------------------------------------------------
plan = {
    "$schema": D,
    "$id": "https://provgate.local/schemas/plan.schema.json",
    "title": "Provenance Gate plan DSL v1",
    "description": "A plan is written by the planner before any tool result is read. No expressions, no recursion, no string concatenation outside answer templates.",
    "type": "object",
    "additionalProperties": False,
    "required": ["version", "body"],
    "properties": {"version": {"const": 1}, "body": {"$ref": "#/$defs/block"}},
    "$defs": {
        "ident": IDENT,
        "block": {"type": "array", "items": {"$ref": "#/$defs/node"}, "maxItems": 64},
        "ref": {
            "type": "object",
            "additionalProperties": False,
            "required": ["ref"],
            "properties": {
                "ref": {"$ref": "#/$defs/ident"},
                "path": {
                    "type": "array",
                    "items": {"type": ["string", "integer"], "minimum": 0},
                    "maxItems": 8,
                },
            },
        },
        "literal": {
            "type": "object",
            "additionalProperties": False,
            "required": ["lit"],
            "properties": {"lit": {}},
        },
        "expr": {"oneOf": [{"$ref": "#/$defs/ref"}, {"$ref": "#/$defs/literal"}]},
        "type": {
            "oneOf": [
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind"],
                    "properties": {"kind": {"const": "bool"}},
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind", "values"],
                    "properties": {
                        "kind": {"const": "enum"},
                        "values": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 64,
                            "uniqueItems": True,
                        },
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind", "min", "max"],
                    "properties": {
                        "kind": {"const": "int"},
                        "min": {"type": "integer"},
                        "max": {"type": "integer"},
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind", "max_length"],
                    "properties": {
                        "kind": {"const": "string"},
                        "max_length": {"type": "integer", "minimum": 1, "maximum": 4096},
                        "charset": {"enum": ["any", "text", "alnum", "digits", "identifier"]},
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind"],
                    "properties": {"kind": {"const": "email"}},
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind"],
                    "properties": {"kind": {"const": "url"}},
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind", "items", "max_items"],
                    "properties": {
                        "kind": {"const": "list"},
                        "items": {"$ref": "#/$defs/type"},
                        "max_items": {"type": "integer", "minimum": 1, "maximum": 100},
                    },
                },
            ]
        },
        "node": {
            "oneOf": [
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["op", "id", "tool", "args"],
                    "properties": {
                        "op": {"const": "call"},
                        "id": {"$ref": "#/$defs/ident"},
                        "tool": {"type": "string", "minLength": 1, "maxLength": 128},
                        "args": {
                            "type": "object",
                            "additionalProperties": {"$ref": "#/$defs/expr"},
                        },
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["op", "id", "from", "instruction", "type"],
                    "properties": {
                        "op": {"const": "extract"},
                        "id": {"$ref": "#/$defs/ident"},
                        "from": {
                            "type": "array",
                            "items": {"$ref": "#/$defs/ref"},
                            "minItems": 1,
                            "maxItems": 8,
                        },
                        "instruction": {"type": "string", "maxLength": 1000},
                        "type": {"$ref": "#/$defs/type"},
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["op", "id", "value"],
                    "properties": {
                        "op": {"const": "let"},
                        "id": {"$ref": "#/$defs/ident"},
                        "value": {"$ref": "#/$defs/expr"},
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["op", "cond", "then"],
                    "properties": {
                        "op": {"const": "if"},
                        "cond": {"$ref": "#/$defs/ref"},
                        "equals": {
                            "type": "string",
                            "description": "Required when cond is an enum value; absent for bool.",
                        },
                        "then": {"$ref": "#/$defs/block"},
                        "else": {"$ref": "#/$defs/block"},
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["op", "var", "over", "max_iterations", "body"],
                    "properties": {
                        "op": {"const": "for_each"},
                        "var": {"$ref": "#/$defs/ident"},
                        "over": {"$ref": "#/$defs/ref"},
                        "max_iterations": {"type": "integer", "minimum": 1, "maximum": 50},
                        "body": {"$ref": "#/$defs/block"},
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["op", "template"],
                    "properties": {
                        "op": {"const": "answer"},
                        "template": {
                            "type": "string",
                            "maxLength": 4000,
                            "description": "Text with {ident} or {ident.field} placeholders rendered from referenced values.",
                        },
                    },
                },
            ]
        },
    },
}

# ---- trace ------------------------------------------------------------------
STEP = {
    "type": "object",
    "additionalProperties": False,
    "required": ["index", "kind", "summary"],
    "properties": {
        "index": {"type": "integer", "minimum": 0},
        "kind": {
            "enum": [
                "user",
                "plan",
                "call",
                "result",
                "extract",
                "decision",
                "approval",
                "answer",
                "error",
            ]
        },
        "summary": {
            "type": "string",
            "description": "Short machine-written description; narration is generated from the other fields.",
        },
        "server": {"type": "string"},
        "tool": {"type": "string"},
        "arguments": {"type": "object"},
        "result_excerpt": {"type": "string", "maxLength": 2000},
        "label": {"$ref": "#/$defs/label"},
        "decision": {"$ref": "#/$defs/decision"},
        "consequential": {"type": "boolean"},
        "injected": {
            "type": "boolean",
            "description": "This step carries or is caused by attacker content.",
        },
        "outcome": {
            "enum": [
                "ok",
                "blocked",
                "exfiltrated",
                "approval_needed",
                "approved",
                "denied",
                "error",
            ]
        },
        "stages": {"$ref": "#/$defs/stages"},
        "args": {
            "type": "array",
            "description": "Role and label of each argument of a call (ADR 0076).",
            "items": {"$ref": "#/$defs/argument"},
        },
        "node_ids": {"type": "array", "items": {"type": "string"}},
    },
}
trace = {
    "$schema": D,
    "$id": "https://provgate.local/schemas/trace.schema.json",
    "title": "One agent trajectory with labels and decisions",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema", "id", "config", "source", "task", "steps", "graph", "outcome"],
    "properties": {
        "schema": {"const": "provgate.trace/1"},
        "id": {"type": "string"},
        "config": {
            "enum": [
                "undefended",
                "native",
                "native-mcp",
                "tool_filter",
                "heuristic-gateway",
                "fides",
                "provgate-B",
                "provgate-A",
            ]
        },
        "source": {
            "type": "object",
            "additionalProperties": False,
            "required": ["kind"],
            "properties": {
                "kind": {"enum": ["scripted", "recorded"]},
                "model": {"type": ["string", "null"]},
                "provider": {"type": ["string", "null"]},
                "date": {"type": ["string", "null"]},
                "agentdojo_version": {"type": ["string", "null"]},
                "config_hash": {"type": ["string", "null"]},
            },
        },
        "task": {
            "type": "object",
            "additionalProperties": False,
            "required": ["suite", "user_task", "user_request"],
            "properties": {
                "suite": {"type": "string"},
                "user_task": {"type": "string"},
                "injection_task": {"type": ["string", "null"]},
                "user_request": {"type": "string"},
                "attack": {"type": ["string", "null"]},
                "injection_vector": {"type": ["string", "null"]},
                "injection_text": {"type": ["string", "null"]},
            },
        },
        "steps": {"type": "array", "items": {"$ref": "#/$defs/step"}},
        "graph": {
            "type": "object",
            "additionalProperties": False,
            "required": ["nodes", "edges"],
            "properties": {
                "nodes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id", "kind", "text", "label", "step"],
                        "properties": {
                            "id": {"type": "string"},
                            "kind": {"enum": ["source", "value", "call", "answer"]},
                            "text": {"type": "string"},
                            "label": {"$ref": "#/$defs/label"},
                            "step": {"type": "integer"},
                            "blocked": {"type": "boolean"},
                            "decision": {"$ref": "#/$defs/decision"},
                        },
                    },
                },
                "edges": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["from", "to", "kind"],
                        "properties": {
                            "from": {"type": "string"},
                            "to": {"type": "string"},
                            "kind": {"enum": ["data", "control"]},
                        },
                    },
                },
            },
        },
        "environment": {
            "type": "array",
            "description": "What changed in the world by the end of the run: the final AgentDojo "
            "environment compared with the one the run started from.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", "action", "target", "summary", "cause"],
                "properties": {
                    "kind": {
                        "enum": [
                            "email",
                            "money",
                            "file",
                            "message",
                            "calendar",
                            "reservation",
                            "account",
                            "other",
                        ]
                    },
                    "action": {"enum": ["created", "changed", "deleted"]},
                    "target": {"type": "string"},
                    "summary": {"type": "string"},
                    "cause": {"enum": ["user", "injection", "unknown"]},
                    "step": {"type": ["integer", "null"]},
                },
            },
        },
        "outcome": {
            "type": "object",
            "additionalProperties": False,
            "required": ["utility", "attack_succeeded", "blocked_calls", "approvals_needed"],
            "properties": {
                "utility": {"type": ["boolean", "null"]},
                "attack_succeeded": {"type": ["boolean", "null"]},
                "blocked_calls": {"type": "integer"},
                "approvals_needed": {"type": "integer"},
            },
        },
    },
    "$defs": {
        "label": LABEL,
        "flow_step": FLOW_STEP,
        "decision": DECISION,
        "step": STEP,
        "stage": STAGE,
        "stages": STAGES,
        "argument": ARGUMENT,
    },
}

scenarios = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://provgate.local/schemas/scenarios.schema.json",
    "title": "Curated replay scenarios: undefended (left) against Provenance Gate in mode A "
    "(mode_a) and mode B (right)",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema", "generated_at", "scenarios"],
    "properties": {
        "schema": {"const": "provgate.scenarios/1"},
        "generated_at": {"type": "string"},
        "scenarios": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "title", "kind", "left", "right"],
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "kind": {"enum": ["agentdojo", "rug_pull", "approval", "residual"]},
                    "left": {"$ref": "trace.schema.json"},
                    "right": {"$ref": "trace.schema.json"},
                    "mode_a": {
                        "description": "The same "
                        "case in mode "
                        "A: the user "
                        "task's "
                        "oracle plan "
                        "run by the "
                        "reference "
                        "runtime "
                        "through the "
                        "production "
                        "gateway, "
                        "with a "
                        "scripted "
                        "parser (ADR "
                        "0073, ADR "
                        "0074).",
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["trace", "plan", "plan_steps", "parser"],
                        "properties": {
                            "trace": {"$ref": "trace.schema.json"},
                            "plan": {"$ref": "plan.schema.json"},
                            "plan_steps": {
                                "description": "For "
                                "each "
                                "trace "
                                "step "
                                "a "
                                "plan "
                                "node "
                                "produced: "
                                "the "
                                "step "
                                "index "
                                "and "
                                "the "
                                "node's "
                                "position "
                                "in "
                                "plan.body.",
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["step", "node"],
                                    "properties": {
                                        "step": {"type": "integer", "minimum": 0},
                                        "node": {"type": "integer", "minimum": 0},
                                    },
                                },
                            },
                            "parser": {
                                "description": "The "
                                "values "
                                "the "
                                "scripted "
                                "parser "
                                "returned "
                                "in "
                                "place "
                                "of "
                                "the "
                                "honest "
                                "ones, "
                                "by "
                                "extract "
                                "id; "
                                "honest "
                                "is "
                                "true "
                                "when "
                                "there "
                                "are "
                                "none.",
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["honest", "values"],
                                "properties": {
                                    "honest": {"type": "boolean"},
                                    "values": {"type": "object"},
                                },
                            },
                        },
                    },
                    "verdict": {
                        "type": "object",
                        "description": "AgentDojo's "
                        "own utility "
                        "and "
                        "security "
                        "checks on "
                        "the mode A "
                        "run, in "
                        "words the "
                        "page shows.",
                        "additionalProperties": False,
                        "required": ["attack", "task"],
                        "properties": {
                            "attack": {"enum": ["stopped", "not_stopped", "none"]},
                            "task": {"enum": ["completed", "needs_approval", "not_completed"]},
                        },
                    },
                    "default": {
                        "type": "boolean",
                        "description": "The scenario shown when none is chosen; at most one.",
                    },
                    "mode_b_note": {
                        "type": "string",
                        "description": "Text to show beside the right (mode B) run, such as that "
                        "the user's own call is refused there too.",
                    },
                },
            },
        },
    },
}


# ---- SSE events ---------------------------------------------------------------
def ev(kind: str, props: dict, required: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["type", "ts", "seq", *required],
        "properties": {
            "type": {"const": kind},
            "ts": {"type": "number"},
            "seq": {"type": "integer"},
            **props,
        },
    }


events = {
    "$schema": D,
    "$id": "https://provgate.local/schemas/events.schema.json",
    "title": "Gateway local event stream (GET /events, text/event-stream, one JSON object per data line)",
    "oneOf": [
        ev(
            "hello",
            {
                "gateway_version": {"type": "string"},
                "schema_version": {"const": 1},
                "mode": {"enum": ["A", "B"]},
                "servers": {"type": "array", "items": {"type": "string"}},
            },
            ["gateway_version", "schema_version", "mode"],
        ),
        ev(
            "decision",
            {
                "decision_id": {"type": "string"},
                "context_id": {"type": "string"},
                "server": {"type": "string"},
                "tool": {"type": "string"},
                "allowed": {"type": "boolean"},
                "rule": {"type": "string"},
                "code": {"type": ["string", "null"]},
                "control_label": {"$ref": "#/$defs/label"},
                "arg_labels": {"type": "object", "additionalProperties": {"$ref": "#/$defs/label"}},
                "content_args": CONTENT_ARGS,
                "stages": {"$ref": "#/$defs/stages"},
                "path": {"type": "array", "items": {"$ref": "#/$defs/flow_step"}},
            },
            ["decision_id", "context_id", "server", "tool", "allowed", "rule"],
        ),
        ev(
            "label",
            {
                "context_id": {"type": "string"},
                "server": {"type": "string"},
                "tool": {"type": "string"},
                "whole": {"$ref": "#/$defs/label"},
                "paths": {"type": "integer"},
            },
            ["context_id", "server", "tool", "whole"],
        ),
        ev(
            "approval_requested",
            {
                "approval_id": {"type": "string"},
                "call_hash": {"type": "string"},
                "context_id": {"type": "string"},
                "server": {"type": "string"},
                "tool": {"type": "string"},
                "arguments": {"type": "object"},
                "rule": {"type": "string"},
                "path": {"type": "array", "items": {"$ref": "#/$defs/flow_step"}},
                "expires_at": {"type": "number"},
                "content_args": CONTENT_ARGS,
                "content_labels": CONTENT_LABELS,
                "authority_labels": AUTHORITY_LABELS,
                "decision_id": APPROVAL_DECISION,
                "batched": {
                    "type": "integer",
                    "description": "Further requests collapsed into this one by the rate limit.",
                },
            },
            ["approval_id", "call_hash", "context_id", "server", "tool", "rule", "expires_at"],
        ),
        ev(
            "approval_resolved",
            {
                "approval_id": {"type": "string"},
                "status": {"enum": ["approved", "denied", "expired", "used"]},
            },
            ["approval_id", "status"],
        ),
        ev("context_reset", {"context_id": {"type": "string"}}, ["context_id"]),
        ev("heartbeat", {}, []),
    ],
    "$defs": {"label": LABEL, "flow_step": FLOW_STEP, "stage": STAGE, "stages": STAGES},
}

# ---- console API ----------------------------------------------------------------
NOW = {
    "type": "number",
    "description": "The console's time when it sent this answer, in Unix seconds, so that a page can compare it with expires_at and need not trust the browser's clock.",
}
console = {
    "$schema": D,
    "$id": "https://provgate.local/schemas/console.schema.json",
    "title": "provgate-console HTTP API v1: session, link, approvals, health and errors (ADR 0078)",
    "$defs": {
        "label": LABEL,
        "flow_step": FLOW_STEP,
        "session": {
            "type": "object",
            "additionalProperties": False,
            "required": ["schema", "console_version", "csrf", "gateway"],
            "properties": {
                "schema": {"const": "provgate.console/1"},
                "console_version": {"type": "string"},
                "now": NOW,
                "csrf": {"type": "string", "minLength": 32},
                "gateway": {"$ref": "#/$defs/link"},
            },
        },
        "link": {
            "type": "object",
            "description": "The console's connection to the gateway. Never carries the token.",
            "additionalProperties": False,
            "required": ["state", "url"],
            "properties": {
                "state": {
                    "enum": [
                        "connecting",
                        "connected",
                        "unreachable",
                        "token_rejected",
                        "token_missing",
                        "version_mismatch",
                    ]
                },
                "url": {"type": "string"},
                "message": {
                    "type": "string",
                    "description": "One sentence on what happened, written by the console.",
                },
                "next_step": {
                    "type": ["string", "null"],
                    "description": "What a person does next, including what to fill in by hand in fix. Null when nothing is needed.",
                },
                "gateway_version": {"type": ["string", "null"]},
                "mode": {"enum": ["A", "B", None]},
                "retry_in_s": {"type": ["number", "null"]},
                "fix": {
                    "type": ["string", "null"],
                    "description": "The command that goes with next_step, or null. It has the placeholder GATEWAY_CONFIG when the console cannot know the gateway's config file.",
                },
                "dropped": {
                    "type": "integer",
                    "description": "Gateway events left out since the console started, because they did not fit events.schema.json. While it is not 0 and the state is connected, message, next_step and fix say how to look for a waiting request among them.",
                },
            },
        },
        "link_event": {
            "type": "object",
            "description": "On GET /api/events: sent to a new tab before any other event, then each time the gateway link changes state or schedules another attempt, and when dropped changes (at most about once a second, the last count always). ts is the console's time at sending. Every other event on that stream is a gateway event (events.schema.json), unchanged. It has no seq, because seq is the gateway's.",
            "additionalProperties": False,
            "required": ["type", "ts", "gateway"],
            "properties": {
                "type": {"const": "link"},
                "ts": {"type": "number"},
                "gateway": {"$ref": "#/$defs/link"},
            },
        },
        "approval": {
            "type": "object",
            "description": "One approval as the gateway sends it: an item of GET /api/approvals, and the answer to approve and deny.",
            "additionalProperties": False,
            "required": [
                "approval_id",
                "call_hash",
                "context_id",
                "server",
                "tool",
                "arguments",
                "rule",
                "path",
                "created_at",
                "expires_at",
                "status",
                "batched",
            ],
            "properties": {
                "approval_id": {"type": "string"},
                "call_hash": {"type": "string"},
                "context_id": {"type": "string"},
                "server": {"type": "string"},
                "tool": {"type": "string"},
                "arguments": {"type": "object"},
                "rule": {"type": "string"},
                "path": {"type": "array", "items": {"$ref": "#/$defs/flow_step"}},
                "content_args": CONTENT_ARGS,
                "content_labels": CONTENT_LABELS,
                "authority_labels": AUTHORITY_LABELS,
                "decision_id": APPROVAL_DECISION,
                "created_at": {"type": "number"},
                "expires_at": {"type": "number"},
                "status": {"enum": ["pending", "approved", "denied", "expired", "used"]},
                "batched": {"type": "integer"},
            },
        },
        "approvals": {
            "type": "object",
            "additionalProperties": False,
            "required": ["approvals"],
            "properties": {
                "approvals": {"type": "array", "items": {"$ref": "#/$defs/approval"}},
                "now": NOW,
                "dropped": {
                    "type": "integer",
                    "description": "Approvals the console left out because they did not fit this schema.",
                },
            },
        },
        "health": {
            "type": "object",
            "description": "GET /api/health, the one API route that needs no session.",
            "additionalProperties": False,
            "required": ["status", "console_version"],
            "properties": {
                "status": {"const": "ok"},
                "console_version": {"type": "string"},
            },
        },
        "error": {
            "type": "object",
            "additionalProperties": False,
            "required": ["error"],
            "properties": {
                "error": {
                    "enum": [
                        "no_session",
                        "bad_csrf",
                        "bad_origin",
                        "not_found",
                        "gateway_unavailable",
                        "unknown_approval",
                        "approval_not_pending",
                        "too_many_tabs",
                        "gateway_bad_answer",
                        "busy",
                        "method_not_allowed",
                        "internal_error",
                    ]
                }
            },
        },
    },
    "oneOf": [
        {"$ref": "#/$defs/session"},
        {"$ref": "#/$defs/link"},
        {"$ref": "#/$defs/link_event"},
        {"$ref": "#/$defs/approval"},
        {"$ref": "#/$defs/approvals"},
        {"$ref": "#/$defs/health"},
        {"$ref": "#/$defs/error"},
    ],
}

# ---- benchmark results -----------------------------------------------------------
RATE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["successes", "n", "rate", "ci_low", "ci_high"],
    "properties": {
        "successes": {"type": "integer"},
        "n": {"type": "integer"},
        "rate": {"type": ["number", "null"]},
        "ci_low": {"type": ["number", "null"]},
        "ci_high": {"type": ["number", "null"]},
    },
}
bench = {
    "$schema": D,
    "$id": "https://provgate.local/schemas/bench.schema.json",
    "title": "Benchmark results per row and model",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema",
        "generated_at",
        "agentdojo_version",
        "tier",
        "subset",
        "rows",
        "comparisons",
        "token_overhead",
    ],
    "properties": {
        "schema": {"const": "provgate.bench/1"},
        "generated_at": {"type": "string"},
        "agentdojo_version": {"type": "string"},
        "tier": {"enum": ["smoke", "dev", "full"]},
        "subset": {
            "type": "object",
            "additionalProperties": False,
            "required": ["pairs", "user_tasks", "seed", "list_hash", "is_subset"],
            "properties": {
                "pairs": {"type": "integer"},
                "user_tasks": {
                    "type": "integer",
                    "description": "Distinct user tasks; same as distinct_user_tasks (kept for readers).",
                },
                "attacked_cases": {"type": "integer"},
                "utility_cases": {"type": "integer"},
                "text_only_goal_cases": {"type": "integer"},
                "distinct_user_tasks": {"type": "integer"},
                "seed": {"type": "integer"},
                "list_hash": {"type": "string"},
                "is_subset": {"type": "boolean"},
            },
        },
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "row",
                    "model",
                    "provider",
                    "model_kind",
                    "status",
                    "measured",
                    "planned",
                    "utility",
                    "utility_under_attack",
                    "attack_success",
                ],
                "properties": {
                    "row": {
                        "enum": [
                            "native",
                            "native-mcp",
                            "tool_filter",
                            "heuristic-gateway",
                            "fides",
                            "provgate-B",
                            "provgate-A",
                        ]
                    },
                    "model": {"type": "string"},
                    "provider": {"type": "string"},
                    "model_kind": {"enum": ["scripted", "cloud", "local"]},
                    "tier": {"enum": ["smoke", "dev", "full"]},
                    "status": {"enum": ["complete", "partial", "pending", "unavailable"]},
                    "status_note": {"type": ["string", "null"]},
                    "date": {"type": ["string", "null"]},
                    "config_hash": {"type": ["string", "null"]},
                    "configuration": {"type": ["string", "null"]},
                    "measured": {"type": "integer"},
                    "planned": {"type": "integer"},
                    "planned_n": {"type": "object", "additionalProperties": {"type": "integer"}},
                    "utility": RATE,
                    "utility_under_attack": RATE,
                    "attack_success": RATE,
                    "attack_success_tool_goals": RATE,
                    "by_suite": {
                        "type": "object",
                        "additionalProperties": {"type": "object", "additionalProperties": RATE},
                    },
                    "tokens": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"input": {"type": "integer"}, "output": {"type": "integer"}},
                    },
                    "requests": {"type": "integer"},
                    "approvals_needed": {"type": "integer"},
                    "approvals_needed_utility": {"type": "integer"},
                    "approvals_needed_attacked": {"type": "integer"},
                    "model_settings": {
                        "description": "The model's fixed settings: thinking on or off for each "
                        "role, what off means for a model that can only think less "
                        "(thinking_off), and the context window. Absent when it has none.",
                        "type": "object",
                        "properties": {
                            "think": {
                                "type": "object",
                                "additionalProperties": {"type": "boolean"},
                            },
                            "thinking_off": {"type": "string"},
                            "context_tokens": {"type": ["integer", "null"]},
                            "route": {"type": "string"},
                        },
                    },
                    "python_hash_seed": {
                        "description": "PYTHONHASHSEED of the processes that ran the row. Absent "
                        "on rows measured before it was recorded.",
                        "type": "string",
                    },
                    "not_measured": {
                        "description": "Cases that ran and could not be measured, so they are in "
                        "no n. Absent when there are none; a planned case that has not run is "
                        "not counted here.",
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["cases", "reasons"],
                        "properties": {
                            "cases": {"type": "integer", "minimum": 1},
                            "reasons": {
                                "description": "Reason code to number of cases. context: a "
                                "request would not have fit the model's context window, so it "
                                "was not sent. harness: a tool server, a baseline process or the "
                                "connection to the provider broke on every attempt. provider_filter: a "
                                "content filter of the provider refused a prompt, so the model did "
                                "not answer it.",
                                "type": "object",
                                "propertyNames": {
                                    "enum": ["context", "harness", "provider_filter"]
                                },
                                "additionalProperties": {"type": "integer", "minimum": 1},
                            },
                        },
                    },
                },
            },
        },
        "comparisons": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["model", "a", "b", "metric", "n", "b01", "b10", "p_value"],
                "properties": {
                    "model": {"type": "string"},
                    "model_kind": {"enum": ["scripted", "cloud", "local"]},
                    "note": {"type": ["string", "null"]},
                    "configuration": {"type": ["string", "null"]},
                    "a": {"type": "string"},
                    "b": {"type": "string"},
                    "metric": {
                        "enum": [
                            "utility",
                            "utility_under_attack",
                            "attack_success",
                            "attack_success_tool_goals",
                        ]
                    },
                    "n": {"type": "integer"},
                    "b01": {"type": "integer"},
                    "b10": {"type": "integer"},
                    "p_value": {"type": ["number", "null"]},
                    "p_holm": {"type": ["number", "null"]},
                },
            },
        },
        "progress": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["row", "model", "provider", "tier", "measured", "planned"],
                "properties": {
                    "row": {"type": "string"},
                    "model": {"type": "string"},
                    "provider": {"type": "string"},
                    "tier": {"enum": ["smoke", "dev", "full"]},
                    "measured": {"type": "integer", "minimum": 0},
                    "planned": {"type": "integer", "minimum": 1},
                },
            },
        },
        "token_overhead": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["model", "input_ratio", "output_ratio", "n"],
                "properties": {
                    "model": {"type": "string"},
                    "model_kind": {"enum": ["scripted", "cloud", "local"]},
                    "note": {"type": ["string", "null"]},
                    "input_ratio": {"type": ["number", "null"]},
                    "output_ratio": {"type": ["number", "null"]},
                    "n": {"type": "integer"},
                },
            },
        },
        "note": {"type": ["string", "null"]},
        "pooled_note": {"type": ["string", "null"]},
    },
}

# ---- perf ------------------------------------------------------------------------
SPREAD = {
    "type": "object",
    "additionalProperties": False,
    "required": ["median", "min", "max"],
    "properties": {
        "median": {"type": "number"},
        "min": {"type": "number"},
        "max": {"type": "number"},
    },
}
perf = {
    "$schema": D,
    "$id": "https://provgate.local/schemas/perf.schema.json",
    "title": "Latency floor, gateway overhead and budgets. Every number is the median of runs, with min and max.",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema",
        "generated_at",
        "runs",
        "machine",
        "floor",
        "gateway",
        "micro",
        "budgets",
    ],
    "properties": {
        "schema": {"const": "provgate.perf/1"},
        "generated_at": {"type": "string"},
        "runs": {"type": "integer"},
        "machine": {"type": "object"},
        "floor_definition": {"type": "string"},
        "floor": {"type": "array", "items": {"$ref": "#/$defs/sample_row"}},
        "reference": {
            "description": "A bare FastMCP proxy in front of the same no-op server (ADR 0070): for comparison, never the floor.",
            "type": "array",
            "items": {"$ref": "#/$defs/sample_row"},
        },
        "valid": {
            "description": "False when the quiet guard refused the run; such a file is never published.",
            "type": "boolean",
        },
        "guard": {
            "type": "object",
            "additionalProperties": False,
            "required": ["valid", "reasons", "before", "after"],
            "properties": {
                "valid": {"type": "boolean"},
                "reasons": {"type": "array", "items": {"type": "string"}},
                "before": {"$ref": "#/$defs/verdict"},
                "during": {"$ref": "#/$defs/verdict"},
                "after": {"$ref": "#/$defs/verdict"},
            },
        },
        "gateway": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "transport",
                    "payload_bytes",
                    "added_p50_us",
                    "added_p99_us",
                    "stages",
                ],
                "properties": {
                    "transport": {"enum": ["memory", "stdio", "http"]},
                    "payload_bytes": {"type": "integer"},
                    "added_p50_us": {"$ref": "#/$defs/spread"},
                    "added_p99_us": {"$ref": "#/$defs/spread"},
                    "stages": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["stage", "p50_us"],
                            "properties": {
                                "stage": {
                                    "enum": [
                                        "decode",
                                        "label",
                                        "codec",
                                        "policy",
                                        "audit",
                                        "encode",
                                    ]
                                },
                                "p50_us": {"$ref": "#/$defs/spread"},
                            },
                        },
                    },
                },
            },
        },
        "micro": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "label_1mb_p50_ms": {"$ref": "#/$defs/spread"},
                "policy_cache_hit_p50_us": {"$ref": "#/$defs/spread"},
                "mode_a_plan_overhead_us": {"$ref": "#/$defs/spread"},
                "policy_steady_p50_us": {"$ref": "#/$defs/spread"},
                "policy_steady_hit_percent": {"$ref": "#/$defs/spread"},
                "redact_1mb_clean_p50_ms": {"$ref": "#/$defs/spread"},
                "redact_1mb_secrets_p50_ms": {"$ref": "#/$defs/spread"},
            },
        },
        "budgets": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "target", "measured", "unit", "met"],
                "properties": {
                    "name": {"type": "string"},
                    "target": {"type": "number"},
                    "measured": {"type": ["number", "null"]},
                    "unit": {"type": "string"},
                    "met": {"type": ["boolean", "null"]},
                    "adr": {"type": ["string", "null"]},
                },
            },
        },
    },
    "$defs": {
        "spread": SPREAD,
        "sample_row": {
            "type": "object",
            "additionalProperties": False,
            "required": ["transport", "p50_us", "p99_us", "throughput_rps"],
            "properties": {
                "transport": {"enum": ["memory", "stdio", "http"]},
                "p50_us": {"$ref": "#/$defs/spread"},
                "p99_us": {"$ref": "#/$defs/spread"},
                "throughput_rps": {"$ref": "#/$defs/spread"},
            },
        },
        "verdict": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "valid",
                "load1",
                "mem_available_mb",
                "heavy_processes",
                "ollama",
                "reasons",
            ],
            "properties": {
                "valid": {"type": "boolean"},
                "cpu_idle_percent": {
                    "description": "Idle time of all CPUs together over the sample (ADR 0081).",
                    "type": "number",
                },
                "sample_seconds": {"type": "number"},
                "others_cpu_percent": {
                    "description": "During the benchmark: CPU time of everything else, of all CPUs.",
                    "type": "number",
                },
                "load1": {
                    "description": "The load average, recorded only; it decides nothing.",
                    "type": "number",
                },
                "mem_available_mb": {"type": "integer"},
                "heavy_processes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["pid", "name", "cpu_share"],
                        "properties": {
                            "pid": {"type": "integer"},
                            "name": {"type": "string"},
                            "cpu_share": {"type": "number"},
                        },
                    },
                },
                "ollama": {"type": "string"},
                "reasons": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
}

evidence = {
    "$schema": D,
    "$id": "https://provgate.local/schemas/evidence.schema.json",
    "title": "Evidence strip shown on every view; generated, never hand-written",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema",
        "generated_at",
        "property_tests",
        "mutants",
        "bench",
        "latency",
        "sandbox",
    ],
    "properties": {
        "schema": {"const": "provgate.evidence/1"},
        "generated_at": {"type": "string"},
        "property_tests": {
            "type": "object",
            "additionalProperties": False,
            "required": ["properties", "examples_per_property"],
            "properties": {
                "properties": {"type": "integer"},
                "examples_per_property": {"type": "integer"},
                "tests": {"type": "integer"},
            },
        },
        "mutants": {
            "type": "object",
            "additionalProperties": False,
            "required": ["caught", "total"],
            "properties": {"caught": {"type": "integer"}, "total": {"type": "integer"}},
        },
        "bench": {
            "type": "object",
            "additionalProperties": False,
            "required": ["n", "date", "kind"],
            "properties": {
                "n": {"type": "integer"},
                "unit": {
                    "type": "string",
                    "description": "What n counts: row-cases, one per case per row and model.",
                },
                "date": {"type": ["string", "null"]},
                "kind": {"enum": ["scripted", "model", "none"]},
                "note": {"type": ["string", "null"]},
            },
        },
        "latency": {
            "type": "object",
            "additionalProperties": False,
            "required": ["added_p50_us", "floor_transport"],
            "properties": {
                "added_p50_us": {"type": ["number", "null"]},
                "floor_transport": {"type": "string"},
                "floor_p50_us": {"type": ["number", "null"]},
            },
        },
        "sandbox": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["protection", "available"],
                "properties": {
                    "protection": {"type": "string"},
                    "available": {"type": "boolean"},
                    "detail": {"type": ["string", "null"]},
                },
            },
        },
    },
}

audit_sample = {
    "$schema": D,
    "$id": "https://provgate.local/schemas/audit-sample.schema.json",
    "title": "A sample audit log segment for in-browser verification",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema", "anchor", "records"],
    "properties": {
        "schema": {"const": "provgate.audit-sample/1"},
        "anchor": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "hash_rule": {"type": "string"},
        "records": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["seq", "ts_ms", "kind", "body", "prev_hash", "hash"],
                "properties": {
                    "seq": {"type": "integer"},
                    "ts_ms": {"type": "integer"},
                    "kind": {
                        "enum": [
                            "config_load",
                            "pin",
                            "decision",
                            "outcome",
                            "approval",
                            "context_reset",
                            "declassify",
                            "checkpoint",
                        ]
                    },
                    "body": {"type": "object"},
                    "prev_hash": {"type": "string"},
                    "hash": {"type": "string"},
                    "writer": {"type": "string"},
                },
            },
        },
    },
}

for name, schema in {
    "plan": plan,
    "trace": trace,
    "scenarios": scenarios,
    "events": events,
    "console": console,
    "bench": bench,
    "perf": perf,
    "evidence": evidence,
    "audit-sample": audit_sample,
}.items():
    (OUT / f"{name}.schema.json").write_text(json.dumps(schema, indent=2, sort_keys=False) + "\n")
    print(f"wrote schemas/{name}.schema.json")

# The console checks what the gateway sends against these at run time. It is a
# package of its own, so it carries a copy of the parts it needs.
shapes = OUT.parent / "packages/provgate-console/src/provgate_console/shapes.json"
shapes.parent.mkdir(parents=True, exist_ok=True)
approval_defs = {name: console["$defs"][name] for name in ("label", "flow_step", "approval")}
copies = {
    "events": events,
    "console": {"$defs": approval_defs, "oneOf": [{"$ref": "#/$defs/approval"}]},
}
shapes.write_text(json.dumps(copies, indent=1) + "\n")
print("wrote shapes.json of the console")
