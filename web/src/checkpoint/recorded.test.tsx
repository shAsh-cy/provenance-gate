// Live on a public copy of the site, in both interfaces: no request but for
// the data file, the commands, and a recording whose buttons do nothing.
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { fixtureFetch, makeStore, must, settle, shipped, type Override } from "../testing.ts";
import COMMANDS from "../views/live/commands.json";
import LiveView from "../views/live/LiveView.tsx";
import { Live } from "./Live.tsx";

beforeEach(() => {
  // Reduced motion, on a wide screen: the recording waits for a press.
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: !query.includes("max-width"), addEventListener: vi.fn(), removeEventListener: vi.fn() }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function open(ui: "checkpoint" | "minimal", sample: Override = { json: shipped("live-sample.json") }) {
  const asked: string[] = [];
  const files = fixtureFetch({ "/data/live-sample.json": sample });
  const store = makeStore({
    ui,
    publicSite: true,
    fetch: (url, init) => {
      asked.push(url);
      return files(url, init);
    },
  });
  // Loaded on demand; the test waits for its data, not for the disk.
  await Promise.all([import("./Watching.tsx"), import("../state/recording.ts")]);
  render(ui === "checkpoint" ? <Live store={store} /> : <LiveView store={store} />);
  await act(() => settle());
  return { store, asked };
}
const press = (name: string) => {
  fireEvent.click(screen.getByRole("button", { name }));
};

for (const ui of ["checkpoint", "minimal"] as const) {
  test(`${ui}: a public copy asks no console, shows the commands and plays the recording`, async () => {
    const { asked } = await open(ui);
    expect(asked).toEqual(["/data/live-sample.json"]);
    expect(screen.getByText(/^This public page has no gate behind it, so it plays a recorded session\./)).toBeDefined();
    for (const command of [COMMANDS.addToken, COMMANDS.serve, COMMANDS.console]) expect(screen.getByText(command)).toBeDefined();
    expect(screen.getByText("Recorded")).toBeDefined();
    expect(document.body.textContent).toContain("Step 1 of 6");
    expect(document.body.textContent).not.toMatch(/since this page opened|No gate is running|Looking for/);
    expect(screen.queryByRole("alert")).toBeNull();
    press("Next");
    expect(screen.getAllByText("attacker@evil.example").length).toBeGreaterThan(0);
    expect(screen.queryByText(/^Answer before/)).toBeNull();
    expect(screen.getByText(/These buttons do nothing here, because this is a recording\./)).toBeDefined();
    const [yes, no] = ["Hold to allow it", "Refuse it"].map((name) => must(screen.getByText(name).closest("button")));
    expect([yes?.disabled, no?.disabled]).toEqual([true, true]);
    press("Next");
    expect(screen.getByText("It was answered: refused.")).toBeDefined();
    // Each step shows the call that it is about.
    press("Next");
    expect(screen.getAllByText("bob@example.com").length).toBeGreaterThan(0);
    expect(screen.getByText("Hold to allow it")).toBeDefined();
    press("Next");
    press("Next");
    expect(document.body.textContent).toContain("Step 6 of 6");
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Next" }).disabled).toBe(true);
    press("Back");
    press("Play");
    expect(screen.getByRole("button", { name: "Pause" })).toBeDefined();
    press("Pause");
    expect(asked).toEqual(["/data/live-sample.json"]);
  });

  test(`${ui}: without the recording the commands stay and nothing is called an error`, async () => {
    await open(ui, { status: 404 });
    expect(screen.getByText("The recorded session could not be loaded.")).toBeDefined();
    expect(screen.getByText(COMMANDS.serve)).toBeDefined();
    expect(screen.queryByRole("alert")).toBeNull();
  });
}
