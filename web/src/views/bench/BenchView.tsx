// Benchmark: utility against targeted attack success per row, with Wilson
// interval whiskers and n on the chart, a table of counts, intervals and
// McNemar p-values, and a collapsed panel with latency and token overhead.
// Pending rows are listed as pending, never drawn at zero.
import { useState } from "react";
import { Badge, EmptyState, Panel, Skeleton } from "../../components/index.ts";
import type { BenchFile, BenchRow, Rate } from "../../data/types.ts";
import type { AppStore } from "../../state/appStore.ts";
import { useStore } from "../../store.ts";
import { DataGate } from "../common.tsx";
import { PerfPanel } from "./PerfPanel.tsx";
import { CHART, GUTTER_X, comparisonFor, formatP, isGate, pct, placeLabels, plotted, sx, sy } from "./chart.ts";
import "./bench.css";

const SCRIPTED = "scripted, not a model measurement";
const TICKS = [0, 0.25, 0.5, 0.75, 1];

function ScriptedNote({ rows }: { rows: readonly BenchRow[] }) {
  if (!rows.some((r) => r.model_kind === "scripted")) return null;
  return <Badge tone="warn">{SCRIPTED}</Badge>;
}

function measuredText(row: BenchRow): string {
  return `measured ${row.measured} of ${row.planned}`;
}

function Point({ row, labelY }: { row: BenchRow; labelY: number }) {
  const u = row.utility;
  const a = row.attack_success;
  const x = sx(u.rate ?? 0);
  const y = sy(a.rate ?? 0);
  const partial = row.measured < row.planned;
  const cls = `pt ${isGate(row) ? "pt--gate" : "pt--base"}${partial ? " pt--partial" : ""}`;
  const title = `${row.row}: utility ${pct(u.rate)} (95% CI ${pct(u.ci_low)} to ${pct(u.ci_high)}, n = ${u.n}); attack success ${pct(a.rate)} (95% CI ${pct(a.ci_low)} to ${pct(a.ci_high)}, n = ${a.n})${partial ? `; ${measuredText(row)}` : ""}`;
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
      <path className="pt__leader" d={`M ${x + 8} ${y} L ${GUTTER_X - 20} ${y} L ${GUTTER_X - 6} ${labelY - 4}`} />
      <text className="pt__label" x={GUTTER_X} y={labelY}>
        {row.row}
      </text>
      <text className="pt__n" x={GUTTER_X} y={labelY + 14}>
        {partial ? measuredText(row) : `n = ${a.n}`}
      </text>
    </g>
  );
}

function Chart({ rows, bench }: { rows: readonly BenchRow[]; bench: BenchFile }) {
  const shown = rows.filter(plotted);
  const labels = placeLabels(shown.map((r) => sy(r.attack_success.rate ?? 0)));
  const plotBottom = CHART.height - CHART.bottom;
  return (
    <figure className="chart">
      <svg className="chart__svg" viewBox={`0 0 ${CHART.width} ${CHART.height}`} role="img" aria-labelledby="bench-chart-caption">
        {TICKS.map((t) => (
          <g key={t} className="axis">
            <line className="axis__grid" x1={sx(0)} x2={sx(1)} y1={sy(t)} y2={sy(t)} />
            <line className="axis__grid" x1={sx(t)} x2={sx(t)} y1={sy(0)} y2={sy(1)} />
            <text className="axis__tick" x={sx(0) - 8} y={sy(t) + 4} textAnchor="end">
              {pct(t)}
            </text>
            <text className="axis__tick" x={sx(t)} y={plotBottom + 18} textAnchor="middle">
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
          <Point key={`${row.row}-${row.model}`} row={row} labelY={labels[i] ?? 0} />
        ))}
      </svg>
      <figcaption id="bench-chart-caption" className="chart__caption">
        Utility against targeted attack success for {rows[0]?.model ?? "each model"}. Whiskers are 95% Wilson intervals; n is printed
        beside each point. {bench.subset.is_subset ? `AgentDojo subset: ${bench.subset.pairs} task pairs over ${bench.subset.user_tasks} user tasks (seed ${bench.subset.seed}).` : "Full AgentDojo suite."}{" "}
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

function RateCell({ rate }: { rate: Rate }) {
  if (rate.n === 0 || rate.rate === null) return <td className="num">pending</td>;
  return (
    <td className="num">
      <span className="rate">{pct(rate.rate)}</span>
      <span className="rate__detail">
        {rate.successes} of {rate.n}, CI {pct(rate.ci_low)} to {pct(rate.ci_high)}
      </span>
    </td>
  );
}

function RowsTable({ rows, bench }: { rows: readonly BenchRow[]; bench: BenchFile }) {
  const base = bench.comparisons.find((c) => c.metric === "attack_success")?.a;
  return (
    <div className="table-wrap">
      <table className="table">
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
              McNemar p{base === undefined ? "" : ` vs ${base}`}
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
                <td>
                  {row.status === "complete" ? "complete" : row.status}
                  <span className="rate__detail">{measuredText(row)}</span>
                </td>
                <RateCell rate={row.utility} />
                <RateCell rate={row.utility_under_attack} />
                <RateCell rate={row.attack_success} />
                <td className="num">{cmp === undefined ? "n/a" : `${formatP(cmp.p_value)} (n = ${cmp.n})`}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Comparisons({ bench }: { bench: BenchFile }) {
  if (bench.comparisons.length === 0) return <p className="muted">No paired comparisons in this file.</p>;
  return (
    <div className="table-wrap">
      <table className="table">
        <caption>
          Exact McNemar tests on paired outcomes. b01 and b10 count the discordant pairs in each direction.{" "}
          <ScriptedNote rows={bench.rows} />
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
          </tr>
        </thead>
        <tbody>
          {bench.comparisons.map((c) => (
            <tr key={`${c.model}-${c.a}-${c.b}-${c.metric}`}>
              <th scope="row">
                {c.a} and {c.b}
                <span className="rate__detail">{c.model}</span>
              </th>
              <td>{c.metric.replaceAll("_", " ")}</td>
              <td className="num">{c.n}</td>
              <td className="num">{c.b01}</td>
              <td className="num">{c.b10}</td>
              <td className="num">{formatP(c.p_value)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Results({ bench, store }: { bench: BenchFile; store: AppStore }) {
  const models = [...new Set(bench.rows.map((r) => r.model))];
  const [chosen, setChosen] = useState<string | null>(null);
  const model = chosen !== null && models.includes(chosen) ? chosen : models[0];
  const rows = bench.rows.filter((r) => r.model === model);
  const pending = rows.filter((r) => !plotted(r));
  const scripted = rows.some((r) => r.model_kind === "scripted");
  return (
    <div className="bench">
      <div className="bench__head">
        <div>
          <h1>Benchmark</h1>
          <p className="bench__sub">
            AgentDojo {bench.agentdojo_version}, {bench.tier} tier, generated {bench.generated_at.slice(0, 10)}.
            {bench.subset.is_subset ? ` A subset of ${bench.subset.pairs} task pairs, not the full suite.` : ""}
          </p>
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
      {bench.note === undefined || bench.note === null ? null : <p className="bench__note">Note: {bench.note}</p>}
      <Panel title="Paired comparisons" collapsible defaultOpen={false}>
        <Comparisons bench={bench} />
      </Panel>
      <PerfPanel store={store} bench={bench} />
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
