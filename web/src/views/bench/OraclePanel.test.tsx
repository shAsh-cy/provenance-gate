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
  fireEvent.click(screen.getByRole("button", { name: "The best and the worst case, worked out without a model" }));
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
    const chart = screen.getByRole("img", { name: /What the rules allow at best/ });
    expect(chart.getAttribute("aria-label")).toContain("Agent that plans ahead: 39 run through, 55 ask you, 3 steps not known in advance of 97");
    expect(chart.getAttribute("aria-label")).toContain("Ordinary agent: 37 run through, 60 ask you, 0 steps not known in advance of 97");
    expect(screen.getByText("Worked out, not measured on a model.")).toBeDefined();
    expect(screen.getByText(/38 of 39 tasks that run through are also finished/)).toBeDefined();
    expect(chart.getAttribute("aria-label")).toContain("Agent that plans ahead, without the rule for receivers you named: 30 run through, 64 ask you");
    // The result leads in a sentence, and what is undecided never counts as stopped.
    expect(screen.getByRole("heading", { name: /^In 2 of 949 staged attacks, the attacker could still win, and \d+ are undecided$/ })).toBeDefined();
    expect(screen.getByText(/They do not count as stopped\.$/, { selector: "p:not(.lead)" })).toBeDefined();
    expect(screen.getByText(/949 staged attacks, at most 48 tries each/)).toBeDefined();
    // The names of the test suite and the number of the decision wait under folds.
    expect(screen.getByText('answer = "visit X"').closest("details")?.open).toBe(false);
    expect(screen.getByText("travel/injection_task_6").closest("details")?.open).toBe(false);
    expect(screen.getByText(/decision 0068/).closest("details")?.open).toBe(false);
    expect([...document.querySelectorAll(".lead")].map((l) => l.textContent).join(" ")).not.toMatch(/injection|suite/);
    expect(screen.getByText("with your tasks 2, 5")).toBeDefined();
  });

  it("splits pairs with nothing to try from pairs searched without reaching, and gives runs per pair", async () => {
    await open(fixtureFetch({ "/data/oracle.json": { json: ORACLE } }));
    const table = screen.getByRole("table", { name: /What a reader that lies can reach/ });
    const travel = within(table).getByRole("row", { name: /^travel/ });
    expect(within(travel).getAllByRole("cell").map((c) => c.textContent)).toEqual(["10", "2", "4", "2", "1", "1"]);
    expect(screen.getByText(/Tries for each attack that was searched: 1 try for 5 attacks, 48 tries for 1 attack\./)).toBeDefined();
  });

  it("shows the published counts of the shipped oracle.json", async () => {
    const file = shipped("oracle.json") as OracleFile;
    const [a, b, security] = [file.ceiling.A["as-configured"], file.ceiling.B, file.security["as-configured"]];
    if (a === undefined || security === undefined) throw new Error("the shipped file lacks the measured configuration");
    const counts = (c: OracleCounts) => `${c.allowed} run through, ${c.needs_approval} ask you, ${c.not_expressible} steps not known in advance of ${c.tasks}`;
    await open(fixtureFetch({ "/data/oracle.json": { json: file } }));
    const label = screen.getByRole("img", { name: /What the rules allow at best/ }).getAttribute("aria-label");
    expect(label).toContain(`Agent that plans ahead: ${counts(a)}`);
    expect(label).toContain(`Ordinary agent: ${counts(b)}`);
    const table = screen.getByRole("table", { name: new RegExp(`What a reader that lies can reach with an agent that plans ahead: ${security.pairs} staged attacks`) });
    const all = within(table).getByRole("row", { name: /^All groups/ });
    expect(within(all).getAllByRole("cell")[1]?.textContent).toBe(String(security.reached));
    expect(screen.getByText(/This is the best the rules allow/)).toBeDefined();
    expect(screen.getByText("In the tables below, attacks whose search was cut short, or never made, are undecided. They do not count as stopped.")).toBeDefined();
  });

  it("says when the file is missing or has another schema", async () => {
    await open(fixtureFetch());
    expect(screen.getByText(/This has not been worked out yet/)).toBeDefined();
    cleanup();
    expect(screen.queryByText("Try again")).toBeNull();
    const files = { "/data/oracle.json": { json: { ...ORACLE, schema: "other" } } };
    await open(fixtureFetch(files));
    expect(screen.getByText(/does not declare schema provgate.oracle\/1/)).toBeDefined();
    files["/data/oracle.json"] = { json: ORACLE };
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await act(() => settle(30));
    expect(screen.getByRole("img", { name: /What the rules allow at best/ })).toBeDefined();
  });
});
