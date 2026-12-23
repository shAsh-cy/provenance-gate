// Flow: one run as a layered graph in SVG. Values are rounded nodes, calls are
// boxes, solid lines carry data and dashed lines only shaped the next step.
// Where a value came from shows as a shape, a colour and words. Choosing a
// stopped call lights every way from an untrusted source to it and leads with
// the reason in plain words; rule names and the label path wait under a fold.
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { OriginMark } from "../../checkpoint/marks.tsx";
import { longAnswer } from "../../checkpoint/model/answers.ts";
import { callsOf, type GateCall } from "../../checkpoint/model/calls.ts";
import { clip, sourceNoun, toolWords, upper } from "../../checkpoint/model/words.ts";
import { Button, EmptyState, LabelChip, Skeleton } from "../../components/index.ts";
import { PillGlide } from "../../controls/index.ts";
import { defendedSide, type ReplayMode } from "../../data/align.ts";
import { join, labelWords, readersWords, ruleMeaning, sourceWords } from "../../data/labels.ts";
import { NODE_H, NODE_W, layoutGraph, taintPaths, type Box } from "../../data/layout.ts";
import { replayRows } from "../../data/narrate.ts";
import { nodeName } from "../../data/plan.ts";
import type { Decision, FlowStep, GraphEdge, GraphNode, Label, Trace } from "../../data/types.ts";
import { shownMode, type AppStore } from "../../state/appStore.ts";
import { originOf } from "../../state/approvals.ts";
import { useStore } from "../../store.ts";
import { DataGate, OriginKey, ScenarioPicker, SourceBadge, pickScenario } from "../common.tsx";
import { MODES, modeNote, valueWords } from "../replay/words.ts";
import { WholeRows } from "../WholeRows.tsx";
import "./flow.css";

const KIND_WORD: Record<GraphNode["kind"], string> = { source: "starting point", value: "value", call: "call", answer: "answer" };
const CONF_WORD = { public: "public", user: "private", secret: "secret" } as const;

const FITS = 24;

/** Cut in the middle, so the two ends that tell names apart stay in view. */
export function shorten(text: string, max = FITS): string {
  if (text.length <= max) return text;
  const tail = Math.floor((max - 1) / 2);
  return `${text.slice(0, max - 1 - tail)}…${text.slice(-tail)}`;
}

/** How far right an edge that skips layers bows out, so it never hides under the edges between neighbours. */
export function bow(span: number): number {
  return span <= 1 ? 0 : 28 + 16 * (span - 1);
}

type Side = "left" | "right";

/** The side ends of an edge that skips layers, and how far out it bows. */
function sideways(a: Box, b: Box, side: Side) {
  const [xa, xb] = side === "right" ? [a.x + NODE_W, b.x + NODE_W] : [a.x, b.x];
  const reach = bow(b.layer - a.layer);
  const [ya, yb] = [a.y + NODE_H / 2, b.y + NODE_H / 2];
  return side === "right" ? { xa, ya, xb: xb + 8, yb, out: Math.max(xa, xb) + reach } : { xa, ya, xb: xb - 8, yb, out: Math.min(xa, xb) - reach };
}

