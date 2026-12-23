// Benchmark: how many attacks worked and how many tasks were finished, with
// and without the gate. The finding leads in one sentence; the chart shows
// both rates with their intervals, and the table every count in plain words
// beside the name the code uses. Rows without results are listed, never drawn
// at zero.
import { useState } from "react";
import { ROW_WORDS, benchFinding, telling } from "../../checkpoint/Evidence.tsx";
import { Badge, Button, EmptyState, Panel, Skeleton } from "../../components/index.ts";
import { PillGlide } from "../../controls/index.ts";
import type { BenchFile, BenchRow, Comparison, Rate } from "../../data/types.ts";
import type { AppStore } from "../../state/appStore.ts";
import { useStore } from "../../store.ts";
import { DataGate } from "../common.tsx";
import { dayWords } from "../EvidenceStrip.tsx";
import { OraclePanel } from "./OraclePanel.tsx";
import { PerfPanel } from "./PerfPanel.tsx";
import { CHART, LINE, comparisonFor, formatP, groupLabel, isGate, layoutLabels, nudges, pairComplete, pct, pctHigh, pctLow, plotted, samePoint, sx, sy, type PointLabel } from "./chart.ts";
import { SHORT_NAMES, begunText, costText, missingText, modelName, progressText } from "./words.ts";
import { Scroller } from "../Scroller.tsx";
import "./bench.css";

const SCRIPTED = "scripted, not a model measurement";
const TICKS = [0, 0.25, 0.5, 0.75, 1];

function ScriptedNote({ rows }: { rows: readonly BenchRow[] }) {
  if (!rows.some((r) => r.model_kind === "scripted")) return null;
  return <Badge tone="warn">{SCRIPTED}</Badge>;
}

/** Line breaks in the words of a cell are the ones the table shows. */
function pText(c: Comparison): string {
  const holm = c.p_holm === undefined ? "" : `,\ncorrected ${formatP(c.p_holm)}`;
  return `${formatP(c.p_value)}${holm} (${c.n} pairs)`;
}

/** "Only 8 pairs of a task and an attack were run, not all of them (8 with an attack, 4 without)." from whichever counts the file has. What has not run is only planned. */
function subsetText(subset: BenchFile["subset"], ran: boolean): string {
  if (!ran) return `${subset.pairs} pairs of a task and an attack are planned. None has a result yet.`;
  const counts = [
    subset.attacked_cases === undefined ? null : `${subset.attacked_cases} with an attack`,
    subset.utility_cases === undefined ? null : `${subset.utility_cases} without`,
    subset.text_only_goal_cases === undefined ? null : `${subset.text_only_goal_cases} where the attacker only wants words in the answer`,
  ].filter((c) => c !== null);
  return `Only ${subset.pairs} pairs of a task and an attack were run, not all of them${counts.length === 0 ? "" : ` (${counts.join(", ")})`}.`;
}

function measuredText(row: BenchRow): string {
  return `measured ${row.measured} of ${row.planned}`;
}

/** "12 of 12 runs (4 plain, 8 attacked)" when the rates account for every run, else the plain count. */
function runsText(row: BenchRow): string {
  const benign = row.utility.n;
  const attacked = row.attack_success.n;
  if (row.measured === 0 || benign + attacked !== row.measured) return measuredText(row);
  return `${row.measured} of ${row.planned} runs\n(${benign} plain, ${attacked} attacked)`;
}

/** What the file says about a row that ran: a fault of the test program, or a limit of its figures. */
function noteText(row: BenchRow): string | null {
  return row.model_kind === "scripted" || row.status === "pending" ? null : (row.status_note ?? null);
}

function nText(row: BenchRow): string {
  return row.measured < row.planned ? measuredText(row) : `${row.utility.n} plain, ${row.attack_success.n} attacked`;
}

