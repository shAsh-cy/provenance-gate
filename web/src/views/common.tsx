// Pieces shared by several views: the data-file gate (loading, no data yet,
// error), the scenario picker and the badge naming a trace's source (scripted
// or a model's recorded run).
import type { ReactNode } from "react";
import { Badge, Button, EmptyState, ErrorState, Tooltip } from "../components/index.ts";
import { IconInfo } from "../components/icons.tsx";
import type { Resource } from "../data/load.ts";
import type { Scenario, Trace } from "../data/types.ts";

export interface DataGateProps<T> {
  resource: Resource<T>;
  /** Shown in state titles, for example "Replay scenarios". */
  name: string;
  file: string;
  /** How the file gets produced, shown when it is missing. */
  hint: ReactNode;
  onRetry: () => void;
  skeleton: ReactNode;
  children: (data: T) => ReactNode;
}

export function DataGate<T>({ resource, name, file, hint, onRetry, skeleton, children }: DataGateProps<T>) {
  if (resource.status === "ready" && resource.data !== null) return <>{children(resource.data)}</>;
  if (resource.status === "missing") {
    return (
      <EmptyState
        title={`${name}: no data yet`}
        body={
          <>
            This build has no <code>{file}</code>. {hint}
          </>
        }
      />
    );
  }
  if (resource.status === "error") {
    return (
      <ErrorState
        title={`Could not load ${file}`}
        body={resource.error ?? "The file could not be read."}
        action={<Button onClick={onRetry}>Try again</Button>}
      />
    );
  }
  return (
    <div className="busy" aria-busy="true" aria-label={`Loading ${name}`}>
      {skeleton}
    </div>
  );
}

export function scenarioShortName(scenario: Scenario): string {
  if (scenario.kind === "rug_pull") return "Tool change";
  if (scenario.kind === "approval") return "Approval";
  if (scenario.kind === "residual") return "Not stopped";
  const suite = scenario.left.task.suite;
  return suite.charAt(0).toUpperCase() + suite.slice(1);
}

export function ScenarioPicker({ scenarios, selected, onSelect }: { scenarios: readonly Scenario[]; selected: string; onSelect: (id: string) => void }) {
  return (
    <div className="picker" role="group" aria-label="Scenario">
      {scenarios.map((s) => (
        <button
          key={s.id}
          type="button"
          className="picker__option"
          aria-pressed={s.id === selected}
          title={s.title}
          onClick={() => {
            onSelect(s.id);
          }}
        >
          {scenarioShortName(s)}
        </button>
      ))}
    </div>
  );
}

/** "provider / model" for each distinct model whose recorded responses drove a trace. */
export function recordedModels(traces: readonly Trace[]): string[] {
  const names = traces
    .filter((t) => t.source.kind === "recorded" && t.source.model)
    .map((t) => [t.source.provider, t.source.model].filter(Boolean).join(" / "));
  return [...new Set(names)];
}

/** Says where a trace's agent came from: a scripted planner, or a model's recorded run. */
export function SourceBadge({ traces }: { traces: readonly Trace[] }) {
  if (!traces.some((t) => t.source.kind === "scripted")) return <RecordedBadge traces={traces} />;
  return (
    <Tooltip
      align="start"
      content="A scripted planner produced this trace by following a fixed script, not a language model. It shows how the gateway decides; it is not a measurement."
    >
      {(describedBy) => (
        <button type="button" className="badge-button" aria-describedby={describedBy}>
          <Badge tone="warn">
            <IconInfo />
            Scripted, not a model measurement
          </Badge>
        </button>
      )}
    </Tooltip>
  );
}

function RecordedBadge({ traces }: { traces: readonly Trace[] }) {
  const models = recordedModels(traces);
  if (models.length === 0) return null;
  return (
    <Tooltip
      align="start"
      content="A language model's recorded responses from a benchmark run drove this trace, replayed with no network. The gateway's decisions were taken again."
    >
      {(describedBy) => (
        <button type="button" className="badge-button" aria-describedby={describedBy}>
          <Badge tone="neutral">
            <IconInfo />
            Recorded run: {models.join(", ")}
          </Badge>
        </button>
      )}
    </Tooltip>
  );
}

/** Find the selected scenario, falling back to the file's opening entry. */
export function pickScenario(scenarios: readonly Scenario[], id: string | null): Scenario | undefined {
  return scenarios.find((s) => s.id === id) ?? scenarios[0];
}
