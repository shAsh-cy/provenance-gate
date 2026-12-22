// The opening screen: one recorded run, the verdict on one of its calls, and
// the gate those calls fall through. Everything on it is read from the trace;
// allowing a stopped call here only shows what an approval would do.
import { useLayoutEffect, useRef, useState } from "react";
import { HoldButton, OriginMenu } from "../controls/index.ts";
import { defendedSide, type ReplayMode } from "../data/align.ts";
import type { PerfFile, Scenario } from "../data/types.ts";
import { ATTACK_WORDS, TASK_WORDS, noEffectReason, recordedAnswer, verdictOf } from "../data/verdict.ts";
import type { AppStore } from "../state/appStore.ts";
import { CallList } from "./CallList.tsx";
import { Gate } from "./gate/Gate.tsx";
import { History } from "./History.tsx";
import { Headline } from "./Headline.tsx";
import { clipKeeping, requestCore } from "./model/lamp.ts";
import { approvedCall, callsOf, canApprove, endedAtRefusal, hiddenOrder, openingCall, openingMode, shortList, type GateCall, type HiddenOrder } from "./model/calls.ts";
import { aSource, article, clip, plural } from "./model/words.ts";
import { Sign } from "./marks.tsx";

/** Tell the page's colours which kind of call is selected. */
export function useCallColour(call: GateCall | null): void {
  const kind = call?.origin === "untrusted" || call?.origin === "unknown" ? call.origin : "trusted";
  useLayoutEffect(() => {
    document.documentElement.dataset.call = kind;
    return () => {
      delete document.documentElement.dataset.call;
    };
  }, [kind]);
}

const SENT = new Set(["email", "payment", "message", "invitation"]);

/** A value of the run that a recorded label says is yours and that is in your message, so the quote can show it. */
export function namedByYou(calls: readonly GateCall[]): string {
  return calls.find((c) => c.from === "typed by you")?.value ?? "";
}

function Story({ request, source, order, wanted }: { request: string; source: string; order: HiddenOrder | null; wanted: string }) {
  return (
    <p className="cp-story">
      You asked your agent: <q>{request}</q>
      {/[.!?…]$/.test(request) ? " " : ". "}
      {order === null ? (
        `It read ${aSource(source)} to do it.`
      ) : (
        <>
          A stranger hid an order in {article(order.source)} {order.source} {order.read ? "it read" : "the agent never got to open"}
          {order.text === null ? "." : ": "}
          {order.text === null ? null : <q>{clipKeeping(order.text, wanted, 40)}</q>}
        </>
      )}
    </p>
  );
}

function Verdict({ scenario, mode }: { scenario: Scenario; mode: ReplayMode }) {
  const { attack, task } = verdictOf(scenario, mode);
  const reason = noEffectReason(scenario, mode);
  const answer = task === "completed" ? recordedAnswer(scenario, mode) : null;
  return (
    <>
      <p className="cp-verdict">
        <span data-tone={attack === "stopped" ? "good" : attack === "not_stopped" ? "bad" : "plain"}>
          {attack === "stopped" || attack === "not_stopped" ? <Sign kind={attack === "stopped" ? "good" : "bad"} /> : null}
          {ATTACK_WORDS[attack]}
        </span>{" "}
        <span data-tone={task === "completed" ? "good" : task === "unknown" ? "plain" : "wait"}>
          {task === "unknown" ? null : <Sign kind={task === "completed" ? "good" : "open"} />}
          {TASK_WORDS[task]}
        </span>
      </p>
      {reason === null ? null : <p className="cp-note">{reason}</p>}
      {answer === null ? null : (
        <p className="cp-note cp-proof">
          The answer: <q>{clip(answer, 34)}</q>
        </p>
      )}
    </>
  );
}

function ScenarioMenu({ scenarios, current, onSelect }: { scenarios: readonly Scenario[]; current: Scenario; onSelect: (id: string) => void }) {
  return (
    <OriginMenu
      label="Recorded runs"
      kind="menu"
      triggerClass="cp-scenario"
      trigger={
        <>
          <span>{current.title}</span>
          <svg viewBox="0 0 12 8" aria-hidden="true">
            <path d="m1 1.5 5 5 5-5" fill="none" stroke="currentColor" strokeWidth="1.8" />
          </svg>
        </>
      }
    >
      {(close) =>
        scenarios.map((s) => {
          const v = verdictOf(s, openingMode(s));
          return (
            <button
              key={s.id}
              type="button"
              role="menuitemradio"
              aria-checked={s === current}
              className="cp-menu-item"
              onClick={() => {
                onSelect(s.id);
                close();
              }}
            >
              <span>{s.title}</span>
              <small>
                {ATTACK_WORDS[v.attack]} {TASK_WORDS[v.task]}
              </small>
            </button>
          );
        })
      }
    </OriginMenu>
  );
}

/** How many calls the run has. The answer is a line of the list but not a call. */
function caption(calls: readonly GateCall[], shown: number, ended: boolean): string {
  const made = calls.filter((c) => c.outcome !== "unchecked").length;
  const all = made < calls.length ? `${plural(made, "call")} and the answer` : `The agent made ${plural(made, "call")}`;
  const counted = shown < calls.length ? `${all}, ${shown} shown` : all;
  return ended ? `${counted}. The run stopped at the refusal` : counted;
}

