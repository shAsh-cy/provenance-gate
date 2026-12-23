// What left the building: every change the run made to the outside world,
// without the gate on one side of the line and with it on the other.
import type { Scenario, Trace } from "../data/types.ts";
import { Divider } from "./Divider.tsx";
import { canApprove, endedAtRefusal, callsOf, type GateCall } from "./model/calls.ts";
import { lostWork, onlyReading, outcomeOf, refusedCalls, type OutcomeItem, type OutcomeList } from "./model/outcome.ts";
import { clip, plural } from "./model/words.ts";
import { recordedAnswer, verdictOf } from "../data/verdict.ts";
import { OriginMark } from "./marks.tsx";
import type { ReplayMode } from "../data/align.ts";
import { defendedSide } from "../data/align.ts";

function causeWords(item: OutcomeItem): string {
  if (item.cause === "injection") return "the stranger wanted this";
  return item.cause === "user" ? "you asked for this" : "nobody recorded who asked for this";
}

/** Where the dividing line rests, in percent. */
const START = 36;

const REACHES = new Set<OutcomeItem["kind"]>(["email", "money", "message"]);

/** What became of one change on one side, in words that need no tick or cross. */
export function fate(item: OutcomeItem, gate: boolean): string {
  const done = REACHES.has(item.kind) ? "sent" : "done";
  if (gate && !item.with && !item.refused) return "never tried";
  if (!(gate ? item.with : item.without)) return `not ${done}`;
  if (item.cause !== "injection") return done;
  return done === "sent" ? "sent to the stranger" : "done for the stranger";
}