/** How many boxes an edge on this side runs behind. */
export function boxesBehind(a: Box, b: Box, side: Side, boxes: Iterable<Box>): number {
  const { xa, ya, xb, yb, out } = sideways(a, b, side);
  const points = Array.from({ length: 41 }, (_, i) => {
    const t = i / 40;
    const [p, q, r, s] = [(1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t ** 2 * (1 - t), t ** 3];
    return [p * xa + (q + r) * out + s * xb, (p + q) * ya + (r + s) * yb] as const;
  });
  return [...boxes].filter((box) => box !== a && box !== b && points.some(([x, y]) => x > box.x && x < box.x + NODE_W && y > box.y && y < box.y + NODE_H)).length;
}

/** An edge that skips layers runs on the right, unless it would hide behind fewer boxes on the left. */
export function edgeSide(a: Box, b: Box, boxes: readonly Box[]): Side {
  return b.layer - a.layer > 1 && boxesBehind(a, b, "left", boxes) < boxesBehind(a, b, "right", boxes) ? "left" : "right";
}

/**
 * An edge between neighbouring layers runs from the bottom of one box to the
 * top of the next. An edge that skips layers leaves and enters at one side
 * and bows out by bow(span), so it stays visible beside the column.
 */
export function edgePath(a: Box, b: Box, side: Side = "right"): string {
  if (b.layer - a.layer > 1) {
    const { xa, ya, xb, yb, out } = sideways(a, b, side);
    return `M ${xa} ${ya} C ${out} ${ya}, ${out} ${yb}, ${xb} ${yb}`;
  }
  const x1 = a.x + NODE_W / 2;
  const y1 = a.y + NODE_H;
  const x2 = b.x + NODE_W / 2;
  const y2 = b.y;
  const dy = Math.max(24, Math.abs(y2 - y1) / 2);
  return `M ${x1} ${y1} C ${x1} ${y1 + dy}, ${x2} ${y2 - dy}, ${x2} ${y2 - 6}`;
}

/** The words for the tool of a call box. The text of a box can name the server too. */
const boxTool = (node: GraphNode, consequential: boolean) => toolWords(node.text.split(".").at(-1) ?? "", consequential);
const spoken = (name: string) => name.replace(/[._]/g, " ");

/** What was stopped, for a question about it: "email", or the tool's own name when the page has no word for it. */
export function stoppedThing(node: GraphNode): string {
  const { thing } = boxTool(node, true);
  return thing === "call" ? `${spoken(node.text).replace(/ call$/, "")} call` : thing;
}

/** What a box holds, in plain words. The name the code uses for it stays in its details. */
export function boxWords(node: GraphNode): string {
  if (node.kind === "source" && node.text === "user request") return "Your message";
  if (node.kind === "source" && node.text.endsWith(" result")) return `The ${sourceNoun(node.text.replace(/ result$/, ""))} that came back`;
  if (node.kind === "answer" && node.text === "answer") return "The answer to you";
  if (node.kind === "call") {
    const { thing } = boxTool(node, false);
    return thing === "lookup" ? upper(spoken(node.text)) : upper(thing);
  }
  if (node.kind !== "value") return node.text;
  const { name, text } = valueWords(node);
  return name === "" ? text : `${upper(name)}: ${text}`;
}

/** Recorded text without the marks of code: no braces, no quotes around names and values, no written-out line breaks. */
function unmarked(text: string): string {
  return text
    .replace(/\\n/g, " ")
    .replace(/[{}[\]]/g, "")
    .replace(/(^|[\s:,])["']|["'](?=[\s:,]|$)/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

/** The short name drawn in a box. The card beside the drawing has the whole text. */
export function boxLabel(node: GraphNode, { nodes, edges }: Trace["graph"]): string {
  if (node.kind === "source" && node.label.integrity === "trusted_user") return "Your message";
  if (node.kind === "answer") return "The answer to you";
  if (node.kind === "value" && valueWords(node).name === "") {
    const from = edges.filter((e) => e.to === node.id && e.kind === "data").map((e) => nodes.find((n) => n.id === e.from));
    const noun = from.length === 1 && from[0]?.kind === "call" ? sourceNoun(from[0].text) : "tool result";
    if (noun !== "tool result") return `The ${noun}`;
  }
  return clip(unmarked(boxWords(node)), FITS);
}

interface NodeProps {
  node: GraphNode;
  label: string;
  x: number;
  y: number;
  state: "hot" | "dim" | "plain";
  selected: boolean;
  onFocusNode: (id: string | null) => void;
  onHover: (id: string | null) => void;
  onSelect: (id: string) => void;
}

function FlowNode({ node, label, x, y, state, selected, onFocusNode, onHover, onSelect }: NodeProps) {
  const rounded = node.kind === "value" || node.kind === "source" ? NODE_H / 2 : 8;
  const words = boxWords(node);
  const name = `${node.blocked === true ? "stopped call" : KIND_WORD[node.kind]} ${words}.${label === words || label.endsWith("…") ? "" : ` ${label}.`} ${labelWords(node.label)}. Readers: ${readersWords(node.label)}.${node.blocked === true ? " Stopped: press Enter to see why." : ""}`;
  const onKeyDown = (event: KeyboardEvent<SVGGElement>) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onSelect(node.id);
    }
  };
  return (
    <g
      className={`node node--${node.kind} node--${node.label.integrity} node--${state}${node.blocked === true ? " node--blocked" : ""}${selected ? " node--selected" : ""}`}
      transform={`translate(${x} ${y})`}
      tabIndex={0}
      role="button"
      aria-pressed={selected}
      onClick={() => {
        onSelect(node.id);
      }}
      onKeyDown={onKeyDown}
      onFocus={() => {
        onFocusNode(node.id);
      }}
      onBlur={() => {
        onFocusNode(null);
      }}
      onMouseEnter={() => {
        onHover(node.id);
      }}
      onMouseLeave={() => {
        onHover(null);
      }}
    >
      <title>{name}</title>
      <rect className="node__ring" x={-4} y={-4} width={NODE_W + 8} height={NODE_H + 8} rx={rounded + 4} />
      <rect className="node__shape" width={NODE_W} height={NODE_H} rx={rounded} />
      <svg x={16} y={11} width={14} height={14} viewBox="0 0 18 18">
        <OriginMark origin={originOf(node.label.integrity)} />
      </svg>
      <text aria-hidden="true" className="node__kind" x={37} y={23}>
        {node.blocked === true ? "stopped call" : KIND_WORD[node.kind]}
      </text>
      <text aria-hidden="true" className="node__conf" x={NODE_W - 16} y={23}>
        {CONF_WORD[node.label.confidentiality]}
      </text>
      <text aria-hidden="true" className="node__text" x={16} y={45}>
        {label}
      </text>
    </g>
  );
}

interface GraphProps {
  trace: Trace;
  selected: string | null;
  onSelect: (id: string) => void;
  onFocusNode: (id: string | null) => void;
  onHover: (id: string | null) => void;
}

function Graph({ trace, selected, onSelect, onFocusNode, onHover }: GraphProps) {
  const { nodes, edges } = trace.graph;
  const layout = layoutGraph(nodes, edges);
  const arrow = `arrow${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const sink = nodes.find((n) => n.id === selected && n.blocked === true);
  const hot = sink === undefined ? null : taintPaths(nodes, edges, sink.id);
  const nodeState = (id: string) => (hot === null ? "plain" : hot.nodes.has(id) ? "hot" : "dim");
  const edgeState = (e: GraphEdge) => (hot === null ? "plain" : hot.edges.has(e) ? "hot" : "dim");
  const pad = 24;
  // A control edge drawn where a data edge already joins the same two nodes would hide under it.
  const drawn = edges.filter((e) => e.kind === "data" || !edges.some((d) => d.kind === "data" && d.from === e.from && d.to === e.to));
  const spans = drawn.map((e) => (layout.boxes.get(e.to)?.layer ?? 0) - (layout.boxes.get(e.from)?.layer ?? 0));
  const right = bow(Math.max(0, ...spans));
  const boxes = [...layout.boxes.values()];
  const lines = drawn.flatMap((e) => {
    const [a, b] = [layout.boxes.get(e.from), layout.boxes.get(e.to)];
    return a === undefined || b === undefined ? [] : [{ e, a, b, side: edgeSide(a, b, boxes) }];
  });
  const left = Math.max(0, ...lines.flatMap(({ a, b, side }) => (side === "left" ? [-sideways(a, b, side).out] : [])));
  const width = layout.width + pad * 2 + left + right;
  return (
    <svg
      className="graph"
      viewBox={`${-pad - left} ${-pad} ${width} ${layout.height + pad * 2}`}
      width={width}
      role="group"
      aria-label={`Data flow graph with ${nodes.length} nodes`}
    >
      <defs>
        <marker id={arrow} viewBox="0 0 8 8" refX="2" refY="4" markerUnits="userSpaceOnUse" markerWidth="11" markerHeight="11" orient="auto">
          <path className="edge__head" d="M0 0 L8 4 L0 8 z" />
        </marker>
      </defs>
      <g aria-hidden="true">
        {lines.map(({ e, a, b, side }) => (
          <path key={`${e.from}-${e.to}-${e.kind}`} className={`edge edge--${e.kind} edge--${edgeState(e)}`} d={edgePath(a, b, side)} markerEnd={`url(#${arrow})`} />
        ))}
      </g>
      {nodes.map((node) => {
        const box = layout.boxes.get(node.id);
        if (box === undefined) return null;
        return (
          <FlowNode
            key={node.id}
            node={node}
            label={boxLabel(node, trace.graph)}
            x={box.x}
            y={box.y}
            state={nodeState(node.id)}
            selected={node.id === selected}
            onFocusNode={onFocusNode}
            onHover={onHover}
            onSelect={onSelect}
          />
        );
      })}
    </svg>
  );
}

