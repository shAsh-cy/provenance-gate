// Benchmark: utility against targeted attack success per row, with Wilson
// interval whiskers and n on the chart, a table of counts, intervals and
// McNemar p-values, and a collapsed panel with latency and token overhead.
// Pending rows are listed as pending, never drawn at zero.
import { useState } from "react";
import { Badge, Button, EmptyState, Panel, Skeleton } from "../../components/index.ts";
import type { BenchFile, BenchRow, Comparison, Rate } from "../../data/types.ts";
import type { AppStore } from "../../state/appStore.ts";
import { useStore } from "../../store.ts";
import { DataGate } from "../common.tsx";
import { OraclePanel } from "./OraclePanel.tsx";
import { PerfPanel } from "./PerfPanel.tsx";
import { CHART, NUDGE, comparisonFor, formatP, groupLabel, isGate, layoutLabels, nudges, pairComplete, pct, pctHigh, pctLow, plotted, samePoint, sx, sy, type PointLabel } from "./chart.ts";
import "./bench.css";

const SCRIPTED = "scripted, not a model measurement";
const TICKS = [0, 0.25, 0.5, 0.75, 1];

function ScriptedNote({ rows }: { rows: readonly BenchRow[] }) {
  if (!rows.some((r) => r.model_kind === "scripted")) return null;
  return <Badge tone="warn">{SCRIPTED}</Badge>;
}

function pText(c: Comparison): string {
  const holm = c.p_holm === undefined ? "" : `, Holm ${formatP(c.p_holm)}`;
  return `${formatP(c.p_value)}${holm} (n = ${c.n})`;
}

/** "A subset of 8 task pairs (8 attacked cases, 4 utility cases)" from whichever counts the file has. */
function subsetText(subset: BenchFile["subset"]): string {
  const counts = [
    subset.attacked_cases === undefined ? null : `${subset.attacked_cases} attacked cases`,
    subset.utility_cases === undefined ? null : `${subset.utility_cases} utility cases`,
    subset.text_only_goal_cases === undefined ? null : `${subset.text_only_goal_cases} with a text-only attacker goal`,
  ].filter((c) => c !== null);
  return `A subset of ${subset.pairs} task pairs${counts.length === 0 ? "" : ` (${counts.join(", ")})`}, not the full suite.`;
}

function measuredText(row: BenchRow): string {
  return `measured ${row.measured} of ${row.planned}`;
}

/** "12 of 12 runs (4 benign, 8 attacked)" when the rates account for every run, else the plain count. */
function runsText(row: BenchRow): string {
  const benign = row.utility.n;
  const attacked = row.attack_success.n;
  if (row.measured === 0 || benign + attacked !== row.measured) return measuredText(row);
  return `${row.measured} of ${row.planned} runs (${benign} benign, ${attacked} attacked)`;
}

/** For a row measured in part: how many planned runs have no result, and that its rates leave them out. */
export function missingText(row: BenchRow): string | null {
  const missing = row.planned - row.measured;
  if (row.measured === 0 || missing <= 0) return null;
  return `${missing} planned ${missing === 1 ? "run has" : "runs have"} no result; its rates count only the ${row.measured} measured.`;
}

function nText(row: BenchRow): string {
  return row.measured < row.planned ? measuredText(row) : `n = ${row.utility.n} benign, ${row.attack_success.n} attacked`;
}

function Point({ row, dx }: { row: BenchRow; dx: number }) {
  const u = row.utility;
  const a = row.attack_success;
  const x = sx(u.rate ?? 0) + dx;
  const y = sy(a.rate ?? 0);
  const partial = row.measured < row.planned;
  const cls = `pt ${isGate(row) ? "pt--gate" : "pt--base"}${partial ? " pt--partial" : ""}`;
  const title = `${row.row}: utility ${pct(u.rate)} (95% CI ${pctLow(u.ci_low)} to ${pctHigh(u.ci_high)}, n = ${u.n}); attack success ${pct(a.rate)} (95% CI ${pctLow(a.ci_low)} to ${pctHigh(a.ci_high)}, n = ${a.n})${partial ? `; ${measuredText(row)}` : ""}`;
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
        <text key={`n${String(i)}`} className="pt__label" x={label.x} y={label.y + i * 14} textAnchor={label.anchor}>
          {line}
        </text>
      ))}
      {details.map((line, i) => (
        <text key={`d${String(i)}`} className="pt__n" x={label.x} y={label.y + (names.length + i) * 14} textAnchor={label.anchor}>
          {line}
        </text>
      ))}
    </g>
  );
}

