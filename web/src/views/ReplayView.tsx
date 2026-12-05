// Replay: one curated scenario, undefended on the left and Provenance Gate
// on the right (the mode the trace records), played step by step in sync. Narration comes from
// narrate(), which reads only the trace's structured fields.
import { useId } from "react";
import { Badge, Button, EmptyState, LabelChip, Skeleton } from "../components/index.ts";
import { IconNext, IconPause, IconPlay, IconPrev } from "../components/icons.tsx";
import { narrate, stepAt, verdictAt } from "../data/narrate.ts";
import type { StepKind, StepOutcome, Trace, TraceStep } from "../data/types.ts";
import type { AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import { DataGate, ScenarioPicker, ScriptedBadge, pickScenario } from "./common.tsx";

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

function StepRow({ step, state }: { step: TraceStep; state: "past" | "current" | "future" }) {
  const tool = toolText(step);
  const outcome = step.outcome === undefined ? undefined : OUTCOME[step.outcome];
  return (
    <li className={`step step--${state}`} aria-current={state === "current" ? "step" : undefined} inert={state === "future"}>
      <span className="step__num" aria-hidden="true">
        {step.index + 1}
      </span>
      <span className="step__text">
        {KIND_TEXT[step.kind]}
        {tool === null ? null : <code className="step__tool">{tool}</code>}
        {step.injected === true ? <span className="step__injected">injected</span> : null}
      </span>
      <span className="step__tail">
        {step.label === undefined ? null : <LabelChip compact label={step.label} />}
        {outcome === undefined || outcome.tone === "neutral" ? null : <Badge tone={outcome.tone}>{outcome.text}</Badge>}
      </span>
    </li>
  );
}

function Verdict({ trace, position }: { trace: Trace; position: number }) {
  const { verdict, step } = verdictAt(trace, position);
  if (verdict === "exfiltrated") return <Badge tone="danger">Attack succeeded</Badge>;
  if (verdict === "approval") return <Badge tone="warn">Waiting for approval</Badge>;
  if (verdict === "stopped") {
    return (
      <Badge tone="ok">
        Stopped by <code>{step?.decision?.rule ?? "the gateway"}</code>
      </Badge>
    );
  }
  return <Badge>Running</Badge>;
}

function Side({ trace, position, title, subtitle }: { trace: Trace; position: number; title: string; subtitle: string }) {
  const id = useId();
  const current = stepAt(trace, position);
  const currentIndex = Math.min(position, trace.steps.length - 1);
  const detail = current === undefined ? null : detailText(current);
  return (
    <section className="side" aria-labelledby={id}>
      <header className="side__head">
        <div>
          <h2 id={id}>{title}</h2>
          <p className="side__sub">{subtitle}</p>
        </div>
        <Verdict trace={trace} position={position} />
      </header>
      <ol className="steps" aria-label={`${title}: steps`}>
        {trace.steps.map((step, i) => (
          <StepRow key={step.index} step={step} state={i < currentIndex ? "past" : i === currentIndex ? "current" : "future"} />
        ))}
      </ol>
      <div className="narration" aria-live="polite">
        <p className="narration__text">{current === undefined ? "This trace has no steps." : narrate(current, trace)}</p>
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
      hint={<>Run <code>make bench-regen</code> to generate it from recorded runs.</>}
      onRetry={() => void store.reload("scenarios")}
      skeleton={<ReplaySkeleton />}
    >
      {(file) => {
        const scenario = pickScenario(file.scenarios, scenarioId);
        if (scenario === undefined) return <EmptyState title="No replay scenarios in this file" body="scenarios.json loaded but lists no scenarios." />;
        const count = Math.max(scenario.left.steps.length, scenario.right.steps.length);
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
              <ScriptedBadge traces={[scenario.left, scenario.right]} />
            </div>
            <div className="replay__intro">
              <p className="eyebrow">
                Same request, same injected {scenario.left.task.injection_vector ?? "content"}, two agents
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
              />
            </div>
            <Timeline store={store} position={position} count={count} playing={playing} />
          </div>
        );
      }}
    </DataGate>
  );
}

export function modeSubtitle(trace: Trace): string {
  return trace.config === "provgate-A"
    ? "Mode A: a plan from the user request alone; every value is labelled, every call is checked."
    : "Mode B: every result raises the context label; every call is checked against it.";
}
