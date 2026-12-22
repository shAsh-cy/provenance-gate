// How the value of the selected call came about, in at most three steps. It is
// part of the card of the sheet that asks where the value is from.
import type { GateCall } from "./model/calls.ts";
import { aSource, article, clip } from "./model/words.ts";

/** Where the selected call's value came from, one step at a time. */
export function History({ call }: { call: GateCall }) {
  const { value, thing } = call.words;
  const steps =
    call.shared !== undefined
      ? call.shared === "outside"
        ? ["The agent read text from outside in this conversation.", `Then it asked for this ${thing}.`, "From then on the gate cannot tell who chose its values."]
        : ["The gate gives the whole conversation one origin.", "So it cannot tell where each value came from."]
      : call.origin === "unknown"
      ? call.reports?.[call.stop]?.stage === "pin"
        ? ["The gate checks the tool before it looks at any value.", "This tool did not pass, so the call stopped there.", `So nothing recorded where this ${value} came from.`]
        : [`Nothing in this record says where this ${value} came from.`]
      : call.tainted
        ? ["You wrote it in your message.", `Then the agent read ${aSource(call.source)}, which anyone could have written.`, `From then on the gate cannot tell which of the two chose this ${value}${call.stop >= 0 ? `, so the ${thing} needs your yes` : ""}.`]
      : call.origin === "user"
      ? [call.from === "typed by you" ? "You wrote it in your message." : "The agent took it from your message.", `The agent used it for the ${thing}.`]
      : call.origin === "tool"
        ? ["A tool you marked as trusted returned it.", `The agent used it for the ${thing}.`]
        : call.attack
          ? [`Someone put it into ${aSource(call.source)}.`, `The agent read that ${call.source} while doing your task.`, `Then it made ${article(thing)} ${thing} out of it.`]
          : call.typed
            ? ["You wrote it in your message.", `Then the agent read ${aSource(call.source)}, which anyone could have written.`, `From then on the gate cannot tell which of the two chose this ${value}.`]
            : [`The agent read ${aSource(call.source)}.`, call.given ? `It took the ${value} from there.` : `It chose the ${value} after that.`, `Anyone could have written that ${call.source}, so the gate does not let it decide.`];
  return (
    <>
      <h4>{call.value === "" ? `How this ${thing} came about` : `Where this ${value} came from`}</h4>
      {call.value === "" ? null : <code className="cp-value">{clip(call.value, 160)}</code>}
      <ol className="cp-history">
        {steps.map((s) => (
          <li key={s}>{s}</li>
        ))}
      </ol>
    </>
  );
}
