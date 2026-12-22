// The exploded gate: seven sheets, the thread of the selected call and the
// calls falling through. React draws the parts once and again only when a
// call or a word changes; the engine moves them.
import { useLayoutEffect, useRef, type ReactNode } from "react";
import { OriginMenu } from "../../controls/index.ts";
import type { PerfFile } from "../../data/types.ts";
import { longAnswer, shortAnswer } from "../model/answers.ts";
import { sheetState, type GateCall } from "../model/calls.ts";
import { REPOSITORY, STAGES, stageTime, timeWords } from "../model/stages.ts";
import { BEADS, GateEngine, type FallingCall } from "./engine.ts";
import "./gate.css";

export interface GateProps {
  selected: GateCall | null;
  keepOpen: boolean;
  /** A person is being asked about the selected call: the stack holds still at its sheet. */
  waiting?: boolean;
  /** Shown under the refusing sheet's label, for example approve and deny. */
  actions?: ReactNode;
  perf: PerfFile | null;
  /** This gate also moves the page's background. */
  leads?: boolean;
  label: string;
  /** More about where the value came from, for the card of that sheet. */
  history?: ReactNode;
}

const PAINT_ORDER = [...STAGES.keys()].reverse();
/** The record has a verdict but no report of each check. */
const DERIVED = "The log keeps only the final answer. We worked out the steps from it.";
const SHEET = "M-50-50H50V50H-50z";

function Gap({ index }: { index: number }) {
  return (
    <g data-gap={index}>
      <line data-thread="" className="gate-thread" />
      {Array.from({ length: BEADS }, (_, i) => (
        <path key={i} data-bead="" fillRule="evenodd" />
      ))}
      <g data-mark="" className="gate-mark">
        <ellipse />
        <path fillRule="evenodd" />
      </g>
    </g>
  );
}

function Drawing({ call }: { call: GateCall | null }) {
  return (
    <svg aria-hidden="true">
      {PAINT_ORDER.map((i) => (
        <g key={i}>
          <g data-sheet={i} className="gate-sheet" data-state={sheetState(call, STAGES[i]?.id ?? "server")}>
            <path data-edge="" className="gate-edge" />
            <g data-top="">
              <path className="gate-face" d={SHEET} vectorEffect="non-scaling-stroke" />
              <path data-glow="" className="gate-glow" d={SHEET} opacity="0" />
              <path className="gate-art" d={STAGES[i]?.art} transform="translate(-50 -50)" vectorEffect="non-scaling-stroke" />
              <circle data-ring="" className="gate-ring" r="0" vectorEffect="non-scaling-stroke" />
            </g>
          </g>
          <Gap index={i} />
        </g>
      ))}
    </svg>
  );
}

function falling(call: GateCall): FallingCall {
  return { origin: call.origin, stop: call.stop, reach: call.reach, falls: call.outcome !== "unchecked", unclear: call.outcome === "unclear" };
}

function StageCard({ index, call, perf, history }: { index: number; call: GateCall | null; perf: PerfFile | null; history: ReactNode }) {
  const stage = STAGES[index];
  if (stage === undefined) return null;
  const report = call?.reports?.find((r) => r.stage === stage.id);
  const reached = report !== undefined && report.outcome !== "not_reached";
  return (
    <>
      <h3>{stage.question}</h3>
      <p>{call === null ? "Pick a call to see what this check does with it." : longAnswer(call, report)}</p>
      {stage.id === "label" ? history : null}
      <dl className="gate-facts">
        <dt>Time</dt>
        <dd>{reached || call === null ? timeWords(stageTime(report, stage.id, perf)) : "It did not run, so there is no time."}</dd>
        <dt>Name in the code</dt>
        <dd>{stage.technical}</dd>
        {typeof report?.rule === "string" ? (
          <>
            <dt>Rule id</dt>
            <dd>
              <code>{report.rule}</code>
            </dd>
          </>
        ) : null}
        {(report?.inputs ?? []).length > 0 ? (
          <>
            <dt>Refused inputs</dt>
            <dd>
              <code>{report?.inputs?.join(", ")}</code>
            </dd>
          </>
        ) : null}
      </dl>
      {call?.derived === true ? <p className="gate-derived">{DERIVED}</p> : null}
      <a href={`${REPOSITORY}${stage.source}`} rel="noreferrer" target="_blank">
        Read the code of this check
      </a>
    </>
  );
}

export function Gate({ selected, keepOpen, waiting = false, actions, perf, leads = false, label, history = null }: GateProps) {
  const stage = useRef<HTMLDivElement>(null);
  const engine = useRef<GateEngine | null>(null);

  useLayoutEffect(() => {
    if (stage.current === null) return undefined;
    const made = new GateEngine(stage.current, leads ? document.querySelector("[data-backdrop]") : null);
    engine.current = made;
    const detach = made.attach();
    return () => {
      detach();
      engine.current = null;
    };
  }, [leads]);

  useLayoutEffect(() => {
    engine.current?.show({ call: selected === null ? null : falling(selected), keepOpen, waiting });
  }, [selected, keepOpen, waiting]);

  const end = selected === null ? -1 : selected.stop;
  return (
    <div className="gate" ref={stage} data-origin={selected?.origin}>
      <Drawing call={selected} />
      <ol className="gate-labels" aria-label={label}>
        {STAGES.map((s, i) => {
          const report = selected?.reports?.find((r) => r.stage === s.id);
          return (
            <li key={s.id} data-label="" data-state={sheetState(selected, s.id)}>
              <OriginMenu
                label={s.question}
                triggerClass="gate-label"
                onFocusTrigger={() => {
                  engine.current?.lookAt(i);
                }}
                onBlurTrigger={() => {
                  engine.current?.lookAt(null);
                }}
                trigger={
                  <>
                    <span data-title="" className="gate-title">
                      {s.question}
                    </span>
                    <span data-answer="" className="gate-answer">
                      {selected === null ? "" : shortAnswer(selected, report)}
                    </span>
                  </>
                }
              >
                {() => <StageCard index={i} call={selected} perf={perf} history={history} />}
              </OriginMenu>
              {i === end ? actions : null}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