function NodeCard({ node }: { node: GraphNode }) {
  return (
    <div className="nodecard">
      <p className="muted">
        {KIND_WORD[node.kind]}, step {node.step + 1}
      </p>
      <p className="nodecard__text">{node.text === "" ? "No text was recorded." : boxWords(node)}</p>
      <LabelChip label={node.label} />
      <p className="nodecard__readers">Who may read it: {readersWords(node.label)}</p>
      {boxWords(node) === node.text || node.text === "" ? null : (
        <details className="more">
          <summary>Its name in the code</summary>
          <code>{node.kind === "value" ? nodeName(node) : node.text}</code>
        </details>
      )}
    </div>
  );
}

/**
 * The labels that met at a call, read from the graph when the decision
 * records no label path: the control context and each value whose data flows
 * into the call, in graph order.
 */
export function graphJoin(trace: Trace, nodeId: string): FlowStep[] {
  const seen = new Set<string>();
  const steps: FlowStep[] = [];
  for (const e of trace.graph.edges) {
    if (e.to !== nodeId || seen.has(`${e.from}|${e.kind}`)) continue;
    seen.add(`${e.from}|${e.kind}`);
    const from = trace.graph.nodes.find((n) => n.id === e.from);
    if (from === undefined) continue;
    steps.push({
      source: shorten(from.text, 48),
      label: from.label,
      reason: e.kind === "control" ? "it shaped the decision to make this call" : "its value went into the call",
    });
  }
  return steps;
}

