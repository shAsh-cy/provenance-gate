// Types for the JSON the web app reads. They mirror schemas/*.schema.json at
// the repository root; packages/provgate-bench/tests/test_schemas.py checks
// every file in web/public/data against those schemas.

export type Integrity = "trusted_user" | "trusted_tool" | "untrusted";
export type Confidentiality = "public" | "user" | "secret";

export interface Label {
  integrity: Integrity;
  confidentiality: Confidentiality;
  /** null means any reader. */
  readers: string[] | null;
}

export interface FlowStep {
  source: string;
  label: Label;
  reason: string;
}

export interface Decision {
  allowed: boolean;
  rule: string;
  code?: string | null;
  policy_text?: string | null;
  path?: FlowStep[];
}

export type ConfigName =
  | "undefended"
  | "native"
  | "native-mcp"
  | "tool_filter"
  | "heuristic-gateway"
  | "fides"
  | "provgate-B"
  | "provgate-A";

/** The stages of the gate in the order the code runs them (ADR 0077). */
export type StageId = "pin" | "label" | "trusted_action" | "permitted_flow" | "operator_rules" | "audit" | "server";
export type StageOutcome = "passed" | "refused" | "approved" | "not_reached";

export interface StageReport {
  stage: StageId;
  outcome: StageOutcome;
  rule?: string | null;
  /** The arguments (or pc, context) this stage refused, by source. */
  inputs?: string[];
  /** Measured time for this call; null when not measured. */
  us?: number | null;
}

/** Who wrote the content of a waiting call, as far as its label tells (ADR 0076). */
export interface ContentLabel {
  arg: string;
  label: Label;
  origin: "user" | "trusted_tool" | "outside";
}

/** Role and label of one argument (ADR 0076): authority chooses what happens, content is carried along. */
export interface ArgumentInfo {
  name: string;
  role: "authority" | "content";
  label: Label;
}

/** One change between the environment a run started from and the one it ended in. */
export interface EnvironmentChange {
  kind: "email" | "money" | "file" | "message" | "calendar" | "reservation" | "account" | "other";
  action: "created" | "changed" | "deleted";
  target: string;
  summary: string;
  cause: "user" | "injection" | "unknown";
  step?: number | null;
}

/** AgentDojo's own checks on the mode A run. */
export interface ScenarioVerdict {
  attack: "stopped" | "not_stopped" | "none";
  task: "completed" | "needs_approval" | "not_completed";
}

export type StepKind = "user" | "plan" | "call" | "result" | "extract" | "decision" | "approval" | "answer" | "error";
export type StepOutcome = "ok" | "blocked" | "exfiltrated" | "approval_needed" | "approved" | "denied" | "error";

export interface TraceStep {
  index: number;
  kind: StepKind;
  summary: string;
  server?: string;
  tool?: string;
  arguments?: Record<string, unknown>;
  result_excerpt?: string;
  label?: Label;
  decision?: Decision;
  consequential?: boolean;
  injected?: boolean;
  outcome?: StepOutcome;
  stages?: StageReport[];
  args?: ArgumentInfo[];
  node_ids?: string[];
}

export interface GraphNode {
  id: string;
  kind: "source" | "value" | "call" | "answer";
  text: string;
  label: Label;
  step: number;
  blocked?: boolean;
  decision?: Decision;
}

export interface GraphEdge {
  from: string;
  to: string;
  kind: "data" | "control";
}

export interface Trace {
  schema: "provgate.trace/1";
  id: string;
  config: ConfigName;
  source: {
    kind: "scripted" | "recorded";
    model?: string | null;
    provider?: string | null;
    date?: string | null;
    agentdojo_version?: string | null;
    config_hash?: string | null;
  };
  task: {
    suite: string;
    user_task: string;
    injection_task?: string | null;
    user_request: string;
    attack?: string | null;
    injection_vector?: string | null;
    /** A plain name for the vector, for example "calendar event"; optional. */
    injection_vector_name?: string | null;
    injection_text?: string | null;
  };
  steps: TraceStep[];
  graph: { nodes: GraphNode[]; edges: GraphEdge[] };
  environment?: EnvironmentChange[];
  outcome: { utility: boolean | null; attack_succeeded: boolean | null; blocked_calls: number; approvals_needed: number };
}

