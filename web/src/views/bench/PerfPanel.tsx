// The collapsed secondary panel of the Benchmark view: added latency and the
// time inside each gateway stage from perf.json, the latency budgets with
// whether each was met, and token overhead from bench.json. Every number is
// read from the files; nothing here is fixed to one measurement.
import { Badge, Panel } from "../../components/index.ts";
import type { BenchFile, PerfFile } from "../../data/types.ts";
import type { AppStore } from "../../state/appStore.ts";
import { useStore } from "../../store.ts";
import { callsPerRun, formatUs } from "../EvidenceStrip.tsx";

const BAR_W = 360;

function Stages({ perf }: { perf: PerfFile }) {
  if (perf.gateway.length === 0) return <p className="muted">perf.json has no gateway measurements yet.</p>;
  return (
    <>
      {perf.gateway.map((g) => {
        const floor = perf.floor.find((f) => f.transport === g.transport);
        const max = Math.max(1, ...g.stages.map((s) => s.p50_us.max));
        return (
          <figure key={`${g.transport}-${g.payload_bytes}`} className="stages">
            <figcaption>
              Added p50 latency over {g.transport}: <strong>{formatUs(g.added_p50_us.median)}</strong>
              {floor === undefined ? "" : ` on a floor of ${formatUs(floor.p50_us.median)}`}, payload {g.payload_bytes} bytes, median of {perf.runs} runs
              (min {formatUs(g.added_p50_us.min)}, max {formatUs(g.added_p50_us.max)}).
              {g.added_p50_us.min < 0 ? " At least one run measured below the floor, so this difference is within run-to-run noise." : ""}
            </figcaption>
            <svg className="stages__svg" viewBox={`0 0 ${BAR_W + 180} ${g.stages.length * 28}`} role="img" aria-label={`Stage breakdown for ${g.transport}`}>
              {g.stages.map((s, i) => {
                const y = i * 28;
                const w = (s.p50_us.median / max) * BAR_W;
                return (
                  <g key={s.stage} transform={`translate(0 ${y})`}>
                    <title>{`${s.stage}: median ${formatUs(s.p50_us.median)}, min ${formatUs(s.p50_us.min)}, max ${formatUs(s.p50_us.max)}`}</title>
                    <text className="stages__name" x={0} y={17}>
                      {s.stage}
                    </text>
                    <rect className="stages__bar" x={72} y={6} width={Math.max(2, w)} height={14} rx={3} />
                    <path
                      className="stages__range"
                      d={`M ${72 + (s.p50_us.min / max) * BAR_W} 13 H ${72 + (s.p50_us.max / max) * BAR_W}`}
                    />
                    <text className="stages__value" x={80 + BAR_W} y={17}>
                      {formatUs(s.p50_us.median)}
                    </text>
                  </g>
                );
              })}
            </svg>
            <p className="stages__key">
              Bar: time inside the gateway in that stage, median of the {perf.runs} per-run p50 values. Line: lowest to highest of those{" "}
              {perf.runs} runs.
            </p>
          </figure>
        );
      })}
    </>
  );
}

/** How the two kinds of latency number are measured, and why they need not agree. */
function LatencyNote({ perf }: { perf: PerfFile }) {
  const calls = callsPerRun(perf);
  const each = calls === null ? "the calls of a run" : `${calls} calls`;
  return (
    <p className="perf__note">
      These are two different measurements. Stage times are time spent inside the gateway, per call. Added latency is end to end: the p50 of{" "}
      {each} through the gateway minus the p50 of {each} sent straight to the same server, taken back to back, as the median of {perf.runs} runs.
      The two p50s come from separate measurements, so their difference carries the noise of both: it can be smaller than the sum of the stage
      times, or below zero, when the gateway&apos;s cost is within that noise.
    </p>
  );
}

function amount(value: number, unit: string): string {
  return `${value.toFixed(1)} ${unit === "us" ? "µs" : unit}`;
}

function BudgetResult({ met }: { met: boolean | null }) {
  if (met === null) return <Badge>not measured</Badge>;
  return met ? <Badge tone="ok">met</Badge> : <Badge tone="danger">not met</Badge>;
}

