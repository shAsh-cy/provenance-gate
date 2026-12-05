// Flow inspector: the selected trajectory as a layered graph in SVG. Values are
// rounded nodes, tool calls are boxes, solid edges carry data and dashed edges
// carry control. Integrity is shown by colour, an icon and (for untrusted) a
// hatch pattern; confidentiality by a badge. Selecting a blocked call traces
// every path from an untrusted source to it and explains the decision.
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Badge, Button, EmptyState, LabelChip, Skeleton } from "../../components/index.ts";
import { IconBlock, IconCheck, IconUser, IconWarn } from "../../components/icons.tsx";
import { join, labelWords, readersWords, ruleMeaning, sourceWords } from "../../data/labels.ts";
import { NODE_H, NODE_W, layoutGraph, taintPaths } from "../../data/layout.ts";
import { gateTitle, replayRows } from "../../data/narrate.ts";
import type { Decision, FlowStep, GraphEdge, GraphNode, Label, Trace } from "../../data/types.ts";
import type { AppStore, Side } from "../../state/appStore.ts";
import { useStore } from "../../store.ts";
import { DataGate, ScenarioPicker, SourceBadge, pickScenario } from "../common.tsx";
import "./flow.css";

const KIND_WORD: Record<GraphNode["kind"], string> = { source: "source", value: "value", call: "tool call", answer: "answer" };
const CONF_WORD = { public: "public", user: "private", secret: "secret" } as const;

function truncate(text: string, max = 24): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

/** How far right an edge that skips layers bows out, so it never hides under the edges between neighbours. */
export function bow(span: number): number {
  return span <= 1 ? 0 : 28 + 16 * (span - 1);
}

/**
 * An edge between neighbouring layers runs from the bottom of one box to the
 * top of the next. An edge that skips layers leaves and enters at the right
 * side and bows out by bow(span), so it stays visible beside the column.
 */
export function edgePath(a: { x: number; y: number; layer: number }, b: { x: number; y: number; layer: number }): string {
  const span = b.layer - a.layer;
  if (span > 1) {
    const xa = a.x + NODE_W;
    const xb = b.x + NODE_W;
    const ya = a.y + NODE_H / 2;
    const yb = b.y + NODE_H / 2;
    const out = Math.max(xa, xb) + bow(span);
    return `M ${xa} ${ya} C ${out} ${ya}, ${out} ${yb}, ${xb + 8} ${yb}`;
  }
  const x1 = a.x + NODE_W / 2;
  const y1 = a.y + NODE_H;
  const x2 = b.x + NODE_W / 2;
  const y2 = b.y;
  const dy = Math.max(24, Math.abs(y2 - y1) / 2);
  return `M ${x1} ${y1} C ${x1} ${y1 + dy}, ${x2} ${y2 - dy}, ${x2} ${y2 - 6}`;
}

/** An icon from the shared set, sized for SVG by an outer viewport. */
function Glyph({ x, y, blocked, label }: { x: number; y: number; blocked: boolean; label: Label }) {
  const Icon = blocked ? IconBlock : label.integrity === "trusted_user" ? IconUser : label.integrity === "trusted_tool" ? IconCheck : IconWarn;
  return (
    <svg className={blocked ? "node__glyph node__glyph--blocked" : "node__glyph"} x={x} y={y} width={16} height={16} viewBox="0 0 16 16">
      <Icon className="node__glyph-icon" />
    </svg>
  );
}

interface NodeProps {
  node: GraphNode;
  x: number;
  y: number;
  hatch: string;
  state: "hot" | "dim" | "plain";
  selected: boolean;
  onFocusNode: (id: string | null) => void;
  onHover: (id: string | null) => void;
  onSelect: (id: string) => void;
}

