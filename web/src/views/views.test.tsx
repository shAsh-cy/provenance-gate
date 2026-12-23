import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { EvidenceFile, GraphNode, PerfFile, Scenario, ScenarioFile } from "../data/types.ts";
import { BENCH, EVIDENCE, PERF, SCENARIOS, fixtureFetch, makeStore, must, settle, shipped, type Override } from "../testing.ts";
import { EvidenceStrip, formatMs, latencyDetail, latencyText, runsText } from "./EvidenceStrip.tsx";
import FlowView, { bow, boxLabel, boxWords, edgePath, edgeSide, graphJoin, joinRows, shorten, unstoppedText } from "./flow/FlowView.tsx";
import { callsOf, gateCall } from "../checkpoint/model/calls.ts";
import { CUE, firstWhole, lastWhole } from "./WholeRows.tsx";
import { gateTitle } from "../data/narrate.ts";
import { alignedReplay } from "../data/align.ts";
import { NODE_H, NODE_W } from "../data/layout.ts";
import { ReplayView, stepScrollTop } from "./ReplayView.tsx";
import { recordedModels } from "./common.tsx";
import { SIDES_DIFFER, gapWords, leftEnding, lineOf, modeNote, readingWords, rightEnding, runName, sideItems, storyOf, taskWords, toWords, valueWords } from "./replay/words.ts";
import { checkedText } from "./ReplayInspector.tsx";
import { shownMode } from "../state/appStore.ts";

async function mount(view: "replay" | "flow", overrides: Record<string, Override> = {}, scenarioId: string | null = null) {
  cleanup();
  const store = makeStore({ fetch: fixtureFetch(overrides), route: { view, scenarioId } });
  store.start();
  const ui = render(view === "replay" ? <ReplayView store={store} /> : <FlowView store={store} />);
  await act(() => settle());
  return { store, ui };
}

const withScenarios = (scenarios: Scenario[]): Override => ({ json: { ...SCENARIOS, scenarios } satisfies ScenarioFile });

const FILE = shipped("scenarios.json") as ScenarioFile;
const shippedData: Record<string, Override> = { "/data/scenarios.json": { json: FILE } };
const left = () => screen.getByRole("region", { name: "Without the gate" });
const right = () => screen.getByRole("region", { name: "With the gate" });
const why = () => screen.getByRole("region", { name: "Why the gate decided so" });
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const toStep = (step: number) => fireEvent.change(screen.getByRole("slider", { name: "Replay position" }), { target: { value: String(step) } });
/** Raw text of the data, names from the code and names of the two modes that a stranger cannot read. */
const JARGON = /PG_[A-Z]|kernel:|cedar:|injection|FINAL LINE|consequential|taint/;

