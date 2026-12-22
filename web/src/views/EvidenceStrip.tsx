// The evidence strip under every view: one line of what was measured, in
// plain words and one unit of time. Every number comes from
// /data/evidence.json, /data/bench.json and /data/perf.json; how each was
// measured opens on a press. Under Replay the figures wait there too. When
// the evidence file is missing it says so.
import { Bar, OriginMenu } from "../controls/index.ts";
import type { BenchFile, EvidenceFile, PerfFile } from "../data/types.ts";
import type { AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";

const digits = (ms: number) => (Math.abs(ms) >= 0.1 || ms === 0 ? 2 : 3);

/**
 * A time in milliseconds, the one unit of this page. It is rounded up, here and
 * everywhere else, so a cost never reads lower than it was measured and the
 * same time never reads as two numbers.
 */
export function formatMs(us: number): string {
  const ms = us / 1000;
  const scale = 10 ** digits(ms);
  // The cut before the rounding keeps 1.34 from becoming 1.35 through floating point.
  return `${(Math.ceil(Number((ms * scale).toFixed(6))) / scale).toFixed(digits(ms))} ms`;
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/**
 * "84 test runs, 12 tasks with 7 set-ups": the counts come from bench.json
 * rows of the same kind, and are shown only when they multiply to n.
 */
export function runsText(n: number, kind: EvidenceFile["bench"]["kind"], file: BenchFile | null): string {
  const runs = plural(n, "test run");
  if (file === null) return runs;
  const rows = file.rows.filter((r) => r.measured > 0 && (kind === "scripted" ? r.model_kind === "scripted" : r.model_kind !== "scripted"));
  const cases = rows[0]?.measured;
  if (cases === undefined || rows.some((r) => r.measured !== cases) || cases * rows.length !== n) return runs;
  return `${runs}, ${plural(cases, "task")} with ${plural(rows.length, "set-up")}`;
}

/** Calls per run as perf.json records them, or null when it does not. */
export function callsPerRun(perf: PerfFile): number | null {
  const calls = perf.machine.calls_per_run;
  return typeof calls === "number" ? calls : null;
}

function sizeText(bytes: number): string {
  return bytes % 1024 === 0 ? `${bytes / 1024} KB` : `${bytes} bytes`;
}

/** The slowest result size measured on `transport`: the size whose added time is the largest. */
function worstPoint(perf: PerfFile | null, transport: string): PerfFile["gateway"][number] | null {
  return (perf?.gateway ?? []).filter((g) => g.transport === transport).reduce<PerfFile["gateway"][number] | null>((w, g) => (w === null || g.added_p50_us.median > w.added_p50_us.median ? g : w), null);
}

/**
 * What the gate adds to a call: the slowest size in perf.json, rounded up,
 * with a missed target named; evidence.json's single figure when perf.json
 * has no measurement for that connection.
 */
export function latencyText(latency: EvidenceFile["latency"], perf: PerfFile | null): string {
  if (latency.added_p50_us === null) return "Time added to a call: not measured yet";
  const worst = worstPoint(perf, latency.floor_transport);
  if (worst === null) return `Adds ${formatMs(latency.added_p50_us)} to a call`;
  const missed = perf?.budgets.find((b) => b.met === false && b.name.startsWith(`added p50 over the ${worst.transport} floor`));
  return `Adds ${formatMs(worst.added_p50_us.median)} to a call${missed === undefined ? "" : `, slower than the ${formatMs(missed.target)} we aim for`}`;
}

/** How that time was measured, for the card. */
export function latencyDetail(latency: EvidenceFile["latency"], perf: PerfFile | null): string {
  if (latency.added_p50_us === null) return "Run make perf in the repository to measure it.";
  const worst = worstPoint(perf, latency.floor_transport);
  const floor = perf?.floor.find((f) => f.transport === latency.floor_transport)?.p50_us.median ?? latency.floor_p50_us;
  const bare = floor === undefined || floor === null ? "" : ` The same call without the gate takes ${formatMs(floor)}.`;
  if (perf === null || worst === null) return `Half of the calls took less, half took more (transport: ${latency.floor_transport}).${bare}`;
  const sizes = perf.gateway.filter((g) => g.transport === worst.transport).length;
  const size = `${sizeText(worst.payload_bytes)} results${sizes > 1 ? `, the slowest of ${String(sizes)} sizes` : ""}`;
  return `The middle of ${String(perf.runs)} runs with ${size} (transport: ${worst.transport}).${bare}`;
}

/** The runs of the public test, or that there are none. */
export function benchText(bench: EvidenceFile["bench"], file: BenchFile | null): string {
  if (bench.kind === "none") return "Staged attacks: not run yet";
  return `${runsText(bench.n, bench.kind, file)}${bench.kind === "scripted" ? ", scripted" : ""}`;
}

const DAY = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });

