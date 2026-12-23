// Live: the calls of a running gate, as they happen. The page asks the
// console it was served by; without one it says how to start it. It never
// sees a token (ADR 0078). What shows the calls themselves is loaded only
// when a gate is connected.
import { useEffect, useRef, type ReactNode } from "react";
import { lazyPart } from "../controls/index.ts";
import type { GatewayLink } from "../data/types.ts";
import type { AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import COMMANDS from "../views/live/commands.json";
import { plural } from "./model/words.ts";
import { Recorded } from "./Recorded.tsx";

const Watching = lazyPart(() => import("./Watching.tsx"));

function Steps({ children }: { children: ReactNode }) {
  return <ol className="cp-steps">{children}</ol>;
}

function Command({ text, children }: { text: string; children: ReactNode }) {
  return (
    <li>
      <span>{children}</span>
      <code>{text}</code>
    </li>
  );
}

function RunIt() {
  return (
    <Steps>
      <Command text={COMMANDS.addToken}>Make a token for the person who approves calls. Keep it in PROVGATE_TOKEN.</Command>
      <Command text={COMMANDS.serve}>Start the gate.</Command>
      <Command text={COMMANDS.console}>In another terminal, start the console and open the link it prints.</Command>
    </Steps>
  );
}

function Start() {
  return (
    <>
      <p>No gate is running behind this page, so there is nothing live to show. Everything else here works without one. To watch your own agent&apos;s calls:</p>
      <RunIt />
    </>
  );
}

/** Used only when the console sends no message of its own. */
const LINK_WORDS: Record<Exclude<GatewayLink["state"], "connected">, string> = {
  connecting: "The console is connecting to the gate.",
  unreachable: "The gate is not answering. The console keeps trying.",
  token_rejected: "The gate refused the console's token.",
  token_missing: "The console has no token for the gate.",
  version_mismatch: "The gate and the console are different versions and cannot talk to each other.",
  unknown: "The console reports a state this page does not know. The two may be different versions.",
};

/** What happened, what to do and the command come from the console, which knows its own configuration. */
function LinkProblem({ link }: { link: GatewayLink }) {
  if (link.state === "connected") return null;
  return (
    <>
      <p role="status">
        {link.message === undefined || link.message === "" ? LINK_WORDS[link.state] : link.message}
        {typeof link.retry_in_s === "number" ? ` Next try in ${plural(Math.ceil(link.retry_in_s), "second")}.` : ""}
      </p>
      {typeof link.fix === "string" && link.fix !== "" ? (
        <Steps>
          <Command text={link.fix}>{link.next_step ?? "Run this command."}</Command>
        </Steps>
      ) : typeof link.next_step === "string" && link.next_step !== "" ? (
        <p>{link.next_step}</p>
      ) : null}
    </>
  );
}

/** Everything before a gate answers, in plain words with what to do. `children` show once it does. */
export function LiveBody({ store, children }: { store: AppStore; children: ReactNode }) {
  const { phase, link, reason } = useStore(store, (s) => s.console);
  switch (phase) {
    case "idle":
    case "checking":
      return <p role="status">Looking for a running gate.</p>;
    case "absent":
      return (
        <>
          <Start />
          <button type="button" className="pgx-button" onClick={() => void store.consoleClient.start()}>
            Check for a gate again
          </button>
        </>
      );
    case "locked":
      return (
        <>
          <p>This page is not signed in to the console. Its link has expired, was already used, or is from before the console was started again. Press Enter in the console&apos;s terminal for a new link, and open that one in this browser.</p>
          <button type="button" className="pgx-button" onClick={() => void store.consoleClient.start()}>
            Check for a gate again
          </button>
        </>
      );
    case "lost":
      return (
        <>
          <p role="alert">{reason ?? "The console stopped answering, so nothing here is current, and no answer can be sent from this page."} This page keeps trying to reach the console.</p>
          <p>
            Look at the terminal in which you started the console. If it has stopped, start it again, then open the new link that it prints in this browser. A call that was waiting for you may still wait, and it is not allowed without an answer.
          </p>
          <Steps>
            <Command text={COMMANDS.console}>Start the console.</Command>
          </Steps>
        </>
      );
    case "recorded":
      return (
        <Recorded store={store} steps={<RunIt />}>
          {children}
        </Recorded>
      );
    case "ready":
      return link?.state === "connected" ? children : <LinkProblem link={link ?? { state: "connecting", url: "" }} />;
  }
}

export function Live({ store }: { store: AppStore }) {
  const { phase, link } = useStore(store, (s) => s.console);
  const perf = useStore(store, (s) => s.data.perf.data);
  const section = useRef<HTMLElement>(null);
  // Ask for a console only when the reader gets here, and stop when the page goes.
  useEffect(() => {
    const el = section.current;
    if (el === null) return undefined;
    if (typeof IntersectionObserver === "undefined") {
      store.startLive();
      return () => {
        store.stopLive();
      };
    }
    const observer = new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting)) return;
      observer.disconnect();
      store.startLive();
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
      store.stopLive();
    };
  }, [store]);
  return (
    <section className="cp-section" aria-labelledby="cp-live" ref={section} data-phase={phase}>
      <h2 id="cp-live">{phase === "ready" && link?.state === "connected" ? "Your agent's calls, as they happen" : "Put it in front of your own agent"}</h2>
      <div className="cp-live-body">
        <LiveBody store={store}>
          <Watching store={store} perf={perf} waiting={<p role="status">Loading the calls.</p>} />
        </LiveBody>
      </div>
    </section>
  );
}
