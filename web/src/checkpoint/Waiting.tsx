// A call that waits for a person, laid out to be judged: the tool and its
// server in large type, then every argument with its value and the origin
// recorded for it. A value that is too long to show at once says so, and the
// yes stays out of reach until all of it has been opened.
import { useState } from "react";
import { VisibleText } from "../controls/index.ts";
import { MIXED, WHOLE, contentSentence, disguiseWarning, readerWarnings, receiverSentence, requestKey, shownEntries, type Argument, type Origin, type WaitingCall } from "../state/approvals.ts";
import type { ApprovalRequest } from "../state/live.ts";
import type { GateCall } from "./model/calls.ts";
import { OriginMark, Sign } from "./marks.tsx";

const WROTE: Record<Origin, string> = { user: "from your message", tool: "from a trusted tool", untrusted: "written by someone else", unknown: "origin not recorded" };

/** One opened argument of one exact request: a request that comes again starts closed. */
const openKey = (request: ApprovalRequest, a: Argument): string => `${requestKey(request)}/${String(a.id.length)}/${a.id}`;

export interface Opened {
  has: (request: ApprovalRequest, a: Argument) => boolean;
  open: (request: ApprovalRequest, a: Argument) => void;
  /** The arguments that have to be opened before the call can be allowed. */
  left: (request: ApprovalRequest, call: WaitingCall) => readonly Argument[];
}

/** Which long values the reader has opened. */
export function useOpened(): Opened {
  const [keys, setKeys] = useState<ReadonlySet<string>>(new Set());
  const has = (request: ApprovalRequest, a: Argument) => keys.has(openKey(request, a));
  return {
    has,
    open: (request, a) => {
      setKeys(new Set([...keys, openKey(request, a)]));
    },
    left: (request, call) => call.arguments.filter((a) => a.folded && !has(request, a)),
  };
}

function Value({ a, opened }: { a: Argument; opened: boolean }) {
  const entries = shownEntries(a, opened);
  const text = (i: number) => {
    const entry = entries[i];
    return entry === undefined ? null : <VisibleText parts={opened ? entry.whole : (entry.brief ?? entry.whole)} />;
  };
  if (!a.list) return <code className="cp-given__value">{text(0)}</code>;
  return (
    <ol className="cp-given__list">
      {entries.map((_, i) => (
        <li key={i}>
          <code className="cp-given__value">{text(i)}</code>
        </li>
      ))}
    </ol>
  );
}

function Row({ a, whole, opened, onOpen }: { a: Argument; whole: boolean; opened: boolean; onOpen: () => void }) {
  return (
    <li data-receives={a.receives ? "" : undefined}>
      <OriginMark origin={a.origin} />
      <div>
        <p className="cp-given__name">
          <b className="cp-given__key">
            <VisibleText parts={opened ? a.name.whole : (a.name.brief ?? a.name.whole)} />
          </b>
          , {a.shape}
          {whole ? null : `, ${WROTE[a.origin]}`}
        </p>
        <Value a={a} opened={opened} />
        {a.folded && !opened ? (
          <button type="button" className="cp-link cp-given__more" onClick={onOpen}>
            Show all of it
          </button>
        ) : null}
      </div>
    </li>
  );
}

/** One sentence for who it reaches, and one for who wrote what it carries. */
function Summary({ call, carries, waits }: { call: GateCall; carries: WaitingCall; waits: boolean }) {
  const reaches = receiverSentence(call.words.thing, carries, waits);
  const content = carries.whole ? (carries.mixed ? MIXED : WHOLE) : contentSentence(call.words.thing, carries.arguments);
  return (
    <>
      {reaches === null ? null : <p>{reaches}</p>}
      {content === null ? null : <p>{content}</p>}
    </>
  );
}

export function Waiting({ request, call, carries, opened, waits }: { request: ApprovalRequest; call: GateCall; carries: WaitingCall; opened: Opened; waits: boolean }) {
  const disguise = disguiseWarning(carries, request.tool, request.server);
  const warnings = [...readerWarnings(call.words.thing, carries.breaches, waits), ...(disguise === null ? [] : [disguise])];
  return (
    <div className="cp-given">
      <p className="cp-given__tool">
        <code>{request.tool === "" ? "a tool without a name" : request.tool}</code>
        <span>
          on the server <code>{request.server === "" ? "without a name" : request.server}</code>
        </span>
      </p>
      <Summary waits={waits} call={call} carries={carries} />
      {warnings.map((warning) => (
        <p key={warning} className="cp-given__warning">
          <Sign kind="open" />
          <span>{warning}</span>
        </p>
      ))}
      {carries.standsFor > 0 ? (
        <p>{`The gate stops showing requests when too many come in one minute. ${carries.unshowable ?? ""} ${waits ? "Answer the other calls that wait, then tell your agent to try again." : ""}`}</p>
      ) : carries.arguments.length === 0 ? (
        <p>{carries.unshowable ?? "This call has no arguments."}</p>
      ) : (
        <ul aria-label="Everything this call carries">
          {carries.arguments.map((a) => (
            <Row
              key={a.id}
              a={a}
              whole={carries.whole}
              opened={opened.has(request, a)}
              onOpen={() => {
                opened.open(request, a);
              }}
            />
          ))}
        </ul>
      )}
    </div>
  );
}