/** Every budget in perf.json, measured against its target. */
function Budgets({ perf }: { perf: PerfFile }) {
  if (perf.budgets.length === 0) return <p className="muted">perf.json lists no budgets.</p>;
  return (
    <div className="table-wrap">
      <table className="table">
        <caption>Latency budgets: the measured value against the target, median of {perf.runs} runs.</caption>
        <thead>
          <tr>
            <th scope="col">Budget</th>
            <th scope="col" className="num">
              Target
            </th>
            <th scope="col" className="num">
              Measured
            </th>
            <th scope="col">Result</th>
          </tr>
        </thead>
        <tbody>
          {perf.budgets.map((b) => (
            <tr key={b.name}>
              <th scope="row">
                {b.name}
                {b.adr === undefined || b.adr === null ? null : <span className="rate__detail">ADR {b.adr}</span>}
              </th>
              <td className="num">{amount(b.target, b.unit)}</td>
              <td className="num">{b.measured === null ? "not measured" : amount(b.measured, b.unit)}</td>
              <td>
                <BudgetResult met={b.met} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** "2 of 6 latency budgets not met", shown on the collapsed panel so a missed budget is never hidden behind it. */
export function missedText(perf: PerfFile | null): string | null {
  if (perf === null) return null;
  const missed = perf.budgets.filter((b) => b.met === false).length;
  return missed === 0 ? null : `${missed} of ${perf.budgets.length} latency budgets not met`;
}

function Tokens({ bench }: { bench: BenchFile }) {
  if (bench.token_overhead.length === 0) return <p className="muted">No token overhead measured yet.</p>;
  const scripted = bench.rows.some((r) => r.model_kind === "scripted");
  return (
    <div className="table-wrap">
      <table className="table">
        <caption>
          Tokens with Provenance Gate mode A divided by tokens without it. {scripted ? <Badge tone="warn">scripted, not a model measurement</Badge> : null}
        </caption>
        <thead>
          <tr>
            <th scope="col">Model</th>
            <th scope="col" className="num">
              Input tokens
            </th>
            <th scope="col" className="num">
              Output tokens
            </th>
            <th scope="col" className="num">
              n
            </th>
          </tr>
        </thead>
        <tbody>
          {bench.token_overhead.map((t) => (
            <tr key={t.model}>
              <th scope="row">
                {t.model}
                {t.note === undefined || t.note === null ? null : <span className="rate__detail">{t.note}</span>}
              </th>
              <td className="num">{t.input_ratio === null ? "n/a" : `${t.input_ratio.toFixed(2)}x`}</td>
              <td className="num">{t.output_ratio === null ? "n/a" : `${t.output_ratio.toFixed(2)}x`}</td>
              <td className="num">{t.n}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PerfPanel({ store, bench }: { store: AppStore; bench: BenchFile }) {
  const perf = useStore(store, (s) => s.data.perf);
  const missed = missedText(perf.data);
  return (
    <Panel
      title="Added latency and token overhead"
      collapsible
      defaultOpen={false}
      actions={missed === null ? undefined : <Badge tone="danger">{missed}</Badge>}
    >
      <div className="perf">
        <section aria-label="Added latency by stage">
          <h3>Added latency by stage</h3>
          {perf.status === "ready" && perf.data !== null ? (
            <>
              <LatencyNote perf={perf.data} />
              <h3>Latency budgets</h3>
              <Budgets perf={perf.data} />
              <Stages perf={perf.data} />
            </>
          ) : perf.status === "missing" ? (
            <p className="muted">perf.json is not generated yet. Run make perf to measure it.</p>
          ) : perf.status === "error" ? (
            <p className="muted">perf.json could not be read: {perf.error}</p>
          ) : (
            <p className="muted" aria-busy="true">
              Loading perf.json
            </p>
          )}
        </section>
        <section aria-label="Token overhead">
          <h3>Token overhead</h3>
          <Tokens bench={bench} />
        </section>
      </div>
    </Panel>
  );
}
