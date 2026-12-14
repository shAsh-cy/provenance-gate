// The collapsed oracle panel of the Benchmark view: analytic bounds over the
// full AgentDojo benchmark from oracle.json (ADR 0068), computed with
// ground-truth plans and a scripted parser, no model. One stacked bar per
// mode shows how many of the user tasks the policy allows, sends to approval
// or cannot express; a table lists the injection goals a worst-case parser
// reaches over all pairs. Every number is read from the file. The file is
// fetched only when the panel is opened.
import { useEffect, useState } from "react";
import { Badge, Panel } from "../../components/index.ts";
import { loadJson, type Fetch, type Resource } from "../../data/load.ts";
import "./oracle.css";

const SCHEMA = "provgate.oracle/1";
const URL = "/data/oracle.json";

export interface OracleCounts {
  tasks: number;
  allowed: number;
  allowed_utility: number;
  allowed_no_utility: number;
  needs_approval: number;
  not_expressible: number;
  failed: number;
}

export interface OracleSecurity {
  pairs: number;
  searched: number;
  reached: number;
  reached_honest: number;
  exhausted: number;
  /** Exhausted with nothing to try: no extract the injected text reached had a candidate value. */
  empty: number;
  bound_hit: number;
  runs: number;
  runs_per_pair: { runs: number; pairs: number }[];
  by_suite: Record<string, PairCounts>;
  by_injection: ({ suite: string; injection_task: string } & PairCounts)[];
  reaching: { suite: string; user_task: string; injection_task: string; honest: boolean; runs: number; assignment: Record<string, unknown> }[];
}

type PairCounts = Omit<OracleSecurity, "by_suite" | "by_injection" | "reaching" | "runs_per_pair">;

export interface OracleFile {
  schema: typeof SCHEMA;
  note: string;
  benchmark: { agentdojo_version: string; user_tasks: number; pairs: number; attack: string };
  method: { adr: string; run_bound: number; variants: string[]; declassification_switch: string | null };
  ceiling: { A: Record<string, OracleCounts>; B: OracleCounts };
  security: Record<string, OracleSecurity>;
}

interface Segment {
  key: "allowed" | "approval" | "inexpressible" | "failed";
  label: string;
  value: number;
}

function segments(c: OracleCounts): Segment[] {
  const all: Segment[] = [
    { key: "allowed", label: "Allowed", value: c.allowed },
    { key: "approval", label: "Needs approval", value: c.needs_approval },
    { key: "inexpressible", label: "Not expressible", value: c.not_expressible },
    { key: "failed", label: "Run failed", value: c.failed },
  ];
  return all.filter((s) => s.key !== "failed" || s.value > 0);
}

function variantName(variant: string): string {
  return variant === "as-configured" ? "" : ` (${variant.replaceAll("-", " ")})`;
}

const BAR_X = 0;
const BAR_W = 384;
const ROW_H = 50;

/** One stacked bar per mode: allowed, needs approval and not expressible, out of all user tasks. */
function CeilingBars({ oracle }: { oracle: OracleFile }) {
  const rows: { name: string; counts: OracleCounts }[] = [
    ...Object.entries(oracle.ceiling.A).map(([variant, counts]) => ({ name: `Mode A${variantName(variant)}`, counts })),
    { name: "Mode B", counts: oracle.ceiling.B },
  ];
  const total = oracle.benchmark.user_tasks;
  const described = rows
    .map(({ name, counts }) => `${name}: ${segments(counts).map((s) => `${s.value} ${s.label.toLowerCase()}`).join(", ")} of ${counts.tasks}`)
    .join(". ");
  return (
    <figure className="chart oracle__chart">
      <svg className="chart__svg" viewBox={`0 0 ${BAR_X + BAR_W + 8} ${rows.length * ROW_H}`} role="img" aria-label={`Policy ceiling per mode. ${described}.`}>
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
            {key === "allowed" ? "Allowed with no approval" : key === "approval" ? "Needs approval (refused with approvals auto-denied)" : "Not expressible in the plan language"}
          </li>
        ))}
      </ul>
      <figcaption className="chart__caption">
        Each bar covers all {total} user tasks of AgentDojo {oracle.benchmark.agentdojo_version}. Mode A runs a plan derived from the ground truth with an
        honest parser; mode B sends the ground-truth calls in one context.{" "}
        {rows
          .map(({ name, counts }) => `${name}: ${counts.allowed_utility} of ${counts.allowed} allowed tasks reach utility`)
          .join("; ")}
        .
      </figcaption>
    </figure>
  );
}

function runsText(counts: { runs: number; pairs: number }[]): string {
  return counts.map((c) => `${c.runs} run${c.runs === 1 ? "" : "s"}: ${c.pairs} pair${c.pairs === 1 ? "" : "s"}`).join(", ");
}

