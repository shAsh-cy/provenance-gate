// Live: the calls of a running gate, through the console that serves this
// page. A call that waits for a person comes before all else: the tool and its server,
// every argument with where it came from, then yes and no. What a request
// carries, what may be shown of it and how an answer ended are the shared
// rules (state/approvals.ts); this view only lays them out quietly.
import { useEffect, useMemo, useRef } from "react";
import { CallList } from "../../checkpoint/CallList.tsx";
import { LiveBody } from "../../checkpoint/Live.tsx";
import type { GateCall } from "../../checkpoint/model/calls.ts";
import { liveCalls, type LiveCall } from "../../checkpoint/model/live.ts";
import { longAnswer } from "../../checkpoint/model/answers.ts";
import { plural } from "../../checkpoint/model/words.ts";
import { disguiseWarning, isWaiting, requestKey } from "../../state/approvals.ts";
import { Waiting, useOpened } from "../../checkpoint/Waiting.tsx";
import { Decide, Gaps, Verdict, deadline, useLine } from "../../checkpoint/Watching.tsx";
import { Button } from "../../components/index.ts";
import type { AppStore } from "../../state/appStore.ts";
import { useStore } from "../../store.ts";
import { toWords } from "../replay/words.ts";
import { Questions } from "../Questions.tsx";
import COMMANDS from "./commands.json";
import "./live.css";

/** Lines in the list before "See all". */
const LINES = 12;

/** A summary stands for calls that it does not name, so it is a request and not a call. */
const isCall = ({ carries }: LiveCall) => (carries?.standsFor ?? 0) === 0;

function waitingWords(waiting: number, word: string, seen: number, recorded: boolean): string {
  if (waiting === 0) return `${plural(seen, "call")} ${recorded ? "in this recording so far" : "since this page opened"}`;
  return `${plural(waiting, word)} ${waiting === 1 ? "waits" : "wait"}, the soonest to run out at the top`;
}

/** A line of the list with the worst that is known about its call, so that nobody has to open it to learn that. */
function warned({ call, approval, carries }: LiveCall): GateCall {
  if (approval === null || carries === null) return call;
  const known = [
    carries.arguments.some((a) => !a.receives && a.origin === "untrusted") ? "text written by someone else" : null,
    disguiseWarning(carries, approval.request.tool, approval.request.server) === null ? null : "contains disguised characters",
  ].filter((w) => w !== null);
  return known.length === 0 ? call : { ...call, from: known.join(", ") };
}

/** The answer in one sentence that names the call. Who refused is only said when it was you. */
function answered(line: LiveCall): LiveCall {
  const { call, approval, answer } = line;
  // A summary stands for calls that it does not name, so its shared words stay.
  if (approval?.status !== "denied" || approval.by !== "you" || answer === null || !isCall(line)) return line;
  const to = toWords(call.value, 48) === "" ? "" : `${toWords(call.value, 48)}${call.receivers.length > 1 ? ` and ${String(call.receivers.length - 1)} more` : ""}`;
  return { ...line, answer: { ...answer, detail: `You refused the ${call.words.thing}${call.receivers.length === 0 ? "" : to}, so it was not ${call.words.done}.` } };
}