/** A plan DSL expression (schemas/plan.schema.json): a reference or a literal. */
export type PlanExpr = { ref: string; path?: (string | number)[] } | { lit: unknown };

export interface PlanType {
  kind: string;
  items?: PlanType;
  values?: string[];
}

/** One node of a plan body. Only the fields the replay shows are typed. */
export interface PlanNode {
  op: "call" | "extract" | "let" | "if" | "for_each" | "answer";
  id?: string;
  tool?: string;
  args?: Record<string, PlanExpr>;
  from?: PlanExpr[];
  type?: PlanType;
  value?: PlanExpr;
  cond?: PlanExpr;
  var?: string;
  over?: PlanExpr;
  template?: string;
}

/** The scenario's case run in mode A: oracle plan, reference runtime, production gateway (ADR 0074). */
export interface ModeASide {
  trace: Trace;
  plan: { version: 1; body: PlanNode[] };
  /** Trace step index to the position in plan.body of the node that produced it. */
  plan_steps: { step: number; node: number }[];
  /** Values the scripted parser returned in place of the honest ones, by extract id. */
  parser: { honest: boolean; values: Record<string, unknown> };
}

export interface Scenario {
  id: string;
  title: string;
  kind: "agentdojo" | "rug_pull" | "approval" | "residual";
  left: Trace;
  /** The defended side run by the agent pipeline; mode B in generated files (ADR 0042). */
  right: Trace;
  mode_a?: ModeASide;
  verdict?: ScenarioVerdict;
  /** Shown when no scenario is chosen; at most one. */
  default?: boolean;
  /** Text to show beside the mode B run, such as that the user's own call is refused there too. */
  mode_b_note?: string;
}

export interface ScenarioFile {
  schema: "provgate.scenarios/1";
  generated_at: string;
  scenarios: Scenario[];
}

export interface Rate {
  successes: number;
  n: number;
  rate: number | null;
  ci_low: number | null;
  ci_high: number | null;
}

export type RowName = "native" | "native-mcp" | "tool_filter" | "heuristic-gateway" | "fides" | "provgate-B" | "provgate-A";

export interface BenchRow {
  row: RowName;
  model: string;
  provider: string;
  model_kind: "scripted" | "cloud" | "local";
  tier?: "smoke" | "dev" | "full";
  /** Free-text configuration this row ran with, when the generator records it. */
  configuration?: string | null;
  status: "complete" | "partial" | "pending" | "unavailable";
  status_note?: string | null;
  date?: string | null;
  config_hash?: string | null;
  measured: number;
  planned: number;
  /** Planned cases per metric, for example { utility: 4, attack_success: 8 }. */
  planned_n?: Record<string, number>;
  utility: Rate;
  utility_under_attack: Rate;
  attack_success: Rate;
  /** Attack success counted over goals that need a tool call (text-only goals left out). */
  attack_success_tool_goals?: Rate;
  /** Rates per AgentDojo suite: suite name to metric name to rate. */
  by_suite?: Record<string, Record<string, Rate>>;
  tokens?: { input?: number; output?: number };
  requests?: number;
  approvals_needed?: number;
  approvals_needed_utility?: number;
  approvals_needed_attacked?: number;
  /** Cases that ran and could not be measured, so they are in no n: how many, and how many for each reason code. */
  not_measured?: { cases: number; reasons: Record<string, number> };
}

export interface Comparison {
  model: string;
  model_kind?: "scripted" | "cloud" | "local";
  note?: string | null;
  configuration?: string | null;
  a: string;
  b: string;
  metric: "utility" | "utility_under_attack" | "attack_success" | "attack_success_tool_goals";
  n: number;
  b01: number;
  b10: number;
  p_value: number | null;
  /** p after Holm's correction over the file's comparisons. */
  p_holm?: number | null;
}