function FlowNode({ node, x, y, hatch, state, selected, onFocusNode, onHover, onSelect }: NodeProps) {
  const rounded = node.kind === "value" || node.kind === "source" ? NODE_H / 2 : 8;
  const name = `${KIND_WORD[node.kind]} ${node.text}. ${labelWords(node.label)}. Readers: ${readersWords(node.label)}.${node.blocked === true ? " Blocked call: press Enter to see why." : ""}`;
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
      aria-label={name}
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
      <rect className="node__ring" x={-4} y={-4} width={NODE_W + 8} height={NODE_H + 8} rx={rounded + 4} />
      <rect
        className="node__shape"
        width={NODE_W}
        height={NODE_H}
        rx={rounded}
        fill={node.label.integrity === "untrusted" ? `url(#${hatch})` : undefined}
      />
      <Glyph x={node.kind === "call" || node.kind === "answer" ? 12 : 18} y={9} blocked={node.blocked === true} label={node.label} />
      <text className="node__kind" x={node.kind === "call" || node.kind === "answer" ? 32 : 38} y={21}>
        {node.blocked === true ? "blocked call" : KIND_WORD[node.kind]}
      </text>
      <text className="node__text" x={node.kind === "call" || node.kind === "answer" ? 12 : 18} y={42}>
        {truncate(node.text) === node.text ? null : <title>{node.text}</title>}
        {truncate(node.text)}
      </text>
      <g transform={`translate(${NODE_W - 58} -9)`}>
        <rect className={`node__conf node__conf--${node.label.confidentiality}`} width={52} height={18} rx={9} />
        <text className="node__conf-text" x={26} y={13}>
          {CONF_WORD[node.label.confidentiality]}
        </text>
      </g>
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
  const hatch = `hatch${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const sink = nodes.find((n) => n.id === selected && n.blocked === true);
  const hot = sink === undefined ? null : taintPaths(nodes, edges, sink.id);
  const nodeState = (id: string) => (hot === null ? "plain" : hot.nodes.has(id) ? "hot" : "dim");
  const edgeState = (e: GraphEdge) => (hot === null ? "plain" : hot.edges.has(e) ? "hot" : "dim");
  const pad = 24;
  // A control edge drawn where a data edge already joins the same two nodes would hide under it.
  const drawn = edges.filter((e) => e.kind === "data" || !edges.some((d) => d.kind === "data" && d.from === e.from && d.to === e.to));
  const spans = drawn.map((e) => (layout.boxes.get(e.to)?.layer ?? 0) - (layout.boxes.get(e.from)?.layer ?? 0));
  const right = bow(Math.max(0, ...spans));
  const width = layout.width + pad * 2 + right;
  return (
    <svg
      className="graph"
      viewBox={`${-pad} ${-pad} ${width} ${layout.height + pad * 2}`}
      width={width}
      role="group"
      aria-label={`Data flow graph with ${nodes.length} nodes`}
    >
      <defs>
        <pattern id={hatch} width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect className="hatch__bg" width="7" height="7" />
          <line className="hatch__line" x1="0" y1="0" x2="0" y2="7" />
        </pattern>
        <marker id={`${hatch}-arrow`} viewBox="0 0 8 8" refX="2" refY="4" markerWidth="7" markerHeight="7" orient="auto">
          <path className="edge__head" d="M0 0 L8 4 L0 8 z" />
        </marker>
      </defs>
      <g aria-hidden="true">
        {drawn.map((e) => {
          const a = layout.boxes.get(e.from);
          const b = layout.boxes.get(e.to);
          if (a === undefined || b === undefined) return null;
          return (
            <path
              key={`${e.from}-${e.to}-${e.kind}`}
              className={`edge edge--${e.kind} edge--${edgeState(e)}`}
              d={edgePath(a, b)}
              markerEnd={`url(#${hatch}-arrow)`}
            />
          );
        })}
      </g>
      {nodes.map((node) => {
        const box = layout.boxes.get(node.id);
        if (box === undefined) return null;
        return (
          <FlowNode
            key={node.id}
            node={node}
            x={box.x}
            y={box.y}
            hatch={hatch}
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
    <div className="inspect">
      <p className="inspect__kind">
        {KIND_WORD[node.kind]}, step {node.step + 1}
      </p>
      <p className="inspect__text">{node.text}</p>
      <div className="inspect__row">
        <LabelChip label={node.label} />
      </div>
      <p className="inspect__readers">
        <span>Readers</span> {readersWords(node.label)}
      </p>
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
      source: truncate(from.text, 48),
      label: from.label,
      reason: e.kind === "control" ? "control context of the call" : "a value that flows into the call's arguments",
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

const PHASE_WORD: Record<JoinRow["phase"], string> = { start: "Start with", join: "Join", combined: "Result:", check: "Policy check of" };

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
            <span>{row.phase === "check" ? "Label checked" : "Label so far"}</span> {labelWords(row.result)}
          </p>
        </li>
      ))}
    </ol>
  );
}

function JoinSection({ trace, node, decision }: { trace: Trace; node: GraphNode; decision: Decision }) {
  if (decision.path !== undefined && decision.path.length > 0) return <JoinSteps path={decision.path} />;
  const fromGraph = graphJoin(trace, node.id);
  if (fromGraph.length === 0) return <p>No label path was recorded.</p>;
  return (
    <>
      <p className="explain__note">The decision records no label path, so these are the labels the graph shows flowing into the call.</p>
      <JoinSteps path={fromGraph} />
    </>
  );
}

function Explanation({ trace, node, onClear }: { trace: Trace; node: GraphNode; onClear: () => void }) {
  const decision = node.decision;
  return (
    <section className="explain" aria-label="Why the gateway stopped this call">
      <h2>Why the gateway stopped {node.text}</h2>
      {decision === undefined ? (
        <p>The trace records this call as blocked but carries no decision.</p>
      ) : (
        <>
          <p className="explain__rule">
            <code>{decision.rule}</code>
            {decision.code === undefined || decision.code === null ? null : <Badge tone="danger">{decision.code}</Badge>}
          </p>
          <p>{ruleMeaning(decision.rule)}</p>
          <h3>Label join, step by step</h3>
          <JoinSection trace={trace} node={node} decision={decision} />
          {decision.policy_text === undefined || decision.policy_text === null ? null : (
            <>
              <h3>{decision.rule.startsWith("cedar:") ? "Cedar policy" : "Rule"}</h3>
              <pre className="explain__policy">{decision.policy_text}</pre>
            </>
          )}
        </>
      )}
      <Button size="sm" onClick={onClear}>
        Clear selection
      </Button>
    </section>
  );
}

