// The calls of a running gate. They fall through the same seven sheets; one
// that needs a person stops at its sheet, with yes and no there. On a phone
// yes and no follow the last thing to read, before the gate and the queue.
import { useMemo, useRef, useState, useSyncExternalStore, type RefObject } from "react";
import { HoldButton } from "../controls/index.ts";
import type { GatewayLink, PerfFile } from "../data/types.ts";
import type { AppStore } from "../state/appStore.ts";
import { approveCommand, isWaiting, requestKey, type Argument, type WaitingCall } from "../state/approvals.ts";
import type { ConsoleState } from "../state/console.ts";
import type { ApprovalRequest } from "../state/live.ts";
import { joined } from "../state/visible.ts";
import { useStore } from "../store.ts";
import { CallList } from "./CallList.tsx";
import { Gate } from "./gate/Gate.tsx";
import { LIVE_LINES, liveCalls, type LiveCall } from "./model/live.ts";
import { plural } from "./model/words.ts";
import { Waiting, useOpened, type Opened } from "./Waiting.tsx";

/** The width below which the gate stands under the text, as in checkpoint.css. */
const STACKED = "(max-width: 1000px)";
const watchStacked = (changed: () => void) => {
  const query = window.matchMedia(STACKED);
  query.addEventListener("change", changed);
  return () => {
    query.removeEventListener("change", changed);
  };
};
const useStacked = () => useSyncExternalStore(watchStacked, () => window.matchMedia(STACKED).matches);

/** Why the yes is out of reach, or null. A no always works. */
function hurdle(carries: WaitingCall, left: readonly Argument[], timed: boolean): string | null {
  if (carries.standsFor > 0) return `There is no yes for this: it holds a number and no call. The agent has to ask again${carries.standsFor === 1 ? "" : " for each one"}.`;
  if (!timed) return "This page is asking the gate whether this call still waits. Until it knows, the call can only be refused.";
  if (carries.unshowable !== null) return `${carries.unshowable} It cannot be allowed from this page, only refused.`;
  if (left.length === 0) return null;
  const names = left.map((a) => joined(a.name.brief ?? a.name.whole)).join(", ");
  return `Open all of ${names} before you can allow this.`;
}

interface DecideProps {
  request: ApprovalRequest;
  sending: boolean;
  /** The time that is left is known, or the gate has just said that the call waits. */
  timed: boolean;
  carries: WaitingCall;
  opened: Opened;
  store: AppStore;
  failure: string | undefined;
  /** Called when an answer goes out: the buttons are about to go, so the focus needs another place. */
  onAnswer: () => void;
  /** Nobody waits for an answer: this is a recording. */
  recorded: boolean;
}

/** Yes and no for one request. The caller gives it the request's key, so a press that began on one request never answers another. */
export function Decide({ request, sending, timed, carries, opened, store, failure, onAnswer, recorded }: DecideProps) {
  const { approval_id: id } = request;
  const closed = recorded ? "These buttons do nothing here, because this is a recording. In your own copy they answer the call." : hurdle(carries, opened.left(request, carries), timed);
  const command = carries.unshowable === null || carries.standsFor > 0 ? null : approveCommand(id);
  const answer = (verdict: "approve" | "deny") => {
    onAnswer();
    void store.consoleClient.resolve(id, verdict);
  };
  return (
    <div className="cp-decide">
      {carries.standsFor > 0 ? null : (
        <HoldButton
          label="Hold to allow it"
          disabled={sending || closed !== null}
          onConfirm={() => {
            answer("approve");
          }}
        />
      )}
      <button
        type="button"
        className="pgx-button"
        disabled={sending || recorded}
        onClick={() => {
          answer("deny");
        }}
      >
        {carries.standsFor > 0 ? "Close this summary" : "Refuse it"}
      </button>
      {closed === null ? null : <p>{closed}</p>}
      {command === null ? null : (
        <p>
          To read and allow it in a terminal: <code>{command}</code>
        </p>
      )}
      {failure === undefined ? null : <p role="alert">{failure}</p>}
    </div>
  );
}

/** What the page cannot show. A person who decides must know that the list is not whole. */
export function Gaps({ missing, link }: { missing: ConsoleState["missing"]; link: GatewayLink | null }) {
  const dropped = link?.dropped ?? 0;
  // A console that says what to do about it also says what it left out. An older one only counts.
  const step = link?.next_step ?? "";
  const said = step !== "" ? `${link?.message ?? ""} ${step}` : `The console left out ${plural(dropped, "message")} from the gate that it could not read.`;
  const waiting =
    missing === "unread"
      ? "The list of waiting requests could not be read, so some may be missing here. Reload the page to try again."
      : missing > 0
        ? `${plural(missing, "waiting request")} cannot be shown here, because this page could not read ${missing === 1 ? "it" : "them"}. The gate still holds ${missing === 1 ? "it" : "them"}.`
        : null;
  return (
    <>
      {waiting === null ? null : <p className="cp-gap" role="status">{waiting}</p>}
      {dropped > 0 ? (
        <p className="cp-gap" role="status">
          {said} {typeof link?.fix === "string" && link.fix !== "" ? <code>{link.fix}</code> : null}
        </p>
      ) : null}
    </>
  );
}

/** "Answer before 14:05", with the date when that is not today. */
export function deadline(seconds: number): string | null {
  const at = new Date(seconds * 1000);
  if (seconds <= 0 || Number.isNaN(at.getTime())) return null;
  return `Answer before ${at.toLocaleString("en-GB", { hour: "2-digit", minute: "2-digit", day: "numeric", month: "long" })}.`;
}

