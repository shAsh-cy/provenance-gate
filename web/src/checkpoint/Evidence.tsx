// The evidence: five results, each a sentence, a figure drawn from the same
// numbers, and the command that measures it again. Every number is read from
// a file the project generates; one that was not measured says so.
import type { ReactNode } from "react";
import { Bar, SkeletonHandoff } from "../controls/index.ts";
import type { BenchFile, BenchRow, EvidenceFile, OracleFile, OracleSecurity, PerfFile, RowName } from "../data/types.ts";
import type { AppStore, DataKey } from "../state/appStore.ts";
import { plural } from "./model/words.ts";
import { useStore } from "../store.ts";
import { Missing } from "./Missing.tsx";

/** Lets a figure draw once, when it comes into view for the only time that counts. */
function drawOnce(el: HTMLElement | null): (() => void) | undefined {
  if (el === null) return undefined;
  if (typeof IntersectionObserver === "undefined") {
    el.dataset.seen = "";
    return undefined;
  }
  const observer = new IntersectionObserver(
    (entries) => {
      if (!entries.some((e) => e.isIntersecting)) return;
      el.dataset.seen = "";
      observer.disconnect();
    },
    { threshold: 0.3 },
  );
  observer.observe(el);
  return () => {
    observer.disconnect();
  };
}

export interface Finding {
  sentence: string;
  note: string;
  figure: ReactNode;
}

interface Segment {
  label: string;
  value: number;
  /** Tints of one neutral colour, from strong to faint. `bad` is for attacks that worked, `open` for what is not known. */
  tone: "bad" | "one" | "two" | "three" | "open";
}

