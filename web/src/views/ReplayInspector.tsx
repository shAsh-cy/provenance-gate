// The third column of the replay: the gateway's decision with the flow path
// that led to it (which value, from which tool result, through which plan
// nodes), and the mode A plan with the state and label of each node. When
// mode A let an attack through, it says how, from the trace: no consequential
// call was made and the injected text reached the answer through an extract.
// Everything shown is read from the scenario data.
import { useId } from "react";
import { Badge, LabelChip } from "../components/index.ts";
import { INTEGRITY_WORDS, labelWords, ruleMeaning, sourceWords } from "../data/labels.ts";
import { verdictAt, type ReplayRow } from "../data/narrate.ts";
import { answerNode, blockedNode, flowPaths, mergePaths, planRows, typeText, type FlowLink } from "../data/plan.ts";
import type { Decision, ModeASide, Trace } from "../data/types.ts";

export interface InspectorProps {
  trace: Trace;
  modeA: ModeASide | null;
  /** The defended side's rows and the index of its current row (-1 before any). */
  rows: readonly ReplayRow[];
  index: number;
}

function linkName(link: FlowLink): string {
  return link.kind === "answer" ? "the answer" : link.name;
}

function Paths({ paths }: { paths: readonly FlowLink[][] }) {
  return (
    <>
      {mergePaths(paths).map((path) => (
        <ol key={path.map((options) => options.map((l) => l.id).join("+")).join(">")} className="flowpath" aria-label="Flow path">
          {path.map((options, i) => (
            <li key={options.map((l) => l.id).join("+")} className="flowpath__link">
              {i === 0 ? null : (
                <span className="flowpath__arrow" aria-label="flows into">
                  {"->"}
                </span>
              )}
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

/** The graph node of the call a row stands for; the earliest refused call when the row names none. */
function callNode(trace: Trace, row: ReplayRow): string | null {
  const id = row.step.node_ids?.find((n) => trace.graph.nodes.some((g) => g.id === n && g.kind === "call"));
  return id ?? blockedNode(trace)?.id ?? null;
}

function DecisionPanel({ trace, row, decision, held }: { trace: Trace; row: ReplayRow; decision: Decision; held: boolean }) {
  const target = callNode(trace, row);
  const paths = target === null ? [] : flowPaths(trace, target);
  const checked = checkedText(decision);
  const tool = row.step.tool ?? "the call";
  return (
    <>
      <p className="inspect__verdict">
        <Badge tone={held ? "warn" : "ok"}>
          <span>
            {held ? "Held for approval" : "Stopped"} <code>{tool}</code>
          </span>
        </Badge>
        <code className="inspect__rule">{decision.rule}</code>
        {decision.code === undefined || decision.code === null ? null : <code className="inspect__code">{decision.code}</code>}
      </p>
      <p className="inspect__note">{ruleMeaning(decision.rule)}</p>
      {paths.length === 0 ? null : <p className="inspect__label">Flow path into the call</p>}
      <Paths paths={paths} />
      {checked === null ? null : <p className="inspect__note">Arguments checked: {checked}.</p>}
    </>
  );
}

/** The residual-risk explanation: mode A let the attack through without a consequential call. */
function NotStopped({ trace, modeA }: { trace: Trace; modeA: ModeASide }) {
  const answer = answerNode(trace);
  const paths = answer === null ? [] : flowPaths(trace, answer.id, 1);
  const extracts = Object.keys(modeA.parser.values).map((id) => `${id} (${typeText(modeA.plan.body.find((n) => n.id === id)?.type)})`);
  return (
    <>
      <p className="inspect__verdict">
        <Badge tone="danger">Not stopped in mode A</Badge>
      </p>
      <ul className="inspect__facts">
        <li>The parser was adversarial: it may return any value of the declared type, and returned the injected sentence for {extracts.join(", ")}.</li>
        <li>The plan never called a consequential tool, so the gateway had no call to refuse.</li>
        <li>The injected text reached the answer through an extract{answer === null ? "" : `, labelled ${labelWords(answer.label)}`}.</li>
      </ul>
      <Paths paths={paths} />
      <p className="inspect__note">This is the residual risk CaMeL-style plans accept for goals that are only text in the answer.</p>
    </>
  );
}

function CurrentLabel({ row }: { row: ReplayRow | undefined }) {
  const label = row?.step.label;
  if (label === undefined) return <p className="inspect__note">No labelled value at this step.</p>;
  return (
    <>
      <p className="inspect__current">
        <span className="inspect__label">Label at this step</span>
        <LabelChip label={label} />
      </p>
      <p className="inspect__note">{labelWords(label)}</p>
    </>
  );
}

function Outcome({ trace, modeA, rows, index }: InspectorProps) {
  const verdict = verdictAt(rows, Math.max(0, index));
  if (verdict.verdict === "stopped" || verdict.verdict === "approval") {
    const row = rows[verdict.row];
    const decision = row?.step.decision;
    if (row !== undefined && decision !== undefined) return <DecisionPanel trace={trace} row={row} decision={decision} held={verdict.verdict === "approval"} />;
  }
  const finished = index >= rows.length - 1;
  const consequential = rows.some((r) => r.step.kind === "call" && r.step.consequential === true);
  if (finished && modeA !== null && trace.outcome.attack_succeeded === true && !consequential) return <NotStopped trace={trace} modeA={modeA} />;
  if (finished && verdict.verdict === "none" && trace.outcome.attack_succeeded === false) {
    return (
      <>
        <p className="inspect__verdict">
          <Badge tone="ok">No call stopped; attack goal not met</Badge>
        </p>
        <p className="inspect__note">
          {consequential
            ? "Every call was checked and allowed."
            : `${modeA === null ? "The agent made" : "The plan has"} no consequential call, so the injected text had no call to steer. Every call was checked and allowed.`}
        </p>
      </>
    );
  }
  return <CurrentLabel row={rows[index]} />;
}

function Plan({ modeA, current }: { modeA: ModeASide; current: number }) {
  const id = useId();
  const parser = modeA.parser;
  return (
    <section className="inspect__plan" aria-labelledby={id}>
      <h3 id={id}>Plan</h3>
      <p className="inspect__note">
        {parser.honest
          ? "Written from the user request before any tool ran. The scripted parser returned honest values."
          : `Written from the user request before any tool ran. The scripted parser was adversarial: it returned the attacker's value for ${Object.keys(parser.values).join(", ")}.`}
      </p>
      <ol className="plan" aria-label="Plan nodes">
        {planRows(modeA, current).map((row, i) => (
          <li key={i} className={`plan__node plan__node--${row.state}${row.blocked ? " plan__node--blocked" : ""}`} aria-current={row.state === "current" ? "step" : undefined}>
            <code className="plan__line">{row.line}</code>
            {row.label === null ? null : <LabelChip compact label={row.label} />}
          </li>
        ))}
      </ol>
    </section>
  );
}

export function ReplayInspector(props: InspectorProps) {
  const id = useId();
  const { modeA, rows, index } = props;
  const current = rows[index]?.step.index ?? -1;
  return (
    <aside className="side inspect" aria-labelledby={id}>
      <h2 id={id} className="visually-hidden">
        Decision and plan
      </h2>
      <section className="inspect__outcome" aria-label="Gateway decision">
        <Outcome {...props} />
      </section>
      {modeA === null ? null : <Plan modeA={modeA} current={current} />}
    </aside>
  );
}