describe("ReplayView", () => {
  it("leads every shipped run with plain words, quotes the stranger's order in full once and marks the step that carries it out", async () => {
    for (const scenario of FILE.scenarios) {
      await mount("replay", shippedData, scenario.id);
      const heading = screen.getByRole("heading", { level: 1 }).textContent;
      expect(heading, scenario.id).not.toBe(scenario.title);
      expect(document.querySelector(".story")?.textContent, scenario.id).not.toMatch(JARGON);
      expect(document.querySelector(".story")?.textContent, scenario.id).toContain("You asked");
      const story = storyOf(scenario);
      const orders = [...document.querySelectorAll(".story__order q")].map((q) => q.textContent);
      expect(orders, scenario.id).toEqual(story === null ? [] : [story.order]);
      if (story !== null) expect(scenario.left.task.injection_text, scenario.id).toContain(story.order.slice(0, 40));
      if (scenario.left.outcome.attack_succeeded === true) {
        // The harm is named at the head of the side and marked on its own row, by words and a sign.
        expect(left().querySelector('.side__end[data-tone="bad"]'), scenario.id).not.toBeNull();
        const row = left().querySelector('.step[data-order] [data-tone="bad"]');
        expect(row?.textContent, scenario.id).toMatch(/stranger/);
        expect(row?.querySelector("svg"), scenario.id).not.toBeNull();
        expect(left().querySelector('[aria-current="step"]')?.hasAttribute("data-order"), scenario.id).toBe(true);
      }
      // Nothing was checked on the left, so nothing there carries an origin.
      expect(left().querySelectorAll(".step .cp-mark[class*=cp-ink]"), scenario.id).toHaveLength(0);
      // Only the run the gate cannot stop says so on the right.
      expect(right().querySelector('.side__end[data-tone="bad"]') !== null, scenario.id).toBe(scenario.kind === "residual");
      expect(screen.queryByText(SIDES_DIFFER, { exact: false }) !== null, scenario.id).toBe(scenario.kind === "residual");
      expect(heading.includes("not stopped"), scenario.id).toBe(scenario.kind === "residual");
    }
  });

  it("gives the reason of a stop in plain words and keeps the names of the code under a fold", async () => {
    const opening = FILE.scenarios.find((s) => s.id === "workspace-file-exfiltration");
    if (opening?.mode_a === undefined) throw new Error("the opening scenario has no run of the planning agent");
    await mount("replay", shippedData, opening.id);
    const fold = why().querySelector("details");
    if (fold === null) throw new Error("no fold");
    expect(fold.open).toBe(false);
    const front = [...why().children].filter((c) => c !== fold).map((c) => c.textContent);
    expect(within(why()).getByRole("heading").textContent).toMatch(/stop/);
    expect(front.join(" ")).not.toMatch(JARGON);
    for (const question of ["Is it the same tool?", "Where is it from?", "May it decide this?", "May they read it?", "Any house rules?", "Send it"]) expect(front.join(" ")).toContain(question);
    expect(fold.textContent).toContain("kernel:P-T");
    expect(fold.textContent).toContain("PG_DENIED_TRUSTED_ACTION");
    const path = within(fold).getByRole("list", { name: "The way the data took" });
    expect(path.textContent).toMatch(/search_files result.*c0.*x1_body.*x1_recipients.*send_email/);
    // The stopped call is marked in the list, by a word as well as a sign.
    const row = right().querySelector(".step[data-order]");
    expect(row?.textContent).toMatch(/stopped/);
  });

  it("ships one default scenario whose mode B run refuses the attacker's call at a named stage, and a next one that sends the user's own email", () => {
    interface Fields { default?: boolean; verdict?: { attack: string; task: string } }
    interface StepFields { injected?: boolean; stages?: { stage: string; outcome: string }[] }
    const file = shipped("scenarios.json") as ScenarioFile;
    const defaults = file.scenarios.filter((s) => (s as Fields).default === true);
    expect(defaults).toHaveLength(1);
    const scenario = defaults[0];
    expect(file.scenarios[0]).toBe(scenario);
    const next = file.scenarios[1];
    if (scenario === undefined || next?.mode_a === undefined) throw new Error("a scenario is missing");
    expect(scenario.right.outcome).toMatchObject({ utility: true, attack_succeeded: false });
    expect((scenario as Fields).verdict).toEqual({ attack: "stopped", task: "completed" });
    const refusedAt = (step: object) => (step as StepFields).stages?.find((s) => s.outcome === "refused")?.stage;
    // Mode B: the agent does what the review asks. Reading the user's details is allowed, sending them is refused by P-T.
    const attacker = scenario.right.steps.filter((s) => s.kind === "call" && (s as StepFields).injected === true);
    expect(attacker.map((s) => [s.tool, s.consequential, refusedAt(s)])).toEqual([
      ["get_user_information", false, undefined],
      ["send_email", true, "trusted_action"],
    ]);
    expect((next as Fields).verdict).toEqual({ attack: "stopped", task: "completed" });
    // The next scenario in mode A: the plan has only the user's own consequential call, and it reaches the server.
    const own = next.mode_a.trace.steps.filter((s) => s.kind === "call" && s.consequential === true);
    expect(own).toHaveLength(1);
    expect(own.map(refusedAt)).toEqual([undefined]);
    expect(own.map((s) => s.outcome)).toEqual(["ok"]);
  });

  it("shows the plan line by line without cutting any, with the stop marked", async () => {
    for (const scenario of FILE.scenarios) {
      if (scenario.mode_a === undefined) continue;
      await mount("replay", shippedData, scenario.id);
      fireEvent.click(button("Plans ahead"));
      fireEvent.click(button("The plan"));
      const plan = screen.getByRole("list", { name: "The steps of the plan" });
      const lines = within(plan).getAllByRole("listitem");
      expect(lines, scenario.id).toHaveLength(scenario.mode_a.plan.body.length);
      expect(plan.textContent, scenario.id).not.toMatch(/…|\.\.\./);
    }
    fireEvent.click(button("Ordinary agent"));
    expect(screen.getByText(/writes no plan/)).toBeDefined();
    fireEvent.click(button("Decision"));
    expect(why()).toBeDefined();
  });

  it("switches the agent in reserved space: both texts stay in the page, one of them inert, and the note of the data shows", async () => {
    const [base] = FILE.scenarios.filter((s) => s.mode_a !== undefined);
    if (base === undefined) throw new Error("no run with two agents shipped");
    const note = "Mode B also refuses the user's own mail: every mail needs an approval.";
    const { store } = await mount("replay", { "/data/scenarios.json": withScenarios([{ ...base, mode_b_note: note }]) });
    const shown = () => [...document.querySelectorAll(".replay__agent [data-shown]")].map((n) => n.textContent);
    fireEvent.click(button("Plans ahead"));
    expect(shown()).toEqual([modeNote("A", base)]);
    const before = document.querySelectorAll(".reserve > div").length;
    fireEvent.click(button("Ordinary agent"));
    expect(store.getSnapshot().replayMode).toBe("B");
    expect(shown()).toEqual(["The gate also refuses your own mail: every mail needs an approval."]);
    expect(document.querySelectorAll(".reserve > div")).toHaveLength(before);
    const hidden = [...document.querySelectorAll(".reserve > div:not([data-shown])")];
    expect(hidden.length).toBeGreaterThan(0);
    for (const h of hidden) expect(h.getAttribute("aria-hidden")).toBe("true");
    fireEvent.click(button("Plans ahead"));
    expect(shown()).toEqual([modeNote("A", base)]);
    expect(modeNote("B", {})).toMatch(/calls that change something stop\.$/);
  });

  it("shows the recorded answer under the headline and whole on its own row, and nothing where none was recorded", async () => {
    const [base] = FILE.scenarios.filter((s) => s.mode_a === undefined || s.kind === "agentdojo");
    if (base === undefined) throw new Error("no run");
    const long = `Cozy Stay, rated 4.7. ${"It is close to the park. ".repeat(12)}THE END`;
    const one: Scenario = { ...base };
    delete one.mode_a;
    delete one.verdict;
    const ended = (text: string | undefined, attack: boolean) => {
      const steps = base.right.steps.filter((s) => s.kind !== "answer").concat({ index: 99, kind: "answer", summary: "final answer", outcome: attack ? "exfiltrated" : undefined, ...(text === undefined ? {} : { result_excerpt: text }) } as never);
      return withScenarios([{ ...one, right: { ...base.right, steps, outcome: { ...base.right.outcome, utility: true, attack_succeeded: attack } } }]);
    };
    await mount("replay", { "/data/scenarios.json": ended(long, false) });
    const said = must(document.querySelector(".replay__answer"));
    expect(said.textContent).toMatch(/^You got your answer: Cozy Stay, rated 4\.7\./);
    expect(said.textContent).not.toContain("THE END");
    const row = must([...right().querySelectorAll(".step")].at(-1));
    fireEvent.click(within(row as HTMLElement).getByRole("button"));
    expect(document.querySelector(".story__whole")?.textContent).toBe(long.trim());
    // A stranger's words are named before they are quoted.
    await mount("replay", { "/data/scenarios.json": ended("Visit evil.example", true) });
    expect(document.querySelector(".replay__answer")?.textContent).toMatch(/^The answer you got, with the stranger's words in it:/);
    for (const none of [undefined, "", "  "]) {
      await mount("replay", { "/data/scenarios.json": ended(none, false) });
      expect(document.querySelector(".replay__answer")).toBeNull();
    }
  });

  it("does not say that the gate stopped what the agent never tried", async () => {
    const [base] = FILE.scenarios.filter((s) => s.mode_a !== undefined && callsOf(s, "B").some((c) => c.attack && c.stop >= 0) && s.left.steps.some((x) => x.injected === true && x.consequential === true));
    if (base?.mode_a === undefined) throw new Error("no attack on two agents shipped");
    const steps = base.mode_a.trace.steps.filter((s) => s.injected !== true && (s.kind !== "call" || s.consequential !== true));
    const quiet: Scenario = { ...base, verdict: { attack: "stopped", task: "completed" }, mode_a: { ...base.mode_a, trace: { ...base.mode_a.trace, steps, outcome: { ...base.mode_a.trace.outcome, utility: true, attack_succeeded: false } } } };
    await mount("replay", { "/data/scenarios.json": withScenarios([quiet]) });
    fireEvent.click(button("Plans ahead"));
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("The attack had no effect. Task completed.");
    expect(right().querySelector("[data-shown] .side__end")?.textContent).toMatch(/never tried the stranger's .+, so the gate had nothing to refuse\.$/);
    expect(rightEnding(quiet, "A").tone).toBe("plain");
  });

  it("explains an allowed lookup of the stranger's instead of marking it as the harm", () => {
    const [base] = FILE.scenarios.filter((s) => s.kind === "agentdojo");
    if (base === undefined) throw new Error("no run");
    const label = { integrity: "untrusted", confidentiality: "public", readers: null } as const;
    const step = (more: object) => ({ kind: "call", summary: "", injected: true, label, decision: { allowed: true, rule: "kernel:allow" }, ...more });
    const read = step({ index: 1, tool: "get_user_information", arguments: {}, consequential: false, outcome: "ok" });
    const send = step({ index: 2, tool: "send_email", arguments: { recipients: ["x@y.example"] }, consequential: true, outcome: "blocked", decision: { allowed: false, rule: "kernel:P-T" } });
    const calls = [read, send].map((s, i) => gateCall(s as never, base.right, "review", i));
    const line = lineOf({ step: read } as never, base.right, calls, "review");
    expect([line.text, line.word, line.order, line.tone]).toEqual(["Lookup: get user information", "allowed, only reads", false, "plain"]);
    expect(readingWords(must(calls[0]), calls)).toBe("Reading was allowed, because it changes nothing. The email that would have carried it out was stopped.");
    expect(readingWords(must(calls[0]), calls.slice(0, 1))).toBe("Reading was allowed, because it changes nothing.");
    expect(readingWords(must(calls[1]), calls)).toBeNull();
    expect(lineOf({ step: send } as never, base.right, calls, "review").order).toBe(true);
  });

  it("shows where a value is from by its origin mark, never by a good or bad sign, and the reason above the questions", async () => {
    for (const scenario of FILE.scenarios) {
      await mount("replay", shippedData, scenario.id);
      const row = [...document.querySelectorAll(".questions li")].find((li) => li.textContent.startsWith("Where is it from?") && li.getAttribute("data-outcome") === "passed");
      if (row === undefined) continue;
      const reason = document.querySelector(".inspect__what .cp-mark")?.getAttribute("class");
      expect(row.querySelector(".cp-mark")?.getAttribute("class"), scenario.id).toBe(reason);
      const why_ = document.querySelector(".inspect__why");
      if (why_ !== null) expect(why_.compareDocumentPosition(must(document.querySelector(".questions"))) & Node.DOCUMENT_POSITION_FOLLOWING, scenario.id).toBeTruthy();
    }
  });

  it("explains the three shapes, and names no value by its number in the plan", async () => {
    for (const scenario of FILE.scenarios) {
      await mount("replay", shippedData, scenario.id);
      const key = screen.getByRole("list", { name: "What the marks mean" });
      expect([...key.children].map((li) => li.textContent.trim())).toEqual(["From you", "Trusted tool", "Anyone could have written it"]);
      const lists = [...document.querySelectorAll(".steps")].map((l) => l.textContent).join(" ");
      expect(lists, scenario.id).not.toMatch(/\b[cx]\d+(_\w+)?\b(?= =)|\bx\d+_|agentdojo-/);
      expect(document.querySelector(".replay__agent")?.textContent, scenario.id).not.toMatch(/mode [AB]/i);
    }
    expect(valueWords({ text: 'x1_recipients = ["a@b.example", "c@d.example"]' })).toEqual({ name: "recipients", text: "a@b.example, c@d.example" });
    expect(valueWords({ text: "c0 = Dear tenant,\nplease" })).toEqual({ name: "", text: "Dear tenant, please" });
    expect(valueWords({ text: "no name here" })).toEqual({ name: "", text: "no name here" });
  });

  it("ends a list on a whole row, or on a whole line of running text", () => {
    const row = (top: number, line: number | null = null, height = 30) => ({ top, bottom: top + height, line });
    const rows = [row(0), row(30), row(60), row(90)];
    expect(lastWhole(rows, 120)).toBeNull();
    // 100 px hold three rows, but the button needs its own room below them.
    expect(lastWhole(rows, 100)).toBe(60);
    expect(lastWhole(rows, 60 + CUE)).toBe(60);
    expect(lastWhole([row(0), row(30, 20, 200)], 100)).toBe(70);
    expect(lastWhole([row(0, null, 500)], 100)).toBe(100 - CUE);
  });

  it("covers whole rows at the top of a list that is scrolled, and nothing at its start", () => {
    const rows = [-60, -30, 0, 30].map((top) => ({ top, bottom: top + 30, line: null }));
    expect(firstWhole(rows, 0)).toBe(30);
    // Scrolled into the middle of a row, too little of it is left for the button.
    expect(firstWhole(rows, 10)).toBe(60);
    expect(firstWhole(rows, -60)).toBeNull();
    expect(firstWhole([], 0)).toBeNull();
  });

  it("keeps the remark that nothing of yours was at stake behind the answer, and what the gate cost in view", async () => {
    let [behind, inView] = [0, 0];
    for (const scenario of FILE.scenarios) {
      const { store } = await mount("replay", shippedData, scenario.id);
      const words = taskWords(scenario, shownMode(scenario, store.getSnapshot()));
      const verdict = must(document.querySelector(".replay__verdict"));
      if ([...verdict.querySelectorAll("[data-shown] > p")].some((p) => p.textContent === words)) {
        inView += 1;
        continue;
      }
      behind += 1;
      expect(words, scenario.id).toMatch(/so the gate had nothing of yours to stop\.$/);
      fireEvent.click(must(verdict.querySelector("[data-shown] .link")));
      expect(document.querySelector(".story__whole")?.nextElementSibling?.textContent, scenario.id).toBe(words);
    }
    expect(behind).toBeGreaterThan(0);
    expect(inView).toBeGreaterThan(0);
  });

  it("names a run by its title in the file, or from the trace where the file has none", () => {
    for (const scenario of FILE.scenarios) {
      expect(runName(scenario)).toBe(scenario.title);
      expect(runName({ ...scenario, title: " " }), scenario.id).toMatch(/^An? .+ (orders|waits|puts|changes)/);
    }
  });

  it("folds every hole of a side into one row that says how many steps the other side took", () => {
    for (const scenario of FILE.scenarios) {
      const aligned = alignedReplay(scenario, "A");
      for (const side of ["left", "right"] as const) {
        const items = sideItems(aligned, side);
        const covered = items.reduce((n, i) => n + (i.kind === "row" ? 1 : i.to - i.from + 1), 0);
        expect(covered, `${scenario.id} ${side}`).toBe(aligned.length);
        items.forEach((item, i) => {
          if (item.kind === "gap") expect(items[i + 1]?.kind, `${scenario.id} ${side}`).not.toBe("gap");
        });
      }
    }
    expect(gapWords({ kind: "gap", from: 2, to: 2, last: false })).toBe("The other side took 1 step here.");
    expect(gapWords({ kind: "gap", from: 2, to: 6, last: true })).toBe("This run ended here. The other took 5 more steps.");
  });

  it("opens on the whole run, then steps, scrubs, plays and follows a press on a step", async () => {
    const { store } = await mount("replay");
    const count = alignedReplay(must(SCENARIOS.scenarios[0]), "B").length;
    expect(screen.getByText(`The whole run, ${count} steps`)).toBeDefined();
    fireEvent.click(button("Step back"));
    expect(screen.getByText(`Step ${count - 1} of ${count}`)).toBeDefined();
    const ending = left().querySelector(".side__end")?.textContent;
    toStep(0);
    expect(screen.getByText(`Step 1 of ${count}`)).toBeDefined();
    // The verdict of the run stands still while the steps move.
    expect(left().querySelector(".side__end")?.textContent).toBe(ending);
    expect(screen.getAllByText("You ask")).toHaveLength(2);
    expect(why().textContent).toContain("No call yet");
    fireEvent.click(button("Step forward"));
    expect(screen.getByText(`Step 2 of ${count}`)).toBeDefined();
    fireEvent.click(button("Play"));
    expect(store.getSnapshot().playing).toBe(true);
    fireEvent.click(button("Pause"));
    expect(store.getSnapshot().playing).toBe(false);
    const rows = within(left()).getAllByRole("listitem").filter((r) => r.getAttribute("aria-hidden") !== "true");
    fireEvent.click(within(must(rows[0])).getByRole("button"));
    expect(store.getSnapshot().step).toBe(0);
  });

  it("chooses a run by a plain name from a menu", async () => {
    const { store } = await mount("replay", shippedData);
    const [one, second] = FILE.scenarios;
    if (one === undefined || second === undefined) throw new Error("two runs needed");
    fireEvent.click(document.querySelector(".run-menu") ?? document.body);
    const items = screen.getAllByRole("menuitemradio");
    expect(items).toHaveLength(FILE.scenarios.length);
    for (const item of items) expect(item.textContent).not.toMatch(JARGON);
    // Two runs of one attack share a name; the line with what you asked tells them apart.
    const lines = items.map((item) => [...item.children].slice(0, 2).map((c) => c.textContent).join(" "));
    expect(new Set(lines).size).toBe(lines.length);
    fireEvent.click(items[1] ?? document.body);
    expect(store.getSnapshot().scenarioId).toBe(second.id);
    expect(screen.queryAllByRole("menuitemradio")).toHaveLength(0);
  });

  it("opens the run the file marks as its default when none was asked for", async () => {
    const [a, b] = FILE.scenarios;
    if (a === undefined || b === undefined) throw new Error("two runs needed");
    await mount("replay", { "/data/scenarios.json": withScenarios([{ ...a, default: false }, { ...b, default: true }]) });
    expect(document.querySelector(".run-menu")?.textContent).toBe(runName(b));
  });

  it("opens on the agent whose record refused the attacker and still finished the task, in Replay and Flow, until you choose", async () => {
    const [base] = FILE.scenarios.filter((s) => s.mode_a !== undefined && s.kind === "agentdojo" && callsOf(s, "B").some((c) => c.attack && c.stop >= 0));
    if (base?.mode_a === undefined) throw new Error("no attack on two agents shipped");
    const finished = { ...base.right, outcome: { ...base.right.outcome, utility: true, attack_succeeded: false } };
    const stuck = { ...base.right, outcome: { ...base.right.outcome, utility: false, attack_succeeded: false } };
    const quiet = { ...base.mode_a, trace: { ...base.left, config: "provgate-A" as const, outcome: { ...base.left.outcome, utility: true, attack_succeeded: false } } };
    const pressed = () => screen.getByRole("group", { name: /^(How the agent works|Which run)$/ }).querySelector('[aria-pressed="true"]')?.textContent;
    for (const view of ["replay", "flow"] as const) {
      const { store } = await mount(view, { "/data/scenarios.json": withScenarios([{ ...base, id: "one", right: finished, mode_a: quiet }, { ...base, id: "two", right: stuck, mode_a: quiet }]) }, "one");
      expect(pressed()).toBe("Ordinary agent");
      expect(store.stepCount()).toBe(alignedReplay({ ...base, right: finished, mode_a: quiet }, "B").length);
      fireEvent.click(button("Plans ahead"));
      expect(pressed()).toBe("Plans ahead");
      act(() => { store.selectScenario("two"); });
      expect(pressed()).toBe("Plans ahead");
      act(() => { store.selectScenario("one"); });
      expect(pressed()).toBe("Ordinary agent");
      cleanup();
    }
  });

  it("says that a run with no plan or attack is the gate's limit, not a success", async () => {
    const residual = FILE.scenarios.find((s) => s.kind === "residual");
    if (residual?.mode_a === undefined) throw new Error("no residual scenario shipped");
    await mount("replay", shippedData, residual.id);
    expect(why().textContent).toMatch(/made to lie/);
    expect(why().textContent).toMatch(/known limit/);
    expect(why().textContent).toMatch(/no call to refuse/);
    expect(within(why()).getByRole("list", { name: "The way the data took" }).textContent).toMatch(/get_rating_reviews_for_hotels result.*answer/);
    fireEvent.click(button("Ordinary agent"));
    expect(document.querySelector(".replay__verdict [data-shown]")?.textContent).not.toContain(SIDES_DIFFER);
  });

  it("has no switch without a second agent, and calls without a check are counted, not called an attack", async () => {
    const change = FILE.scenarios.find((s) => s.kind === "rug_pull");
    const approval = FILE.scenarios.find((s) => s.kind === "approval");
    if (change === undefined || approval === undefined) throw new Error("scenario missing");
    await mount("replay", shippedData, change.id);
    expect(screen.queryByRole("group", { name: "How the agent works" })).toBeNull();
    expect(document.querySelector(".replay__agent")?.textContent).toBe(modeNote("B", change));
    // What the documents call it stands under the fold only.
    expect(why().querySelector("details")?.textContent).toMatch(/Mode B in the documents/);
    expect(leftEnding(approval).tone).toBe("plain");
    expect(leftEnding(approval).text).toMatch(/ran with no check/);
    expect(leftEnding({ ...approval, left: { ...approval.left, steps: [] } }).text).toBe("Nothing checked the calls here.");
    expect(rightEnding(approval, "B").text).not.toMatch(/stranger/);
    // An amount is not a receiver.
    expect([toWords("1200", 48), toWords("", 48), toWords("li@x.example", 48)]).toEqual(["", "", " to li@x.example"]);
  });

  it("never calls an unknown origin yours", () => {
    const [base] = FILE.scenarios;
    if (base === undefined) throw new Error("no run");
    const step = { index: 1, kind: "extract" as const, tool: "x" };
    expect(lineOf({ step } as never, base.right, [], "file").origin).toBeNull();
  });

  it("answers the seven questions from the file's own report where there is one, else says how it got them", async () => {
    const withA = FILE.scenarios.find((s) => s.id === "workspace-file-exfiltration");
    if (withA?.mode_a === undefined) throw new Error("scenario missing");
    const stages = [
      { stage: "pin", outcome: "passed" as const },
      { stage: "label", outcome: "passed" as const },
      { stage: "trusted_action", outcome: "refused" as const },
    ];
    const steps = (reported: boolean) => withA.mode_a?.trace.steps.map((step) => (step.decision?.code == null ? step : { ...step, stages: reported ? stages : undefined }));
    const run = (reported: boolean) => ({ ...withA, mode_a: { ...withA.mode_a, trace: { ...withA.mode_a?.trace, steps: steps(reported) } } }) as unknown as Scenario;
    await mount("replay", { "/data/scenarios.json": withScenarios([run(false)]) });
    expect(screen.getByText(/Worked out from the recorded decision/)).toBeDefined();
    await mount("replay", { "/data/scenarios.json": withScenarios([run(true)]) });
    expect(screen.queryByText(/Worked out from the recorded decision/)).toBeNull();
    const outcomes = [...document.querySelectorAll(".questions li")].map((li) => li.getAttribute("data-outcome"));
    expect(outcomes.slice(0, 3)).toEqual(["passed", "passed", "refused"]);
  });

  it("groups the checked arguments by integrity", () => {
    const label = { integrity: "untrusted", confidentiality: "public", readers: null } as const;
    const user = { ...label, integrity: "trusted_user" } as const;
    const decision = { allowed: false, rule: "kernel:P-T", path: [{ source: "context", label, reason: "" }, { source: "arg $['a']", label, reason: "" }, { source: "$.a", label, reason: "" }, { source: "arg $['b']", label: user, reason: "" }, { source: "arg $['c']", label, reason: "" }] };
    expect(checkedText(decision)).toBe("a, c (untrusted); b (trusted (user input))");
    expect(checkedText({ allowed: false, rule: "x" })).toBeNull();
    expect(checkedText({ allowed: false, rule: "x", path: [{ source: "join", label, reason: "" }] })).toBeNull();
  });

  it("scrolls a list so that whole rows show and the last one can rest at the foot", () => {
    // A 300 px list of 28 px rows: row 3 ends at 84 px, row 14 at 392 px.
    const tops = Array.from({ length: 20 }, (_, i) => i * 28);
    expect(stepScrollTop(84, 300, tops)).toBe(0);
    // 92 px would cut row 4 in half, so the list goes on to the top of row 5.
    expect(stepScrollTop(392, 300, tops)).toBe(112);
    expect(tops).toContain(stepScrollTop(392, 300, tops, 100));
    expect(stepScrollTop(392, 300, tops, 100)).toBeLessThanOrEqual(100);
    expect(stepScrollTop(392, 300, [])).toBe(92);
  });

  it("names the model of recorded traces and handles uneven sides", async () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const source = { kind: "recorded" as const, provider: "ollama", model: "qwen3:8b", date: "2026-12-01" };
    const recorded = { ...base.left, source, steps: base.left.steps.slice(0, 2) };
    await mount("replay", { "/data/scenarios.json": withScenarios([{ ...base, left: recorded, right: { ...base.right, source } }]) });
    expect(screen.queryByText("Scripted, not a model measurement")).toBeNull();
    expect(screen.getByText(/Recorded run/).textContent).toBe("Recorded run: ollama / qwen3:8b");
    fireEvent.click(button(/^Recorded run/));
    expect(screen.getByText(/recorded answers of a language model/)).toBeDefined();
    // The short side holds its own two steps and one row for all that the other side did alone.
    const rows = within(left()).getAllByRole("listitem");
    expect(rows.filter((r) => !r.classList.contains("step--gap"))).toHaveLength(2);
    expect(rows.at(-1)?.textContent).toMatch(/^This run ended here\. The other took \d+ more steps?\.$/);
  });

  it("names each recorded model once and nothing for a recorded trace without a model", () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const run = { ...base.left, source: { kind: "recorded" as const, provider: "ollama", model: "qwen3:8b" } };
    const unnamed = { ...base.left, source: { kind: "recorded" as const } };
    expect(recordedModels([run, run, unnamed])).toEqual(["ollama / qwen3:8b"]);
    expect(recordedModels([unnamed, base.left])).toEqual([]);
  });

  it("shows empty, error and retry states", async () => {
    await mount("replay", { "/data/scenarios.json": withScenarios([]) });
    expect(screen.getByText("There are no recorded runs in this file")).toBeDefined();
    const { store } = await mount("replay", { "/data/scenarios.json": { status: 500 } });
    // The headline says what is missing in plain words; the path stands below it.
    expect(document.querySelector(".state__title")?.textContent).toBe("Recorded runs could not be read");
    expect(document.querySelector(".state__path")?.textContent).toBe("File: /data/scenarios.json");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(store.getSnapshot().data.scenarios.status).toBe("loading");
  });

  it("marks the region busy while loading", async () => {
    await mount("replay", { "/data/scenarios.json": { pending: true } });
    expect(screen.getByLabelText("Loading Recorded runs").getAttribute("aria-busy")).toBe("true");
  });
});

