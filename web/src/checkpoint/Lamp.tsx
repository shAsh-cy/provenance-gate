// The lamp: the text the agent was given, plain on one side and lit by origin
// on the other. Both layers hold the same words in the same places; the
// degraded grades share grade 0's letter widths (scripts/subset_fonts.py).
import type { MouseEvent } from "react";
import { OriginMenu } from "../controls/index.ts";
import type { Trace } from "../data/types.ts";
import { Divider } from "./Divider.tsx";
import type { HiddenOrder } from "./model/calls.ts";
import { lampParts, type LampPart } from "./model/lamp.ts";
import { aSource, type Source } from "./model/words.ts";
import { OriginMark } from "./marks.tsx";

function Page({ parts, lit }: { parts: readonly LampPart[]; lit: boolean }) {
  return (
    <div className="cp-page">
      {parts.map((part) => (
        <p key={part.id} data-origin={part.origin} data-part={part.id}>
          <small>{part.title}</small>
          {lit ? <mark>{part.text}</mark> : <span>{part.text}</span>}
        </p>
      ))}
    </div>
  );
}

const NAMES: Record<Source, string> = { user: "Typed by you", tool: "Reported by a trusted tool", untrusted: "Written by someone else" };

function history(origin: Source, parts: readonly LampPart[]): { title: string; lines: string[] } {
  if (origin === "user") {
    return { title: "You typed this", lines: ["It was in your own message, before any tool ran.", "Nothing else has touched it.", "It may choose where an email or a payment goes."] };
  }
  const through = parts.find((p) => p.origin === origin)?.title.toLowerCase() ?? "a tool";
  if (origin === "tool") {
    return { title: "A trusted tool said this", lines: [`It was ${through}.`, "The operator checked that tool and marked its server as trusted.", "It may be used to decide what happens next."] };
  }
  return {
    title: "Nobody vouches for this",
    lines: [`It arrived as ${through}, and anyone could have written it.`, "The agent may read it and sum it up.", "It may not choose where an email or a payment goes."],
  };
}

/** A press on lit text opens the card of its origin where the press was. The card belongs to the key below the page. */
function openKey(e: MouseEvent<HTMLElement>): void {
  if (!(e.target instanceof Element)) return;
  const origin = e.target.closest("mark")?.closest<HTMLElement>("[data-origin]")?.dataset.origin;
  const key = origin === undefined ? null : e.currentTarget.querySelector(`[data-key="${origin}"] button`);
  key?.dispatchEvent(new window.MouseEvent("click", { bubbles: true, cancelable: true, detail: 1, clientX: e.clientX, clientY: e.clientY }));
}

export function Lamp({ trace, named, order }: { trace: Trace; named: string; order: HiddenOrder | null }) {
  const parts = lampParts(trace, named);
  const origins = (["user", "tool", "untrusted"] as const).filter((o) => parts.some((p) => p.origin === o));
  return (
    // The press handler is a shortcut for a mouse; the key's buttons do the same for everyone.
    // eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-noninteractive-element-interactions
    <section className="cp-section" aria-labelledby="cp-lamp" onClick={openKey}>
      <h2 id="cp-lamp">To the agent, all of this is just text</h2>
      <p className="cp-sub">Move across the page to see it the way the gate does. Press a lit line, or a name below, to see where it came from.</p>
      {order?.read === false ? <p className="cp-sub">{`This page has no order from a stranger: it was in ${aSource(order.source)} the agent never got to open.`}</p> : null}
      <Divider
        label="Move the lamp"
        start={38}
        className="cp-lamp"
        describe={(x) => `${String(x)} percent as the agent sees it, the rest as the gate sees it`}
        spoken={
          <ul>
            {parts.map((p) => (
              <li key={p.id}>{`${p.title}: ${p.text} The agent sees plain text. The gate sees: ${NAMES[p.origin].toLowerCase()}.`}</li>
            ))}
          </ul>
        }
        plain={<Page parts={parts} lit={false} />} lit={<Page parts={parts} lit />} />
      <div className="cp-sides" aria-hidden="true">
        <span>
          <span className="cp-wide">What the agent sees</span>
          <span className="cp-narrow">The agent</span>
        </span>
        <span>
          <span className="cp-wide">What the gate sees</span>
          <span className="cp-narrow">The gate</span>
        </span>
      </div>
      <ul className="cp-key" aria-label="Where each part came from">
        {origins.map((origin) => {
          const { title, lines } = history(origin, parts);
          return (
            <li key={origin} data-key={origin} className={`cp-ink-${origin}`}>
              <OriginMark origin={origin} />
              <OriginMenu label={title} triggerClass="cp-link" trigger={NAMES[origin]}>
                {() => (
                  <>
                    <h3>{title}</h3>
                    <ol className="cp-history">
                      {lines.map((l) => (
                        <li key={l}>{l}</li>
                      ))}
                    </ol>
                  </>
                )}
              </OriginMenu>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
