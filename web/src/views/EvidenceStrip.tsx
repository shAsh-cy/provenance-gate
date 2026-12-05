// The evidence strip under every view. Every number comes from
// /data/evidence.json, with the run breakdown taken from /data/bench.json
// when it adds up; when the evidence file is missing the strip says so quietly.
import { Skeleton, Tooltip } from "../components/index.ts";
import type { BenchFile, EvidenceFile } from "../data/types.ts";
import type { AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";

export function formatUs(us: number): string {
  return us >= 1000 ? `${(us / 1000).toFixed(2)} ms` : `${us.toFixed(0)} µs`;
}

function Item({ label, value, pending = false }: { label: string; value: string; pending?: boolean }) {
  return (
    <div className="evidence__item">
      <dt>{label}</dt>
      <dd className={pending ? "evidence__pending" : undefined}>{value}</dd>
    </div>
  );
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/**
 * "84 runs (12 cases x 7 rows)": the case and row counts come from bench.json
 * rows of the same kind, and are shown only when they multiply to n.
 */
export function runsText(n: number, kind: EvidenceFile["bench"]["kind"], file: BenchFile | null, unit: string | null = null): string {
  const runs = unit === null || unit === "" ? plural(n, "run") : `${n} ${unit}`;
  if (file === null) return runs;
  const rows = file.rows.filter((r) => r.measured > 0 && (kind === "scripted" ? r.model_kind === "scripted" : r.model_kind !== "scripted"));
  const cases = rows[0]?.measured;
  if (cases === undefined || rows.some((r) => r.measured !== cases) || cases * rows.length !== n) return runs;
  return `${runs} (${plural(cases, "case")} x ${plural(rows.length, "row")})`;
}

function benchText(bench: EvidenceFile["bench"], file: BenchFile | null): string {
  if (bench.kind === "none") return "not run yet";
  const parts = [runsText(bench.n, bench.kind, file, bench.unit ?? null), bench.date ?? "date not recorded"];
  if (bench.kind === "scripted") parts.push("scripted, not a model measurement");
  return parts.join(", ");
}

function latencyText(latency: EvidenceFile["latency"]): string {
  if (latency.added_p50_us === null) return "not measured yet";
  const floor = latency.floor_p50_us === undefined || latency.floor_p50_us === null ? "" : ` of ${formatUs(latency.floor_p50_us)}`;
  return `${formatUs(latency.added_p50_us)} over the ${latency.floor_transport} floor${floor}`;
}

function Strip({ evidence, bench }: { evidence: EvidenceFile; bench: BenchFile | null }) {
  const available = evidence.sandbox.filter((s) => s.available);
  const sandboxDetail = evidence.sandbox.map((s) => `${s.protection}: ${s.available ? "available" : "not available"}${s.detail ? ` (${s.detail})` : ""}`).join("; ");
  return (
    <dl className="evidence__list">
      <Item
        label="Property tests"
        value={`${evidence.property_tests.properties} properties, ${evidence.property_tests.examples_per_property} examples each`}
      />
      {evidence.mutants.total === 0 ? (
        <Item label="Mutants caught" value="not run yet" pending />
      ) : (
        <Item label="Mutants caught" value={`${evidence.mutants.caught} of ${evidence.mutants.total}`} />
      )}
      <Item label="Benchmark" value={benchText(evidence.bench, bench)} pending={evidence.bench.kind === "none"} />
      <Item label="Added p50 latency" value={latencyText(evidence.latency)} pending={evidence.latency.added_p50_us === null} />
      <div className="evidence__item">
        <dt>Sandbox (build machine)</dt>
        <dd>
          <Tooltip align="start" content={sandboxDetail}>
            {(describedBy) => (
              <button type="button" className="evidence__more" aria-describedby={describedBy}>
                {available.length} of {evidence.sandbox.length} protections
              </button>
            )}
          </Tooltip>
        </dd>
      </div>
    </dl>
  );
}

export function EvidenceStrip({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.evidence);
  const bench = useStore(store, (s) => s.data.bench.data);
  const generated = resource.data?.generated_at;
  return (
    <footer className="evidence" aria-label="Evidence">
      <h2 className="evidence__title">
        Evidence
        {generated === undefined ? null : <span className="evidence__date"> generated {generated.slice(0, 10)}</span>}
      </h2>
      {resource.status === "ready" && resource.data !== null ? (
        <Strip evidence={resource.data} bench={bench} />
      ) : resource.status === "missing" || resource.status === "error" ? (
        <p className="evidence__none">Evidence not generated yet. It appears here after the test, mutant and benchmark runs write evidence.json.</p>
      ) : (
        <div className="evidence__busy" aria-busy="true" aria-label="Loading evidence">
          <Skeleton lines={1} height={14} />
        </div>
      )}
    </footer>
  );
}
