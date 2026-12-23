import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { SCENARIOS, fixtureFetch, makeStore, must } from "../testing.ts";
import { addressOf, followAddress, readAddress } from "./address.ts";
import { AppStore } from "./appStore.ts";

const ID = must(SCENARIOS.scenarios.at(-1)).id;
const STATE = { scenarioId: null, step: null, modeChosen: false, replayMode: "A", theme: "light" } as const;
const NOTHING = { scenarioId: null, step: null, mode: null, theme: null };

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  window.history.replaceState(null, "", "/");
});

test("a link names a run, a call, an agent and a theme, and what is not known is ignored", () => {
  expect(readAddress("?view=minimal&scenario=a%20b&call=3&agent=ordinary&theme=dark")).toEqual({ scenarioId: "a b", step: 2, mode: "B", theme: "dark" });
  expect(readAddress("?agent=plans").mode).toBe("A");
  expect(readAddress("")).toEqual(NOTHING);
  for (const call of ["0", "-1", "1.5", "x", "", "99999", "1e2"]) expect(readAddress(`?scenario=&call=${call}&theme=blue&agent=C`)).toEqual(NOTHING);
});

test("the address says what is on screen, keeps what it does not know, and names the theme only when asked for", () => {
  const at = "https://x.example/?view=minimal&other=1#flow";
  expect(addressOf(at, STATE, "light")).toBe(at);
  expect(addressOf(at, { ...STATE, scenarioId: "s 1", step: 4, modeChosen: true, replayMode: "B", theme: "dark" }, "light")).toBe("https://x.example/?view=minimal&other=1&scenario=s+1&call=5&agent=ordinary&theme=dark#flow");
  expect(addressOf("https://x.example/?theme=dark&call=2", STATE, "light")).toBe("https://x.example/?theme=light");
  expect(addressOf("https://x.example/#replay/old", { ...STATE, scenarioId: "new" }, "light")).toBe("https://x.example/?scenario=new#replay");
});

test("the address follows run, call and theme without a new entry in the history", async () => {
  const store = makeStore();
  await store.reload("scenarios");
  followAddress(store, "light");
  const entries = window.history.length;
  const write = vi.spyOn(window.history, "replaceState");
  store.selectScenario(ID);
  store.seek(0);
  store.seek(1);
  store.setTheme("dark");
  vi.advanceTimersByTime(300);
  expect(write).toHaveBeenCalledTimes(1);
  expect(window.location.search).toBe(`?scenario=${ID}&call=2&theme=dark`);
  expect(window.history.length).toBe(entries);
  store.seek(0);
  store.play();
  vi.advanceTimersByTime(90);
  store.pause();
  vi.advanceTimersByTime(300);
  expect(window.location.search).toContain("call=1&");
});

test("a run or a call that the file does not have is dropped, a known one opens", async () => {
  const open = async (scenarioId: string | null, step: number) => {
    const store = new AppStore({ fetch: fixtureFetch() }, { route: { view: "replay", scenarioId }, theme: "light", ui: "minimal", step, mode: "B" });
    await store.reload("scenarios");
    const { scenarioId: id, step: at, modeChosen, replayMode } = store.getSnapshot();
    return { id, at, mode: modeChosen ? replayMode : null };
  };
  expect(await open("nobody", 1)).toEqual({ id: null, at: null, mode: null });
  expect(await open(ID, 1)).toEqual({ id: ID, at: 1, mode: "B" });
  expect(await open(ID, 900)).toEqual({ id: ID, at: null, mode: "B" });
  expect(await open(null, 0)).toEqual({ id: null, at: 0, mode: "B" });
});