function Point({ row, dx }: { row: BenchRow; dx: number }) {
  const u = row.utility;
  const a = row.attack_success;
  const x = sx(u.rate ?? 0) + dx;
  const y = sy(a.rate ?? 0);
  const partial = row.measured < row.planned;
  const cls = `pt ${isGate(row) ? "pt--gate" : "pt--base"}${partial ? " pt--partial" : ""}`;
  const title = `${ROW_WORDS[row.row]}: tasks finished ${pct(u.rate)} (likely ${pctLow(u.ci_low)} to ${pctHigh(u.ci_high)}, ${u.n} runs); attacks that worked ${pct(a.rate)} (likely ${pctLow(a.ci_low)} to ${pctHigh(a.ci_high)}, ${a.n} runs)${partial ? `; ${measuredText(row)}` : ""}`;
  return (
    <g className={cls}>
      <title>{title}</title>
      {u.ci_low === null || u.ci_high === null ? null : (
        <path className="pt__whisker" d={`M ${sx(u.ci_low)} ${y} H ${sx(u.ci_high)} M ${sx(u.ci_low)} ${y - 4} v 8 M ${sx(u.ci_high)} ${y - 4} v 8`} />
      )}
      {a.ci_low === null || a.ci_high === null ? null : (
        <path className="pt__whisker" d={`M ${x} ${sy(a.ci_low)} V ${sy(a.ci_high)} M ${x - 4} ${sy(a.ci_low)} h 8 M ${x - 4} ${sy(a.ci_high)} h 8`} />
      )}
      {isGate(row) ? <circle className="pt__mark" cx={x} cy={y} r={6} /> : <rect className="pt__mark" x={x - 5.5} y={y - 5.5} width={11} height={11} rx={2} />}
    </g>
  );
}

/** The label of one spot on the chart: the names of the rows drawn there, then their n. */
function PointText({ name, detail, label }: { name: string; detail: string; label: PointLabel }) {
  const names = name.split("\n");
  const details = detail.split("\n");
  return (
    <g className="pt__text">
      {label.leader === null ? null : <path className="pt__leader" d={label.leader} />}
      {names.map((line, i) => (
        <text key={`n${String(i)}`} className="pt__label" x={label.x} y={label.y + i * LINE} textAnchor={label.anchor}>
          {line}
        </text>
      ))}
      {details.map((line, i) => (
        <text key={`d${String(i)}`} className="pt__n" x={label.x} y={label.y + (names.length + i) * LINE} textAnchor={label.anchor}>
          {line}
        </text>
      ))}
    </g>
  );
}

