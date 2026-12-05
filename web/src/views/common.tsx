// Pieces shared by several views: the data-file gate (loading, no data yet,
// error), the scenario picker and the scripted-recording badge.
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

export function ScriptedBadge({ traces }: { traces: readonly Trace[] }) {
  if (!traces.some((t) => t.source.kind === "scripted")) return null;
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

/** Find the selected scenario, falling back to the file's opening entry. */
export function pickScenario(scenarios: readonly Scenario[], id: string | null): Scenario | undefined {
  return scenarios.find((s) => s.id === id) ?? scenarios[0];
}
