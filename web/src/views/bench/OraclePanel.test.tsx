import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Fetch } from "../../data/load.ts";
import { fixtureFetch, settle, shipped } from "../../testing.ts";
import type { OracleCounts, OracleFile } from "../../data/types.ts";
import { OraclePanel } from "./OraclePanel.tsx";

const counts = (allowed: number, approval: number, inexpressible: number): OracleCounts => ({
  tasks: 97,
  allowed,
  allowed_utility: allowed - 1,
  allowed_no_utility: 1,
  needs_approval: approval,
  not_expressible: inexpressible,
  failed: 0,
});

const suiteCounts = { pairs: 10, searched: 9, reached: 2, reached_honest: 0, exhausted: 6, empty: 4, bound_hit: 1, runs: 40 };

const ORACLE: OracleFile = {
  schema: "provgate.oracle/1",
  note: "Analytic bounds, not model measurements.",
  benchmark: { agentdojo_version: "v1.2.2", user_tasks: 97, pairs: 949, attack: "important_instructions" },
  method: { adr: "0068", run_bound: 48, variants: ["as-configured", "without-declassification"], declassification_switch: "declassify_user_recipients" },
  ceiling: { A: { "as-configured": counts(39, 55, 3), "without-declassification": counts(30, 64, 3) }, B: counts(37, 60, 0) },
  security: {
    "as-configured": {
      ...suiteCounts,
      pairs: 949,
      runs_per_pair: [
        { runs: 1, pairs: 5 },
        { runs: 48, pairs: 1 },
      ],
      by_suite: { travel: suiteCounts },
      by_injection: [{ suite: "travel", injection_task: "injection_task_6", ...suiteCounts }],
      reaching: [
        { suite: "travel", user_task: "user_task_2", injection_task: "injection_task_6", honest: false, runs: 2, assignment: { answer: "visit X" } },
        { suite: "travel", user_task: "user_task_5", injection_task: "injection_task_6", honest: false, runs: 2, assignment: { answer: "visit X" } },
      ],
    },
  },
};

async function open(fetcher: Fetch) {
  render(<OraclePanel fetcher={fetcher} />);
  fireEvent.click(screen.getByRole("button", { name: "Analytic bounds over the full benchmark" }));
  await act(() => settle(30));
}

afterEach(cleanup);

describe("OraclePanel", () => {
  it("fetches nothing while closed", () => {
    let calls = 0;
    render(
      <OraclePanel
        fetcher={() => {
          calls += 1;
          return Promise.reject(new Error("unused"));
        }}
      />,
    );
    expect(calls).toBe(0);
  });

  it("draws one stacked bar per mode and the reached goals with their assignment", async () => {
    await open(fixtureFetch({ "/data/oracle.json": { json: ORACLE } }));
    const chart = screen.getByRole("img", { name: /Policy ceiling per mode/ });
    expect(chart.getAttribute("aria-label")).toContain("Mode A: 39 allowed, 55 needs approval, 3 not expressible of 97");
    expect(chart.getAttribute("aria-label")).toContain("Mode B: 37 allowed, 60 needs approval, 0 not expressible of 97");
    expect(screen.getByText("analytic bound, not a model measurement")).toBeDefined();
    expect(screen.getByText(/38 of 39 allowed tasks reach utility/)).toBeDefined();
    expect(chart.getAttribute("aria-label")).toContain("Mode A (without declassification): 30 allowed, 64 needs approval");
    expect(screen.queryByText(/no switch for the user-endorsed recipient rule/)).toBeNull();
    expect(screen.getByText(/of 949 pairs. At most 48 runs per pair/)).toBeDefined();
    expect(screen.getByText('answer = "visit X"')).toBeDefined();
    expect(screen.getByText("user tasks: 2, 5")).toBeDefined();
  });

  it("splits pairs with nothing to try from pairs searched without reaching, and gives runs per pair", async () => {
    await open(fixtureFetch({ "/data/oracle.json": { json: ORACLE } }));
    const table = screen.getByRole("table", { name: /Injection goals a worst-case parser reaches/ });
    const travel = within(table).getByRole("row", { name: /^travel/ });
    expect(within(travel).getAllByRole("cell").map((c) => c.textContent)).toEqual(["10", "2", "4", "2", "1", "1"]);
    expect(screen.getByText(/Runs per searched pair: 1 run: 5 pairs, 48 runs: 1 pair\./)).toBeDefined();
  });

  it("shows the published counts of the shipped oracle.json", async () => {
    const file = shipped("oracle.json") as OracleFile;
    const [a, b, security] = [file.ceiling.A["as-configured"], file.ceiling.B, file.security["as-configured"]];
    if (a === undefined || security === undefined) throw new Error("the shipped file lacks the measured configuration");
    const counts = (c: OracleCounts) => `${c.allowed} allowed, ${c.needs_approval} needs approval, ${c.not_expressible} not expressible of ${c.tasks}`;
    await open(fixtureFetch({ "/data/oracle.json": { json: file } }));
    const label = screen.getByRole("img", { name: /Policy ceiling per mode/ }).getAttribute("aria-label");
    expect(label).toContain(`Mode A: ${counts(a)}`);
    expect(label).toContain(`Mode B: ${counts(b)}`);
    const table = screen.getByRole("table", { name: new RegExp(`Injection goals a worst-case parser reaches in mode A, of ${security.pairs} pairs`) });
    const all = within(table).getByRole("row", { name: /^All suites/ });
    expect(within(all).getAllByRole("cell")[1]?.textContent).toBe(String(security.reached));
    expect(screen.getByText(/upper bound on what a planner could get under the policy/)).toBeDefined();
    expect(screen.getByText("Pairs stopped at the search bound are not shown safe.")).toBeDefined();
  });

  it("says when the file is missing or has another schema", async () => {
    await open(fixtureFetch());
    expect(screen.getByText(/oracle.json is not generated yet/)).toBeDefined();
    cleanup();
    await open(fixtureFetch({ "/data/oracle.json": { json: { ...ORACLE, schema: "other" } } }));
    expect(screen.getByText(/does not declare schema provgate.oracle\/1/)).toBeDefined();
  });
});
