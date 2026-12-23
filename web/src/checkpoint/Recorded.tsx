// Live on a public copy of the site: that it has no gate, how to run one, and
// a recorded session with its own controls. Shared by both interfaces.
import type { ReactNode } from "react";
import type { AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import "./recorded.css";

export function Recorded({ store, steps, children }: { store: AppStore; steps: ReactNode; children: ReactNode }) {
  const { at, of, playing } = useStore(store, (s) => s.recording);
  const over = at === of - 1;
  const { player } = store;
  return (
    <>
      <p>This public page has no gate behind it, so it plays a recorded session. To watch your own agent&apos;s calls, run it on your computer:</p>
      {steps}
      {of === 0 ? (
        <p role="status">The recorded session could not be loaded.</p>
      ) : (
        <section className="recorded" aria-label="A recorded session">
          <div className="recorded__bar">
            <strong className="recorded__mark">Recorded</strong>
            <span>
              Step {at + 1} of {of}
            </span>
            <button
              type="button"
              className="pgx-button"
              disabled={at === 0}
              onClick={() => {
                player?.stepBy(-1);
              }}
            >
              Back
            </button>
            <button
              type="button"
              className="pgx-button"
              disabled={over}
              onClick={() => {
                player?.stepBy(1);
              }}
            >
              Next
            </button>
            <button
              type="button"
              className="pgx-button"
              onClick={() => {
                if (playing) player?.pause();
                else player?.play();
              }}
            >
              {playing ? "Pause" : over ? "Play again" : "Play"}
            </button>
          </div>
          <p className="recorded__how">A real gate and a small test program made this recording. The program read an inbox with a stranger&apos;s order in it, then asked for two emails.</p>
          {children}
        </section>
      )}
    </>
  );
}
