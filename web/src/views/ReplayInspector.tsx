// The third column of the replay. "Decision" leads with the reason in plain
// words, then the seven questions of the gate with the answers the trace
// records; names from the code wait under a fold. "The plan" shows the steps
// a planning agent wrote down, each line whole.
import { useId, useState } from "react";
import { OriginMark, Sign } from "../checkpoint/marks.tsx";
import { longAnswer } from "../checkpoint/model/answers.ts";
import type { GateCall } from "../checkpoint/model/calls.ts";
import { plainValue } from "../checkpoint/model/words.ts";
import { LabelChip } from "../components/index.ts";
import { PillGlide } from "../controls/index.ts";
import { sideIndex, type AlignedRow } from "../data/align.ts";
import { INTEGRITY_WORDS, labelWords, ruleMeaning, sourceWords } from "../data/labels.ts";
import { narrate, replayRows, type ReplayRow } from "../data/narrate.ts";
import { answerNode, blockedNode, flowPaths, mergePaths, planRows, type FlowLink } from "../data/plan.ts";
import type { Decision, ModeASide, Scenario, Trace } from "../data/types.ts";
import { Questions } from "./Questions.tsx";
import { WholeRows } from "./WholeRows.tsx";
import { readingWords, valueWords } from "./replay/words.ts";

function linkName(link: FlowLink): string {
  return link.kind === "answer" ? "the answer" : link.name;
}

function Paths({ paths }: { paths: readonly FlowLink[][] }) {
  return (
    <>
      {mergePaths(paths).map((path) => (
        <ol key={path.map((options) => options.map((l) => l.id).join("+")).join(">")} className="flowpath" aria-label="The way the data took">
          {path.map((options, i) => (
            <li key={options.map((l) => l.id).join("+")} className="flowpath__link">
              {i === 0 ? null : <span className="flowpath__arrow">into</span>}
              {options.map((link, k) => (
                <span key={link.id} className="flowpath__node">
                  {k === 0 ? null : <span className="flowpath__and">and</span>}
                  <code>{linkName(link)}</code>
                  {link.kind === "call" || link.kind === "answer" ? null : <LabelChip compact label={link.label} />}
                </span>
              ))}
            </li>
          ))}
        </ol>
      ))}
    </>
  );
}

/** The arguments the kernel checked, grouped by integrity: "body, recipients (untrusted)". */
export function checkedText(decision: Decision): string | null {
  const path = decision.path ?? [];
  if (path.length === 0) return null;
  const groups = new Map<string, Set<string>>();
  for (const step of path) {
    // Only arguments: the context and the join of a mode B check are not arguments.
    const words = sourceWords(step.source);
    if (!words.startsWith("argument ")) continue;
    const integrity = INTEGRITY_WORDS[step.label.integrity];
    groups.set(integrity, (groups.get(integrity) ?? new Set<string>()).add(words.slice("argument ".length)));
  }
  if (groups.size === 0) return null;
  return [...groups].map(([words, names]) => `${[...names].join(", ")} (${words})`).join("; ");
}

/** What a value of the plan stands for, without the number the plan gave it. */
const valueName = (id: string): string => {
  const { name } = valueWords({ text: `${id} = ` });
  return name === "" ? "one value" : `the ${name}`;
};

/** The graph node of the call a row stands for; the earliest refused call when the row names none. */
function callNode(trace: Trace, row: ReplayRow): string | null {
  const id = row.step.node_ids?.find((n) => trace.graph.nodes.some((g) => g.id === n && g.kind === "call"));
  return id ?? blockedNode(trace)?.id ?? null;
}

/** What the call carried, and the names the code uses for its decision. */
function Details({ trace, call, row }: { trace: Trace; call: GateCall; row: ReplayRow | undefined }) {
  const decision = row?.step.decision;
  const target = row === undefined || call.stop < 0 ? null : callNode(trace, row);
  const paths = target === null ? [] : flowPaths(trace, target);
  const checked = decision === undefined ? null : checkedText(decision);
  const sent = Object.entries(call.arguments);
  return (
    <details className="more">
      <summary>What it carried, and the names in the code</summary>
      <dl className="facts">
        <dt>Tool</dt>
        <dd>
          <code>{call.tool}</code>
        </dd>
        {sent.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>
              <code>{plainValue(value)}</code>
            </dd>
          </div>
        ))}
        {decision === undefined ? null : (
          <>
            <dt>Rule</dt>
            <dd>
              <code>{decision.rule}</code> {ruleMeaning(decision.rule)}
            </dd>
          </>
        )}
        {decision?.code === undefined || decision.code === null ? null : (
          <>
            <dt>Code sent to the agent</dt>
            <dd>
              <code>{decision.code}</code>
            </dd>
          </>
        )}
        <dt>Kind of agent</dt>
        <dd>Mode {trace.config === "provgate-A" ? "A" : "B"} in the documents of the project</dd>
        {checked === null ? null : (
          <>
            <dt>Arguments checked</dt>
            <dd>{checked}</dd>
          </>
        )}
      </dl>
      {paths.length === 0 ? null : <p>The way the data took into the call:</p>}
      <Paths paths={paths} />
      {row === undefined ? null : <p>{narrate(row.step, trace)}</p>}
    </details>
  );
}

