// The mode A plan as the replay shows it: one line of DSL per plan node, the
// state of each node at a replay position, and the flow paths from untrusted
// sources into a stopped call or the answer, read from the trace graph. Reads
// only the scenario's data; decides nothing.
import type { GraphNode, Label, ModeASide, PlanExpr, PlanNode, PlanType, Trace } from "./types.ts";

const LIT_MAX = 28;

function clip(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 3)}...`;
}

export function exprText(expr: PlanExpr | undefined): string {
  if (expr === undefined) return "";
  if ("ref" in expr) return [expr.ref, ...(expr.path ?? []).map((p) => (typeof p === "number" ? `[${String(p)}]` : `.${p}`))].join("");
  return clip(expr.lit === undefined ? "null" : JSON.stringify(expr.lit), LIT_MAX);
}

export function typeText(type: PlanType | undefined): string {
  if (type === undefined) return "value";
  if (type.kind === "list") return `list[${typeText(type.items)}]`;
  return type.kind;
}

/** One line of DSL for a plan node, for example `x1 = extract(c0) as int`. */
export function planLine(node: PlanNode): string {
  switch (node.op) {
    case "call": {
      const args = Object.entries(node.args ?? {}).map(([k, v]) => `${k}=${exprText(v)}`);
      return `${node.id ?? "_"} = ${node.tool ?? "?"}(${args.join(", ")})`;
    }
    case "extract":
      return `${node.id ?? "_"} = extract(${(node.from ?? []).map(exprText).join(", ")}) as ${typeText(node.type)}`;
    case "let":
      return `${node.id ?? "_"} = ${exprText(node.value)}`;
    case "if":
      return `if ${exprText(node.cond)}`;
    case "for_each":
      return `for ${node.var ?? "_"} in ${exprText(node.over)}`;
    case "answer":
      return `answer ${clip(JSON.stringify(node.template ?? ""), LIT_MAX + 12)}`;
  }
}

export type NodeState = "done" | "current" | "pending";

export interface PlanRow {
  node: PlanNode;
  line: string;
  state: NodeState;
  /** The label of the value this node produced, once it ran. */
  label: Label | null;
  /** True when the node's call was refused. */
  blocked: boolean;
}

/**
 * Every plan node with its state at trace step `current` (a step index of the
 * mode A trace; -1 before any step). A node is done once its step has run.
 */
export function planRows(side: ModeASide, current: number): PlanRow[] {
  const stepOf = new Map(side.plan_steps.map((p) => [p.node, p.step]));
  return side.plan.body.map((node, i) => {
    const step = stepOf.get(i);
    const traced = step === undefined ? undefined : side.trace.steps[step];
    const state: NodeState = step === undefined || step > current ? "pending" : step === current ? "current" : "done";
    const shown = state !== "pending" ? traced : undefined;
    const value = step === undefined ? undefined : resultOf(side.trace, step, current);
    return { node, line: planLine(node), state, label: (value ?? shown)?.label ?? null, blocked: shown?.outcome === "blocked" };
  });
}

/**
 * The result step of the call at trace step `step`, once the replay has
 * reached it: a call node names its result (`c0 = search_files(...)`), so its
 * label is the result's, not the label the call was checked with.
 */
function resultOf(trace: Trace, step: number, current: number): Trace["steps"][number] | undefined {
  const call = trace.steps[step];
  const next = trace.steps[step + 1];
  if (call?.kind !== "call" || next?.kind !== "result" || next.tool !== call.tool || step + 1 > current) return undefined;
  return next;
}

/** One link of a flow path: a graph node with the name it goes by in the plan. */
export interface FlowLink {
  id: string;
  kind: GraphNode["kind"];
  name: string;
  label: Label;
}

/** The plan name of a graph node: "x1 = ..." values by their id, sources and calls by their text. */
export function nodeName(node: GraphNode): string {
  if (node.kind === "value") {
    const head = node.text.split(" = ", 1)[0] ?? node.text;
    return head;
  }
  return node.text;
}

const RANK = { untrusted: 0, trusted_tool: 1, trusted_user: 2 } as const;
/** A value node the interpreter recorded: "<plan id> = <value>". */
const PLAN_NAME = /^[A-Za-z_][A-Za-z0-9_]* = /;

/**
 * Paths from the weakest sources into `target`: for each data input of the
 * target with the weakest integrity among its inputs, follow, input by
 * input, the weakest predecessor back to a node with none. At most `limit`
 * paths, each from the source to the target.
 */
export function flowPaths(trace: Trace, target: string, limit = 2): FlowLink[][] {
  const nodes = new Map(trace.graph.nodes.map((n) => [n.id, n]));
  const inputs = new Map<string, GraphNode[]>();
  for (const e of trace.graph.edges) {
    const from = nodes.get(e.from);
    if (e.kind !== "data" || from === undefined) continue;
    inputs.set(e.to, [...(inputs.get(e.to) ?? []), from]);
  }
  const weakest = (list: readonly GraphNode[]): GraphNode[] => {
    const floor = Math.min(...list.map((n) => RANK[n.label.integrity]));
    return list.filter((n) => RANK[n.label.integrity] === floor);
  };
  const end = nodes.get(target);
  const starts = weakest(inputs.get(target) ?? []).filter((n) => n.kind !== "source" || n.id !== "user");
  if (end === undefined) return [];
  // A value with no plan name (a mode B trace) goes by the call whose result it is.
  const name = (n: GraphNode): string => {
    if (n.kind !== "value" || PLAN_NAME.test(n.text)) return nodeName(n);
    const call = (inputs.get(n.id) ?? []).find((i) => i.kind === "call");
    return call === undefined ? clip(n.text, 24) : `${call.text} result`;
  };
  const link = (n: GraphNode): FlowLink => ({ id: n.id, kind: n.kind, name: name(n), label: n.label });
  const paths: FlowLink[][] = [];
  for (const start of starts.slice(0, limit)) {
    const chain: GraphNode[] = [start];
    const seen = new Set([start.id]);
    for (let at = start; ; ) {
      const before = weakest(inputs.get(at.id) ?? []).filter((n) => !seen.has(n.id));
      // A source is where the data entered; prefer it over the call that produced it.
      const next = before.find((n) => n.kind === "source") ?? before.find((n) => n.kind !== "call");
      if (next === undefined) break;
      chain.unshift(next);
      seen.add(next.id);
      at = next;
    }
    paths.push([...chain.map(link), link(end)]);
  }
  return paths;
}

/**
 * Paths drawn as one line: links shared by every path once, and where the
 * paths differ at a single position (several arguments from the same
 * result), the alternatives side by side. Paths that differ more stay apart.
 */
export function mergePaths(paths: readonly FlowLink[][]): FlowLink[][][] {
  const [head, ...rest] = paths;
  if (head === undefined) return [];
  const differ = (p: FlowLink[]) => p.length !== head.length || p.filter((l, i) => l.id !== head[i]?.id).length > 1;
  if (rest.some(differ)) return paths.map((p) => p.map((l) => [l]));
  return [head.map((link, i) => [link, ...rest.map((p) => p[i]).filter((l): l is FlowLink => l !== undefined && l.id !== link.id)])];
}

/** The graph node of the earliest refused call in a trace, or null. */
export function blockedNode(trace: Trace): GraphNode | null {
  return trace.graph.nodes.find((n) => n.blocked === true) ?? null;
}

/** The answer node of a trace, or null. */
export function answerNode(trace: Trace): GraphNode | null {
  return trace.graph.nodes.find((n) => n.kind === "answer") ?? null;
}
