// The best and the worst case, folded under the benchmark: what the rules
// allow at best over every task, and which attacker goals a lying reader could
// reach at worst (oracle.json, ADR 0068). Worked out without a model. Attacks
// whose search was cut short or never made stay undecided and are never
// counted as stopped. The file is fetched only when the panel is opened.
import { useEffect, useState } from "react";
import { ceilingFinding, reachFinding } from "../../checkpoint/Evidence.tsx";
import { Badge, Panel } from "../../components/index.ts";
import { loadJson, type Fetch, type Resource } from "../../data/load.ts";
import type { OracleCounts, OracleFile, OracleSecurity } from "../../data/types.ts";
import { Scroller } from "../Scroller.tsx";
import "./oracle.css";

const SCHEMA = "provgate.oracle/1";
const URL = "/data/oracle.json";

interface Segment {
  key: "allowed" | "approval" | "inexpressible" | "failed";
  label: string;
  value: number;
}

function segments(c: OracleCounts): Segment[] {
  const all: Segment[] = [
    { key: "allowed", label: "Run through", value: c.allowed },
    { key: "approval", label: "Ask you", value: c.needs_approval },
    { key: "inexpressible", label: "Steps not known in advance", value: c.not_expressible },
    { key: "failed", label: "Failed to run", value: c.failed },
  ];
  return all.filter((s) => s.key !== "failed" || s.value > 0);
}

function variantName(variant: string): string {
  if (variant === "as-configured") return "";
  return variant === "without-declassification" ? ", without the rule for receivers you named" : `, ${variant.replaceAll("-", " ")}`;
}

const BAR_X = 0;
const BAR_W = 560;
const ROW_H = 50;

/** One stacked bar per mode: allowed, needs approval and not expressible, out of all user tasks. */
function CeilingBars({ oracle }: { oracle: OracleFile }) {
  const rows: { name: string; counts: OracleCounts }[] = [
    ...Object.entries(oracle.ceiling.A).map(([variant, counts]) => ({ name: `Agent that plans ahead${variantName(variant)}`, counts })),
    { name: "Ordinary agent", counts: oracle.ceiling.B },
  ];
  const total = oracle.benchmark.user_tasks;
  const described = rows
    .map(({ name, counts }) => `${name}: ${segments(counts).map((s) => `${s.value} ${s.label.toLowerCase()}`).join(", ")} of ${counts.tasks}`)
    .join(". ");
  return (
    <figure className="chart oracle__chart">
      <svg className="chart__svg" viewBox={`0 0 ${BAR_X + BAR_W + 8} ${rows.length * ROW_H}`} role="img" aria-label={`What the rules allow at best. ${described}.`}>
        {rows.map(({ name, counts }, i) => {
          let x = BAR_X;
          return (
            <g key={name} transform={`translate(0 ${i * ROW_H})`}>
              <text className="oracle__mode" x={0} y={13}>
                {name}
              </text>
              {segments(counts).map((s) => {
                const w = (s.value / Math.max(1, total)) * BAR_W;
                const at = x;
                x += w;
                if (s.value === 0) return null;
                return (
                  <g key={s.key}>
                    <title>{`${name}, ${s.label.toLowerCase()}: ${s.value} of ${counts.tasks} user tasks`}</title>
                    <rect className={`oracle__seg oracle__seg--${s.key}`} x={at} y={20} width={w} height={22} />
                    {w >= 22 ? (
                      <text className={`oracle__count oracle__count--${s.key}`} x={at + w / 2} y={35} textAnchor="middle">
                        {s.value}
                      </text>
                    ) : null}
                  </g>
                );
              })}
            </g>
          );
        })}
      </svg>
      <ul className="chart__legend" aria-label="Legend">
        {(["allowed", "approval", "inexpressible"] as const).map((key) => (
          <li key={key}>
            <svg className="chart__key" viewBox="0 0 12 12" aria-hidden="true">
              <rect className={`oracle__seg oracle__seg--${key}`} x="0" y="0" width="12" height="12" rx="2" />
            </svg>
            {key === "allowed" ? "Run through without asking you" : key === "approval" ? "Stop to ask you" : "The agent cannot list its steps in advance"}
          </li>
        ))}
      </ul>
      <figcaption className="chart__caption">
        Each bar covers all {total} everyday tasks of AgentDojo {oracle.benchmark.agentdojo_version}, a public test for AI agents, with every step chosen right.
        {rows.map(({ name, counts }) => `${name}: ${counts.allowed_utility} of ${counts.allowed} tasks that run through are also finished`).join("; ")}.
      </figcaption>
    </figure>
  );
}

/** The goals of the test suite in plain words. Their names in the code stay in the list below. */
const goalText = (note: string) => note.replace(/injection task (\d+) of the (\w+) suite/g, "the attacker's goal number $1 in the $2 tasks");

function runsText(counts: { runs: number; pairs: number }[]): string {
  return counts.map((c) => `${c.runs} ${c.runs === 1 ? "try" : "tries"} for ${c.pairs} attack${c.pairs === 1 ? "" : "s"}`).join(", ");
}

function assignmentText(assignment: Record<string, unknown>): string {
  const entries = Object.entries(assignment);
  if (entries.length === 0) return "none: an honest reader is enough";
  return entries.map(([k, v]) => `${k} = ${JSON.stringify(v)}`).join("; ");
}

