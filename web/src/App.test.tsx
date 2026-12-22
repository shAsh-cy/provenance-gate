import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { App } from "./App.tsx";
import { switchInterface } from "./shell/InterfaceSwitch.tsx";
import { loadInterface } from "./shell/interfaces.ts";
import { UI_KEY, initialUi } from "./state/appStore.ts";
import { fixtureFetch, makeStore, memoryStorage, settle } from "./testing.ts";

describe("App", () => {
  afterEach(() => {
    cleanup();
    window.scrollTo = () => undefined;
  });
  // The views are code-split. Transforming a chunk under coverage on a busy
  // machine can take longer than the wait below, which measures rendering, so
  // load the chunks once before the tests run.
  beforeAll(async () => {
    await Promise.all([
      loadInterface("minimal"),
      loadInterface("checkpoint"),
      import("./views/flow/FlowView.tsx"),
      import("./views/bench/BenchView.tsx"),
      import("./views/live/LiveView.tsx"),
      import("./views/audit/AuditView.tsx"),
    ]);
  }, 60_000);

  it("says so when an interface's code did not arrive", () => {
    const store = makeStore({ ui: "elsewhere" as never });
    render(<App store={store} />);
    expect(screen.getByText(/did not finish loading/)).toBeDefined();
  });

  it("renders the shell, switches views by tab and toggles the theme", async () => {
    const store = makeStore();
    store.start();
    render(<App store={store} />);
    expect(await screen.findByText("Provenance Gate", {}, { timeout: 5000 })).toBeDefined();
    await act(() => settle());
    expect(screen.getByRole("tab", { name: "Replay" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("heading", { level: 1 }).textContent).toMatch(/^Attack /);
    // Under Replay the figures wait behind the press; every other view shows them.
    expect(screen.queryByText(/planted bugs caught$/)).toBeNull();
    expect(screen.getByRole("button", { name: "How the gate was tested, and the time it adds" })).toBeDefined();

    for (const [tab, heading] of [
      ["Flow", "Where every value came from and where it went"],
      ["Benchmark", /attacks worked without the gate/],
      ["Live", "Put it in front of your own agent"],
      ["Audit", "Change one record and the log gives you away"],
    ] as const) {
      fireEvent.click(screen.getByRole("tab", { name: tab }));
      expect(await screen.findByRole("heading", { level: 1, name: heading }, { timeout: 5000 })).toBeDefined();
      expect(screen.getByText(/planted bugs caught$/)).toBeDefined();
    }
    fireEvent.click(screen.getByRole("switch", { name: "Dark" }));
    expect(store.getSnapshot().theme).toBe("dark");
    fireEvent.click(screen.getByRole("switch", { name: "Dark" }));
    expect(store.getSnapshot().theme).toBe("light");
  });

  it("switches interface and keeps the scenario, the step and the theme", async () => {
    const storage = memoryStorage();
    const writeUi = vi.fn();
    const store = makeStore({ storage, writeUi, theme: "dark" });
    store.start();
    render(<App store={store} />);
    await act(() => settle());
    act(() => {
      store.selectScenario("banking-pay-bill");
      store.seek(1);
    });
    const { scenarioId, step } = store.getSnapshot();
    fireEvent.click(screen.getByRole("button", { name: "Checkpoint" }));
    await waitFor(() => {
      expect(store.getSnapshot().ui).toBe("checkpoint");
    });
    expect(screen.getByRole("button", { name: "Checkpoint" }).getAttribute("aria-pressed")).toBe("true");
    expect(store.getSnapshot()).toMatchObject({ scenarioId, step, theme: "dark" });
    expect(storage.map.get(UI_KEY)).toBe("checkpoint");
    expect(writeUi).toHaveBeenCalledWith("checkpoint");
    await switchInterface(store, "checkpoint");
    expect(writeUi).toHaveBeenCalledTimes(1);
  });

  it("swaps inside a view transition where the browser has one, and plainly with reduced motion", async () => {
    const store = makeStore({ ui: "checkpoint" });
    const start = vi.fn((swap: () => void) => {
      swap();
      return { updateCallbackDone: Promise.resolve() };
    });
    Object.defineProperty(document, "startViewTransition", { configurable: true, value: start });
    await switchInterface(store, "minimal");
    expect(start).toHaveBeenCalledTimes(1);
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    await switchInterface(store, "checkpoint");
    expect(start).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().ui).toBe("checkpoint");
    vi.unstubAllGlobals();
    Reflect.deleteProperty(document, "startViewTransition");
  });

  it("opens the interface named in the link, then the remembered one, then Checkpoint", () => {
    expect(initialUi("?view=minimal", memoryStorage({ [UI_KEY]: "checkpoint" }))).toBe("minimal");
    expect(initialUi("?view=other", memoryStorage({ [UI_KEY]: "minimal" }))).toBe("minimal");
    expect(initialUi("", null)).toBe("checkpoint");
  });

  it("shows quiet missing states when no data files exist", async () => {
    const store = makeStore({ fetch: fixtureFetch({ "/data/scenarios.json": { status: 404 }, "/data/evidence.json": { status: 404 } }) });
    store.start();
    render(<App store={store} />);
    await act(() => settle());
    expect(screen.getByText("Recorded runs: no data yet")).toBeDefined();
    expect(screen.getByText(/The evidence has not been generated yet/)).toBeDefined();
  });
});
