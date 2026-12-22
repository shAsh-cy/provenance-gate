// How much time the gate adds, folded under the benchmark: the added time and
// the time inside each step from perf.json, the project's own targets with
// whether each was met, and the tokens a run costs from bench.json. One unit,
// the millisecond. Every number is read from the files.
import { STAGE_WORDS, TRANSPORTS } from "../../checkpoint/Evidence.tsx";
import { Scroller } from "../Scroller.tsx";
import { Badge, Panel } from "../../components/index.ts";
import type { BenchFile, PerfFile } from "../../data/types.ts";
import type { AppStore } from "../../state/appStore.ts";
import { useStore } from "../../store.ts";
import { upper } from "../../checkpoint/model/words.ts";
import { callsPerRun, formatMs } from "../EvidenceStrip.tsx";
import { modelName } from "./words.ts";

const BAR_W = 300;
const BAR_X = 140;

function Stages({ perf }: { perf: PerfFile }) {
  if (perf.gateway.length === 0) return <p className="muted">No added time has been measured yet.</p>;
  return (
    <>
      {perf.gateway.map((g) => {
        const floor = perf.floor.find((f) => f.transport === g.transport);
        const max = Math.max(1, ...g.stages.map((s) => s.p50_us.max));
        return (
          <figure key={`${g.transport}-${g.payload_bytes}`} className="stages">
            <figcaption>
              <strong>{formatMs(g.added_p50_us.median)}</strong> added to a typical call {TRANSPORTS[g.transport] ?? `over ${g.transport}`}
              {floor === undefined ? "" : `, which takes ${formatMs(floor.p50_us.median)} without the gate`}. Results of {g.payload_bytes} bytes, the middle of{" "}
              {perf.runs} runs ({formatMs(g.added_p50_us.min)} to {formatMs(g.added_p50_us.max)}).
              {g.added_p50_us.min < 0 ? " At least one run was faster with the gate than without it, so this difference is no larger than the noise." : ""}
            </figcaption>
            <svg className="stages__svg" viewBox={`0 0 ${BAR_X + BAR_W + 90} ${g.stages.length * 28}`} role="img" aria-label={`Time inside each step, ${TRANSPORTS[g.transport] ?? g.transport}`}>
              {g.stages.map((s, i) => {
                const y = i * 28;
                const w = (s.p50_us.median / max) * BAR_W;
                return (
                  <g key={s.stage} transform={`translate(0 ${y})`}>
                    <title>{`${STAGE_WORDS[s.stage] ?? s.stage} (${s.stage}): median ${formatMs(s.p50_us.median)}, min ${formatMs(s.p50_us.min)}, max ${formatMs(s.p50_us.max)}`}</title>
                    <text className="stages__name" x={0} y={17}>
                      {STAGE_WORDS[s.stage] ?? s.stage}
                    </text>
                    <rect className="stages__bar" x={BAR_X} y={6} width={Math.max(2, w)} height={14} rx={3} />
                    <path
                      className="stages__range"
                      d={`M ${BAR_X + (s.p50_us.min / max) * BAR_W} 13 H ${BAR_X + (s.p50_us.max / max) * BAR_W}`}
                    />
                    <text className="stages__value" x={BAR_X + BAR_W + 8} y={17}>
                      {formatMs(s.p50_us.median)}
                    </text>
                  </g>
                );
              })}
            </svg>
            <p className="stages__key">
              Bar: time inside the gate in that step, the middle of {perf.runs} runs. Line: the lowest to the highest of them.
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
      Two things were measured. The time in each step is time inside the gate. The added time is what you would notice: {each} sent through the gate,
      minus {each} sent straight to the same tool, one after the other, as the middle of {perf.runs} runs. Both carry some noise, so the added time can be
      smaller than the steps together, or even below zero.
    </p>
  );
}

const amount = (value: number, unit: string) => (unit === "us" ? formatMs(value) : unit === "ms" ? formatMs(value * 1000) : `${value} ${unit}`);

/** A target in plain words. The name in the file is written for people who know the code. */
export function budgetWords(name: string): string {
  const added = /^added (p50|p99) over the (\w+) floor/.exec(name);
  if (added !== null) return `Added to ${added[1] === "p50" ? "a typical call" : "a slow call (1 in 100)"} ${TRANSPORTS[added[2] ?? ""] ?? `over ${added[2] ?? ""}`}`;
  if (name.startsWith("policy decision on a cache hit")) return "Checking the rules for a call it has seen before";
  if (name.startsWith("label a 1 MB result")) return "Marking the origin of a 1 MB result";
  return name;
}

function BudgetResult({ met }: { met: boolean | null }) {
  if (met === null) return <Badge>not measured</Badge>;
  return met ? <Badge tone="ok">met</Badge> : <Badge tone="danger">not met</Badge>;
}

/** Every budget in perf.json, measured against its target. */
function Budgets({ perf }: { perf: PerfFile }) {
  if (perf.budgets.length === 0) return <p className="muted">The file names no targets.</p>;
  return (
    <>
      <Scroller label="The table of targets">
        <table className="table">
          <caption>What the project aims for and what was measured, the middle of {perf.runs} runs.</caption>
          <thead>
            <tr>
              <th scope="col">Time</th>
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
                  {budgetWords(b.name)}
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
      </Scroller>
      <details className="more">
        <summary>The names in the file</summary>
        <dl className="facts">
          {perf.budgets.map((b) => (
            <div key={b.name}>
              <dt>{budgetWords(b.name)}</dt>
              <dd>
                {b.name}
                {b.adr === undefined || b.adr === null ? "" : `, decision ${b.adr}`}
              </dd>
            </div>
          ))}
        </dl>
      </details>
    </>
  );
}

/** "2 of 6 time targets not met", shown on the collapsed panel so a missed budget is never hidden behind it. */
export function missedText(perf: PerfFile | null): string | null {
  if (perf === null) return null;
  const missed = perf.budgets.filter((b) => b.met === false).length;
  return missed === 0 ? null : `${missed} of ${perf.budgets.length} time targets not met`;
}

function Tokens({ bench }: { bench: BenchFile }) {
  if (bench.token_overhead.length === 0) return <p className="muted">No token count yet.</p>;
  const scripted = bench.rows.some((r) => r.model_kind === "scripted");
  return (
    <Scroller label="The table of tokens">
      <table className="table">
        <caption>
          Tokens with this gate and an agent that plans ahead, divided by tokens without a gate. {scripted ? <Badge tone="warn">scripted, not a model measurement</Badge> : null}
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
              Runs
            </th>
          </tr>
        </thead>
        <tbody>
          {bench.token_overhead.map((t) => (
            <tr key={t.model}>
              <th scope="row">
                {upper(modelName(t.model))}
                {t.note === undefined || t.note === null ? null : <span className="rate__detail">{t.note}</span>}
              </th>
              <td className="num">{t.input_ratio === null ? "n/a" : `${t.input_ratio.toFixed(2)}x`}</td>
              <td className="num">{t.output_ratio === null ? "n/a" : `${t.output_ratio.toFixed(2)}x`}</td>
              <td className="num">{t.n}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Scroller>
  );
}

export function PerfPanel({ store, bench }: { store: AppStore; bench: BenchFile }) {
  const perf = useStore(store, (s) => s.data.perf);
  const missed = missedText(perf.data);
  return (
    <Panel
      title="What the gate costs in time and tokens"
      collapsible
      defaultOpen={false}
      actions={missed === null ? undefined : <Badge tone="danger">{missed}</Badge>}
    >
      <div className="perf">
        <section aria-label="Added time">
          <h3>Added time</h3>
          {perf.status === "ready" && perf.data !== null ? (
            <>
              <LatencyNote perf={perf.data} />
              <Budgets perf={perf.data} />
              <Stages perf={perf.data} />
            </>
          ) : perf.status === "missing" ? (
            <p className="muted">The time has not been measured yet. Run make perf in the repository to measure it.</p>
          ) : perf.status === "error" ? (
            <p className="muted">
              The file perf.json could not be read: {perf.error}{" "}
              <button type="button" className="link" onClick={() => void store.reload("perf")}>
                Try again
              </button>
            </p>
          ) : (
            <p className="muted" aria-busy="true">
              Loading the time measurements
            </p>
          )}
        </section>
        <section aria-label="Tokens">
          <h3>Tokens</h3>
          <Tokens bench={bench} />
        </section>
      </div>
    </Panel>
  );
}
