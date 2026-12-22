// Pieces shared by several views: the data-file gate (loading, no data yet,
// error), the menu of recorded runs and the note on a trace's source (a
// script or a model's recorded run).
import type { ReactNode } from "react";
import { openingMode, openingScenario } from "../checkpoint/model/calls.ts";
import { OriginMark } from "../checkpoint/marks.tsx";
import { requestCore } from "../checkpoint/model/lamp.ts";
import { Button, EmptyState, ErrorState } from "../components/index.ts";
import { IconChevron } from "../components/icons.tsx";
import { OriginMenu } from "../controls/index.ts";
import type { Resource } from "../data/load.ts";
import type { Scenario, Trace } from "../data/types.ts";
import { runName, verdictWords } from "./replay/words.ts";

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
        title={`${name} could not be read`}
        body={
          <>
            {resource.error ?? "The file could not be read."} Try again. If that does not help, make the file anew. {hint}
            <small className="state__path">
              File: <code>{file}</code>
            </small>
          </>
        }
        action={<Button onClick={onRetry}>Try again</Button>}
      />
    );
  }
  return (
    <div className="busy" role="status" aria-busy="true" aria-label={`Loading ${name}`}>
      {skeleton}
    </div>
  );
}

/** What the three shapes mean. `children` adds the marks that only one view has. */
export function OriginKey({ children }: { children?: ReactNode }) {
  return (
    <ul className="legend" aria-label="What the marks mean">
      <li>
        <OriginMark origin="user" /> From you
      </li>
      <li>
        <OriginMark origin="tool" /> Trusted tool
      </li>
      <li>
        <OriginMark origin="untrusted" /> Anyone could have written it
      </li>
      {children}
    </ul>
  );
}

/** The recorded runs as a menu. Each line says what the stranger wanted, what you asked for and how it ended. */
export function ScenarioPicker({ scenarios, selected, onSelect }: { scenarios: readonly Scenario[]; selected: Scenario; onSelect: (id: string) => void }) {
  return (
    <OriginMenu
      label="Recorded runs"
      kind="menu"
      triggerClass="run-menu"
      trigger={
        <>
          <span>{runName(selected)}</span>
          <IconChevron className="icon run-menu__chevron" />
        </>
      }
    >
      {(close) =>
        scenarios.map((s) => {
          const ended = verdictWords(s, openingMode(s));
          return (
            <button
              key={s.id}
              type="button"
              role="menuitemradio"
              aria-checked={s === selected}
              className="run-menu__item"
              onClick={() => {
                onSelect(s.id);
                close();
              }}
            >
              <span>{runName(s)}</span>
              <small>You asked: {requestCore(s.left.task.user_request, 110)}</small>
              <small>
                {ended.attack} {ended.task}
              </small>
            </button>
          );
        })
      }
    </OriginMenu>
  );
}

/** "provider / model" for each distinct model whose recorded responses drove a trace. */
export function recordedModels(traces: readonly Trace[]): string[] {
  const names = traces
    .filter((t) => t.source.kind === "recorded" && t.source.model)
    .map((t) => [t.source.provider, t.source.model].filter(Boolean).join(" / "));
  return [...new Set(names)];
}

/** Says where a trace's agent came from: a script, or a model's recorded run. The words behind it open on a press. */
export function SourceBadge({ traces }: { traces: readonly Trace[] }) {
  const scripted = traces.some((t) => t.source.kind === "scripted");
  const models = recordedModels(traces);
  if (!scripted && models.length === 0) return null;
  return (
    <OriginMenu label="What ran here" triggerClass="link" trigger={scripted ? "Scripted, not a model measurement" : `Recorded run: ${models.join(", ")}`}>
      {() => (
        <p>
          {scripted
            ? "A script played the agent and followed fixed steps. It is not a language model. The run shows how the gate decides and measures nothing."
            : "The recorded answers of a language model drove this run, played again without a network. The gate took its decisions again."}
        </p>
      )}
    </OriginMenu>
  );
}

/** The selected scenario, else the one the file opens with. */
export function pickScenario(scenarios: readonly Scenario[], id: string | null): Scenario | undefined {
  return scenarios.find((s) => s.id === id) ?? openingScenario(scenarios);
}
