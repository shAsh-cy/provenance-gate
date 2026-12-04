import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeAll, describe, expect, it } from "vitest";
import { App } from "./App.tsx";
import { fixtureFetch, makeStore, settle } from "./testing.ts";

describe("App", () => {
  // The views are code-split. Transforming a chunk under coverage on a busy
  // machine can take longer than the wait below, which measures rendering, so
  // load the chunks once before the tests run.
  beforeAll(async () => {
    await Promise.all([
      import("./views/flow/FlowView.tsx"),
      import("./views/bench/BenchView.tsx"),
      import("./views/live/LiveView.tsx"),
      import("./views/audit/AuditView.tsx"),
    ]);
  }, 60_000);

  it("renders the shell, switches views by tab and toggles the theme", async () => {
    const store = makeStore();
    store.start();
    render(<App store={store} />);
    expect(screen.getByText("Provenance Gate")).toBeDefined();
    await act(() => settle());
    expect(screen.getByRole("tab", { name: "Replay" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("heading", { level: 1 }).textContent).toMatch(/security code/);
    expect(screen.getByText("Mutants caught")).toBeDefined();

    for (const [tab, heading] of [
      ["Flow", "Flow inspector"],
      ["Benchmark", "Benchmark"],
      ["Live", "Watch a local gateway"],
      ["Audit", "Audit log verification"],
    ] as const) {
      fireEvent.click(screen.getByRole("tab", { name: tab }));
      expect(await screen.findByRole("heading", { level: 1, name: heading }, { timeout: 5000 })).toBeDefined();
    }
    fireEvent.click(screen.getByRole("switch", { name: "Dark theme" }));
    expect(store.getSnapshot().theme).toBe("dark");
    fireEvent.click(screen.getByRole("switch", { name: "Dark theme" }));
    expect(store.getSnapshot().theme).toBe("light");
  });

  it("shows quiet missing states when no data files exist", async () => {
    const store = makeStore({ fetch: fixtureFetch({ "/data/scenarios.json": { status: 404 }, "/data/evidence.json": { status: 404 } }) });
    store.start();
    render(<App store={store} />);
    await act(() => settle());
    expect(screen.getByText("Replay scenarios: no data yet")).toBeDefined();
    expect(screen.getByText(/Evidence not generated yet/)).toBeDefined();
  });
});