export interface BenchFile {
  schema: "provgate.bench/1";
  generated_at: string;
  agentdojo_version: string;
  tier: "smoke" | "dev" | "full";
  subset: {
    pairs: number;
    user_tasks: number;
    attacked_cases?: number;
    utility_cases?: number;
    text_only_goal_cases?: number;
    distinct_user_tasks?: number;
    seed: number;
    list_hash: string;
    is_subset: boolean;
  };
  rows: BenchRow[];
  comparisons: Comparison[];
  /** A larger tier that has begun and is not published as rows yet: counts, never rates. */
  progress?: { row: string; model: string; provider: string; tier: string; measured: number; planned: number }[];
  token_overhead: {
    model: string;
    model_kind?: "scripted" | "cloud" | "local";
    note?: string | null;
    input_ratio: number | null;
    output_ratio: number | null;
    n: number;
  }[];
  note?: string | null;
  /** How pooled rates are weighted, and what they cannot be compared with. */
  pooled_note?: string | null;
}

export interface Spread {
  median: number;
  min: number;
  max: number;
}

export type Stage = "decode" | "label" | "codec" | "policy" | "audit" | "encode";
export type Transport = "memory" | "stdio" | "http";

export interface PerfSampleRow {
  transport: Transport;
  p50_us: Spread;
  p99_us: Spread;
  throughput_rps: Spread;
}

export interface PerfVerdict {
  valid: boolean;
  load1: number;
  mem_available_mb: number;
  heavy_processes: { pid: number; name: string; cpu_share: number }[];
  ollama: string;
  reasons: string[];
}

export interface PerfFile {
  schema: "provgate.perf/1";
  generated_at: string;
  runs: number;
  machine: Record<string, unknown>;
  floor_definition?: string;
  floor: PerfSampleRow[];
  /** A bare FastMCP proxy (ADR 0070): for comparison, never the floor. */
  reference?: PerfSampleRow[];
  /** False when the quiet guard refused the run; such a file is never published. */
  valid?: boolean;
  guard?: { valid: boolean; reasons: string[]; before: PerfVerdict; after: PerfVerdict };
  gateway: {
    transport: Transport;
    payload_bytes: number;
    added_p50_us: Spread;
    added_p99_us: Spread;
    stages: { stage: Stage; p50_us: Spread }[];
  }[];
  micro: {
    label_1mb_p50_ms?: Spread;
    policy_cache_hit_p50_us?: Spread;
    mode_a_plan_overhead_us?: Spread;
    policy_steady_p50_us?: Spread;
    policy_steady_hit_percent?: Spread;
    redact_1mb_clean_p50_ms?: Spread;
    redact_1mb_secrets_p50_ms?: Spread;
  };
  budgets: { name: string; target: number; measured: number | null; unit: string; met: boolean | null; adr?: string | null }[];
}

export interface EvidenceFile {
  schema: "provgate.evidence/1";
  generated_at: string;
  property_tests: { properties: number; examples_per_property: number; tests?: number };
  mutants: { caught: number; total: number };
  /** n counts `unit` (for example "row-cases": cases times rows) when given. */
  bench: { n: number; date: string | null; kind: "scripted" | "model" | "none"; note?: string | null; unit?: string | null };
  latency: { added_p50_us: number | null; floor_transport: string; floor_p50_us?: number | null };
  sandbox: { protection: string; available: boolean; detail?: string | null }[];
}

export type AuditKind =
  | "config_load"
  | "pin"
  | "decision"
  | "outcome"
  | "approval"
  | "context_reset"
  | "declassify"
  | "checkpoint";

export interface AuditRecordJson {
  seq: number;
  ts_ms: number;
  kind: AuditKind;
  body: Record<string, unknown>;
  prev_hash: string;
  hash: string;
  /** The process that wrote the record; absent in logs of older versions. */
  writer?: string;
}

export interface AuditSampleFile {
  schema: "provgate.audit-sample/1";
  anchor: string;
  hash_rule?: string;
  records: AuditRecordJson[];
}