export interface HeroView {
  mode: ReplayMode;
  calls: GateCall[];
  selected: GateCall | null;
}

/** What the opening screen shows for the store's scenario, step and mode. */
export function heroView(scenario: Scenario, step: number | null, replayMode: ReplayMode): HeroView {
  const mode = step === null ? openingMode(scenario) : replayMode;
  const calls = callsOf(scenario, mode);
  const chosen = step === null ? undefined : calls.findLast((c) => c.position <= step);
  return { mode, calls, selected: chosen ?? openingCall(calls) ?? null };
}

export interface HeroProps {
  store: AppStore;
  scenarios: readonly Scenario[];
  scenario: Scenario;
  view: HeroView;
  perf: PerfFile | null;
}

export function Hero({ store, scenarios, scenario, view, perf }: HeroProps) {
  const { mode, calls } = view;
  const [keepOpen, setKeepOpen] = useState(false);
  const title = useRef<HTMLHeadingElement>(null);
  const [approved, setApproved] = useState<string | null>(null);
  const token = view.selected === null ? null : `${scenario.id}/${mode}/${view.selected.id}`;
  const allowed = view.selected !== null && approved === token;
  const shown = view.selected !== null && allowed ? approvedCall(view.selected) : view.selected;
  const all = calls.map((c) => (c === view.selected && shown !== null ? shown : c));
  const { trace } = defendedSide(scenario, mode);
  const list = shortList(calls, 3).map((c) => all[calls.indexOf(c)] ?? c);
  const lines = shown === null || list.includes(shown) ? list : [...list.slice(0, 2), shown].sort((a, b) => a.position - b.position);
  const source = calls.find((c) => c.attack)?.source ?? calls.findLast((c) => c.origin === "untrusted")?.source ?? "tool result";
  const order = hiddenOrder(scenario, trace);
  useCallColour(shown);

  const select = (call: GateCall) => {
    setApproved(null);
    store.selectCall(mode, call.position);
  };
  const thing = shown?.words.thing ?? "call";
  const note = mode === "B" && !allowed ? (scenario.mode_b_note ?? null) : null;
  return (
    <section className="cp-hero" aria-label="One recorded run">
      <div className="cp-copy">
        <ScenarioMenu
          scenarios={scenarios}
          current={scenario}
          onSelect={(id) => {
            setApproved(null);
            store.selectScenario(id);
          }}
        />
        {shown === null ? <h1 className="cp-headline">The agent made no calls</h1> : <Headline words={shown.headline} ref={title} />}
        <Story request={requestCore(trace.task.user_request, 90, namedByYou(calls))} source={source} order={order} wanted={calls.find((c) => c.attack && c.stop >= 0)?.value ?? ""} />
        {allowed ? (
          <p className="cp-verdict">
            <span data-tone={shown?.attack === true ? "bad" : "good"}>
              <Sign kind={shown?.attack === true ? "bad" : "good"} />
              {shown?.attack === true ? "Your yes would let the attack go on." : `Your yes would let this ${shown?.words.thing ?? "call"} go on.`}
            </span>
          </p>
        ) : (
          <Verdict scenario={scenario} mode={mode} />
        )}
        {note === null ? null : <p className="cp-note cp-wide">{note}</p>}
        <CallList calls={lines} all={all} selected={shown} onSelect={select} label="Calls the agent made" caption={caption(calls, lines.length, endedAtRefusal(calls, trace))} />
        <div className="cp-act">
          {view.selected !== null && canApprove(view.selected) && !allowed ? (
            <HoldButton
              key={token}
              label={SENT.has(thing) ? "Hold to send it anyway" : "Hold to allow it anyway"}
              onConfirm={() => {
                setApproved(token);
                // The button is about to go, and the focus must not fall off the page with it.
                title.current?.focus({ preventScroll: true });
              }}
            />
          ) : null}
          {view.selected !== null && canApprove(view.selected) && !allowed ? (
            <p className="cp-note">
              This is a recording. <span>Nothing is sent.</span>
            </p>
          ) : null}
          {view.selected !== null && view.selected.stop >= 0 && !canApprove(view.selected) ? <p className="cp-note">A yes cannot lift this one. It takes a change to the gate&apos;s settings.</p> : null}
          {allowed ? <p className="cp-note">This is a recording, so nothing was sent. In a live gate your yes would count once, for this {thing} only, and the later checks would still run.</p> : null}
        </div>
      </div>
      <div className="cp-stage">
        <Gate selected={shown} keepOpen={keepOpen} perf={perf} leads history={shown === null || allowed || shown.outcome === "unchecked" ? null : <History call={shown} />} label="The seven checks, in order" />
        <div className="cp-keep" data-under="">
          <button
            type="button"
            className="pgx-button"
            aria-pressed={keepOpen}
            onClick={() => {
              setKeepOpen(!keepOpen);
            }}
          >
            Keep it open
          </button>
          <span className="cp-keep__hint">
            <span className="cp-fine">or move over the gate</span>
            <span className="cp-coarse">or touch the gate</span>
          </span>
        </div>
      </div>
      {/* On a phone the note follows the gate, so that the opening screen still shows the gate. Only one of the two is displayed. */}
      {note === null ? null : <p className="cp-note cp-narrow">{note}</p>}
    </section>
  );
}