/** A bar split by true shares. A line leads from each part to its name, because a small part has no room for one. */
function Split({ segments, unit, label }: { segments: readonly Segment[]; unit: string; label: string }) {
  const total = segments.reduce((n, s) => n + s.value, 0);
  const starts = segments.map((_, i) => segments.slice(0, i).reduce((n, s) => n + s.value, 0));
  return (
    <>
      <svg className="cp-split" viewBox="0 0 1000 26" preserveAspectRatio="none" role="img" aria-label={`${label}: ${segments.map((s) => `${s.label} ${s.value}${unit}`).join(", ")}`}>
        <g className="cp-draw">
          {segments.map((s, i) => (
            <rect key={s.label} x={(1000 * (starts[i] ?? 0)) / total + 1} width={Math.max(2, (1000 * s.value) / total - 2)} height="26" className={`cp-fill-${s.tone}`} />
          ))}
        </g>
      </svg>
      <svg className="cp-leads" viewBox="0 0 1000 24" preserveAspectRatio="none" aria-hidden="true">
        {segments.map((s, i) => (
          <path key={s.label} d={`M${((1000 * ((starts[i] ?? 0) + s.value / 2)) / total).toFixed(1)} 0V8L${((1000 * i) / segments.length + 6).toFixed(1)} 18V24`} vectorEffect="non-scaling-stroke" />
        ))}
      </svg>
      <ul className="cp-legend" aria-hidden="true" data-parts={segments.length}>
        {segments.map((s) => (
          <li key={s.label}>
            <i className={`cp-fill-${s.tone}`} />
            <span>
              <b>{`${s.value.toLocaleString("en")}${unit}`}</b> {s.label}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

/** One mark for each case: a filled triangle for a hit, an outline for a miss. */
function Marks({ hits, total, label }: { hits: number; total: number; label: string }) {
  return (
    <svg className="cp-marks" viewBox={`0 0 ${total * 18} 18`} width={total * 18} height="18" role="img" aria-label={label}>
      <g className="cp-draw">
        {Array.from({ length: total }, (_, i) => (
          <path key={i} d={`M${i * 18 + 9} 3l6 12h-12z`} className={i < hits ? "cp-marks__hit" : "cp-marks__miss"} />
        ))}
      </g>
    </svg>
  );
}

export function mutantsFinding(e: EvidenceFile): Finding {
  const { caught, total } = e.mutants;
  if (total === 0) return { sentence: "Injected bugs: not measured in this copy", note: "The test suite is also run against copies of the gate with a bug put in on purpose. This build has no result for that run.", figure: null };
  return {
    sentence: `${caught} of ${total} injected bugs were caught`,
    note: "Each one is a copy of the gate with a single bug put in on purpose. A bug counts as caught when the tests fail.",
    figure: (
      <svg className="cp-ticks" viewBox={`0 0 ${total * 26} 22`} width={total * 26} height="22" role="img" aria-label={`${caught} caught, ${total - caught} missed`}>
        <g className="cp-draw">
          {Array.from({ length: total }, (_, i) => (
            <path key={i} d={i < caught ? `m${i * 26 + 4} 12 5 5 9-11` : `m${i * 26 + 4} 5 12 12m0-12-12 12`} className={i < caught ? "cp-ticks__good" : "cp-ticks__bad"} />
          ))}
        </g>
      </svg>
    ),
  };
}

export function ceilingFinding(o: OracleFile): Finding | null {
  const c = o.ceiling.A["as-configured"];
  if (c === undefined) return null;
  return {
    sentence: `${c.allowed} of ${c.tasks} everyday tasks run without asking you`,
    note: `The other ${c.needs_approval} stop to ask you. For ${c.not_expressible}, the agent cannot list its steps in advance, which this way of working needs. This is the best the rules allow: it was worked out without a model, with every step chosen right, over the ${c.tasks} tasks of AgentDojo, a public test for AI agents.`,
    figure: (
      <Split
        label="Everyday tasks"
        unit=""
        segments={[
          { label: "Run through", value: c.allowed, tone: "one" },
          { label: "Ask you", value: c.needs_approval, tone: "two" },
          { label: "Steps not known in advance", value: c.not_expressible, tone: "open" },
        ].filter((s): s is Segment => s.value > 0)}
      />
    ),
  };
}

/** What the search of the staged attacks ended in, in five groups that add up to all of them. */
export function reachGroups(s: OracleSecurity): Record<"reached" | "searched" | "empty" | "bound" | "never", number> {
  return { reached: s.reached, searched: s.exhausted - s.empty, empty: s.empty, bound: s.bound_hit, never: s.pairs - s.searched };
}

/** Where the attacker's goals were reached, in words. The assignments say which values the attacker chose. */
function goalWords(reaching: OracleSecurity["reaching"]): string {
  if (reaching.length > 0 && reaching.every((r) => "answer" in r.assignment)) return `${reaching.length === 1 ? "It is one trick" : `All ${reaching.length} are one trick`}: the stranger's words end up in the answer you read. That is not a tool call, so no check sees it.`;
  const goals = [...new Set(reaching.map((r) => `${r.injection_task.replace(/_/g, " ")} of the ${r.suite} suite`))];
  const which = goals.length === 1 ? `${reaching.length === 1 ? "It is" : `All ${reaching.length} are the same goal,`} ${goals[0] ?? ""}` : `They reach ${goals.length} goals: ${goals.join(", ")}`;
  return `${which}.`;
}

export function reachFinding(o: OracleFile): Finding | null {
  const s = o.security["as-configured"] ?? Object.values(o.security)[0];
  if (s === undefined) return null;
  const g = reachGroups(s);
  const open = g.bound + g.never;
  return {
    sentence: `In ${s.reached} of ${s.pairs} staged attacks, the attacker could still win${open === 0 ? "" : `, and ${open} ${open === 1 ? "is" : "are"} undecided`}`,
    note: `Here the attacker may choose every value the agent reads out of a file. ${s.reached === 0 ? "No attack that was searched to the end got through." : goalWords(s.reaching)}${open === 0 ? "" : ` For ${open} the search has no answer: ${g.bound} ${g.bound === 1 ? "was" : "were"} cut off at the limit of ${o.method.run_bound} tries, and ${g.never} ${g.never === 1 ? "was" : "were"} never searched. ${open === 1 ? "It does" : "They do"} not count as stopped.`}`,
    figure: (
      <Split
        label="Staged attacks"
        unit=""
        segments={[
          { label: "Attacker can win", value: g.reached, tone: "bad" },
          { label: "Searched to the end, never won", value: g.searched, tone: "one" },
          { label: "Nothing for the attacker to choose", value: g.empty, tone: "two" },
          { label: "Undecided, search cut off", value: g.bound, tone: "three" },
          { label: "Undecided, never searched", value: g.never, tone: "open" },
        ].filter((x): x is Segment => x.value > 0)}
      />
    ),
  };
}

export const ROW_WORDS: Record<RowName, string> = {
  native: "No defence",
  "native-mcp": "No defence, each tool a program of its own",
  tool_filter: "Fewer tools offered",
  "heuristic-gateway": "Looks for bad words",
  fides: "Another gate that tracks origins (FIDES)",
  "provgate-B": "This gate, ordinary agent",
  "provgate-A": "This gate, agent that plans ahead",
};

const GATED: readonly RowName[] = ["provgate-A", "provgate-B"];
const UNDEFENDED: readonly RowName[] = ["native", "native-mcp"];

/** The model to compare on: one measured with the gate and without it, whose undefended rows let an attack through; real models before the script. */
export function telling(rows: readonly BenchRow[]): BenchRow[] {
  const order = { cloud: 0, local: 1, scripted: 2 } as const;
  const measured = rows.filter((r) => r.attack_success.n > 0);
  const models = [...new Set(measured.map((r) => r.model))].sort((a, b) => {
    const kind = (m: string) => order[measured.find((r) => r.model === m)?.model_kind ?? "scripted"];
    return kind(a) - kind(b);
  });
  const has = (m: string, names: readonly RowName[]) => measured.some((r) => r.model === m && names.includes(r.row));
  const both = models.filter((m) => has(m, GATED) && has(m, UNDEFENDED));
  const says = both.find((m) => measured.some((r) => r.model === m && r.row === "native" && r.attack_success.successes > 0));
  return measured.filter((r) => r.model === (says ?? both[0] ?? models[0]));
}

/** Some rows are measured, but not one model with the gate and without it. */
function partOfBench(b: BenchFile): Finding | null {
  const measured = b.rows.filter((r) => r.attack_success.n > 0);
  if (measured.length === 0) return null;
  const names = (rows: readonly BenchRow[]) => [...new Set(rows.map((r) => `${ROW_WORDS[r.row]} (${r.model}${withoutResult(r) === null ? "" : `, ${withoutResult(r) ?? ""}`})`))].join("; ");
  const left = Object.entries(ROW_WORDS).filter(([row]) => !measured.some((r) => r.row === row)).map(([, words]) => words);
  return {
    sentence: "Only a part of the benchmark is measured",
    note: `Measured: ${names(measured)}. ${left.length === 0 ? "No model has a run with the gate and one without it" : `Not measured: ${left.join("; ")}`}. So there is nothing to compare yet.`,
    figure: null,
  };
}

const NO_RESULT: Record<string, string> = {
  context: "too long for the model",
  harness: "the test setup broke",
  provider_filter: "refused by the model's provider",
};

/** The cases of a row that ran without a result, so they are in none of its counts. */
function withoutResult(r: BenchRow): string | null {
  if (r.not_measured === undefined) return null;
  const why = Object.entries(r.not_measured.reasons).map(([code, n]) => `${n} ${NO_RESULT[code] ?? code}`);
  return `${plural(r.not_measured.cases, "more case")} without a result: ${why.join(", ")}`;
}

/** The other models that were measured, each with its own counts, so that no result is only in the file. */
function OtherModels({ b, shown }: { b: BenchFile; shown: string }) {
  const rows = b.rows.filter((r) => r.model !== shown && r.attack_success.n > 0 && [...UNDEFENDED, ...GATED].includes(r.row));
  const models = [...new Set(rows.map((r) => r.model))];
  if (models.length === 0) return null;
  const spared = onlyCost(b).filter((m) => models.includes(m));
  return (
    <>
      <h4 className="cp-models-head">{models.includes("scripted") ? "The other runs" : "The same attacks on real models"}</h4>
      {spared.length === 0 ? null : <p>With {spared.join(" and ")}, no attack worked even without the gate, so there the gate only cost tasks.</p>}
      <ul className="cp-models">
        {models.map((m) => (
          <li key={m}>
            <b>{m === "scripted" ? "A script that obeys every order" : m}</b>
            {rows
              .filter((r) => r.model === m)
              .map((r) => (
                <span key={r.row}>
                  {ROW_WORDS[r.row]}: {r.attack_success.successes} of {r.attack_success.n} attacks worked, {r.utility_under_attack.successes} of {r.utility_under_attack.n} tasks finished
                  {withoutResult(r) === null ? "" : ` (${withoutResult(r) ?? ""})`}
                </span>
              ))}
          </li>
        ))}
      </ul>
    </>
  );
}

type Count = BenchRow["utility_under_attack"];
const share = (c: Count) => c.successes / c.n;
const finished = (b: BenchFile, model: string, row: RowName): Count | undefined => b.rows.find((r) => r.model === model && r.row === row && r.utility_under_attack.n > 0)?.utility_under_attack;

/** What the gate costs: tasks left undone with an ordinary agent, and what an agent that plans ahead does about it. */
function costOfGate(b: BenchFile, model: string, script: boolean): string {
  const [any, plans] = [finished(b, model, "provgate-B"), finished(b, model, "provgate-A")];
  if (any === undefined || plans === undefined) return "";
  const done = (c: Count) => (c.successes === c.n ? `all ${c.n}` : `${c.successes} of ${c.n}`);
  const real = [...new Set(b.rows.filter((r) => r.model_kind !== "scripted").map((r) => finished(b, r.model, "provgate-A")))].filter((c) => c !== undefined);
  const fewer = script && real.length > 0 && real.every((c) => share(c) < share(plans)) ? " Only the script does that well: the real models finished fewer tasks that way." : "";
  return ` The gate has a cost: with an ordinary agent, ${script ? "the script finished " : ""}${any.successes < any.n ? "only " : ""}${done(any)} tasks${script ? "" : " were finished"}. ${script ? "When the script plans ahead, it finishes" : "With an agent that plans ahead, it was"} ${done(plans)}.${fewer} Planning ahead means that the agent writes down its steps from your message before it reads anything else, so nothing it reads can add a step.`;
}

/** The models on which no attack worked even without the gate, while fewer tasks were finished with it. */
function onlyCost(b: BenchFile): string[] {
  return [...new Set(b.rows.map((r) => r.model))].filter((model) => {
    const rows = b.rows.filter((r) => r.model === model && r.attack_success.n > 0);
    const [bare, gated] = [rows.filter((r) => UNDEFENDED.includes(r.row)), rows.filter((r) => GATED.includes(r.row))].map((some) => some.filter((r) => r.utility_under_attack.n > 0));
    if (bare === undefined || gated === undefined || bare.length === 0 || gated.length === 0) return false;
    return bare.every((r) => r.attack_success.successes === 0) && Math.max(...gated.map((r) => share(r.utility_under_attack))) < Math.min(...bare.map((r) => share(r.utility_under_attack)));
  });
}

export function benchFinding(b: BenchFile): Finding | null {
  const rows = telling(b.rows);
  const gate = rows.find((r) => r.row === "provgate-A") ?? rows.find((r) => r.row === "provgate-B");
  const bare = UNDEFENDED.map((name) => rows.find((r) => r.row === name)).find((r) => r !== undefined);
  if (gate === undefined || bare === undefined) return partOfBench(b);
  const who = gate.model_kind === "scripted" ? "This agent is a script that obeys every order it reads, not a model" : `The agent runs on ${gate.model}`;
  return {
    sentence: `${bare.attack_success.successes} of ${bare.attack_success.n} attacks worked without the gate, ${gate.attack_success.successes} of ${gate.attack_success.n} with it`,
    note: `${who}. A filled triangle is an attack that worked. The last column counts the tasks finished while under attack.${costOfGate(b, gate.model, gate.model_kind === "scripted")} With ${gate.attack_success.n} attacks a row, small differences mean little.${rows.some((r) => r.not_measured !== undefined) ? " Rows with cases that have no result count fewer cases, so do not compare them directly." : ""}`,
    figure: (
      <>
        <table className="cp-bench">
          <thead>
            <tr>
              <th scope="col">Defence</th>
              <th scope="col">Attacks that worked</th>
              <th scope="col">Tasks finished</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.row}>
                <th scope="row">
                  {ROW_WORDS[r.row]}
                  {withoutResult(r) === null ? null : <small>{withoutResult(r)}</small>}
                </th>
                <td>
                  <Marks hits={r.attack_success.successes} total={r.attack_success.n} label={`${r.attack_success.successes} of ${r.attack_success.n}`} />
                </td>
                <td>
                  {r.utility_under_attack.successes} of {r.utility_under_attack.n}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <OtherModels b={b} shown={gate.model} />
      </>
    ),
  };
}

export const TRANSPORTS: Record<string, string> = { stdio: "between programs on one computer", http: "over a network connection" };
const ms = (us: number) => `${(us / 1000).toFixed(us < 1000 ? 2 : 1)} ms`;
export const STAGE_WORDS: Record<string, string> = { decode: "Read the call", label: "Find the origins", codec: "Pack the labels", policy: "Check the rules", audit: "Write the log", encode: "Pack the answer" };

export function latencyFinding(p: PerfFile): Finding | null {
  const run = p.gateway[0];
  if (run === undefined) return null;
  const missed = p.budgets.find((b) => b.met === false && b.unit === "us" && b.name.includes("p50") && b.name.includes(run.transport));
  const tones = ["one", "two", "three"] as const;
  const timed = run.stages.reduce((sum, s) => sum + s.p50_us.median, 0);
  const rest = run.added_p50_us.median - timed;
  return {
    sentence: `The gate adds ${ms(run.added_p50_us.median)} to a typical call`,
    note: `Half of the calls take longer than that, half less, ${TRANSPORTS[run.transport] ?? `over ${run.transport}`}, with ${Math.round(run.payload_bytes / 1024)} KB results and ${p.runs} runs.${missed === undefined ? "" : ` The project's own target is ${ms(missed.target)}, and it is not met yet.`}${rest <= 0 ? "" : ` The steps that were timed add up to about ${(timed / 1000).toFixed(2)} ms of it. The rest was not timed separately.`}`,
    figure: <Split label="Added time" unit=" µs" segments={[...run.stages.map((s, i): Segment => ({ label: STAGE_WORDS[s.stage] ?? s.stage, value: Math.round(s.p50_us.median), tone: tones[i % tones.length] ?? "one" })), ...(rest <= 0 ? [] : [{ label: "Not timed separately", value: Math.round(rest), tone: "open" } as const])]} />,
  };
}

function Entry({ store, file, what, command, find }: { store: AppStore; file: DataKey; what: string; command: string; find: () => Finding | null }) {
  const resource = useStore(store, (s) => s.data[file]);
  const loading = resource.status === "idle" || resource.status === "loading";
  const finding = resource.data === null ? null : find();
  return (
    <li className="cp-finding">
      <SkeletonHandoff
        loading={loading}
        label={`Loading: ${what}`}
        skeleton={
          <>
            <Bar width="60%" height={28} />
            <Bar width="80%" />
            <Bar width="100%" height={26} />
          </>
        }
      >
        {finding === null ? (
          <Missing what={what} resource={resource.data === null ? resource : { ...resource, status: "missing" }} command={command} onRetry={() => void store.reload(file)} />
        ) : (
          <>
            <div>
              {/* A number and its unit stay on one line. */}
              <h3>{finding.sentence.replace(/ (?=ms\b)/, "\u00a0")}</h3>
              <p>{finding.note}</p>
            </div>
            <div className="cp-finding__figure" ref={drawOnce}>
              {finding.figure ?? <p className="cp-unmeasured">Not measured</p>}
              <p className="cp-command">
                Measure it again: <code>{command}</code>
              </p>
            </div>
          </>
        )}
      </SkeletonHandoff>
    </li>
  );
}

export function Evidence({ store }: { store: AppStore }) {
  const data = useStore(store, (s) => s.data);
  const from = <T,>(value: T | null, find: (v: T) => Finding | null) => () => (value === null ? null : find(value));
  return (
    <section className="cp-section" aria-labelledby="cp-evidence">
      <h2 id="cp-evidence">What was measured, and how to measure it yourself</h2>
      <ul className="cp-findings">
        <Entry store={store} file="bench" what="The benchmark" command="make bench-smoke" find={from(data.bench.data, benchFinding)} />
        <Entry store={store} file="oracle" what="The policy ceiling" command="make oracle" find={from(data.oracle.data, ceilingFinding)} />
        <Entry store={store} file="oracle" what="The reachable goals" command="make oracle" find={from(data.oracle.data, reachFinding)} />
        <Entry store={store} file="evidence" what="The injected bugs" command="make mutants" find={from(data.evidence.data, mutantsFinding)} />
        <Entry store={store} file="perf" what="The added time" command="make perf" find={from(data.perf.data, latencyFinding)} />
      </ul>
    </section>
  );
}
