// The seven questions the gate asks about a call, each with what the record
// says. A question without an answer in the record gets no mark.
import { OriginMark, Sign } from "../checkpoint/marks.tsx";
import { shortAnswer } from "../checkpoint/model/answers.ts";
import { notKnown, type GateCall } from "../checkpoint/model/calls.ts";
import { STAGES } from "../checkpoint/model/stages.ts";
import type { StageReport } from "../data/types.ts";

const MARKS: Record<StageReport["outcome"], "good" | "bad" | null> = { passed: "good", refused: "bad", approved: "good", not_reached: null };

/** A mark is only good for what the record proves: an unknown end or an unknown receiver stays open. */
function markOf(call: GateCall, report: StageReport | undefined): "good" | "bad" | "open" | null {
  if (report === undefined) return null;
  if (notKnown(call, report.stage)) return "open";
  if (report.stage === "permitted_flow" && report.outcome === "passed" && call.receivers.some((r) => r.origin === "unknown")) return "open";
  return MARKS[report.outcome];
}

/** The questions in order. Those in a row that an earlier stop left unasked share one line. */
function linesOf(call: GateCall) {
  const lines: { questions: string[]; report: StageReport | undefined }[] = [];
  for (const { id, question } of STAGES) {
    const report = call.reports?.find((r) => r.stage === id);
    const last = lines.at(-1);
    if (last !== undefined && report?.outcome === "not_reached" && last.report?.outcome === "not_reached") last.questions.push(question);
    else lines.push({ questions: [question], report });
  }
  return lines;
}

/** The shared answers in the width of a third of the page, so that none wraps for one word. The long form stands above the list. */
const brief = (answer: string): string =>
  answer.replace("Unchanged since you checked it", "It has not changed").replace(/cannot choose the [\w ]+$/, "cannot choose it").replace("Every refusal is written down too", "Refusals are, too");

export function Questions({ call }: { call: GateCall }) {
  return (
    <ol className="questions" aria-label="The gate's seven questions">
      {linesOf(call).map(({ questions, report }) => {
        const mark = markOf(call, report);
        // The answer to where it is from is an origin, which is neither good nor bad.
        const origin = report?.stage === "label" && report.outcome === "passed" && mark !== "open";
        return (
          <li key={questions[0]} data-outcome={report?.outcome ?? "none"}>
            <span className="questions__mark">{origin ? <OriginMark origin={call.origin} /> : mark === null ? null : <Sign kind={mark} />}</span>
            <span>
              <b>{questions.join(" ")}</b> {brief(shortAnswer(call, report))}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
