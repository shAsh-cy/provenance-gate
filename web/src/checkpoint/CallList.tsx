// The ruled list of calls: what decided each one, where that came from and
// what became of it. One marker glides to the selected line.
import { OriginMenu, useGlide } from "../controls/index.ts";
import type { GateCall } from "./model/calls.ts";
import { clip, plural } from "./model/words.ts";
import { OriginMark } from "./marks.tsx";

function title(call: GateCall): string {
  if (call.receivers.length > 1) return call.receivers[0]?.value ?? "";
  return call.value === "" ? (call.tool === "" ? call.words.thing : call.tool) : clip(call.value, 34);
}

function Line({ call }: { call: GateCall }) {
  const more = call.receivers.length - 1;
  return (
    <>
      <OriginMark origin={call.origin} />
      <span className="cp-call__text">
        <span className="cp-call__title">
          <code>{title(call)}</code>
          {more > 0 ? <span>{` and ${String(more)} more`}</span> : null}
        </span>
        <span>
          {call.words.thing}, {call.from}
        </span>
      </span>
      <span className="cp-call__word" data-outcome={call.outcome}>
        {call.outcomeWord}
      </span>
    </>
  );
}

export interface CallListProps {
  /** The lines shown. */
  calls: readonly GateCall[];
  /** Every call of the run, for the menu. */
  all: readonly GateCall[];
  selected: GateCall | null;
  onSelect: (call: GateCall) => void;
  label: string;
  caption: string;
}

export function CallList({ calls, all, selected, onSelect, label, caption }: CallListProps) {
  const ref = useGlide<HTMLDivElement>(selected?.id ?? "", calls.map((c) => c.id).join(" "));
  return (
    <div className="cp-calls-wrap">
      <div className="cp-calls-head">
        <span>{caption}</span>
        {all.length > calls.length ? (
          <OriginMenu label={`All ${plural(all.length, "call")}`} kind="menu" triggerClass="cp-link" trigger={`See all ${all.length}`}>
            {(close) =>
              all.map((call) => (
                <button
                  key={call.id}
                  type="button"
                  role="menuitemradio"
                  aria-checked={call === selected}
                  className="cp-menu-item cp-call"
                  onClick={() => {
                    onSelect(call);
                    close();
                  }}
                >
                  <Line call={call} />
                </button>
              ))
            }
          </OriginMenu>
        ) : null}
      </div>
      <div className="cp-calls" role="group" aria-label={label} ref={ref}>
        <span className="cp-calls__pill" data-pill="" aria-hidden="true" />
        {calls.map((call) => (
          <button
            key={call.id}
            type="button"
            className="cp-call"
            data-glide={call.id}
            aria-pressed={call.id === selected?.id}
            onClick={() => {
              onSelect(call);
            }}
          >
            <Line call={call} />
          </button>
        ))}
      </div>
    </div>
  );
}
