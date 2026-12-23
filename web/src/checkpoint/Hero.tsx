// The opening screen: one recorded run, the verdict on one of its calls, and
// the gate those calls fall through. Everything on it is read from the trace;
// allowing a stopped call here only shows what an approval would do.
import { useLayoutEffect, useRef, useState } from "react";
import { HoldButton, OriginMenu } from "../controls/index.ts";
import { defendedSide, type ReplayMode } from "../data/align.ts";
import type { PerfFile, Scenario } from "../data/types.ts";
import { ATTACK_WORDS, TASK_WORDS, noEffectReason, verdictOf } from "../data/verdict.ts";
import type { AppStore } from "../state/appStore.ts";
import { AllCalls, CallList } from "./CallList.tsx";
import { Gate } from "./gate/Gate.tsx";
import { History } from "./History.tsx";
import { Headline } from "./Headline.tsx";
import { requestCore } from "./model/lamp.ts";
import { approvedCall, callsOf, canApprove, endedAtRefusal, hiddenOrder, openingCall, openingMode, shortList, type GateCall, type HiddenOrder } from "./model/calls.ts";
import { aSource, article, plural } from "./model/words.ts";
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

/** The most letters of your message in the story, so that it stays within two lines beside the gate. What the order said is under the lamp, whole. */
const ASKED = 54;
const UNREAD = " the agent never got to open";

function Story({ asked, source, order }: { asked: string; source: string; order: HiddenOrder | null }) {
  const request = requestCore(asked, order?.read === false ? ASKED - UNREAD.length : ASKED);
  return (
    <p className="cp-story">
      You asked: <q>{request}</q>
      {/[.!?…]$/.test(request) ? " " : ". "}
      {order === null ? `It read ${aSource(source)} to do it.` : `A stranger hid an order in ${article(order.source)} ${order.source}${order.read ? "" : UNREAD}.`}
    </p>
  );
}

function Verdict({ scenario, mode }: { scenario: Scenario; mode: ReplayMode }) {
  const { attack, task } = verdictOf(scenario, mode);
  const reason = noEffectReason(scenario, mode);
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

/** How many calls the run has. The answer is a line of the menu but not a call. */
function allWords(calls: readonly GateCall[], ended: boolean): string {
  const made = calls.filter((c) => c.outcome !== "unchecked").length;
  const all = made < calls.length ? `All ${plural(made, "call")} and the answer` : `All ${plural(made, "call")}`;
  return ended ? `${all}. The run stopped at the refusal` : all;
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
  // Two calls: the one the run is about, and the chosen one or else one to compare it with.
  const list = shortList(calls, 2);
  const kept = view.selected === null || list.includes(view.selected) ? list : [...shortList(calls, 1), view.selected].sort((a, b) => a.position - b.position);
  const lines = kept.map((c) => all[calls.indexOf(c)] ?? c);
  const source = calls.find((c) => c.attack)?.source ?? calls.findLast((c) => c.origin === "untrusted")?.source ?? "tool result";
  const order = hiddenOrder(scenario, trace);
  useCallColour(shown);

  const select = (call: GateCall) => {
    setApproved(null);
    store.selectCall(mode, call.position);
  };
  const thing = shown?.words.thing ?? "call";
  const scripted = trace.source.kind === "scripted";
  const recording = scripted ? "Recorded, scripted agent." : "This is a recording.";
  const note = mode === "B" ? (scenario.mode_b_note ?? null) : null;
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
        <Story asked={trace.task.user_request} source={source} order={order} />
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
        {note === null ? null : <p className={`cp-note cp-wide${allowed ? " cp-gone" : ""}`}>{note}</p>}
        <CallList calls={lines} selected={shown} onSelect={select} label="Calls the agent made" />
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
              {recording} <span>Nothing is sent.</span>
            </p>
          ) : null}
          {scripted && view.selected !== null && view.selected.stop < 0 ? <p className="cp-note">{recording}</p> : null}
          {view.selected !== null && view.selected.stop >= 0 && !canApprove(view.selected) ? <p className="cp-note">A yes cannot lift this one. It takes a change to the gate&apos;s settings.</p> : null}
          {allowed ? <p className="cp-note">A recording: nothing was sent. Live, your yes counts once, for this {thing}, and the later checks still run.</p> : null}
          {all.length > lines.length ? <AllCalls all={all} selected={shown} onSelect={select} label={allWords(calls, endedAtRefusal(calls, trace))} /> : null}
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
      {note === null ? null : <p className={`cp-note cp-narrow${allowed ? " cp-gone" : ""}`}>{note}</p>}
    </section>
  );
}