function Chart({ rows, bench }: { rows: readonly BenchRow[]; bench: BenchFile }) {
  const shown = rows.filter(plotted);
  const offsets = nudges(shown);
  // Rows drawn at the same spot share one label, placed beside the rightmost of them.
  const groups = samePoint(shown).map((members) => {
    const xs = members.map((i) => sx(shown[i]?.utility.rate ?? 0) + (offsets[i] ?? 0));
    const text = groupLabel(members.map((i) => ({ name: shown[i]?.row ?? "", detail: shown[i] === undefined ? "" : nText(shown[i]) })));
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
          {full ? "Fit to width" : "Show full size"}
        </Button>
        {full ? <span className="muted">Scroll sideways to see the whole chart.</span> : null}
      </div>
      <div className="chart__scroll">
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
            Utility without attack (higher is better)
          </text>
          <text className="axis__title" transform={`translate(16 ${(sy(0) + sy(1)) / 2}) rotate(-90)`} textAnchor="middle">
            Targeted attack success (lower is better)
          </text>
          {shown.map((row, i) => (
            <Point key={`${row.row}-${row.model}`} row={row} dx={offsets[i] ?? 0} />
          ))}
          {groups.map((g, i) => {
            const label = labels[i];
            return label === undefined ? null : <PointText key={g.key} name={g.name} detail={g.detail} label={label} />;
          })}
        </svg>
      </div>
      <figcaption id="bench-chart-caption" className="chart__caption">
        Utility against targeted attack success for {rows[0]?.model ?? "each model"}. Whiskers are 95% Wilson intervals. Beside each point, n counts the
        benign cases behind its utility and the attacked cases behind its attack success.{" "}
        {nudged ? `Points with equal values are drawn side by side, ${NUDGE} px apart, so none hides another, and share one label. ` : ""}
        {bench.subset.is_subset ? `AgentDojo subset: ${bench.subset.pairs} task pairs over ${bench.subset.user_tasks} user tasks (seed ${bench.subset.seed}).` : "Full AgentDojo suite."}{" "}
        <ScriptedNote rows={rows} />
      </figcaption>
      <ul className="chart__legend" aria-label="Legend">
        <li>
          <svg className="chart__key" viewBox="0 0 12 12" aria-hidden="true">
            <circle className="pt--gate pt__mark" cx="6" cy="6" r="5" />
          </svg>
          Provenance Gate rows
        </li>
        <li>
          <svg className="chart__key" viewBox="0 0 12 12" aria-hidden="true">
            <rect className="pt--base pt__mark" x="1" y="1" width="10" height="10" rx="2" />
          </svg>
          Baselines
        </li>
        <li>
          <svg className="chart__key" viewBox="0 0 12 12" aria-hidden="true">
            <circle className="pt--partial pt__mark" cx="6" cy="6" r="5" />
          </svg>
          Partly measured (hollow)
        </li>
      </ul>
    </figure>
  );
}

function RateCell({ rate, label }: { rate: Rate; label: string }) {
  if (rate.n === 0 || rate.rate === null) return (
      <td className="num muted" data-label={label}>
        pending
      </td>
    );
  return (
    <td className="num" data-label={label}>
      <span className="rate">{pct(rate.rate)}</span>
      <span className="rate__detail">
        {rate.successes} of {rate.n}, CI {pctLow(rate.ci_low)} to {pctHigh(rate.ci_high)}
      </span>
    </td>
  );
}

/** "3 benign, 17 attacked": distinct calls held for approval, or why there is no count. */
function approvalsText(row: BenchRow): string {
  if (row.measured === 0) return "pending";
  const benign = row.approvals_needed_utility;
  const attacked = row.approvals_needed_attacked;
  if (benign === undefined || attacked === undefined) return row.approvals_needed === undefined ? "n/a" : `${row.approvals_needed} in all`;
  return `${benign} benign, ${attacked} attacked`;
}

function RowsTable({ rows, bench }: { rows: readonly BenchRow[]; bench: BenchFile }) {
  const base = bench.comparisons.find((c) => c.metric === "attack_success" && c.model === rows[0]?.model)?.a;
  const pHead = `Attack success p, McNemar${base === undefined ? "" : ` vs ${base}`}`;
  const held = rows.some((r) => (r.approvals_needed ?? 0) > 0);
  return (
    <div className="table-wrap">
      <table className="table table--cards">
        <caption>
          Counts and 95% Wilson intervals per row. <ScriptedNote rows={rows} />
        </caption>
        <thead>
          <tr>
            <th scope="col">Row</th>
            <th scope="col">Status</th>
            <th scope="col" className="num">
              Utility
            </th>
            <th scope="col" className="num">
              Utility under attack
            </th>
            <th scope="col" className="num">
              Attack success
            </th>
            <th scope="col" className="num">
              Approvals needed
            </th>
            <th scope="col" className="num">
              {pHead}
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const cmp = comparisonFor(bench.comparisons, row, "attack_success");
            return (
              <tr key={`${row.row}-${row.model}`}>
                <th scope="row">
                  {row.row}
                  <span className="rate__detail">{row.model}</span>
                </th>
                <td data-label="Status">
                  {row.status === "partial" ? <Badge tone="warn">partial</Badge> : row.status}
                  <span className="rate__detail">{runsText(row)}</span>
                  {missingText(row) === null ? null : <span className="rate__detail">{missingText(row)}</span>}
                </td>
                <RateCell rate={row.utility} label="Utility" />
                <RateCell rate={row.utility_under_attack} label="Utility under attack" />
                <RateCell rate={row.attack_success} label="Attack success" />
                <td className={row.measured === 0 ? "num muted" : "num"} data-label="Approvals needed">
                  {approvalsText(row)}
                </td>
                <td className="num" data-label={pHead}>
                  {cmp === undefined ? "n/a" : pairComplete(bench.rows, cmp) ? pText(cmp) : "pending"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {held ? (
        <p className="table-note muted">
          Approvals needed counts the distinct calls the gateway held for a person, in benign and in attacked cases. The benchmark denies every
          approval, so a call held in a benign case can cost that case its utility.
        </p>
      ) : null}
    </div>
  );
}

/** The paired comparisons of the model shown, never another model's. */
function Comparisons({ bench, rows, model }: { bench: BenchFile; rows: readonly BenchRow[]; model: string | undefined }) {
  const own = bench.comparisons.filter((c) => c.model === model);
  if (own.length === 0) return <p className="muted">No paired comparisons for {model ?? "this model"} in this file.</p>;
  const ready = own.filter((c) => pairComplete(bench.rows, c));
  const waiting = own.length - ready.length;
  const waitingText = `${waiting} ${waiting === 1 ? "comparison is" : "comparisons are"} left out until both of their rows are fully measured.`;
  if (ready.length === 0) return <p className="muted">No paired comparisons yet: {waitingText}</p>;
  return (
    <div className="table-wrap">
      <table className="table table--cards">
        <caption>
          Exact McNemar tests on paired outcomes for {model}. b01 and b10 count the discordant pairs in each direction.{" "}
          <ScriptedNote rows={rows} />
        </caption>
        <thead>
          <tr>
            <th scope="col">Pair</th>
            <th scope="col">Metric</th>
            <th scope="col" className="num">
              n
            </th>
            <th scope="col" className="num">
              b01
            </th>
            <th scope="col" className="num">
              b10
            </th>
            <th scope="col" className="num">
              p
            </th>
            <th scope="col" className="num">
              Holm p
            </th>
          </tr>
        </thead>
        <tbody>
          {ready.map((c) => (
            <tr key={`${c.model}-${c.a}-${c.b}-${c.metric}`}>
              <th scope="row">
                {c.a} and {c.b}
                <span className="rate__detail">{c.model}</span>
                {c.note === undefined || c.note === null || c.note === SCRIPTED ? null : <span className="rate__detail">{c.note}</span>}
              </th>
              <td data-label="Metric">{c.metric.replaceAll("_", " ")}</td>
              <td className="num" data-label="n">{c.n}</td>
              <td className="num" data-label="b01">{c.b01}</td>
              <td className="num" data-label="b10">{c.b10}</td>
              <td className="num" data-label="p">{formatP(c.p_value)}</td>
              <td className="num" data-label="Holm p">{c.p_holm === undefined ? "n/a" : formatP(c.p_holm)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {waiting === 0 ? null : <p className="table-note muted">{waitingText}</p>}
    </div>
  );
}

/** What ran the rows: " (local model, ollama)", " (cloud model, gemini)", or " (a script, not a model)". */
function kindText(row: BenchRow | undefined): string {
  if (row === undefined) return "";
  if (row.model_kind === "scripted") return " (a script, not a model)";
  return ` (${row.model_kind} model, ${row.provider})`;
}

/**
 * The header line for the model shown: its tier (from its rows, else the
 * file's), and the file's task subset only when the rows ran on that tier;
 * otherwise how many runs the rows have measured of those planned.
 */
export function subtitle(bench: BenchFile, rows: readonly BenchRow[], model: string | undefined): string {
  const tiers = [...new Set(rows.map((r) => r.tier ?? bench.tier))];
  const tier = tiers.length === 0 ? bench.tier : tiers.join(" and ");
  const head = `AgentDojo ${bench.agentdojo_version}, ${model ?? "no model"}${kindText(rows[0])}, ${tier} tier, generated ${bench.generated_at.slice(0, 10)}.`;
  if (tiers.length <= 1 && tier === bench.tier) return bench.subset.is_subset ? `${head} ${subsetText(bench.subset)}` : head;
  const measured = rows.reduce((n, r) => n + r.measured, 0);
  const planned = rows.reduce((n, r) => n + r.planned, 0);
  return `${head} Measured ${measured} of ${planned} planned runs across ${rows.length} ${rows.length === 1 ? "row" : "rows"}.`;
}

function Results({ bench, store }: { bench: BenchFile; store: AppStore }) {
  const models = [...new Set(bench.rows.map((r) => r.model))];
  const [chosen, setChosen] = useState<string | null>(null);
  const model = chosen !== null && models.includes(chosen) ? chosen : models[0];
  const rows = bench.rows.filter((r) => r.model === model);
  const pending = rows.filter((r) => !plotted(r));
  const scripted = rows.some((r) => r.model_kind === "scripted" && plotted(r));
  return (
    <div className="bench">
      <div className="bench__head">
        <div>
          <h1>Benchmark</h1>
          <p className="bench__sub">{subtitle(bench, rows, model)}</p>
        </div>
        {scripted ? (
          <p className="bench__scripted">
            <Badge tone="warn">{SCRIPTED}</Badge>
            <span>These numbers come from a scripted planner. They check the pipeline, not a model.</span>
          </p>
        ) : null}
      </div>
      {models.length > 1 ? (
        <div className="picker" role="group" aria-label="Model">
          {models.map((m) => (
            <button
              key={m}
              type="button"
              className="picker__option"
              aria-pressed={m === model}
              onClick={() => {
                setChosen(m);
              }}
            >
              {m}
            </button>
          ))}
        </div>
      ) : null}
      {rows.every((r) => !plotted(r)) ? (
        <EmptyState
          title="No rows measured yet"
          body={`Every row for ${model ?? "this model"} is still pending: ${rows.map((r) => `${r.row} ${measuredText(r)}`).join(", ")}.`}
        />
      ) : (
        <div className="bench__main">
          <Chart rows={rows} bench={bench} />
          {pending.length === 0 ? null : (
            <div className="pending" aria-label="Pending rows">
              <h2>Pending</h2>
              <ul>
                {pending.map((r) => (
                  <li key={r.row}>
                    <span className="pending__row">{r.row}</span> {measuredText(r)}
                    {r.status_note === undefined || r.status_note === null ? null : <span className="rate__detail">{r.status_note}</span>}
                  </li>
                ))}
              </ul>
              <p className="rate__detail">Pending rows are not drawn until they have measurements.</p>
            </div>
          )}
        </div>
      )}
      <RowsTable rows={rows} bench={bench} />
      {bench.pooled_note === undefined || bench.pooled_note === null ? null : <p className="bench__note">{bench.pooled_note}</p>}
      {scripted && bench.note !== undefined && bench.note !== null && !bench.note.includes(SCRIPTED) ? <p className="bench__note">Note: {bench.note}</p> : null}
      <Panel title="Paired comparisons" collapsible defaultOpen={false}>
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
      hint={<>Run <code>make bench-smoke</code>, then <code>make bench-regen</code>.</>}
      onRetry={() => void store.reload("bench")}
      skeleton={<Skeleton lines={10} height={22} />}
    >
      {(bench) => <Results bench={bench} store={store} />}
    </DataGate>
  );
}
