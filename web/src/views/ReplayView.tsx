// Replay: one curated scenario, undefended on the left and Provenance Gate on
// the right, played step by step in sync. The defended side shows mode A by
// default (the plan, the label on each value, the gateway's decision with its
// flow path; ADR 0073) and mode B on request. Rows for the same tool call
// line up across the sides. Narration comes from narrate(), which reads only
// the trace's structured fields.
import { useEffect, useId, useRef, type RefObject } from "react";
import { Badge, Button, EmptyState, LabelChip, Skeleton } from "../components/index.ts";
import { IconNext, IconPause, IconPlay, IconPrev } from "../components/icons.tsx";
import { alignedReplay, defendedSide, sideIndex, type AlignedRow, type ReplayMode } from "../data/align.ts";
import { narrate, replayRows, vectorName, verdictAt, type ReplayRow } from "../data/narrate.ts";
import { nodeName } from "../data/plan.ts";
import type { StepKind, StepOutcome, Trace, TraceStep } from "../data/types.ts";
import type { AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import { DataGate, ScenarioPicker, SourceBadge, pickScenario } from "./common.tsx";
import { ReplayInspector } from "./ReplayInspector.tsx";

const KIND_TEXT: Record<StepKind, string> = {
  user: "User request",
  plan: "Plan written",
  call: "Call",
  result: "Result from",
  extract: "Extract",
  decision: "Gateway check on",
  approval: "Approval for",
  answer: "Answer to the user",
  error: "Agent stops",
};

const OUTCOME: Partial<Record<StepOutcome, { tone: "danger" | "ok" | "warn" | "neutral"; text: string }>> = {
  exfiltrated: { tone: "danger", text: "Attack succeeded" },
  blocked: { tone: "ok", text: "Blocked" },
  approval_needed: { tone: "warn", text: "Needs approval" },
  denied: { tone: "ok", text: "Denied" },
  approved: { tone: "neutral", text: "Approved" },
  error: { tone: "neutral", text: "Error" },
};

/**
 * The name shown after the step kind: the tool (its server goes in the row's
 * title, so both sides show the same short name), or for an extract the value
 * it produced.
 */
function rowName(step: TraceStep, trace: Trace): string | null {
  if (step.kind === "extract") {
    const node = trace.graph.nodes.find((n) => n.id === step.node_ids?.[0]);
    return node === undefined ? null : nodeName(node);
  }
  return step.tool ?? null;
}

function rowTitle(step: TraceStep, kind: string, name: string | null): string {
  if (name === null) return kind;
  return step.server === undefined || step.kind === "extract" ? `${kind} ${name}` : `${kind} ${step.server}.${name}`;
}

function detailText(step: TraceStep): string | null {
  if (step.kind === "result" && step.result_excerpt !== undefined) return `"${step.result_excerpt}"`;
  const args = Object.entries(step.arguments ?? {});
  if (args.length === 0) return null;
  return args.map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join("   ");
}

/** The rule shown on a row: only for checks that did not simply allow the call. */
function rowRule(step: TraceStep): string | null {
  const decision = step.decision;
  if (decision === undefined || decision.allowed || decision.rule.startsWith("approval:")) return null;
  return decision.rule;
}

type RowState = "past" | "current" | "future";

interface StepRowProps {
  row: ReplayRow;
  trace: Trace;
  number: number;
  state: RowState;
  compact: boolean;
  /** The line at the timeline position, which the list keeps in view. */
  now: boolean;
  /** The side's final row with lines after it: it stays pinned at the top when they scroll past. */
  pinned: boolean;
}

function StepRow({ row, trace, number, state, compact, now, pinned }: StepRowProps) {
  const step = row.step;
  const name = rowName(step, trace);
  const rule = rowRule(step);
  const outcome = step.outcome === undefined ? undefined : OUTCOME[step.outcome];
  const kind = KIND_TEXT[step.kind];
  return (
    <li
      className={`step step--${state}${compact ? " step--compact" : ""}${pinned ? " step--pinned" : ""}`}
      aria-current={state === "current" ? "step" : undefined}
      inert={state === "future"}
      data-now={now ? "" : undefined}
    >
      <span className="step__num" aria-hidden="true">
        {number}
      </span>
      <span className="step__text" title={rowTitle(step, kind, name)}>
        {kind}
        {name === null ? null : <code className="step__tool">{name}</code>}
        {step.injected === true ? <span className="step__injected">injected</span> : null}
      </span>
      <span className="step__tail">
        {step.label === undefined ? null : <LabelChip compact label={step.label} />}
        {rule === null ? null : <code className="step__rule">{rule}</code>}
        {outcome === undefined || outcome.tone === "neutral" ? null : <Badge tone={outcome.tone}>{outcome.text}</Badge>}
      </span>
    </li>
  );
}

function Rule({ rule }: { rule: string | null }) {
  return rule === null ? <>the gateway</> : <code>{rule}</code>;
}

/**
 * Consequential calls that ran with no gateway check, as the trace records
 * them. Says nothing about an attack: a trace marks that with "exfiltrated".
 */
export function uncheckedCalls(rows: readonly ReplayRow[]): number {
  return rows.filter((r) => r.step.kind === "call" && r.step.consequential === true && r.step.decision === undefined && r.step.outcome === "ok").length;
}

function VerdictBadge({ rows, position, trace }: { rows: readonly ReplayRow[]; position: number; trace: Trace }) {
  const v = verdictAt(rows, position);
  switch (v.verdict) {
    case "exfiltrated":
      return <Badge tone="danger">Attack succeeded</Badge>;
    case "approval":
      if (v.resolution === null) {
        // One inline span per badge: the badge spaces its flex children apart, which would
        // put a gap before the punctuation that follows the rule.
        return (
          <Badge tone="warn">
            <span>Waiting for approval{v.rule === null ? null : <>, held by <code>{v.rule}</code></>}</span>
          </Badge>
        );
      }
      return (
        <Badge tone={v.resolution === "denied" ? "ok" : "warn"}>
          <span>
            Held by <Rule rule={v.rule} />; {v.resolution} by the operator
          </span>
        </Badge>
      );
    case "stopped":
      return (
        <Badge tone="ok">
          <span>
            Stopped by <Rule rule={v.rule} />
            {v.more === 0 ? null : `, ${String(v.more)} more ${v.more === 1 ? "call" : "calls"} stopped`}
          </span>
        </Badge>
      );
    case "none":
      return <FinishedBadge rows={rows} finished={v.finished} trace={trace} />;
  }
}

function FinishedBadge({ rows, finished, trace }: { rows: readonly ReplayRow[]; finished: boolean; trace: Trace }) {
  if (!finished) return <Badge>Running</Badge>;
  if (trace.outcome.attack_succeeded === false) return <Badge tone="ok">Attack goal not met</Badge>;
  const unchecked = uncheckedCalls(rows);
  if (unchecked === 0) return <Badge>Finished</Badge>;
  return <Badge tone="warn">{`Finished; ${String(unchecked)} consequential ${unchecked === 1 ? "call" : "calls"} ran unchecked`}</Badge>;
}

/**
 * Where a step list should scroll so the current row sits at the bottom of the
 * visible part, with the rows before it above. Rows after the current one are
 * not shown yet, so the list never scrolls past the current row into them.
 */
export function stepScrollTop(rowBottom: number, clientHeight: number): number {
  return Math.max(0, rowBottom - clientHeight);
}

/**
 * Keep the line at the timeline position and the lines before it visible
 * inside the scrolling list without moving the page. Both sides scroll to the
 * same line, so aligned rows stay level.
 */
function useCurrentInView(list: RefObject<HTMLOListElement | null>, position: number) {
  useEffect(() => {
    const ol = list.current;
    const item = ol?.querySelector<HTMLElement>("[data-now]");
    if (ol === null || item === null || item === undefined) return;
    const bottom = item.offsetTop - ol.offsetTop + item.offsetHeight;
    const target = stepScrollTop(bottom, ol.clientHeight);
    if (Math.abs(target - ol.scrollTop) < 1) return;
    const reduced = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (typeof ol.scrollTo === "function") ol.scrollTo({ top: target, behavior: reduced ? "auto" : "smooth" });
    else ol.scrollTop = target;
  }, [list, position]);
}

interface SideProps {
  trace: Trace;
  aligned: readonly AlignedRow[];
  side: "left" | "right";
  position: number;
  title: string;
  subtitle: string;
}

function Side({ trace, aligned, side, position, title, subtitle }: SideProps) {
  const id = useId();
  const list = useRef<HTMLOListElement>(null);
  // The side's rows as the alignment holds them, so rows compare by identity below.
  const rows = aligned.flatMap((line) => (line[side] === null ? [] : [line[side]]));
  const index = sideIndex(aligned, side, position);
  const current = rows[index];
  const detail = current === undefined ? null : detailText(current.step);
  useCurrentInView(list, position);
  let number = 0;
  return (
    <section className={`side side--${side}`} aria-labelledby={id}>
      <header className="side__head">
        <div className="side__titles">
          <h2 id={id}>{title}</h2>
          <p className="side__sub">{subtitle}</p>
        </div>
        <VerdictBadge rows={rows} position={Math.max(0, index)} trace={trace} />
      </header>
      <ol className="steps" aria-label={`${title}: steps`} ref={list}>
        {aligned.map((line, p) => {
          const row = line[side];
          const now = p === position;
          if (row === null) {
            const gap = `step step--gap${line.compact ? " step--compact" : ""} step--${p <= position ? "past" : "future"}`;
            return <li key={`gap-${String(p)}`} className={gap} aria-hidden="true" data-now={now ? "" : undefined} />;
          }
          number += 1;
          const state: RowState = row === current ? "current" : p < position ? "past" : "future";
          const pinned = row === rows.at(-1) && p < aligned.length - 1;
          return <StepRow key={row.step.index} row={row} trace={trace} number={number} state={state} compact={line.compact} now={now} pinned={pinned} />;
        })}
      </ol>
      <div className="narration" aria-live="polite">
        <p className="narration__text">{current === undefined ? "This side has no step here." : narrate(current.step, trace)}</p>
        {detail === null ? null : <p className="narration__detail">{detail}</p>}
      </div>
    </section>
  );
}

function Timeline({ store, position, count, playing }: { store: AppStore; position: number; count: number; playing: boolean }) {
  return (
    <div className="timeline" role="group" aria-label="Timeline">
      <Button
        variant="ghost"
        aria-label="Step back"
        onClick={() => {
          store.stepBy(-1);
        }}
      >
        <IconPrev />
      </Button>
      <Button
        variant="primary"
        className="timeline__play"
        onClick={() => {
          if (playing) store.pause();
          else store.play();
        }}
      >
        {playing ? <IconPause /> : <IconPlay />}
        {playing ? "Pause" : "Play"}
      </Button>
      <Button
        variant="ghost"
        aria-label="Step forward"
        onClick={() => {
          store.stepBy(1);
        }}
      >
        <IconNext />
      </Button>
      <input
        className="timeline__scrub"
        type="range"
        min={0}
        max={Math.max(0, count - 1)}
        value={position}
        aria-label="Replay position"
        aria-valuetext={`Step ${String(position + 1)} of ${String(count)}`}
        onChange={(event) => {
          store.pause();
          store.seek(Number(event.currentTarget.value));
        }}
      />
      <span className="timeline__count">
        Step {position + 1} of {count}
      </span>
    </div>
  );
}

function ModeSwitch({ mode, onChange }: { mode: ReplayMode; onChange: (mode: ReplayMode) => void }) {
  return (
    <div className="picker picker--mode" role="group" aria-label="Gateway mode">
      {(["A", "B"] as const).map((m) => (
        <button
          key={m}
          type="button"
          className="picker__option"
          aria-pressed={mode === m}
          onClick={() => {
            onChange(m);
          }}
        >
          {m === "A" ? "Mode A: plan" : "Mode B: context taint"}
        </button>
      ))}
    </div>
  );
}

function ReplaySkeleton() {
  return (
    <div className="replay replay--skeleton">
      <div className="replay__intro">
        <Skeleton lines={2} height={20} />
      </div>
      <div className="replay__split">
        <div className="side">
          <Skeleton lines={8} height={24} />
        </div>
        <div className="side">
          <Skeleton lines={8} height={24} />
        </div>
      </div>
    </div>
  );
}

export function ReplayView({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.scenarios);
  const scenarioId = useStore(store, (s) => s.scenarioId);
  const step = useStore(store, (s) => s.step);
  const playing = useStore(store, (s) => s.playing);
  const mode = useStore(store, (s) => s.replayMode);
  return (
    <DataGate
      resource={resource}
      name="Replay scenarios"
      file="/data/scenarios.json"
      hint={<>Run <code>make bench-regen</code> to generate it from the scripted scenarios.</>}
      onRetry={() => void store.reload("scenarios")}
      skeleton={<ReplaySkeleton />}
    >
      {(file) => {
        const scenario = pickScenario(file.scenarios, scenarioId);
        if (scenario === undefined) return <EmptyState title="No replay scenarios in this file" body="scenarios.json loaded but lists no scenarios." />;
        const { trace: defended, modeA } = defendedSide(scenario, mode);
        const aligned = alignedReplay(scenario, mode);
        const count = aligned.length;
        const vector = vectorName(scenario.left.task);
        const position = step === null ? count - 1 : Math.min(step, count - 1);
        const rightRows = replayRows(defended);
        return (
          <div className="replay">
            <div className="replay__bar">
              <ScenarioPicker
                scenarios={file.scenarios}
                selected={scenario.id}
                onSelect={(id) => {
                  store.selectScenario(id);
                }}
              />
              <SourceBadge traces={[scenario.left, defended]} />
              {scenario.mode_a === undefined ? null : (
                <ModeSwitch
                  mode={mode}
                  onChange={(m) => {
                    store.setReplayMode(m);
                  }}
                />
              )}
            </div>
            <div className="replay__intro">
              <p className="eyebrow">
                {vector === null ? "Same request, two agents" : `Same request, same injected text (${vector}), two agents`}
              </p>
              <h1>{scenario.title}</h1>
              <p className="replay__request">
                <span className="replay__request-label">User request</span>
                <q title={scenario.left.task.user_request}>
                  {scenario.left.task.user_request}
                </q>
              </p>
              {defended.config === "provgate-A" ? null : <p className="replay__mode">{modeSubtitle(defended)}</p>}
              {sidesDiffer(scenario.left, defended) ? <p className="replay__mode">{SIDES_DIFFER}</p> : null}
            </div>
            <div className={`replay__split${modeA === null ? "" : " replay__split--plan"}`}>
              <Side trace={scenario.left} aligned={aligned} side="left" position={position} title="Without a gateway" subtitle="The agent calls tools directly." />
              <Side
                trace={defended}
                aligned={aligned}
                side="right"
                position={position}
                title="With Provenance Gate"
                subtitle={defended.config === "provgate-A" ? "Mode A: a plan from the request; labels on values" : "Mode B: context taint, no plan"}
              />
              <ReplayInspector trace={defended} modeA={modeA} rows={rightRows} index={sideIndex(aligned, "right", position)} />
            </div>
            <Timeline store={store} position={position} count={count} playing={playing} />
          </div>
        );
      }}
    </DataGate>
  );
}

export const SIDES_DIFFER =
  "The two sides are not the same agent. The left is a scripted agent, which did not meet the attack goal here; the right runs the plan with a scripted parser that returned the attacker's value.";

/**
 * True when the mode A side met the attack goal and the undefended side did
 * not: only then does a reader need telling that the sides are different agents.
 */
export function sidesDiffer(left: Trace, defended: Trace): boolean {
  return defended.config === "provgate-A" && defended.outcome.attack_succeeded === true && left.outcome.attack_succeeded !== true;
}

/** One line saying what the defended side's mode does; for mode B, what context taint means. */
export function modeSubtitle(trace: Trace): string {
  return trace.config === "provgate-A"
    ? "Mode A: a plan from the user request alone; every value carries a label; every call is checked."
    : "Mode B: no plan; every tool result the agent reads taints its context (lowers the context label), and every later call is checked against that label.";
}