/** "14 December 2026" for an ISO date, else the text as it is. */
export function dayWords(date: string): string {
  const at = new Date(date);
  return Number.isNaN(at.getTime()) ? date : DAY.format(at);
}

/** `quiet`: the figures wait behind the press, because the view above has a story of its own to tell. */
function Strip({ evidence, bench, perf, quiet }: { evidence: EvidenceFile; bench: BenchFile | null; perf: PerfFile | null; quiet: boolean }) {
  const { mutants, property_tests, sandbox, latency } = evidence;
  const active = sandbox.filter((s) => s.available).length;
  const date = evidence.bench.date;
  const figures = (
    <ul className="evidence__list">
      <li>{mutants.total === 0 ? "Planted bugs: not run yet" : `${mutants.caught} of ${mutants.total} planted bugs caught`}</li>
      <li>{property_tests.properties} properties tested</li>
      <li>{benchText(evidence.bench, bench)}</li>
      <li>{latencyText(latency, perf)}</li>
    </ul>
  );
  return (
    <>
      {quiet ? null : figures}
      <OriginMenu label="How this was measured" triggerClass="link" trigger={quiet ? "How the gate was tested, and the time it adds" : "How?"}>
        {() => (
          <>
            {quiet ? figures : null}
            <dl className="facts">
              <dt>Planted bugs</dt>
              <dd>Copies of the gate, each with one bug put in on purpose. A bug counts as caught when the tests fail.</dd>
              <dt>Properties</dt>
              <dd>Statements that must hold for every call. Each is tried on {property_tests.examples_per_property} made-up examples.</dd>
              <dt>Test runs</dt>
              <dd>
                {evidence.bench.kind === "none"
                  ? "Nothing has been run in this copy."
                  : `Run on ${date === null ? "a date that was not recorded" : dayWords(date)}${evidence.bench.kind === "scripted" ? " with a script in place of a model, so they measure the test and not a model" : ""}. The Benchmark view has every row.`}
              </dd>
              <dt>Added time</dt>
              <dd>{latencyDetail(latency, perf)}</dd>
              <dt>Protections of the computer it was built on</dt>
              <dd>
                {active} of {sandbox.length} were available.{" "}
                {sandbox
                  .filter((s) => !s.available)
                  .map((s) => `Not ${s.protection.replaceAll("_", " ")}${s.detail ? ` (${s.detail})` : ""}.`)
                  .join(" ")}
              </dd>
              <dt>File made</dt>
              <dd>{dayWords(evidence.generated_at)}</dd>
            </dl>
          </>
        )}
      </OriginMenu>
    </>
  );
}

export function EvidenceStrip({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.evidence);
  const quiet = useStore(store, (s) => s.view === "replay");
  const bench = useStore(store, (s) => s.data.bench.data);
  const perf = useStore(store, (s) => s.data.perf.data);
  return (
    <footer className="evidence" aria-label="Evidence">
      {resource.status === "ready" && resource.data !== null ? (
        <Strip evidence={resource.data} bench={bench} perf={perf} quiet={quiet} />
      ) : resource.status === "error" ? (
        <p>
          The file evidence.json could not be read: {resource.error}{" "}
          <button type="button" className="link" onClick={() => void store.reload("evidence")}>
            Try again
          </button>
        </p>
      ) : resource.status === "missing" ? (
        <p>The evidence has not been generated yet. It appears here after the test, mutant and benchmark runs.</p>
      ) : (
        <div className="evidence__busy" role="status" aria-busy="true" aria-label="Loading evidence">
          <Bar width="100%" height={14} />
        </div>
      )}
    </footer>
  );
}