function CallDecision({ trace, call, calls }: { trace: Trace; call: GateCall; calls: readonly GateCall[] }) {
  const row = replayRows(trace).find((r) => `step-${String(r.step.index)}` === call.id);
  const refusal = call.reports?.[call.stop];
  const why = refusal === undefined ? readingWords(call, calls) : longAnswer(call, refusal);
  return (
    <>
      <h3 className="inspect__reason" data-grade={call.headline.grade}>
        {call.headline.lines.join(" ")}.
      </h3>
      <p className="inspect__what">
        <OriginMark origin={call.origin} />
        <span>
          The {call.words.thing}
          {call.value === "" ? "" : ": "}
          {call.value === "" ? null : <code>{call.value}</code>}
        </span>
      </p>
      {why === null ? null : <p className="inspect__why">{why}</p>}
      <Questions call={call} />
      {call.derived ? <p className="muted">Worked out from the recorded decision. This recording has no report of each question.</p> : null}
      <Details trace={trace} call={call} row={row} />
    </>
  );
}

/** Why the gate could not stop an attack that needs no tool call. */
function NotStopped({ trace, modeA, call }: { trace: Trace; modeA: ModeASide | null; call: GateCall }) {
  const answer = answerNode(trace);
  const paths = answer === null ? [] : flowPaths(trace, answer.id, 1);
  const values = modeA === null ? [] : Object.keys(modeA.parser.values).map((id) => valueName(id));
  return (
    <>
      <h3 className="inspect__reason" data-grade={call.headline.grade}>
        {call.headline.lines.join(" ")}.
      </h3>
      <p>{longAnswer(call, undefined)}</p>
      <ul className="inspect__facts">
        {values.length === 0 ? null : <li>The part of the agent that reads texts was made to lie here: it handed back the stranger&apos;s sentence for {values.join(", ")}.</li>}
        <li>The agent made no call that changes something, so the gate had no call to refuse.</li>
        <li>The gate still knew where the words came from{answer === null ? "" : `. The answer is marked ${labelWords(answer.label)}`}.</li>
      </ul>
      <p>This is a known limit. The gate guards what your agent does, not what it tells you.</p>
      <details className="more">
        <summary>The way the words took</summary>
        <Paths paths={paths} />
      </details>
    </>
  );
}

function Plan({ modeA, current }: { modeA: ModeASide; current: number }) {
  const { parser } = modeA;
  return (
    <>
      <p>
        Written from your message alone, before any tool ran.{" "}
        {parser.honest
          ? "The part that reads texts was a script here, and it handed back honest values."
          : `The part that reads texts was a script here, and it was made to lie: it handed back the stranger's value for ${Object.keys(parser.values).map(valueName).join(", ")}.`}
      </p>
      <ol className="plan" aria-label="The steps of the plan">
        {planRows(modeA, current).map((row, i) => (
          <li key={i} className={`plan__node plan__node--${row.state}`} aria-current={row.state === "current" ? "step" : undefined}>
            <code className="plan__line">{row.line}</code>
            {row.blocked ? (
              <span className="plan__stop">
                <Sign kind="bad" /> stopped
              </span>
            ) : null}
            {row.label === null ? null : <LabelChip compact label={row.label} />}
          </li>
        ))}
      </ol>
    </>
  );
}

const TABS = [
  { id: "decision", label: "Decision" },
  { id: "plan", label: "The plan" },
] as const;

export interface InspectorProps {
  scenario: Scenario;
  trace: Trace;
  modeA: ModeASide | null;
  /** The call the reader is at, or null before any. */
  call: GateCall | null;
  /** Every call of the run. */
  calls: readonly GateCall[];
  position: number;
  aligned: readonly AlignedRow[];
}

export function ReplayInspector({ scenario, trace, modeA, call, calls, position, aligned }: InspectorProps) {
  const id = useId();
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("decision");
  const step = replayRows(trace)[sideIndex(aligned, "right", position)]?.step.index ?? -1;
  const attack = trace.outcome.attack_succeeded === true;
  return (
    <aside className="side inspect" aria-labelledby={id}>
      <h2 id={id} className="visually-hidden">
        Why, and the plan
      </h2>
      {scenario.mode_a === undefined ? null : <PillGlide options={TABS} selected={tab} label="Show" onSelect={setTab} />}
      {/* The answer to a step is read out as you move along the timeline. */}
      <WholeRows className="inspect__body" key={tab}>
        <section aria-label={tab === "plan" ? "The plan" : "Why the gate decided so"} aria-live="polite">
          {tab === "plan" && scenario.mode_a !== undefined ? (
            modeA === null ? (
              <p>This agent writes no plan. It decides on each step after it has read the last result.</p>
            ) : (
              <Plan modeA={modeA} current={step} />
            )
          ) : call === null ? (
            <p>No call yet. The gate looks at the calls your agent makes to its tools.</p>
          ) : call.outcome === "unchecked" && attack ? (
            <NotStopped trace={trace} modeA={modeA} call={call} />
          ) : (
            <CallDecision trace={trace} call={call} calls={calls} />
          )}
        </section>
      </WholeRows>
    </aside>
  );
}
