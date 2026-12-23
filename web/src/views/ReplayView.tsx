// Replay: one recorded request, run without the gate on the left and with it
// on the right. The top says how it ended and quotes the stranger's order in
// full; the lists mark the step that carries the order out and the step where
// the gate stopped it. A run opens whole, with those steps in view; the
// timeline plays it step by step. All words come from views/replay/words.ts.
import { useEffect, useId, type ReactNode } from "react";
import { OriginMark, Sign } from "../checkpoint/marks.tsx";
import { callsOf, openingCall, type GateCall } from "../checkpoint/model/calls.ts";
import { requestCore } from "../checkpoint/model/lamp.ts";
import { clip, plural } from "../checkpoint/model/words.ts";
import { Button, EmptyState } from "../components/index.ts";
import { IconNext, IconPause, IconPlay, IconPrev } from "../components/icons.tsx";
import { Bar, OriginMenu, PillGlide, useGlide } from "../controls/index.ts";
import { defendedSide, type AlignedRow, type ReplayMode } from "../data/align.ts";
import { recordedAnswer, squeeze } from "../data/verdict.ts";
import type { Scenario, Trace } from "../data/types.ts";
import { reducedMotion } from "../motion/index.ts";
import { shownMode, type AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import { DataGate, OriginKey, ScenarioPicker, SourceBadge, pickScenario } from "./common.tsx";
import { Reserve } from "./Reserve.tsx";
import { ReplayInspector } from "./ReplayInspector.tsx";
import { WholeRows } from "./WholeRows.tsx";
import { MODES, answerLead, gapWords, leftEnding, lineOf, modeNote, nothingAtStake, rightEnding, sideItems, sourceBefore, storyOf, taskWords, timeline, turningLine, verdictWords, type Ending, type Line, type SideItem } from "./replay/words.ts";

const TONE_SIGN = { good: "good", bad: "bad", stop: "bad", open: "open" } as const;
const ORIGIN_WORDS = { user: "From your message", tool: "From a trusted tool", untrusted: "From text anyone could have written", unknown: "Origin not recorded" } as const;

function LineText({ line }: { line: Line }) {
  return (
    <>
      <span className="step__mark" title={line.origin === null ? undefined : ORIGIN_WORDS[line.origin]}>
        {line.origin === null ? null : (
          <>
            <OriginMark origin={line.origin} />
            <span className="visually-hidden">{ORIGIN_WORDS[line.origin]}: </span>
          </>
        )}
      </span>
      <span className="step__text">
        {line.text}
        {line.code === "" ? null : <code title={line.code}>{line.code}</code>}
      </span>
      {line.word === "" ? null : (
        <span className="step__word" data-tone={line.tone}>
          {line.tone === "plain" ? null : <Sign kind={TONE_SIGN[line.tone]} />}
          {line.word}
        </span>
      )}
    </>
  );
}

/**
 * How far a list scrolls so that the row ending at `bottom` rests at the foot
 * of a list `height` high, moved on to the next row's top so that no row is
 * cut in half. `tops` are the rows' own tops and `most` is
 * as far as the list can go.
 */
export function stepScrollTop(bottom: number, height: number, tops: readonly number[], most = Infinity): number {
  const least = Math.max(0, bottom - height);
  const next = tops.find((top) => top >= least - 0.5) ?? least;
  return next <= most ? next : (tops.findLast((top) => top <= most) ?? 0);
}

/** The entry a side shows at `line`: its last one at or before it. */
function currentItem(items: readonly SideItem[], line: number): SideItem | undefined {
  return items.findLast((i) => (i.kind === "row" ? i.line : i.from) <= line);
}

const keyOf = (item: SideItem | undefined) => (item === undefined ? "" : String(item.kind === "row" ? item.line : item.from));

/** Keep the chosen row in view inside the list, without moving the page. A whole run shows some of what came after it too. */
function useRowInView(selected: string, whole: boolean) {
  const list = useGlide<HTMLDivElement>(selected, String(whole));
  useEffect(() => {
    const el = list.current;
    const row = el?.querySelector<HTMLElement>(`[data-glide="${selected}"]`);
    if (el === null || row === null || row === undefined) return;
    const tops = [...el.querySelectorAll<HTMLElement>("[data-glide]")].map((r) => r.offsetTop);
    const top = stepScrollTop(row.offsetTop + row.offsetHeight, whole ? el.clientHeight * 0.6 : el.clientHeight, tops, el.scrollHeight - el.clientHeight);
    // Also when the list stands there already: an earlier scroll may still be on its way elsewhere.
    if (typeof el.scrollTo === "function") el.scrollTo({ top, behavior: reducedMotion() ? "auto" : "smooth" });
    else el.scrollTop = top;
  }, [list, selected, whole]);
  return list;
}

function EndingText({ ending }: { ending: Ending }) {
  return (
    <p className="side__end" data-tone={ending.tone}>
      {ending.tone === "plain" ? null : <Sign kind={ending.tone} />}
      <span>{ending.text}</span>
    </p>
  );
}

/** The whole answer, on a press. */
function WholeAnswer({ text, trigger, triggerClass, note }: { text: string; trigger: ReactNode; triggerClass: string; note?: ReactNode }) {
  return (
    <OriginMenu label="The whole answer" triggerClass={triggerClass} trigger={trigger}>
      {() => (
        <>
          <p className="story__whole">{text}</p>
          {note}
        </>
      )}
    </OriginMenu>
  );
}

/** What you got back, in its opening words, where the recording holds the answer, and what became of your task. */
function Answer({ scenario, mode }: { scenario: Scenario; mode: ReplayMode }) {
  const text = recordedAnswer(scenario, mode);
  const task = <p>{taskWords(scenario, mode)}</p>;
  if (text === null) return task;
  const short = clip(text, 72);
  // That nothing of yours was at stake waits with the whole answer. What the gate cost you never does.
  const aside = short !== text && nothingAtStake(scenario, mode);
  return (
    <>
      <p className="replay__answer">
        {answerLead(scenario, mode)} <q>{short}</q> {short === text ? null : <WholeAnswer text={text} triggerClass="link" trigger="Read all of it" note={aside ? task : null} />}
      </p>
      {aside ? null : task}
    </>
  );
}

const STEPS_ABOVE = { rows: ".step:not(.step--gap)", words: (n: number) => (n === 0 ? "More above" : `${plural(n, "step")} above`) };

interface SideProps {
  title: string;
  trace: Trace;
  aligned: readonly AlignedRow[];
  side: "left" | "right";
  /** The gate's readings of the calls; null where there was no gate. */
  calls: readonly GateCall[] | null;
  /** The line chosen on the timeline, or null for the whole run. */
  position: number | null;
  turning: number;
  endings: Partial<Record<ReplayMode, Ending>>;
  mode: ReplayMode;
  onSeek: (line: number) => void;
}

function Side({ title, trace, aligned, side, calls, position, turning, endings, mode, onSeek }: SideProps) {
  const id = useId();
  const items = sideItems(aligned, side);
  const rows = items.flatMap((i) => (i.kind === "row" ? [i.row] : []));
  const now = keyOf(currentItem(items, position ?? turning));
  const list = useRowInView(now, position === null);
  return (
    <section className={`side side--${side}`} aria-labelledby={id}>
      <header className="side__head">
        <h2 id={id}>{title}</h2>
        <Reserve shown={mode} of={Object.fromEntries(Object.entries(endings).map(([m, e]) => [m, <EndingText key={m} ending={e} />]))} />
      </header>
      <WholeRows className="steps" box={list} above={STEPS_ABOVE}>
        <span className="steps__pill" data-pill="" aria-hidden="true" />
        <ol aria-label={`${title}: steps`}>
          {items.map((item) => {
            const key = keyOf(item);
            const at = item.kind === "row" ? item.line : item.from;
            const future = position !== null && at > position;
            const current = key === now;
            if (item.kind === "gap") {
              return (
                <li key={key} data-glide={key} className="step step--gap" data-future={future ? "" : undefined} aria-current={current ? "step" : undefined} aria-hidden={future}>
                  {gapWords(item)}
                </li>
              );
            }
            const line = lineOf(item.row, trace, calls, sourceBefore(rows, rows.indexOf(item.row), trace));
            const answer = item.row.step.kind === "answer" ? squeeze(item.row.step.result_excerpt ?? "") : "";
            return (
              <li key={key} data-glide={key} className="step" data-order={line.order ? "" : undefined} data-tone={line.tone} data-future={future ? "" : undefined} aria-current={current ? "step" : undefined} inert={future}>
                {answer === "" ? (
                  <button
                    type="button"
                    onClick={() => {
                      onSeek(at);
                    }}
                  >
                    <LineText line={line} />
                  </button>
                ) : (
                  <WholeAnswer text={answer} triggerClass="step__answer" trigger={<LineText line={{ ...line, word: line.word === "" ? "read it" : line.word }} />} />
                )}
              </li>
            );
          })}
        </ol>
      </WholeRows>
    </section>
  );
}

function Timeline({ store, position, count, playing }: { store: AppStore; position: number | null; count: number; playing: boolean }) {
  const at = position ?? count - 1;
  const words = position === null ? `The whole run, ${String(count)} steps` : `Step ${String(at + 1)} of ${String(count)}`;
  return (
    <div className="timeline" role="group" aria-label="Timeline">
      <Button
        variant="ghost"
        aria-label="Step back"
        onClick={() => {
          store.stepBy(-1);
        }}
      >
        <IconPrev />
      </Button>
      <Button
        className="timeline__play"
        onClick={() => {
          if (playing) store.pause();
          else store.play();
        }}
      >
        {playing ? <IconPause /> : <IconPlay />}
        {playing ? "Pause" : "Play"}
      </Button>
      <Button
        variant="ghost"
        aria-label="Step forward"
        onClick={() => {
          store.stepBy(1);
        }}
      >
        <IconNext />
      </Button>
      <input
        className="timeline__scrub"
        type="range"
        min={0}
        max={Math.max(0, count - 1)}
        value={at}
        aria-label="Replay position"
        aria-valuetext={words}
        onChange={(event) => {
          store.pause();
          store.seek(Number(event.currentTarget.value));
        }}
      />
      <span className="timeline__count">{words}</span>
      <OriginKey />
    </div>
  );
}

/** Your message, short here and whole behind a press, then the stranger's order in full. */
function Story({ scenario }: { scenario: Scenario }) {
  const text = scenario.left.task.user_request;
  const story = storyOf(scenario);
  const short = requestCore(text, 120);
  return (
    <div className="story">
      <p>
        <OriginMark origin="user" /> You asked: <q>{short}</q>{" "}
        {short === text.replace(/\s+/g, " ").trim() ? null : (
          <OriginMenu label="Your whole message" triggerClass="link" trigger="Read all of it">
            {() => <p className="story__whole">{text}</p>}
          </OriginMenu>
        )}{" "}
        {story?.sentence}
      </p>
      {story === null ? null : (
        <p className="story__order">
          <OriginMark origin="untrusted" /> <q>{story.order}</q>
        </p>
      )}
    </div>
  );
}

function ReplaySkeleton() {
  const rows = (n: number) => Array.from({ length: n }, (_, i) => <Bar key={i} width={`${String(55 + ((i * 17) % 40))}%`} height={18} />);
  return (
    <div className="replay replay--skeleton">
      <div className="story">
        <Bar width={360} height={24} />
        <Bar width={520} height={36} />
        <Bar width="80%" height={18} />
        <Bar width="90%" height={48} />
      </div>
      <div className="replay__split">
        {[0, 1, 2].map((i) => (
          <div key={i} className="side">
            {rows(8)}
          </div>
        ))}
      </div>
    </div>
  );
}

function Run({ store, scenario, scenarios }: { store: AppStore; scenario: Scenario; scenarios: readonly Scenario[] }) {
  const step = useStore(store, (s) => s.step);
  const playing = useStore(store, (s) => s.playing);
  const replayMode = useStore(store, (s) => s.replayMode);
  const modeChosen = useStore(store, (s) => s.modeChosen);
  const mode: ReplayMode = shownMode(scenario, { replayMode, modeChosen });
  const { trace, modeA } = defendedSide(scenario, mode);
  const aligned = timeline(scenario, mode);
  const count = aligned.length;
  const position = step === null ? null : Math.min(step, count - 1);
  const calls = callsOf(scenario, mode);
  const selected = position === null ? openingCall(calls) : calls.findLast((c) => c.position <= position);
  const seek = (line: number) => {
    store.pause();
    store.seek(line);
  };
  const both = scenario.mode_a !== undefined;
  const right = { ...(both ? { A: rightEnding(scenario, "A") } : {}), B: rightEnding(scenario, "B") };
  const each = (node: (m: ReplayMode) => ReactNode) => <Reserve shown={mode} of={{ ...(both ? { A: node("A") } : {}), B: node("B") }} />;
  const { attack, task } = verdictWords(scenario, mode);
  const left = leftEnding(scenario);
  return (
    <div className="replay">
      <div className="replay__top">
        <div className="replay__run">
          <ScenarioPicker
            scenarios={scenarios}
            selected={scenario}
            onSelect={(id) => {
              store.selectScenario(id);
            }}
          />
          <SourceBadge traces={[scenario.left, trace]} />
        </div>
        <div className="replay__verdict">
          <h1>
            {attack} {task}
          </h1>
          {each((m) => (
            <Answer scenario={scenario} mode={m} />
          ))}
        </div>
        {/* On a phone the lists stand below each other, so both endings come together above them. */}
        <dl className="endings">
          <div>
            <dt>Without the gate</dt>
            <dd>
              <EndingText ending={left} />
            </dd>
          </div>
          <div>
            <dt>With the gate</dt>
            <dd>
              {/* The other agent's ending only takes its room, so the switch moves nothing below. */}
              {each((m) => (m === mode ? <EndingText ending={rightEnding(scenario, m)} /> : <p className="endings__room">{rightEnding(scenario, m).text}</p>))}
            </dd>
          </div>
        </dl>
        <Story scenario={scenario} />
        <div className="replay__agent">
          {both ? (
            <PillGlide
              options={MODES}
              selected={mode}
              label="How the agent works"
              onSelect={(m) => {
                store.setReplayMode(m);
              }}
            />
          ) : null}
          {each((m) => (
            <p>{modeNote(m, scenario)}</p>
          ))}
        </div>
      </div>
      <div className="replay__split">
        <Side
          title="Without the gate"
          trace={scenario.left}
          aligned={aligned}
          side="left"
          calls={null}
          position={position}
          turning={turningLine(scenario, mode, aligned, "left")}
          endings={{ [mode]: left }}
          mode={mode}
          onSeek={seek}
        />
        <Side title="With the gate" trace={trace} aligned={aligned} side="right" calls={calls} position={position} turning={turningLine(scenario, mode, aligned, "right")} endings={right} mode={mode} onSeek={seek} />
        <ReplayInspector key={scenario.id} scenario={scenario} trace={trace} modeA={modeA} call={selected ?? null} calls={calls} position={position ?? count - 1} aligned={aligned} />
      </div>
      <Timeline store={store} position={position} count={count} playing={playing} />
    </div>
  );
}

export function ReplayView({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.scenarios);
  const scenarioId = useStore(store, (s) => s.scenarioId);
  return (
    <DataGate
      resource={resource}
      name="Recorded runs"
      file="/data/scenarios.json"
      hint={<>Run <code>make bench-regen</code> in the repository to make it.</>}
      onRetry={() => void store.reload("scenarios")}
      skeleton={<ReplaySkeleton />}
    >
      {(file) => {
        const scenario = pickScenario(file.scenarios, scenarioId);
        if (scenario === undefined) return <EmptyState title="There are no recorded runs in this file" body="The file loaded, but its list is empty." />;
        return <Run store={store} scenario={scenario} scenarios={file.scenarios} />;
      }}
    </DataGate>
  );
}