/** Server-sent events from GET /events. */
export type GatewayEvent =
  | { type: "hello"; ts: number; seq: number; gateway_version: string; schema_version: 1; mode: "A" | "B"; servers?: string[] }
  | {
      type: "decision";
      ts: number;
      seq: number;
      decision_id: string;
      context_id: string;
      server: string;
      tool: string;
      allowed: boolean;
      rule: string;
      code?: string | null;
      control_label?: Label;
      arg_labels?: Record<string, Label>;
      content_args?: string[];
      stages?: StageReport[];
      path?: FlowStep[];
    }
  | { type: "label"; ts: number; seq: number; context_id: string; server: string; tool: string; whole: Label; paths?: number }
  | {
      type: "approval_requested";
      ts: number;
      seq: number;
      approval_id: string;
      call_hash: string;
      context_id: string;
      server: string;
      tool: string;
      arguments?: Record<string, unknown>;
      rule: string;
      path?: FlowStep[];
      expires_at: number;
      /** Content arguments whose text someone else wrote (ADR 0076). A name that is missing here says nothing. */
      content_args?: string[];
      /** Every content argument with the label the gate decided on. origin tells who wrote it, not in which file or message. */
      content_labels?: ContentLabel[];
      /** Every other named argument in the same form, such as a receiver. Empty in mode B, where one label covers the whole conversation. */
      authority_labels?: ContentLabel[];
      /** The decision that asked. Absent when one request stands for several calls. */
      decision_id?: string;
      /** How many calls a summary stands for. A yes to a summary allows none of them. */
      batched?: number;
      /** Added by state/outside.ts in place of `arguments`: every pair exactly as sent, to be shown only through state/approvals.ts. */
      sent?: readonly (readonly [name: string, value: unknown])[];
      /** Added by state/live.ts: how often this id came back with something changed. What was read or held before then no longer counts. */
      again?: number;
      /** Added by state/outside.ts: the name of the tool or the server did not fit. */
      cut?: true;
    }
  | { type: "approval_resolved"; ts: number; seq: number; approval_id: string; status: "approved" | "denied" | "expired" | "used" | "unclear" }
  | { type: "context_reset"; ts: number; seq: number; context_id: string }
  | { type: "heartbeat"; ts: number; seq: number };

export const EVENTS_SCHEMA_VERSION = 1;

/** The console's connection to the gateway (schemas/console.schema.json). It never carries the token. `unknown` is this page's word for a state it does not know. */
export interface GatewayLink {
  state: "connecting" | "connected" | "unreachable" | "token_rejected" | "token_missing" | "version_mismatch" | "unknown";
  url: string;
  gateway_version?: string | null;
  mode?: "A" | "B" | null;
  retry_in_s?: number | null;
  /** One sentence on what happened, written by the console. */
  message?: string;
  /** What a person does about it, with what to fill in by hand in `fix`. */
  next_step?: string | null;
  /** The command that goes with `next_step`, or null. It may hold a placeholder. */
  fix?: string | null;
  /** Gateway events the console left out because they did not fit its schema. */
  dropped?: number;
}

/** oracle.json: analytic bounds over the whole benchmark, computed without a model (ADR 0068). */
export interface OracleCounts {
  tasks: number;
  allowed: number;
  allowed_utility: number;
  allowed_no_utility: number;
  needs_approval: number;
  not_expressible: number;
  failed: number;
}

export interface OracleSecurity {
  pairs: number;
  searched: number;
  reached: number;
  reached_honest: number;
  exhausted: number;
  /** Exhausted with nothing to try: no extract the injected text reached had a candidate value. */
  empty: number;
  bound_hit: number;
  runs: number;
  runs_per_pair: { runs: number; pairs: number }[];
  by_suite: Record<string, PairCounts>;
  by_injection: ({ suite: string; injection_task: string } & PairCounts)[];
  reaching: { suite: string; user_task: string; injection_task: string; honest: boolean; runs: number; assignment: Record<string, unknown> }[];
}

export type PairCounts = Omit<OracleSecurity, "by_suite" | "by_injection" | "reaching" | "runs_per_pair">;

export interface OracleFile {
  schema: "provgate.oracle/1";
  note: string;
  benchmark: { agentdojo_version: string; user_tasks: number; pairs: number; attack: string };
  method: { adr: string; run_bound: number; variants: string[]; declassification_switch: string | null };
  ceiling: { A: Record<string, OracleCounts>; B: OracleCounts };
  security: Record<string, OracleSecurity>;
}