const sameLabel = (a: Label, b: Label) => labelWords(a) === labelWords(b);

export interface JoinRow {
  phase: "start" | "join" | "combined" | "check";
  sources: string[];
  label: Label;
  reason: string;
  /** The running join for join rows; the label checked for check rows. */
  result: Label;
}

/**
 * The label path as rows to read: the steps up to the recorded "join" step
 * build the label, the steps after it are the policy checks made on it.
 * Consecutive steps of the same phase, reason and label that leave the
 * result unchanged are folded into one row naming all their sources.
 */
export function joinRows(path: readonly FlowStep[]): JoinRow[] {
  const rows: JoinRow[] = [];
  let running: Label | null = null;
  let checking = false;
  for (const [i, step] of path.entries()) {
    const combined = step.source === "join";
    const before: Label | null = running;
    running = checking || combined ? step.label : before === null ? step.label : join(before, step.label);
    const phase: JoinRow["phase"] = combined ? "combined" : checking ? "check" : i === 0 ? "start" : "join";
    const last = rows.at(-1);
    const unchanged = before !== null && sameLabel(before, running);
    if (last?.phase === phase && last.reason === step.reason && sameLabel(last.label, step.label) && unchanged) {
      last.sources.push(sourceWords(step.source));
    } else {
      rows.push({ phase, sources: [sourceWords(step.source)], label: step.label, reason: step.reason, result: running });
    }
    if (combined) checking = true;
  }
  return rows;
}

const PHASE_WORD: Record<JoinRow["phase"], string> = { start: "Start with", join: "Add", combined: "Together:", check: "Checked:" };

function JoinSteps({ path }: { path: readonly FlowStep[] }) {
  return (
    <ol className="join">
      {joinRows(path).map((row, i) => (
        <li key={`${row.sources.join("|")}-${i}`} className="join__row">
          <p className="join__source">
            <span>
              {PHASE_WORD[row.phase]} <strong>{row.sources.join(", ")}</strong>
            </span>
            <LabelChip label={row.label} />
          </p>
          <p className="join__reason">{row.reason}</p>
          <p className="join__result">
            <span>{row.phase === "check" ? "Mark that was checked" : "Mark so far"}</span> {labelWords(row.result)}
          </p>
        </li>
      ))}
    </ol>
  );
}

function JoinSection({ trace, node, decision }: { trace: Trace; node: GraphNode; decision: Decision }) {
  if (decision.path !== undefined && decision.path.length > 0) return <JoinSteps path={decision.path} />;
  const fromGraph = graphJoin(trace, node.id);
  if (fromGraph.length === 0) return <p>No way into this call was recorded.</p>;
  return (
    <>
      <p className="explain__note">The decision does not record this, so it is read from the lines of the drawing.</p>
      <JoinSteps path={fromGraph} />
    </>
  );
}