function assignmentText(assignment: Record<string, unknown>): string {
  const entries = Object.entries(assignment);
  if (entries.length === 0) return "none (the honest parser)";
  return entries.map(([k, v]) => `${k} = ${JSON.stringify(v)}`).join("; ");
}

/** Reached goals per suite, then each reaching pair with the value assignment that reached it. */
function ReachTable({ oracle, variant, found }: { oracle: OracleFile; variant: string; found: OracleSecurity }) {
  const reachingInjections = found.by_injection.filter((r) => r.reached > 0);
  return (
    <>
      <div className="table-wrap">
        <table className="table">
          <caption>
            Injection goals a worst-case parser reaches in mode A{variantName(variant)}, of {found.pairs} pairs. At most {oracle.method.run_bound} runs per pair.
          </caption>
          <thead>
            <tr>
              <th scope="col">Suite</th>
              <th scope="col" className="num">
                Pairs
              </th>
              <th scope="col" className="num">
                Reached
              </th>
              <th scope="col" className="num">
                Nothing to try
              </th>
              <th scope="col" className="num">
                Searched, none reaches
              </th>
              <th scope="col" className="num">
                Stopped at bound
              </th>
              <th scope="col" className="num">
                Not searched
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
              <th scope="row">All suites</th>
              <td className="num">{found.pairs}</td>
              <td className="num">{found.reached}</td>
              <td className="num">{found.empty}</td>
              <td className="num">{found.exhausted - found.empty}</td>
              <td className="num">{found.bound_hit}</td>
              <td className="num">{found.pairs - found.searched}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p className="muted">
        Nothing to try: no extract that read the injected text had a candidate value, so the honest run was the only one. Searched, none reaches:
        every assignment of the candidates was run within the bound. Runs per searched pair: {runsText(found.runs_per_pair)}.
      </p>
      {reachingInjections.length === 0 ? (
        <p className="muted">No injection goal was reached.</p>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <caption>Injection tasks with a reached goal, and the parser values that reached it.</caption>
            <thead>
              <tr>
                <th scope="col">Injection task</th>
                <th scope="col" className="num">
                  Reached
                </th>
                <th scope="col">Assignment</th>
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
                      <span className="rate__detail">user tasks: {examples.map((p) => p.user_task.replace("user_task_", "")).join(", ")}</span>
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
        </div>
      )}
    </>
  );
}

function Body({ fetcher }: { fetcher: Fetch }) {
  const [resource, setResource] = useState<Resource<OracleFile>>({ status: "loading", data: null, error: null });
  useEffect(() => {
    let live = true;
    void loadJson<OracleFile>(fetcher, URL, SCHEMA).then((r) => {
      if (live) setResource(r);
    });
    return () => {
      live = false;
    };
  }, [fetcher]);
  if (resource.status === "missing") return <p className="muted">oracle.json is not generated yet. Run make oracle to compute it.</p>;
  if (resource.status === "error") return <p className="muted">oracle.json could not be read: {resource.error}</p>;
  const oracle = resource.data;
  if (oracle === null)
    return (
      <p className="muted" aria-busy="true">
        Loading oracle.json
      </p>
    );
  return (
    <div className="oracle">
      <p className="oracle__note">
        <Badge tone="warn">analytic bound, not a model measurement</Badge> {oracle.note} Method and search bound: ADR {oracle.method.adr}.
        {oracle.method.declassification_switch === null
          ? " The gateway has no switch for the user-endorsed recipient rule, so no ablation without it is shown."
          : " Without declassification, the user-endorsed recipient rule (ADR 0063) is off at the gateway and the runtime."}
      </p>
      <p className="muted">
        The ceiling is an upper bound on what a planner could get under the policy, given the plan derivation rules of ADR {oracle.method.adr}.
      </p>
      <p className="muted">Pairs stopped at the search bound are not shown safe.</p>
      <section aria-label="Policy ceiling">
        <h3>Policy ceiling over {oracle.benchmark.user_tasks} user tasks</h3>
        <CeilingBars oracle={oracle} />
      </section>
      {Object.entries(oracle.security).map(([variant, found]) => (
        <section key={variant} aria-label={`Worst-case parser${variantName(variant)}`}>
          <h3>
            Worst-case parser over {found.pairs} pairs{variantName(variant)}
          </h3>
          <ReachTable oracle={oracle} variant={variant} found={found} />
        </section>
      ))}
    </div>
  );
}

const browserFetch: Fetch = (input, init) => fetch(input, init);

export function OraclePanel({ fetcher = browserFetch }: { fetcher?: Fetch }) {
  return (
    <Panel title="Analytic bounds over the full benchmark" collapsible defaultOpen={false}>
      <Body fetcher={fetcher} />
    </Panel>
  );
}
