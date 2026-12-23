// What a link to this page can say besides the view: the recorded run, the
// call, the agent and the theme. The number of a call is the step that the
// timeline of Minimal shows. What is not known here is ignored, and the
// address follows the page without a new entry in the browser's history.
import type { ReplayMode } from "../data/align.ts";
import type { AppState, Theme } from "./appStore.ts";

export interface Linked {
  scenarioId: string | null;
  /** Timeline position, counted from 0. */
  step: number | null;
  /** The agent behind the gate, when the reader picked one. */
  mode: ReplayMode | null;
  theme: Theme | null;
}

const AGENTS = { plans: "A", ordinary: "B" } as const;

export function readAddress(search: string): Linked {
  const query = new URLSearchParams(search);
  const call = query.get("call") ?? "";
  const theme = query.get("theme");
  const agent = query.get("agent");
  return {
    scenarioId: query.get("scenario") === "" ? null : query.get("scenario"),
    step: /^[1-9]\d{0,3}$/.test(call) ? Number(call) - 1 : null,
    mode: agent === "plans" || agent === "ordinary" ? AGENTS[agent] : null,
    theme: theme === "light" || theme === "dark" ? theme : null,
  };
}

/** The address for what is on screen. `system` is the theme a reader gets without asking for one. */
export function addressOf(href: string, state: Pick<AppState, "scenarioId" | "step" | "modeChosen" | "replayMode" | "theme">, system: Theme): string {
  const url = new URL(href);
  const put = (name: string, value: string | null) => {
    if (value === null) url.searchParams.delete(name);
    else url.searchParams.set(name, value);
  };
  put("scenario", state.scenarioId);
  put("call", state.step === null ? null : String(state.step + 1));
  put("agent", state.modeChosen ? (state.replayMode === "A" ? "plans" : "ordinary") : null);
  if (url.searchParams.has("theme") || state.theme !== system) put("theme", state.theme);
  // An older form of the link names the run behind the view.
  url.hash = url.hash.replace(/^(#(?:replay|flow))\/.*$/, "$1");
  return url.href;
}

/** Keep the address in step with the page. Browsers limit how often it may change, so quick changes are written once. */
export function followAddress(store: { getSnapshot: () => AppState; subscribe: (listener: () => void) => unknown }, system: Theme, wait = 250): void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  store.subscribe(() => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      const state = store.getSnapshot();
      if (state.playing) return;
      const next = addressOf(window.location.href, state, system);
      if (next !== window.location.href) window.history.replaceState(window.history.state, "", next);
    }, wait);
  });
}