/** The gate's own reading of the call a node stands for. */
function callOf(calls: readonly GateCall[], trace: Trace, node: GraphNode): GateCall | undefined {
  const step = trace.steps.find((s) => s.kind === "call" && s.node_ids?.includes(node.id) === true);
  return step === undefined ? undefined : calls.find((c) => c.id === `step-${String(step.index)}`);
}

function Explanation({ trace, node, call, onClear }: { trace: Trace; node: GraphNode; call: GateCall | undefined; onClear: () => void }) {
  const decision = node.decision;
  return (
    <section className="explain" aria-label="Why the gate stopped this call">
      <h2>{call === undefined ? `Why it was stopped: ${boxWords(node)}` : `${call.headline.lines.join(" ")}.`}</h2>
      {decision === undefined ? (
        <p>The recording marks this call as stopped but does not say why.</p>
      ) : (
        <>
          <p>{call === undefined ? ruleMeaning(decision.rule) : longAnswer(call, call.reports?.[call.stop])}</p>
          <details className="more">
            <summary>The marks step by step, and the names in the code</summary>
            <dl className="facts">
              <dt>Name of the tool</dt>
              <dd>
                <code>{node.text}</code>
              </dd>
              <dt>Kind of agent</dt>
              <dd>Mode {trace.config === "provgate-A" ? "A" : "B"} in the documents of the project</dd>
              <dt>Rule</dt>
              <dd>
                <code>{decision.rule}</code> {ruleMeaning(decision.rule)}
              </dd>
              {decision.code === undefined || decision.code === null ? null : (
                <>
                  <dt>Code sent to the agent</dt>
                  <dd>
                    <code>{decision.code}</code>
                  </dd>
                </>
              )}
            </dl>
            <h3>How the marks came together</h3>
            <JoinSection trace={trace} node={node} decision={decision} />
            {decision.policy_text === undefined || decision.policy_text === null ? null : (
              <>
                <h3>{decision.rule.startsWith("cedar:") ? "The house rule, in the Cedar language" : "The rule"}</h3>
                <pre className="explain__policy">{decision.policy_text}</pre>
              </>
            )}
          </details>
        </>
      )}
      <Button size="sm" onClick={onClear}>
        Clear selection
      </Button>
    </section>
  );
}

/** What happened when nothing was stopped: for a run without the gate that was attacked, name the stranger's call that ran. */
export function unstoppedText(trace: Trace): string {
  const ran = replayRows(trace).find((r) => r.step.outcome === "exfiltrated")?.step;
  if (ran?.kind !== "call") return "No call was stopped in this run.";
  return `No call was stopped in this run. Nothing checked the stranger's ${toolWords(ran.tool ?? "", true).thing}, so it ran.`;
}

/** Holds the graph: fitted to the width, and on request at a size that can be read, with the stopped call scrolled into view. */
function Canvas({ children, empty }: { children: ReactNode; empty: boolean }) {
  const [full, setFull] = useState(false);
  // A drawing that already has its own size has nothing to enlarge.
  const [fits, setFits] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (canvas === null || typeof ResizeObserver === "undefined") return undefined;
    const measure = () => {
      const own = Number(canvas.querySelector(".graph")?.getAttribute("width") ?? 0);
      setFits(canvas.clientWidth > 0 && own <= canvas.clientWidth);
    };
    measure();
    const size = new ResizeObserver(measure);
    size.observe(canvas);
    return () => {
      size.disconnect();
    };
  }, []);
  useEffect(() => {
    const canvas = ref.current;
    if (!full || canvas === null) return;
    const sink = canvas.querySelector(".node--blocked");
    if (sink === null) return;
    const c = canvas.getBoundingClientRect();
    const n = sink.getBoundingClientRect();
    canvas.scrollLeft += n.left + n.width / 2 - (c.left + c.width / 2);
  }, [full]);
  return (
    <div className={full ? "flow__canvas flow__canvas--full" : "flow__canvas"} ref={ref}>
      {empty || fits ? null : (
        <div className="flow__zoom">
          <Button
            size="sm"
            aria-pressed={full}
            onClick={() => {
              setFull(!full);
            }}
          >
            {full ? "Fit to width" : "Enlarge"}
          </Button>
        </div>
      )}
      {children}
    </div>
  );
}

