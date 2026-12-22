// The log section: what the records are for. The records themselves, their
// check and their search are loaded when the reader comes near them.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { asksForSearch, lazyPart } from "../controls/index.ts";
import { TAMPER_INDEX } from "../data/audit.ts";
import type { AppStore } from "../state/appStore.ts";

const LogBody = lazyPart(() => import("./LogBody.tsx"));

export function Log({ store }: { store: AppStore }) {
  const section = useRef<HTMLElement>(null);
  const room = useRef<HTMLDivElement>(null);
  const [wanted, setWanted] = useState(typeof IntersectionObserver === "undefined");
  const [search, setSearch] = useState(false);
  useEffect(() => {
    if (wanted || section.current === null) return undefined;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) show();
      },
      { rootMargin: "100%" },
    );
    observer.observe(section.current);
    return () => {
      observer.disconnect();
    };
  }, [wanted]);
  // The search listens for "/" itself once it is there. Until then the key loads it.
  // A layout effect, because a key pressed just after the section appears would be lost before an ordinary one has run.
  useLayoutEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!asksForSearch(e) || room.current?.querySelector('[role="search"]') !== null) return;
      e.preventDefault();
      setSearch(true);
      setWanted(true);
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, []);
  /** The button goes when the records come. Whoever was on it stays in this place. */
  const show = () => {
    if (room.current?.contains(document.activeElement) === true) room.current.focus({ preventScroll: true });
    setWanted(true);
  };
  return (
    <section className="cp-section" aria-labelledby="cp-log" ref={section}>
      <h2 id="cp-log">Change one record and the log gives you away</h2>
      <p className="cp-sub">Each record carries a hash of the one before it: a short fingerprint that changes when any letter of that record changes. Alter record {TAMPER_INDEX}, then check the log. Your browser works the fingerprints out again, on a sample log the project ships.</p>
      <div className="cp-log-room" ref={room} role="group" aria-label="The records of the log" tabIndex={-1}>
        {wanted ? (
          <LogBody store={store} search={search} waiting={<p role="status">Loading the records.</p>} />
        ) : (
          <>
            <p>The records are loaded when you come here.</p>
            <button type="button" className="pgx-button" onClick={show}>
              Show the records
            </button>
          </>
        )}
      </div>
    </section>
  );
}