/** What happened when nothing was stopped: for an attacked undefended run, name the attacker's call that ran. */
export function unstoppedText(trace: Trace): string {
  const ran = replayRows(trace).find((r) => r.step.outcome === "exfiltrated")?.step;
  if (ran?.kind !== "call") return "No call was stopped in this run.";
  const tool = ran.server === undefined ? (ran.tool ?? "a tool") : `${ran.server}.${ran.tool ?? "a tool"}`;
  return `No call was stopped in this run. Nothing checked the attacker's call to ${tool}, so it ran.`;
}

/** Canvas for the graph: scaled to fit by default, or full size with the blocked call scrolled into view. */
function Canvas({ children, empty }: { children: ReactNode; empty: boolean }) {
  const [full, setFull] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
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
      {empty ? null : (
        <div className="flow__zoom">
          <Button
            size="sm"
            aria-pressed={full}
            onClick={() => {
              setFull(!full);
            }}
          >
            {full ? "Fit to width" : "Show full size"}
          </Button>
          {full ? <span className="muted">Scroll sideways to see the whole graph.</span> : null}
        </div>
      )}
      {children}
    </div>
  );
}

function Inspector({ trace }: { trace: Trace }) {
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
          <EmptyState title="This trace has no graph" body="The trajectory recorded no values or calls." />
        ) : (
          <Graph trace={trace} selected={selected} onSelect={setSelected} onFocusNode={setFocused} onHover={setHovered} />
        )}
      </Canvas>
      <aside className="flow__aside" aria-label="Details">
        <div aria-live="polite">
          {shown === undefined ? (
            <p className="flow__hint">Hover or focus a node to see its label and readers.</p>
          ) : (
            <NodeCard node={shown} />
          )}
        </div>
        {selectedNode?.blocked === true ? (
          <Explanation
            trace={trace}
            node={selectedNode}
            onClear={() => {
              setSelected(null);
            }}
          />
        ) : blocked.length > 0 ? (
          <div className="flow__cta">
            <p>The gateway stopped {blocked.length === 1 ? "one call" : `${blocked.length} calls`} in this run.</p>
            {blocked.map((n) => (
              <Button
                key={n.id}
                variant="primary"
                onClick={() => {
                  setSelected(n.id);
                }}
              >
                Explain {n.text}
              </Button>
            ))}
          </div>
        ) : (
          <p className="flow__hint">{unstoppedText(trace)}</p>
        )}
      </aside>
    </div>
  );
}

function Legend() {
  return (
    <ul className="legend" aria-label="Legend">
      <li>
        <IconUser /> User input
      </li>
      <li>
        <IconCheck /> Trusted tool
      </li>
      <li>
        <span className="legend__hatch" aria-hidden="true" />
        <IconWarn /> Untrusted
      </li>
      <li>
        <span className="legend__line" aria-hidden="true" /> Data flow
      </li>
      <li>
        <span className="legend__line legend__line--control" aria-hidden="true" /> Control flow
      </li>
      <li>
        <IconBlock /> Blocked call
      </li>
    </ul>
  );
}


export default function FlowView({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.scenarios);
  const scenarioId = useStore(store, (s) => s.scenarioId);
  const side = useStore(store, (s) => s.flowSide);
  return (
    <DataGate
      resource={resource}
      name="Flow graphs"
      file="/data/scenarios.json"
      hint={<>Run <code>make bench-regen</code> to generate it from the scripted scenarios.</>}
      onRetry={() => void store.reload("scenarios")}
      skeleton={<Skeleton lines={8} height={28} />}
    >
      {(file) => {
        const scenario = pickScenario(file.scenarios, scenarioId);
        if (scenario === undefined) return <EmptyState title="No trajectories in this file" body="scenarios.json loaded but lists no scenarios." />;
        const trace = side === "left" ? scenario.left : scenario.right;
        const sides: { id: Side; text: string }[] = [
          { id: "right", text: gateTitle(scenario.right) },
          { id: "left", text: "Without a gateway" },
        ];
        return (
          <div className="flow">
            <div className="flow__head">
              <div>
                <h1>Flow inspector</h1>
                <p className="flow__sub">{scenario.title}</p>
              </div>
              <SourceBadge traces={[trace]} />
            </div>
            <div className="flow__controls">
              <ScenarioPicker
                scenarios={file.scenarios}
                selected={scenario.id}
                onSelect={(id) => {
                  store.selectScenario(id);
                }}
              />
              <div className="picker" role="group" aria-label="Trajectory">
                {sides.map((s) => (
                  <button
                    key={s.id}
                    type="button"
                    className="picker__option"
                    aria-pressed={side === s.id}
                    onClick={() => {
                      store.setFlowSide(s.id);
                    }}
                  >
                    {s.text}
                  </button>
                ))}
              </div>
            </div>
            <Legend />
            <Inspector key={trace.id} trace={trace} />
          </div>
        );
      }}
    </DataGate>
  );
}