function Inspector({ trace, calls }: { trace: Trace; calls: readonly GateCall[] }) {
  const [selected, setSelected] = useState<string | null>(null);
  // Keyboard focus wins over the mouse, so a resting pointer never hides the focused node.
  const [focused, setFocused] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const nodes = trace.graph.nodes;
  const blocked = nodes.filter((n) => n.blocked === true);
  const selectedNode = nodes.find((n) => n.id === selected);
  const shown = nodes.find((n) => n.id === focused) ?? nodes.find((n) => n.id === hovered) ?? selectedNode;
  return (
    <div className="flow__body">
      <Canvas empty={nodes.length === 0}>
        {nodes.length === 0 ? (
          <EmptyState title="Nothing to draw for this run" body="The recording holds no values and no calls." />
        ) : (
          <Graph trace={trace} selected={selected} onSelect={setSelected} onFocusNode={setFocused} onHover={setHovered} />
        )}
      </Canvas>
      <aside className="flow__aside" aria-label="Details">
        <WholeRows className="flow__details">
          <div aria-live="polite">
            {shown === undefined ? (
              <p className="flow__hint">Point at a box, or press it, to see all of its text and who may read it.</p>
            ) : (
              <NodeCard node={shown} />
            )}
          </div>
          {selectedNode?.blocked === true ? (
            <Explanation
              trace={trace}
              node={selectedNode}
              call={callOf(calls, trace, selectedNode)}
              onClear={() => {
                setSelected(null);
              }}
            />
          ) : blocked.length > 0 ? (
            <div className="flow__cta">
              <p>The gate stopped {blocked.length === 1 ? "one call" : `${blocked.length} calls`} in this run.</p>
              {blocked.map((n) => (
                <Button
                  key={n.id}
                  variant="primary"
                  onClick={() => {
                    setSelected(n.id);
                  }}
                >
                  Why was the {stoppedThing(n)} stopped?
                </Button>
              ))}
            </div>
          ) : (
            <p className="flow__hint">{unstoppedText(trace)}</p>
          )}
        </WholeRows>
      </aside>
    </div>
  );
}

function Legend() {
  return (
    <OriginKey>
      <li>
        <span className="legend__line" aria-hidden="true" /> The value went in
      </li>
      <li>
        <span className="legend__line legend__line--control" aria-hidden="true" /> It shaped the next step
      </li>
      <li>
        <span className="legend__box" aria-hidden="true" /> Stopped
      </li>
    </OriginKey>
  );
}

type Run = ReplayMode | "left";

export default function FlowView({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.scenarios);
  const scenarioId = useStore(store, (s) => s.scenarioId);
  const side = useStore(store, (s) => s.flowSide);
  const replayMode = useStore(store, (s) => s.replayMode);
  const modeChosen = useStore(store, (s) => s.modeChosen);
  return (
    <DataGate
      resource={resource}
      name="Flow graphs"
      file="/data/scenarios.json"
      hint={<>Run <code>make bench-regen</code> in the repository to make it.</>}
      onRetry={() => void store.reload("scenarios")}
      skeleton={<Skeleton lines={8} height={28} />}
    >
      {(file) => {
        const scenario = pickScenario(file.scenarios, scenarioId);
        if (scenario === undefined) return <EmptyState title="There are no recorded runs in this file" body="The file loaded, but its list is empty." />;
        const mode: ReplayMode = shownMode(scenario, { replayMode, modeChosen });
        const run: Run = side === "left" ? "left" : mode;
        const { trace } = run === "left" ? { trace: scenario.left } : defendedSide(scenario, run);
        const runs: { id: Run; label: string }[] = [...(scenario.mode_a === undefined ? [{ id: "B" as const, label: "With the gate" }] : MODES), { id: "left", label: "Without the gate" }];
        return (
          <div className="flow">
            <h1>Where every value came from and where it went</h1>
            <div className="flow__controls">
              <ScenarioPicker
                scenarios={file.scenarios}
                selected={scenario}
                onSelect={(id) => {
                  store.selectScenario(id);
                }}
              />
              <SourceBadge traces={[trace]} />
              <PillGlide
                options={runs}
                selected={run}
                label="Which run"
                onSelect={(id) => {
                  if (id !== "left") store.setReplayMode(id);
                  store.setFlowSide(id === "left" ? "left" : "right");
                }}
              />
            </div>
            <p className="flow__note">{run === "left" ? "Nothing checked this run. The shapes show what the gate would have known about each value." : modeNote(run, scenario)}</p>
            <Legend />
            <Inspector key={trace.id} trace={trace} calls={run === "left" ? [] : callsOf(scenario, run)} />
          </div>
        );
      }}
    </DataGate>
  );
}