/** What the line in view says at the top: how a request ended, or the verdict of the gate. */
export function Verdict({ line, failure, said }: { line: LiveCall; failure: string | undefined; said: RefObject<HTMLParagraphElement | null> }) {
  const { answer, call } = line;
  return (
    <>
      <p className="cp-live__headline" role="status" tabIndex={-1} ref={said} data-grade={answer === null ? call.headline.grade : 0}>
        {answer === null ? call.headline.lines.join(" ") : `${answer.title}.`}
      </p>
      {answer === null ? null : <p>{line.approval?.status === "unclear" && failure !== undefined ? `${failure} ${answer.detail}` : answer.detail}</p>}
    </>
  );
}

/**
 * Which line is in view. A request on screen stays there, also when another
 * one runs out sooner, until it is answered and the reader moves on: nobody
 * should read one call and answer another. A recording has nobody to answer,
 * so each of its steps shows the call it is about.
 */
export function useLine(lines: readonly LiveCall[], recorded: boolean) {
  const [picked, setPicked] = useState<{ id: string; from: readonly LiveCall[] } | null>(null);
  const [held, setHeld] = useState<string | null>(null);
  const chosen = recorded && picked?.from !== lines ? null : (picked?.id ?? null);
  const line = lines.find((l) => l.call.id === chosen) ?? (recorded ? undefined : lines.find((l) => l.call.id === held)) ?? lines[0] ?? null;
  const waits = line?.approval != null && isWaiting(line.approval.status);
  if (waits && line.call.id !== held) setHeld(line.call.id);
  return {
    line,
    waits,
    choose: (id: string) => {
      setPicked({ id, from: lines });
    },
    next: () => {
      setPicked(null);
      setHeld(null);
    },
  };
}

export default function Watching({ store, perf }: { store: AppStore; perf: PerfFile | null }) {
  const { phase, live, link, missing, failures, clock, listed } = useStore(store, (s) => s.console);
  const recorded = phase === "recorded";
  const lines = useMemo(() => liveCalls(live), [live]);
  const { line, waits, choose, next } = useLine(lines, recorded);
  const opened = useOpened();
  const said = useRef<HTMLParagraphElement>(null);
  const calls = lines.map((l) => l.call);
  const waiting = lines.filter((l) => l.approval !== null && isWaiting(l.approval.status)).length;
  const others = waiting - (waits ? 1 : 0);
  const stacked = useStacked();
  const request = line?.approval?.request;
  const failure = request === undefined ? undefined : failures[request.approval_id];
  const top = calls.slice(0, LIVE_LINES);
  const decide =
    waits && request !== undefined && line?.carries != null ? (
      <Decide
        key={requestKey(request)}
        request={request}
        sending={line.approval?.status === "sending"}
        timed={clock !== null || listed.includes(request.approval_id)}
        carries={line.carries}
        opened={opened}
        store={store}
        failure={failure}
        onAnswer={() => said.current?.focus({ preventScroll: true })}
        recorded={recorded}
      />
    ) : null;
  return (
    <div className="cp-live">
      <div className="cp-live__call">
        {line === null ? (
          <p role="status">{missing === 0 && (link?.dropped ?? 0) === 0 ? "Connected. No call since you opened this page. Ask your agent to do something." : "Connected. There is no call yet that this page can show, but it does not know of every one."}</p>
        ) : (
          <>
            <Verdict line={line} failure={failure} said={said} />
            {line.approval?.status === "unclear" ? (
              <button type="button" className="pgx-button" onClick={() => void store.consoleClient.recheck()}>
                Ask the gate again
              </button>
            ) : null}
            {request === undefined || line.carries === null ? null : (
              <>
                <Waiting request={request} call={line.call} carries={line.carries} opened={opened} waits={waits} />
                {waits && !recorded && line.carries.standsFor === 0 && deadline(request.expires_at) !== null ? <p className="cp-gap">{deadline(request.expires_at)}</p> : null}
              </>
            )}
            {stacked ? decide : null}
          </>
        )}
      </div>
      <div className="cp-stage cp-stage--live">
        <Gate
          selected={line?.call ?? null}
          keepOpen={false}
          waiting={waits}
          perf={perf}
          label="The seven checks, for the selected live call"
          actions={stacked ? null : decide}
        />
      </div>
      <div className="cp-live__queue">
        {line === null ? null : (
          <>
            {others === 0 ? null : (
              <p className="cp-more" role="status">
                {others === 1 ? "1 more call waits" : `${plural(others, "more call")} wait`} for your answer.{" "}
                {waits ? null : (
                  <button type="button" className="cp-link" onClick={next}>
                    Go to the next one
                  </button>
                )}
              </p>
            )}
            <CallList
              calls={top.includes(line.call) ? top : [...top.slice(0, LIVE_LINES - 1), line.call]}
              all={calls}
              selected={line.call}
              onSelect={(c) => {
                choose(c.id);
              }}
              label="Latest calls"
              caption={waiting === 0 ? `${plural(Math.max(live.decisionsSeen, calls.length), "call")} ${recorded ? "in this recording so far" : "since this page opened"}` : `${plural(waiting, "call")} ${waiting === 1 ? "waits" : "wait"}, the soonest to run out at the top`}
            />
          </>
        )}
        <Gaps missing={missing} link={link} />
      </div>
    </div>
  );
}