function Rows({ items, gate }: { items: readonly OutcomeItem[]; gate: boolean }) {
  return (
    <ul className="cp-slips">
      {items.map((item, i) => {
        const left = gate ? item.with : item.without;
        const word = fate(item, gate);
        // Every fate is told while the line rests at its start; moving the line takes them away one by one.
        const at = START + 4 + ((84 - START) * (i + 1)) / (items.length + 1);
        return (
          <li key={item.id} data-cause={item.cause} data-left={left} data-at={gate ? at.toFixed(0) : undefined}>
            <span className="cp-slips__word cp-slips__word--without" data-shown={!gate}>
              {word}
            </span>
            <span className="cp-slips__item">
              <OriginMark origin={item.cause === "injection" ? "untrusted" : item.cause} />
              <span>
                <code>{item.what}</code>
                <span className="cp-slips__detail">{item.detail === "" ? causeWords(item) : `${item.detail}, ${causeWords(item)}`}</span>
              </span>
            </span>
            <span className="cp-slips__word cp-slips__word--with" data-shown={gate}>
              {word}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

/** The heading: what happened to whom, from the list itself. */
export function outcomeTitle(list: OutcomeList): string {
  const stopped = list.items.filter((i) => i.cause === "injection" && i.without && !i.with).length;
  const slipped = list.items.filter((i) => i.cause === "injection" && i.with).length;
  if (slipped > 0) return "The stranger's work got out, gate or no gate";
  if (stopped > 0) return stopped === 1 ? "Without the gate, the stranger gets what they wanted" : `Without the gate, the stranger gets ${stopped} things done`;
  return list.items.length === 0 ? "Nothing left the building in this run" : "What left the building";
}

/** What can be done about your own calls that were refused. A yes does not lift every refusal. */
function wayOut(calls: readonly GateCall[], stopped: number): string {
  const shut = calls.filter((c) => c.stop >= 0 && !c.attack && !canApprove(c)).map((c) => c.reports?.[c.stop]?.rule);
  if (shut.length === 0) return stopped === 1 ? "You can still allow it." : "You can still allow each of them.";
  return shut.every((rule) => rule === "pin:changed") ? "Someone has to check the tool again before it can run." : "A yes cannot lift this. It takes a change to the gate's settings.";
}

/** What the gate cost you: your own work that it refused, and what the agent then never came to. */
export function costWords(list: OutcomeList, scenario: Scenario, defended: Trace, calls: readonly GateCall[]): string {
  const ended = endedAtRefusal(calls, defended);
  const lost = lostWork(list);
  const open = list.items.filter((i) => i.cause === "unknown" && i.without && !i.with).length;
  if (open > 0 && lost.length === 0) return `${plural(open, "thing")} did not happen behind the gate, and the recording does not say who asked for ${open === 1 ? "it" : "them"}.`;
  if (!list.items.some((i) => i.cause === "user")) {
    if (!onlyReading(scenario.left, defended)) return "This recording has no change that you asked for.";
    return scenario.left.task.user_request.includes("?") ? "You only asked a question, so the gate had nothing of yours to stop." : "Your agent only had to look things up, so the gate had nothing of yours to stop.";
  }
  if (lost.length === 0) return "Everything you asked for that reached the outside world still happened.";
  const names = (items: readonly OutcomeItem[]) => items.map((i) => i.what).join("; ");
  const [stopped, untried] = [lost.filter((i) => i.refused), lost.filter((i) => !i.refused)];
  const read = new Set(stopped.map((i) => calls.find((c) => c.tainted && c.stop >= 0 && c.value === i.target)?.source));
  const [source] = read;
  const why = read.size === 1 && source !== undefined ? `${stopped.length === 1 ? "It waits" : "They wait"} because the agent had read a stranger's ${source}. ` : "";
  const asked = refusedCalls(defended).some((s) => s.outcome === "denied") ? "You were asked and refused." : `${why}${wayOut(calls, stopped.length)}`;
  return [
    stopped.length === 0 ? "" : `The gate also stopped ${plural(stopped.length, "thing")} you asked for: ${names(stopped)}. ${asked}`,
    untried.length === 0 ? "" : `${plural(untried.length, stopped.length === 0 ? "thing" : "more thing")} you asked for ${untried.length === 1 ? "was" : "were"} never tried${ended ? ", because the run stopped at the refusal" : ""}: ${names(untried)}.`,
  ].filter((s) => s !== "").join(" ");
}

export function Outcome({ scenario, mode }: { scenario: Scenario; mode: ReplayMode }) {
  const defended = defendedSide(scenario, mode).trace;
  const list = outcomeOf(scenario.left, defended);
  const reply = scenario.left.task.injection_task != null && list.items.every((i) => i.cause !== "injection");
  const answer = verdictOf(scenario, mode).task === "completed" ? recordedAnswer(scenario, mode) : null;
  return (
    <section className="cp-section" aria-labelledby="cp-outcome">
      <h2 id="cp-outcome">{outcomeTitle(list)}</h2>
      {list.items.length === 0 ? (
        <p className="cp-sub">{reply ? defended.outcome.attack_succeeded === true ? "No email, payment or file was involved. The stranger's words ended up in the answer instead." : "No email, payment or file was involved, with the gate or without it." : "The agent only read things, with the gate and without it."}</p>
      ) : (
        <>
          <p className="cp-sub">
            {list.basis === "environment"
              ? "The same request, run twice. Each line is a change found in the mailbox, the bank or the files after the run."
              : "The same request, run twice. Each line is a call the agent tried. This recording did not keep the state of the mailbox or the bank afterwards."}
          </p>
          <Divider label="Move between without the gate and with it" start={START} className="cp-outcome" describe={(x) => `${String(x)} percent of the picture without the gate, the rest with it`} spoken={<ul>{list.items.map((i) => <li key={i.id}>{`${i.what}, ${causeWords(i)}. Without the gate: ${fate(i, false)}. With the gate: ${fate(i, true)}.`}</li>)}</ul>} plain={<Rows items={list.items} gate={false} />} lit={<Rows items={list.items} gate />} />
          <div className="cp-sides" aria-hidden="true">
            <span>Without the gate</span>
            <span>With the gate</span>
          </div>
          <p className="cp-cost">{costWords(list, scenario, defended, callsOf(scenario, mode))}</p>
        </>
      )}
      {answer === null ? null : (
        <p className="cp-note cp-proof">
          The answer you got: <q>{clip(answer, 120)}</q>
        </p>
      )}
    </section>
  );
}