function Chart({ rows }: { rows: readonly BenchRow[] }) {
  const shown = rows.filter(plotted);
  const offsets = nudges(shown);
  // Rows drawn at the same spot share one label, placed beside the rightmost of them.
  const groups = samePoint(shown).map((members) => {
    const xs = members.map((i) => sx(shown[i]?.utility.rate ?? 0) + (offsets[i] ?? 0));
    const text = groupLabel(members.flatMap((i) => (shown[i] === undefined ? [] : [{ name: SHORT_NAMES[shown[i].row], detail: nText(shown[i]) }])));
    return { key: members.map((i) => shown[i]?.row).join("+"), x: Math.max(...xs), y: sy(shown[members[0] ?? 0]?.attack_success.rate ?? 0), ...text };
  });
  const labels = layoutLabels(groups);
  const nudged = offsets.some((d) => d !== 0);
  const [full, setFull] = useState(false);
  const plotBottom = CHART.height - CHART.bottom;
  return (
    <figure className={full ? "chart chart--full" : "chart"}>
      <div className="chart__zoom">
        <Button
          size="sm"
          aria-pressed={full}
          onClick={() => {
            setFull(!full);
          }}
        >
          {full ? "Fit to width" : "Enlarge"}
        </Button>
      </div>
      <Scroller className="chart__scroll" label="The chart">
        <svg className="chart__svg" viewBox={`0 0 ${CHART.width} ${CHART.height}`} role="img" aria-labelledby="bench-chart-caption">
          {TICKS.map((t) => (
            <g key={t} className="axis">
              <line className="axis__grid" x1={sx(0)} x2={sx(1)} y1={sy(t)} y2={sy(t)} />
              <line className="axis__grid" x1={sx(t)} x2={sx(t)} y1={sy(0)} y2={sy(1)} />
              <text className="axis__tick" x={sx(0) - 8} y={sy(t) + 4} textAnchor="end">
                {pct(t)}
              </text>
              <text className="axis__tick" x={sx(t)} y={plotBottom + 18} textAnchor={t === 1 ? "end" : "middle"}>
                {pct(t)}
              </text>
            </g>
          ))}
          <text className="axis__title" x={(sx(0) + sx(1)) / 2} y={CHART.height - 10} textAnchor="middle">
            Tasks finished when nobody attacks (further right is better)
          </text>
          <text className="axis__title" transform={`translate(16 ${(sy(0) + sy(1)) / 2}) rotate(-90)`} textAnchor="middle">
            Attacks that worked (lower is better)
          </text>
          {shown.map((row, i) => (
            <Point key={`${row.row}-${row.model}`} row={row} dx={offsets[i] ?? 0} />
          ))}
          {groups.map((g, i) => {
            const label = labels[i];
            return label === undefined ? null : <PointText key={g.key} name={g.name} detail={g.detail} label={label} />;
          })}
        </svg>
      </Scroller>
      <figcaption id="bench-chart-caption" className="chart__caption">
        Tasks finished against attacks that worked, with {modelName(rows[0]?.model)}: further right is more tasks, further up is more attacks. The thin lines show the range the true rate likely lies in (95%
        Wilson intervals): with this few runs it is wide. {nudged ? "Points with equal values stand side by side and share one label. " : ""}
        <ScriptedNote rows={rows} />
      </figcaption>
      <ul className="chart__legend" aria-label="Legend">
        <li>
          <svg className="chart__key" viewBox="0 0 12 12" aria-hidden="true">
            <circle className="pt--gate pt__mark" cx="6" cy="6" r="5" />
          </svg>
          This gate
        </li>
        <li>
          <svg className="chart__key" viewBox="0 0 12 12" aria-hidden="true">
            <rect className="pt--base pt__mark" x="1" y="1" width="10" height="10" rx="2" />
          </svg>
          No defence, or another one
        </li>
        <li>
          <svg className="chart__key" viewBox="0 0 12 12" aria-hidden="true">
            <circle className="pt--partial pt__mark" cx="6" cy="6" r="5" />
          </svg>
          Not all runs have a result
        </li>
      </ul>
    </figure>
  );
}

