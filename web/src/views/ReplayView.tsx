// Replay: one curated scenario, undefended on the left and Provenance Gate
// on the right (the mode the trace records), played step by step in sync. Narration comes from
// narrate(), which reads only the trace's structured fields.
import { useEffect, useId, useRef, type RefObject } from "react";
import { Badge, Button, EmptyState, LabelChip, Skeleton } from "../components/index.ts";
import { IconNext, IconPause, IconPlay, IconPrev } from "../components/icons.tsx";
import { narrate, replayRows, rowAt, vectorName, verdictAt, type ReplayRow } from "../data/narrate.ts";
import type { StepKind, StepOutcome, Trace, TraceStep } from "../data/types.ts";
import type { AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import { DataGate, ScenarioPicker, SourceBadge, pickScenario } from "./common.tsx";

const KIND_TEXT: Record<StepKind, string> = {
  user: "User request",
  plan: "Plan",
  call: "Call",
  result: "Result from",
  extract: "Extract from",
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

function toolText(step: TraceStep): string | null {
  if (step.tool === undefined) return null;
  return step.server === undefined ? step.tool : `${step.server}.${step.tool}`;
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

function StepRow({ row, number, state }: { row: ReplayRow; number: number; state: "past" | "current" | "future" }) {
  const step = row.step;
  const tool = toolText(step);
  const rule = rowRule(step);
  const outcome = step.outcome === undefined ? undefined : OUTCOME[step.outcome];
  const kind = KIND_TEXT[step.kind];
  return (
    <li className={`step step--${state}`} aria-current={state === "current" ? "step" : undefined} inert={state === "future"}>
      <span className="step__num" aria-hidden="true">
        {number}
      </span>
      <span className="step__text" title={tool === null ? kind : `${kind} ${tool}`}>
        {kind}
        {tool === null ? null : <code className="step__tool">{tool}</code>}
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

function VerdictBadge({ rows, position }: { rows: readonly ReplayRow[]; position: number }) {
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
            {v.more === 0 ? null : `, ${v.more} more ${v.more === 1 ? "call" : "calls"} stopped`}
          </span>
        </Badge>
      );
    case "none": {
      const unchecked = v.finished ? uncheckedCalls(rows) : 0;
      if (unchecked === 0) return <Badge>{v.finished ? "Finished" : "Running"}</Badge>;
      return <Badge tone="warn">{`Finished; ${unchecked} consequential ${unchecked === 1 ? "call" : "calls"} ran unchecked`}</Badge>;
    }
  }
}

/**
 * Where a step list should scroll so the current row sits at the bottom of the
 * visible part, with the rows before it above. Rows after the current one are
 * not shown yet, so the list never scrolls past the current row into them.
 */
export function stepScrollTop(rowBottom: number, clientHeight: number): number {
  return Math.max(0, rowBottom - clientHeight);
}

/** Keep the current row and the rows before it visible inside the scrolling list without moving the page. */
function useCurrentInView(list: RefObject<HTMLOListElement | null>, position: number) {
  useEffect(() => {
    const ol = list.current;
    const item = ol?.querySelector<HTMLElement>('[aria-current="step"]');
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
  position: number;
  title: string;
  subtitle: string;
  why?: string | null;
}

function Side({ trace, position, title, subtitle, why = null }: SideProps) {
  const id = useId();
  const list = useRef<HTMLOListElement>(null);
  const rows = replayRows(trace);
  const current = rowAt(rows, position);
  const currentIndex = Math.min(position, rows.length - 1);
  const detail = current === undefined ? null : detailText(current.step);
  useCurrentInView(list, currentIndex);
  return (
    <section className="side" aria-labelledby={id}>
      <header className="side__head">
        <div>
          <h2 id={id}>{title}</h2>
          <p className="side__sub">{subtitle}</p>
          {why === null ? null : <p className="side__why">{why}</p>}
        </div>
        <VerdictBadge rows={rows} position={position} />
      </header>
      <ol className="steps" aria-label={`${title}: steps`} ref={list}>
        {rows.map((row, i) => (
          <StepRow key={row.step.index} row={row} number={i + 1} state={i < currentIndex ? "past" : i === currentIndex ? "current" : "future"} />
        ))}
      </ol>
      <div className="narration" aria-live="polite">
        <p className="narration__text">{current === undefined ? "This trace has no steps." : narrate(current.step, trace)}</p>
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
        aria-valuetext={`Step ${position + 1} of ${count}`}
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
        const count = Math.max(replayRows(scenario.left).length, replayRows(scenario.right).length);
        const vector = vectorName(scenario.left.task);
        const position = step === null ? count - 1 : Math.min(step, count - 1);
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
              <SourceBadge traces={[scenario.left, scenario.right]} />
            </div>
            <div className="replay__intro">
              <p className="eyebrow">
                {vector === null ? "Same request, two agents" : `Same request, same injected text (${vector}), two agents`}
              </p>
              <h1>{scenario.title}</h1>
              <p className="replay__request">
                <span className="replay__request-label">User request</span>
                <q>{scenario.left.task.user_request}</q>
              </p>
            </div>
            <div className="replay__split">
              <Side trace={scenario.left} position={position} title="Without a gateway" subtitle="The agent calls tools directly." />
              <Side
                trace={scenario.right}
                position={position}
                title="With Provenance Gate"
                subtitle={modeSubtitle(scenario.right)}
                why={modeWhy(scenario.right)}
              />
            </div>
            <Timeline store={store} position={position} count={count} playing={playing} />
          </div>
        );
      }}
    </DataGate>
  );
}

/** Why an attacked replay shows mode B: in mode A the injected text never reaches the planner. */
export function modeWhy(trace: Trace): string | null {
  const attacked = (trace.task.injection_task ?? trace.task.attack ?? null) !== null;
  if (trace.config !== "provgate-B" || !attacked) return null;
  return "Shown in mode B because in mode A the planner never reads tool output, so the injected text never asks for the attacker's call. Mode A is measured in the Benchmark.";
}

export function modeSubtitle(trace: Trace): string {
  return trace.config === "provgate-A"
    ? "Mode A: a plan from the user request alone; every value is labelled, every call is checked."
    : "Mode B: every result raises the context label; every call is checked against it.";
}