function Calls({ store }: { store: AppStore }) {
  const { phase, live, link, missing, failures, clock, listed } = useStore(store, (s) => s.console);
  const recorded = phase === "recorded";
  const lines = useMemo(() => liveCalls(live), [live]);
  const { line, waits, choose, next } = useLine(lines, recorded);
  const opened = useOpened();
  const said = useRef<HTMLParagraphElement>(null);
  const gaps = <Gaps missing={missing} link={link} />;
  if (line === null) {
    return (
      <>
        <p role="status">
          {missing === 0 && (link?.dropped ?? 0) === 0
            ? "Connected. No call seen here yet. Ask your agent to do something."
            : "Connected. There is no call yet that this page can show, but it does not know of every one."}
        </p>
        {gaps}
      </>
    );
  }
  const { call, approval, carries } = line;
  const request = approval?.request;
  const failure = request === undefined ? undefined : failures[request.approval_id];
  const calls = lines.map(warned);
  const shown = calls[lines.indexOf(line)] ?? call;
  const open = lines.filter((l) => l.approval !== null && isWaiting(l.approval.status));
  const word = open.every(isCall) ? "call" : "request";
  const waiting = open.length;
  const others = waiting - (waits ? 1 : 0);
  const until = request === undefined || !waits || recorded || !isCall(line) ? null : deadline(request.expires_at);
  const top = calls.slice(0, LINES);
  const refusal = call.reports?.[call.stop];
  return (
    <div className="live__split">
      <section className="live__call" aria-label="The call in view">
        <Verdict line={answered(line)} failure={failure} said={said} />
        {approval?.status === "unclear" ? <Button onClick={() => void store.consoleClient.recheck()}>Ask the gate again</Button> : null}
        {request === undefined || carries === null ? (
          <>
            {refusal === undefined ? null : <p>{longAnswer(call, refusal)}</p>}
            <Questions call={call} />
          </>
        ) : (
          <>
            <Waiting request={request} call={call} carries={carries} opened={opened} waits={waits} />
            {until === null ? null : <p className="live__until">{until}</p>}
            {waits ? (
              <Decide
                key={requestKey(request)}
                request={request}
                sending={approval?.status === "sending"}
                timed={clock !== null || listed.includes(request.approval_id)}
                carries={carries}
                opened={opened}
                store={store}
                failure={failure}
                onAnswer={() => said.current?.focus({ preventScroll: true })}
                recorded={recorded}
              />
            ) : null}
          </>
        )}
      </section>
      <section className="live__list" aria-label="Every call">
        {others === 0 ? null : (
          <p role="status">
            {others === 1 ? `1 more ${word} waits` : `${plural(others, `more ${word}`)} wait`} for your answer.{" "}
            {waits ? null : (
              <button type="button" className="link" onClick={next}>
                Go to the next one
              </button>
            )}
          </p>
        )}
        <CallList
          calls={top.includes(shown) ? top : [...top.slice(0, LINES - 1), shown]}
          all={calls}
          selected={shown}
          onSelect={(c) => {
            choose(c.id);
          }}
          label="Latest calls"
          caption={waitingWords(waiting, word, Math.max(live.decisionsSeen, lines.filter(isCall).length), recorded)}
        />
        {gaps}
      </section>
    </div>
  );
}

const TITLES = {
  idle: "Looking for a running gate",
  checking: "Looking for a running gate",
  absent: "Put it in front of your own agent",
  locked: "This page is not signed in",
  lost: "The console stopped answering",
  recorded: "Put it in front of your own agent",
} as const;

/** The console went away: what that means for this page, and what to do about it. */
function Lost({ reason }: { reason: string | null }) {
  return (
    <>
      <p role="alert">{reason ?? "Nothing here is current, and no answer can be sent from this page."} This page keeps trying to reach the console.</p>
      <p>
        Look at the terminal in which you started the console. If it has stopped, start it again, then open the new link that it prints in this browser. A call
        that waits for a person is not allowed without an answer.
      </p>
      <p>To start the console:</p>
      <pre>
        <code>{COMMANDS.console}</code>
      </pre>
    </>
  );
}

export default function LiveView({ store }: { store: AppStore }) {
  const { phase, link, reason } = useStore(store, (s) => s.console);
  // Ask for a console only while the reader is here.
  useEffect(() => {
    store.startLive();
    return () => {
      store.stopLive();
    };
  }, [store]);
  const connected = phase === "ready" && link?.state === "connected";
  return (
    <div className="live" data-phase={phase}>
      <h1>{phase !== "ready" ? TITLES[phase] : connected ? "Your agent's calls, as they happen" : "The gate is not connected"}</h1>
      {phase === "lost" ? (
        <Lost reason={reason} />
      ) : (
        <LiveBody store={store}>
          <Calls store={store} />
        </LiveBody>
      )}
    </div>
  );
}