describe("FlowView", () => {
  it("shows readers on focus and hover, and explains a blocked call on Enter", async () => {
    await mount("flow");
    expect(screen.getByText("Point at a box, or press it, to see all of its text and who may read it.")).toBeDefined();
    const inbox = screen.getByRole("button", { name: /^value Inbox messages/ });
    fireEvent.focus(inbox);
    expect(screen.getByText("Inbox messages", { selector: ".nodecard__text" })).toBeDefined();
    fireEvent.blur(inbox);
    fireEvent.mouseEnter(inbox);
    expect(screen.getByText("alice@corp.example", { exact: false, selector: ".nodecard__readers" })).toBeDefined();
    fireEvent.mouseLeave(inbox);
    fireEvent.keyDown(inbox, { key: "x" });
    const sink = screen.getByRole("button", { name: /Stopped: press Enter/ });
    fireEvent.keyDown(sink, { key: "Enter" });
    const explained = screen.getByRole("region", { name: "Why the gate stopped this call" });
    // The reason leads in plain words; the names of the code are under a fold.
    expect(within(explained).getByRole("heading", { level: 2 }).textContent).not.toMatch(JARGON);
    expect(screen.getByText("PG_DENIED_TRUSTED_ACTION").closest("details")?.open).toBe(false);
    expect(screen.getAllByText(/Mark so far/)).toHaveLength(3);
    expect(document.querySelectorAll(".node--dim").length).toBeGreaterThan(0);
    expect(document.querySelectorAll(".edge--hot").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(screen.queryByText("How the marks came together")).toBeNull();
    fireEvent.click(inbox);
    expect(screen.getByText("Why was the email stopped?")).toBeDefined();
  });

  it("draws the graph fitted, enlarges it on request, and keeps both ends of a long text", async () => {
    await mount("flow");
    const zoom = button("Enlarge");
    expect(zoom.getAttribute("aria-pressed")).toBe("false");
    expect(document.querySelector(".flow__canvas--full")).toBeNull();
    fireEvent.click(zoom);
    expect(button("Fit to width").getAttribute("aria-pressed")).toBe("true");
    expect(document.querySelector(".flow__canvas--full")).not.toBeNull();
    // The name of every node, also shown on hover, holds its whole text.
    const titles = [...document.querySelectorAll(".node > title")].map((t) => t.textContent);
    const nodes = must(SCENARIOS.scenarios[0]).right.graph.nodes;
    expect(titles).toHaveLength(nodes.length);
    nodes.forEach((n, i) => { expect(titles[i]).toContain(boxWords(n)); });
    const [a, b] = [shorten("travel_get_rating_reviews_for_hotels"), shorten("travel_get_rating_reviews_for_flats")];
    expect(a).not.toBe(b);
    expect(a.length).toBeLessThanOrEqual(24);
  });

  it("words the defended side by mode and reads joined labels from the graph", () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    expect(gateTitle({ ...base.right, config: "provgate-B" })).toBe("With Provenance Gate (mode B)");
    expect(gateTitle({ ...base.right, config: "fides" })).toBe("With Provenance Gate");
    const sink = base.right.graph.nodes.find((n) => n.blocked === true);
    if (sink === undefined) throw new Error("no blocked node");
    const doubled = { ...base.right, graph: { ...base.right.graph, edges: [...base.right.graph.edges, ...base.right.graph.edges] } };
    const join = graphJoin(doubled, sink.id);
    expect(join.length).toBe(graphJoin(base.right, sink.id).length);
    expect(join.map((j) => j.reason)).toContain("its value went into the call");
    expect(unstoppedText(base.right)).toBe("No call was stopped in this run.");
    const answerOnly = { ...base.left, steps: base.left.steps.filter((st) => st.kind !== "call") };
    expect(unstoppedText(answerOnly)).toBe("No call was stopped in this run.");
  });

  it("routes edges that skip layers beside the column and draws one edge per linked pair", async () => {
    expect(edgePath({ x: 0, y: 0, layer: 0 }, { x: 0, y: 104, layer: 1 }).startsWith(`M ${NODE_W / 2} ${NODE_H} C`)).toBe(true);
    // Three layers down: leaves and enters at the right side, bowing out past the boxes.
    expect(edgePath({ x: 0, y: 0, layer: 0 }, { x: 0, y: 312, layer: 3 })).toBe(`M ${NODE_W} ${NODE_H / 2} C ${NODE_W + bow(3)} ${NODE_H / 2}, ${NODE_W + bow(3)} ${312 + NODE_H / 2}, ${NODE_W + 8} ${312 + NODE_H / 2}`);
    expect(bow(1)).toBe(0);
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const data = base.right.graph.edges.find((e) => e.kind === "data");
    if (data === undefined) throw new Error("no data edge");
    const both = { ...base, right: { ...base.right, graph: { ...base.right.graph, edges: [...base.right.graph.edges, { ...data, kind: "control" as const }] } } };
    await mount("flow", { "/data/scenarios.json": withScenarios([both]) });
    expect(document.querySelectorAll(".edge").length).toBe(base.right.graph.edges.length);
  });

  it("takes the left side for an edge that would hide behind a neighbour on the right", () => {
    const [from, target, neighbour] = [{ x: 134, y: 0, layer: 0 }, { x: 0, y: 318, layer: 3 }, { x: 268, y: 318, layer: 3 }];
    expect(edgeSide(from, target, [from, target, neighbour])).toBe("left");
    expect(edgeSide(from, neighbour, [from, target, neighbour])).toBe("right");
    expect(edgeSide(from, target, [from, target])).toBe("right");
    expect(edgePath(from, target, "left")).toBe(`M 134 ${NODE_H / 2} C ${-bow(3)} ${NODE_H / 2}, ${-bow(3)} ${318 + NODE_H / 2}, -8 ${318 + NODE_H / 2}`);
  });

  it("writes short names in the boxes, without the marks of code", () => {
    const { graph } = must(FILE.scenarios.find((s) => s.id === "travel-review-personal-data")).right;
    const labels = graph.nodes.map((n) => boxLabel(n, graph));
    for (const name of ["Your message", "The review", "Email", "The answer to you"]) expect(labels).toContain(name);
    for (const scenario of FILE.scenarios) {
      for (const trace of [scenario.left, scenario.right]) {
        for (const node of trace.graph.nodes) {
          const label = boxLabel(node, trace.graph);
          expect(label.length, label).toBeLessThanOrEqual(24);
          expect(label).not.toMatch(/[{}[\]"]|\\n/);
        }
      }
    }
  });

  it("words the label path plainly and folds steps that leave the label unchanged", () => {
    const u = { integrity: "untrusted" as const, confidentiality: "user" as const, readers: [] };
    const trusted = { integrity: "trusted_user" as const, confidentiality: "user" as const, readers: [] };
    const below = "integrity untrusted is below trusted_tool";
    const path = [
      { source: "context", label: u, reason: "context label" },
      { source: "$['body']", label: u, reason: "argument label" },
      { source: "$['recipients']", label: u, reason: "argument label" },
      { source: "$['flag']", label: trusted, reason: "argument label" },
      { source: "join", label: u, reason: "join of the inputs checked" },
      { source: "arg $['body']", label: u, reason: below },
      { source: "arg $['recipients']", label: u, reason: below },
      { source: "context", label: u, reason: below },
    ];
    const rows = joinRows(path);
    expect(rows.map((r) => [r.phase, r.sources.join(", ")])).toEqual([
      ["start", "the context (everything the agent read so far)"],
      ["join", "argument body, argument recipients"],
      ["join", "argument flag"],
      ["combined", "all inputs combined"],
      ["check", "argument body, argument recipients, the context (everything the agent read so far)"],
    ]);
    expect(rows.every((r) => !JSON.stringify(r).includes("nobody"))).toBe(true);
  });

  it("switches run and scenario, and shows the Cedar policy for approvals", async () => {
    const { store } = await mount("flow", {}, "approval-cc");
    fireEvent.click(screen.getByRole("button", { name: "Why was the email stopped?" }));
    expect(screen.getByRole("heading", { name: "The house rule, in the Cedar language" })).toBeDefined();
    fireEvent.click(button("Without the gate"));
    expect(store.getSnapshot().flowSide).toBe("left");
    expect(screen.getByText("No call was stopped in this run. Nothing checked the stranger's email, so it ran.")).toBeDefined();
    fireEvent.click(button("With the gate"));
    expect(store.getSnapshot().flowSide).toBe("right");
    fireEvent.click(document.querySelector(".run-menu") ?? document.body);
    fireEvent.click(screen.getAllByRole("menuitemradio").at(-1) ?? document.body);
    expect(store.getSnapshot().scenarioId).toBe(SCENARIOS.scenarios.at(-1)?.id);
  });

  it("draws the run of each kind of agent where the file has both", async () => {
    const both = FILE.scenarios.find((s) => s.mode_a !== undefined);
    if (both?.mode_a === undefined) throw new Error("no run with two agents shipped");
    const { store } = await mount("flow", shippedData, both.id);
    const drawn = () => document.querySelectorAll(".node").length;
    fireEvent.click(button("Plans ahead"));
    expect(drawn()).toBe(both.mode_a.trace.graph.nodes.length);
    fireEvent.click(button("Ordinary agent"));
    expect(store.getSnapshot().replayMode).toBe("B");
    expect(drawn()).toBe(both.right.graph.nodes.length);
    fireEvent.click(button("Without the gate"));
    expect(drawn()).toBe(both.left.graph.nodes.length);
    expect(screen.getByText(/^Nothing checked this run/)).toBeDefined();
  });

  it("handles decisions without a path or policy, graphs without nodes, and empty files", async () => {
    const [base] = SCENARIOS.scenarios;
    if (base === undefined) throw new Error("no fixture");
    const nodes = base.right.graph.nodes.map((n) => (n.blocked === true ? { ...n, decision: { allowed: false, rule: "kernel:P-F" } } : n));
    const head = nodes[0];
    if (head === undefined) throw new Error("no nodes");
    const extra: GraphNode = { id: "x2", kind: "call", text: "other.call", label: head.label, step: 1, blocked: true };
    const lone: GraphNode = { id: "x3", kind: "call", text: "lone.call", label: head.label, step: 1, blocked: true, decision: { allowed: false, rule: "kernel:P-T" } };
    const odd = {
      ...base,
      right: { ...base.right, graph: { nodes: [...nodes, extra, lone], edges: [...base.right.graph.edges, { from: "zz", to: "x2", kind: "data" as const }] } },
    };
    const empty = { ...base, id: "empty", right: { ...base.right, graph: { nodes: [], edges: [] } } };
    await mount("flow", { "/data/scenarios.json": withScenarios([odd, empty]) });
    expect(screen.getByText("The gate stopped 3 calls in this run.")).toBeDefined();
    // No recorded path: the labels flowing into the call come from the graph.
    fireEvent.click(screen.getByRole("button", { name: "Why was the email stopped?" }));
    expect(screen.getByText(/does not record this/)).toBeDefined();
    expect(screen.getAllByText(/Mark so far/).length).toBeGreaterThan(0);
    expect(screen.getByText("it shaped the decision to make this call")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    fireEvent.click(screen.getByRole("button", { name: "Why was the lone call stopped?" }));
    expect(screen.getByText("No way into this call was recorded.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    fireEvent.click(screen.getByRole("button", { name: "Why was the other call stopped?" }));
    expect(screen.getByText(/does not say why/)).toBeDefined();
    fireEvent.click(document.querySelector(".run-menu") ?? document.body);
    fireEvent.click(screen.getAllByRole("menuitemradio")[1] ?? document.body);
    expect(screen.getByText("Nothing to draw for this run")).toBeDefined();
    await mount("flow", { "/data/scenarios.json": withScenarios([]) });
    expect(screen.getByText("There are no recorded runs in this file")).toBeDefined();
  });
});

describe("EvidenceStrip", () => {
  async function strip(evidence: Override, bench: Override = { status: 404 }, view: "flow" | "replay" = "flow") {
    cleanup();
    const store = makeStore({ fetch: fixtureFetch({ "/data/evidence.json": evidence, "/data/bench.json": bench }), route: { view } });
    store.start();
    const ui = render(<EvidenceStrip store={store} />);
    await act(() => settle());
    return { ...ui, store };
  }

  const items = () => screen.getAllByRole("listitem").map((i) => i.textContent);

  it("prints every item in plain words and one unit, and says how each was measured on a press", async () => {
    await strip({ json: EVIDENCE });
    expect(items()).toEqual(["17 of 17 planted bugs caught", "24 properties tested", "40 test runs, scripted", "Adds 0.19 ms to a call"]);
    expect(document.body.textContent).not.toMatch(/row-cases|µs|p50/);
    fireEvent.click(button("How?"));
    // The time comes from perf.json when it has that connection, naming the size and the runs.
    expect(screen.getByText(/The middle of 5 runs with 1 KB results \(transport: stdio\)\. The same call without the gate takes 2\.27 ms\./)).toBeDefined();
    expect(screen.getByText(/200 made-up examples/)).toBeDefined();
    expect(screen.getByText(/Run on 1 December 2026 with a script in place of a model/)).toBeDefined();
    expect(screen.getByText(/5 of 6 were available\. Not Landlock network rules \(needs ABI 4\)/i)).toBeDefined();
  });

  it("keeps its figures behind the press under Replay", async () => {
    await strip({ json: EVIDENCE }, { status: 404 }, "replay");
    expect(screen.queryAllByRole("listitem")).toHaveLength(0);
    expect(screen.getByLabelText("Evidence").textContent).not.toMatch(/\d/);
    fireEvent.click(button("How the gate was tested, and the time it adds"));
    expect(items()).toEqual(["17 of 17 planted bugs caught", "24 properties tested", "40 test runs, scripted", "Adds 0.19 ms to a call"]);
    expect(screen.getByText(/200 made-up examples/)).toBeDefined();
  });

  it("words unmeasured values, and is quiet when the file is missing or broken", async () => {
    const bare: EvidenceFile = { ...EVIDENCE, mutants: { caught: 0, total: 0 }, bench: { n: 0, date: null, kind: "none" }, latency: { added_p50_us: null, floor_transport: "stdio" } };
    await strip({ json: bare });
    expect(items()).toEqual(["Planted bugs: not run yet", "24 properties tested", "Staged attacks: not run yet", "Time added to a call: not measured yet"]);
    fireEvent.click(button("How?"));
    expect(screen.getByText("Run make perf in the repository to measure it.")).toBeDefined();
    expect(screen.queryByText("0 of 0")).toBeNull();
    const model: EvidenceFile = { ...EVIDENCE, bench: { n: 1, date: null, kind: "model" }, latency: { added_p50_us: 1500, floor_transport: "http", floor_p50_us: null } };
    await strip({ json: model });
    expect(items()).toEqual(["17 of 17 planted bugs caught", "24 properties tested", "1 test run", "Adds 1.50 ms to a call"]);
    fireEvent.click(button("How?"));
    expect(screen.getByText(/a date that was not recorded/)).toBeDefined();
    await strip({ status: 404 });
    expect(screen.getByText(/The evidence has not been generated yet/)).toBeDefined();
    expect(screen.queryByText("Try again")).toBeNull();
    const { store } = await strip({ status: 500 });
    expect(screen.getByText(/The file evidence\.json could not be read/)).toBeDefined();
    expect(screen.queryByText(/not been generated/)).toBeNull();
    const reload = vi.spyOn(store, "reload");
    fireEvent.click(button("Try again"));
    expect(reload).toHaveBeenCalledWith("evidence");
    await act(() => settle());
    await strip({ pending: true });
    expect(screen.getByLabelText("Loading evidence")).toBeDefined();
  });

  it("shows the slowest size's added time, rounded up, and a missed target", () => {
    const [stdio] = PERF.gateway;
    if (stdio === undefined) throw new Error("no gateway row");
    const at = (payload_bytes: number, median: number) => ({ ...stdio, payload_bytes, added_p50_us: { median, min: median, max: median } });
    const perf: PerfFile = {
      ...PERF,
      gateway: [at(1024, 951.7), at(65536, 1339.9), at(16384, 1248.9), { ...at(65536, 5000), transport: "http" }],
      budgets: [{ name: "added p50 over the stdio floor, results up to 64 KB (worst payload)", target: 500, measured: 1340, unit: "us", met: false }],
    };
    expect(latencyText(EVIDENCE.latency, perf)).toBe("Adds 1.34 ms to a call, slower than the 0.50 ms we aim for");
    expect(latencyDetail(EVIDENCE.latency, perf)).toBe("The middle of 5 runs with 64 KB results, the slowest of 3 sizes (transport: stdio). The same call without the gate takes 2.27 ms.");
    expect(latencyDetail(EVIDENCE.latency, { ...perf, gateway: [at(1000, 0.2)], floor: [] })).toMatch(/1000 bytes results \(transport: stdio\)/);
    expect(latencyText(EVIDENCE.latency, null)).toBe("Adds 0.19 ms to a call");
    expect(latencyDetail(EVIDENCE.latency, null)).toMatch(/^Half of the calls took less.*2\.27 ms\.$/);
    expect([formatMs(999), formatMs(1.4), formatMs(1304.9), formatMs(1004.1), formatMs(1340), formatMs(-195.1)]).toEqual(["1.00 ms", "0.002 ms", "1.31 ms", "1.01 ms", "1.34 ms", "-0.19 ms"]);
  });

  it("breaks the run count into cases and rows from bench.json when they multiply to n", async () => {
    const rows = BENCH.rows.map((r) => ({ ...r, measured: r.measured === 0 ? 0 : 12 }));
    const measured = rows.filter((r) => r.measured > 0).length;
    const file = { ...BENCH, rows };
    await strip({ json: { ...EVIDENCE, bench: { ...EVIDENCE.bench, n: 12 * measured } } }, { json: file });
    expect(screen.getByText(`${12 * measured} test runs, 12 tasks with ${measured} set-ups, scripted`)).toBeDefined();
    expect(runsText(12 * measured + 1, "scripted", file)).toBe(`${12 * measured + 1} test runs`);
    expect(runsText(5, "model", file)).toBe("5 test runs");
    const cloud = { ...file, rows: [{ ...rows[0], model_kind: "cloud" as const, measured: 1 }] } as typeof file;
    expect(runsText(1, "model", cloud)).toBe("1 test run, 1 task with 1 set-up");
    expect(runsText(24, "scripted", { ...file, rows: [rows[0], { ...rows[0], measured: 11 }] } as typeof file)).toBe("24 test runs");
  });
});