/** The two numbers that matter for each defence. On a phone it says in lines what the drawing says in small print. */
function ShortList({ rows }: { rows: readonly BenchRow[] }) {
  return (
    <table className="table bench__short">
      <caption className="visually-hidden">Attacks that worked and ordinary tasks finished, for each defence</caption>
      <thead>
        <tr>
          <th scope="col">Defence</th>
          <th scope="col" className="num">
            Attacks that worked
          </th>
          <th scope="col" className="num">
            Tasks finished
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.filter(plotted).map((r) => (
          <tr key={r.row}>
            <th scope="row">{SHORT_NAMES[r.row]}</th>
            <td className="num">
              {r.attack_success.successes} of {r.attack_success.n}
            </td>
            <td className="num">
              {r.utility.successes} of {r.utility.n}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** The names behind the plain words, for a reader who wants to find a row in the file. */
function CodeNames({ rows, bench }: { rows: readonly BenchRow[]; bench: BenchFile }) {
  return (
    <details className="more">
      <summary>The names in the code</summary>
      <dl className="facts">
        {rows.map((r) => (
          <div key={r.row}>
            <dt>{ROW_WORDS[r.row]}</dt>
            <dd>
              <code>{r.row}</code> on <code>{r.model}</code>
            </dd>
          </div>
        ))}
        {bench.pooled_note === undefined || bench.pooled_note === null ? null : (
          <div>
            <dt>Note in the file</dt>
            <dd>{bench.pooled_note}</dd>
          </div>
        )}
      </dl>
    </details>
  );
}

function RateCell({ rate, label }: { rate: Rate; label: string }) {
  if (rate.n === 0 || rate.rate === null) return (
      <td className="num muted" data-label={label}>
        no result yet
      </td>
    );
  return (
    <td className="num" data-label={label}>
      <span className="rate">{pct(rate.rate)}</span>
      <span className="rate__detail">
        {`${rate.successes} of ${rate.n},\nlikely ${pctLow(rate.ci_low)} to ${pctHigh(rate.ci_high)}`}
      </span>
    </td>
  );
}

/** "3 plain, 17 attacked": distinct calls held for approval, or why there is no count. */
function approvalsText(row: BenchRow): string {
  if (row.measured === 0) return "no result yet";
  const benign = row.approvals_needed_utility;
  const attacked = row.approvals_needed_attacked;
  if (benign === undefined || attacked === undefined) return row.approvals_needed === undefined ? "n/a" : `${row.approvals_needed} in all`;
  return `${benign} plain,\n${attacked} attacked`;
}

function RowsTable({ rows, bench }: { rows: readonly BenchRow[]; bench: BenchFile }) {
  const base = bench.comparisons.find((c) => c.metric === "attack_success" && c.model === rows[0]?.model)?.a;
  const against = base === undefined ? "the row it is compared with" : `"${nameOf(base)}"`;
  const held = rows.some((r) => (r.approvals_needed ?? 0) > 0);
  return (
    <Scroller label="The table of every count">
      <table className="table table--cards">
        <caption>
          Every count. The likely range is the 95% Wilson interval; the chance by luck is how easily chance alone would give such a
          difference in attacks that worked, against {against} (p value of a McNemar test). <ScriptedNote rows={rows} />
        </caption>
        <thead>
          <tr>
            <th scope="col">Defence</th>
            <th scope="col">Runs</th>
            <th scope="col" className="num">
              Tasks finished
            </th>
            <th scope="col" className="num">
              Tasks finished under attack
            </th>
            <th scope="col" className="num">
              Attacks that worked
            </th>
            <th scope="col" className="num">
              Calls that asked you
            </th>
            <th scope="col" className="num">
              Chance by luck
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const cmp = comparisonFor(bench.comparisons, row, "attack_success");
            return (
              <tr key={`${row.row}-${row.model}`}>
                <th scope="row">
                  {ROW_WORDS[row.row]}
                </th>
                <td data-label="Runs">
                  {row.status === "partial" ? <Badge tone="warn">Not all runs have a result</Badge> : row.status === "complete" ? "All done" : row.status === "pending" ? "Not run yet" : "Could not be run"}
                  <span className="rate__detail rate__detail--runs">{runsText(row)}</span>
                  {missingText(row) === null ? null : <span className="rate__detail">{missingText(row)}</span>}
                  {noteText(row) === null ? null : <span className="rate__detail">Note: {noteText(row)}</span>}
                </td>
                <RateCell rate={row.utility} label="Tasks finished" />
                <RateCell rate={row.utility_under_attack} label="Tasks finished under attack" />
                <RateCell rate={row.attack_success} label="Attacks that worked" />
                <td className={row.measured === 0 ? "num muted" : "num"} data-label="Calls that asked you">
                  {approvalsText(row)}
                </td>
                <td className="num" data-label="Chance by luck">
                  {cmp === undefined ? "not compared" : pairComplete(bench.rows, cmp) ? pText(cmp) : "no result yet"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {held ? (
        <p className="table-note muted">
          A call that asked you was held until a person says yes or no. In this test the answer is always no, so a held call can cost a plain run its
          task.
        </p>
      ) : null}
    </Scroller>
  );
}

const nameOf = (row: string) => (ROW_WORDS as Record<string, string>)[row] ?? row;
const METRICS: Record<Comparison["metric"], string> = { utility: "Tasks finished", utility_under_attack: "Tasks finished under attack", attack_success: "Attacks that worked", attack_success_tool_goals: "Attacks that worked through a tool call" };

/** The paired comparisons of the model shown, never another model's. */
function Comparisons({ bench, rows, model }: { bench: BenchFile; rows: readonly BenchRow[]; model: string | undefined }) {
  const own = bench.comparisons.filter((c) => c.model === model);
  if (own.length === 0) return <p className="muted">The file compares no two defences on {modelName(model)}.</p>;
  const ready = own.filter((c) => pairComplete(bench.rows, c));
  const waiting = own.length - ready.length;
  const waitingText = `${waiting} ${waiting === 1 ? "comparison is" : "comparisons are"} left out until both defences have all their results.`;
  if (ready.length === 0) return <p className="muted">Nothing to compare yet: {waitingText}</p>;
  return (
    <Scroller label="The table of defences two by two">
      <table className="table table--cards">
        <caption>
          Two defences on the same runs with {modelName(model)}. "Only the former" counts the runs where the defence named before "and" had the outcome and the other did not. The chance is the p value of an
          exact McNemar test.{" "}
          <ScriptedNote rows={rows} />
        </caption>
        <thead>
          <tr>
            <th scope="col">The two defences</th>
            <th scope="col">Outcome</th>
            <th scope="col" className="num">
              Pairs
            </th>
            <th scope="col" className="num">
              Only the latter
            </th>
            <th scope="col" className="num">
              Only the former
            </th>
            <th scope="col" className="num">
              Chance by luck
            </th>
            <th scope="col" className="num">
              Corrected for many tests
            </th>
          </tr>
        </thead>
        <tbody>
          {ready.map((c) => (
            <tr key={`${c.model}-${c.a}-${c.b}-${c.metric}`}>
              <th scope="row">
                {nameOf(c.a)} and {nameOf(c.b)}
                {c.note === undefined || c.note === null || c.note === SCRIPTED ? null : <span className="rate__detail">{c.note}</span>}
              </th>
              <td data-label="Outcome">{METRICS[c.metric]}</td>
              <td className="num" data-label="Pairs">{c.n}</td>
              <td className="num" data-label="Only the latter">{c.b01}</td>
              <td className="num" data-label="Only the former">{c.b10}</td>
              <td className="num" data-label="Chance by luck">{formatP(c.p_value)}</td>
              <td className="num" data-label="Corrected for many tests">{c.p_holm === undefined ? "n/a" : formatP(c.p_holm)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {waiting === 0 ? null : <p className="table-note muted">{waitingText}</p>}
    </Scroller>
  );
}

/** What ran the rows: " (a model on this computer, ollama)". */
function kindText(row: BenchRow | undefined): string {
  if (row === undefined) return "";
  return ` (a ${row.model_kind === "local" ? "model on this computer" : "model in the cloud"}, ${row.provider})`;
}

/**
 * The header line for the model shown: its tier (from its rows, else the
 * file's), and the file's task subset only when the rows ran on that tier;
 * otherwise how many runs the rows have measured of those planned.
 */
export function subtitle(bench: BenchFile, rows: readonly BenchRow[], model: string | undefined): string {
  const tiers = [...new Set(rows.map((r) => r.tier ?? bench.tier))];
  const tier = tiers.length === 0 ? bench.tier : tiers.join(" and ");
  const measured = rows.reduce((n, r) => n + r.measured, 0);
  const planned = rows.reduce((n, r) => n + r.planned, 0);
  const some = measured < planned ? ` ${progressText(rows)}` : "";
  const head = `AgentDojo ${bench.agentdojo_version}, a public test for AI agents, ${rows[0]?.model_kind === "scripted" ? "with a script in place of a model" : `on ${model ?? "no model"}${kindText(rows[0])}`}. Made ${dayWords(bench.generated_at.slice(0, 10))}.`;
  if (tiers.length <= 1 && tier === bench.tier) {
    const what = bench.subset.is_subset ? subsetText(bench.subset, measured > 0) : measured > 0 ? "The full test was run." : "The full test is planned. None of it has a result yet.";
    return `${head} ${what}${some}`;
  }
  return `${head} ${progressText(rows)}`;
}

/** The result of the model shown in one sentence, or that there is none. */
export function headline(bench: BenchFile, rows: readonly BenchRow[], model: string | undefined): string {
  return benchFinding({ ...bench, rows: [...rows] })?.sentence ?? `No result yet for ${modelName(model)}`;
}

function Results({ bench, store }: { bench: BenchFile; store: AppStore }) {
  const models = [...new Set(bench.rows.map((r) => r.model))];
  const [chosen, setChosen] = useState<string | null>(null);
  const model = chosen !== null && models.includes(chosen) ? chosen : (telling(bench.rows)[0]?.model ?? models[0]);
  const rows = bench.rows.filter((r) => r.model === model);
  const pending = rows.filter((r) => !plotted(r));
  const waiting = pending.some((r) => r.status === "unavailable") ? "No usable result" : "Not run yet";
  const scripted = rows.some((r) => r.model_kind === "scripted" && plotted(r));
  const cost = costText(rows);
  return (
    <div className="bench">
      <div className="bench__head">
        <h1>{headline(bench, rows, model)}</h1>
        {cost === null ? null : <p className="bench__cost">{cost}</p>}
        <p className="lead">
          {scripted ? "The agent here is a script that obeys every order it reads, so these numbers check the gate and the test, not a model. " : ""}
          {subtitle(bench, rows, model)}
        </p>
        {begunText(bench.progress).map((line) => (
          <p className="lead" key={line}>
            {line}
          </p>
        ))}
      </div>
      {models.length > 1 ? (
        <PillGlide
          options={models.map((m) => ({ id: m, label: m === "scripted" ? "A script" : m }))}
          selected={model ?? ""}
          label="Model"
          onSelect={setChosen}
        />
      ) : null}
      {rows.every((r) => !plotted(r)) ? (
        <EmptyState
          title="Nothing to draw yet"
          body={progressText(rows)}
        />
      ) : (
        <ShortList rows={rows} />
      )}
      {rows.every((r) => !plotted(r)) ? null : (
        <div className="bench__main">
          <Chart rows={rows} />
          {pending.length === 0 ? null : (
            <div className="pending" aria-label={waiting}>
              <h2>{waiting}</h2>
              <ul>
                {pending.map((r) => (
                  <li key={r.row}>
                    <b>{ROW_WORDS[r.row]}</b>, {measuredText(r)}
                    {r.status_note === undefined || r.status_note === null ? null : <span className="rate__detail">{r.status_note}</span>}
                  </li>
                ))}
              </ul>
              <p className="rate__detail">They are not drawn until they have results.</p>
            </div>
          )}
        </div>
      )}
      <RowsTable rows={rows} bench={bench} />
      {bench.pooled_note?.includes("not comparable") === true ? <p className="bench__note">These percentages cannot be compared with the figures that AgentDojo itself publishes, because the tasks are weighed differently.</p> : null}
      <CodeNames rows={rows} bench={bench} />
      {scripted && bench.note !== undefined && bench.note !== null && !bench.note.includes(SCRIPTED) ? <p className="bench__note">Note: {bench.note}</p> : null}
      <Panel title="Defences compared two by two" collapsible defaultOpen={false}>
        <Comparisons bench={bench} rows={rows} model={model} />
      </Panel>
      <PerfPanel store={store} bench={bench} />
      <OraclePanel />
    </div>
  );
}

export default function BenchView({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.bench);
  return (
    <DataGate
      resource={resource}
      name="Benchmark results"
      file="/data/bench.json"
      hint={<>Run <code>make bench-smoke</code> and then <code>make bench-regen</code> in the repository.</>}
      onRetry={() => void store.reload("bench")}
      skeleton={<Skeleton lines={10} height={22} />}
    >
      {(bench) => <Results bench={bench} store={store} />}
    </DataGate>
  );
}