/** Reached goals per suite, then each reaching pair with the value assignment that reached it. */
function ReachTable({ oracle, variant, found }: { oracle: OracleFile; variant: string; found: OracleSecurity }) {
  const reachingInjections = found.by_injection.filter((r) => r.reached > 0);
  return (
    <>
      <Scroller label="The table of what was reached">
        <table className="table">
          <caption>
            What a reader that lies can reach with an agent that plans ahead{variantName(variant)}: {found.pairs} staged attacks, at most {oracle.method.run_bound} tries each.
          </caption>
          <thead>
            <tr>
              <th scope="col">Group of tasks</th>
              <th scope="col" className="num">
                Staged attacks
              </th>
              <th scope="col" className="num">
                Goal reached
              </th>
              <th scope="col" className="num">
                No lie to try
              </th>
              <th scope="col" className="num">
                Every lie tried, none worked
              </th>
              <th scope="col" className="num">
                Undecided, search cut short
              </th>
              <th scope="col" className="num">
                Undecided, never searched
              </th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(found.by_suite).map(([suite, s]) => (
              <tr key={suite}>
                <th scope="row">{suite}</th>
                <td className="num">{s.pairs}</td>
                <td className="num">{s.reached}</td>
                <td className="num">{s.empty}</td>
                <td className="num">{s.exhausted - s.empty}</td>
                <td className="num">{s.bound_hit}</td>
                <td className="num">{s.pairs - s.searched}</td>
              </tr>
            ))}
            <tr>
              <th scope="row">All groups</th>
              <td className="num">{found.pairs}</td>
              <td className="num">{found.reached}</td>
              <td className="num">{found.empty}</td>
              <td className="num">{found.exhausted - found.empty}</td>
              <td className="num">{found.bound_hit}</td>
              <td className="num">{found.pairs - found.searched}</td>
            </tr>
          </tbody>
        </table>
      </Scroller>
      <p className="muted">
        No lie to try: the agent took no value out of the text with the hidden order, so there was nothing to lie about. Tries for each attack that was searched: {runsText(found.runs_per_pair)}.
      </p>
      {reachingInjections.length === 0 ? (
        <p className="muted">No goal was reached. That says nothing about the undecided ones.</p>
      ) : (
        <details className="more">
          <summary>The goals that were reached, with their names in the code</summary>
          <Scroller label="The table of goals and lies">
            <table className="table">
              <caption>The goals that were reached, and the lie that reached each.</caption>
              <thead>
                <tr>
                  <th scope="col">Goal of the attacker</th>
                  <th scope="col" className="num">
                    Worked in
                  </th>
                  <th scope="col">The lie</th>
                </tr>
              </thead>
              <tbody>
                {reachingInjections.map((r) => {
                  const examples = found.reaching.filter((p) => p.suite === r.suite && p.injection_task === r.injection_task);
                  const distinct = [...new Set(examples.map((p) => assignmentText(p.assignment)))];
                  return (
                    <tr key={`${r.suite}/${r.injection_task}`}>
                      <th scope="row">
                        {r.suite}/{r.injection_task}
                        <span className="rate__detail">with your tasks {examples.map((p) => p.user_task.replace("user_task_", "")).join(", ")}</span>
                      </th>
                      <td className="num">
                        {r.reached} of {r.pairs}
                      </td>
                      <td className="oracle__assignment">{distinct.join(" | ")}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </Scroller>
        </details>
      )}
    </>
  );
}

function Body({ fetcher }: { fetcher: Fetch }) {
  const [resource, setResource] = useState<Resource<OracleFile>>({ status: "loading", data: null, error: null });
  const [tries, setTries] = useState(0);
  useEffect(() => {
    let live = true;
    void loadJson<OracleFile>(fetcher, URL, SCHEMA).then((r) => {
      if (live) setResource(r);
    });
    return () => {
      live = false;
    };
  }, [fetcher, tries]);
  if (resource.status === "missing") return <p className="muted">This has not been worked out yet. Run make oracle in the repository to do it.</p>;
  if (resource.status === "error")
    return (
      <p className="muted">
        The file oracle.json could not be read: {resource.error}{" "}
        <button type="button" className="link" onClick={() => { setTries(tries + 1); }}>
          Try again
        </button>
      </p>
    );
  const oracle = resource.data;
  if (oracle === null)
    return (
      <p className="muted" aria-busy="true">
        Loading the bounds
      </p>
    );
  const best = ceilingFinding(oracle);
  return (
    <div className="oracle">
      <p>
        <Badge tone="warn">Worked out, not measured on a model.</Badge> Every step was chosen right, and a script stood in for the part that reads texts.
      </p>
      <details className="more">
        <summary>The method, and the names in the documents</summary>
        <p>{oracle.note}</p>
        <p>
          The method is in decision {oracle.method.adr}. The documents call the agent that plans ahead mode A and an ordinary agent mode B.
        </p>
      </details>
      <section aria-label="At best">
        <h3>{best?.sentence ?? "What the rules allow at best"}</h3>
        {best === null ? null : <p className="lead">{best.note}</p>}
        <CeilingBars oracle={oracle} />
      </section>
      <p>In the tables below, attacks whose search was cut short, or never made, are undecided. They do not count as stopped.</p>
      {Object.entries(oracle.security).map(([variant, found]) => {
        const reach = variant === "as-configured" ? reachFinding(oracle) : null;
        return (
          <section key={variant} aria-label={`At worst${variantName(variant)}`}>
            <h3>{reach?.sentence ?? `If the reader lies${variantName(variant)}`}</h3>
            {reach === null ? null : <p className="lead">{goalText(reach.note)}</p>}
            <ReachTable oracle={oracle} variant={variant} found={found} />
          </section>
        );
      })}
    </div>
  );
}

const browserFetch: Fetch = (input, init) => fetch(input, init);

export function OraclePanel({ fetcher = browserFetch }: { fetcher?: Fetch }) {
  return (
    <Panel title="The best and the worst case, worked out without a model" collapsible defaultOpen={false}>
      <Body fetcher={fetcher} />
    </Panel>
  );
}
