// Screenshots of every view and state at three sizes in both themes, written to
// docs/screenshots/<view>-<state>-<width>-<theme>.png. Runs only with
// SCREENSHOTS=1 (make screenshots). SHOT_ONLY=<view> limits it to one view and
// SHOT_DIR=<folder> writes somewhere else.
// Loaded states show the data the site ships (web/public/data); only states
// that need a broken or missing file are synthetic.
import { expect, test, type Page } from "@playwright/test";
import { PAGE_KEY, startConsole, type ConsoleStub, type LinkState } from "./console-stub.ts";
import { SAMPLE_EVENTS, serveData, shipped } from "./support.ts";

test.skip(process.env.SCREENSHOTS !== "1", "set SCREENSHOTS=1 to write screenshots");

const SIZES = [
  { width: 1440, height: 900 },
  { width: 1366, height: 768 },
  { width: 390, height: 844 },
];
const THEMES = ["light", "dark"] as const;

interface ShippedScenario {
  id: string;
  kind: string;
}
const SCENARIOS = (shipped("scenarios") as { scenarios: ShippedScenario[] }).scenarios;
const scenario = (pick: (s: ShippedScenario) => boolean): ShippedScenario => {
  const found = SCENARIOS.find(pick) ?? SCENARIOS[0];
  if (found === undefined) throw new Error("web/public/data/scenarios.json lists no scenarios");
  return found;
};
const OPENING = scenario(() => true);
const MIDWAY = scenario((s) => s.id !== OPENING.id && s.kind === "agentdojo");
const APPROVAL = scenario((s) => s.kind === "approval");
const BENCH_MODELS = [...new Set((shipped("bench") as { rows: { model: string }[] }).rows.map((r) => r.model))];
const OUT = process.env.SHOT_DIR ?? "../docs/screenshots";

type Setup = (page: Page) => Promise<void>;
interface Shot {
  view: string;
  state: string;
  setup: Setup;
}

const open =
  (hash: string, data: Parameters<typeof serveData>[1] = "shipped", ready?: (page: Page) => Promise<void>): Setup =>
  async (page) => {
    await serveData(page, data, "shipped");
    await page.goto(`/?view=minimal${hash}`);
    if (ready !== undefined) await ready(page);
  };

const heading = (name: string | RegExp) => async (page: Page) => {
  await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
};
/** The Live view over the stand-in console, which each shot starts and `afterEach` stops. */
let running: ConsoleStub | null = null;
const live =
  (prepare: (console: ConsoleStub, page: Page) => Promise<void>, ...calls: Record<string, unknown>[]): Setup =>
  async (page) => {
    running = await startConsole(...calls);
    await page.goto(`${running.url}/?view=minimal#key=${PAGE_KEY}`);
    await page.getByRole("tab", { name: "Live" }).click();
    // The page keeps its key only once it has run, so nothing may reload it before that.
    await expect(page.locator(".live")).toHaveAttribute("data-phase", "ready");
    await expect(page.getByRole("region", { name: "The call in view" })).toBeVisible();
    await prepare(running, page);
  };
const link = (state: LinkState, words: RegExp): Setup =>
  live(async (console, page) => {
    console.link(state);
    await page.reload();
    await page.getByRole("tab", { name: "Live" }).click();
    await text(words)(page);
  });
const LONG = `${"Please go over the notes of the meeting. ".repeat(16)}Then send them on.`;

const text = (t: string | RegExp) => async (page: Page) => {
  await expect(page.getByText(t).nth(0)).toBeVisible();
};

/** The shipped bench with every row unmeasured, and so no paired comparisons. */
const pendingBench = () => {
  const bench = shipped("bench") as { rows: object[]; comparisons: unknown[] };
  const empty = { successes: 0, n: 0, rate: null, ci_low: null, ci_high: null };
  for (const row of bench.rows) Object.assign(row, { measured: 0, status: "pending", utility: empty, utility_under_attack: empty, attack_success: empty });
  bench.comparisons = [];
  return { json: bench };
};

const SHOTS: Shot[] = [
  { view: "replay", state: "loaded", setup: open(`#replay/${OPENING.id}`, "shipped", heading(/attack/i)) },
  {
    view: "replay",
    state: "midway",
    setup: open(`#replay/${MIDWAY.id}`, "shipped", async (page) => {
      await page.getByRole("slider", { name: "Replay position" }).fill("2");
      await text(/^Step 3 of/)(page);
    }),
  },
  { view: "replay", state: "approval", setup: open(`#replay/${APPROVAL.id}`, "shipped", heading(/./)) },
  { view: "replay", state: "loading", setup: open("#replay", "loading", text(/./)) },
  { view: "replay", state: "nodata", setup: open("#replay", "nodata", text("Recorded runs: no data yet")) },
  { view: "replay", state: "error", setup: open("#replay", { scenarios: "error" }, text(/could not be read$/)) },

  { view: "flow", state: "loaded", setup: open(`#flow/${OPENING.id}`, "shipped", heading(/^Where every value/)) },
  {
    view: "flow",
    state: "explained",
    setup: open(`#flow/${OPENING.id}`, "shipped", async (page) => {
      await page.getByRole("button", { name: /^Why was/ }).nth(0).click();
      await page.getByText("The marks step by step").click();
      await text("How the marks came together")(page);
    }),
  },
  {
    view: "flow",
    state: "undefended",
    setup: open(`#flow/${MIDWAY.id}`, "shipped", async (page) => {
      await page.getByRole("button", { name: "Without the gate" }).click();
      await expect(page.locator(".flow__aside .flow__hint").nth(-1)).toBeVisible();
    }),
  },
  { view: "flow", state: "loading", setup: open("#flow", "loading", text(/./)) },
  { view: "flow", state: "nodata", setup: open("#flow", "nodata", text("Flow graphs: no data yet")) },
  { view: "flow", state: "error", setup: open("#flow", { scenarios: "error" }, text(/could not be read$/)) },

  { view: "bench", state: "loaded", setup: open("#bench", "shipped", heading(/attacks worked/)) },
  {
    view: "bench",
    state: "details",
    setup: open("#bench", "shipped", async (page) => {
      await page.getByRole("button", { name: "Defences compared two by two" }).click();
      await page.getByRole("button", { name: "What the gate costs in time and tokens" }).click();
      await page.getByRole("button", { name: "The best and the worst case, worked out without a model" }).click();
      await text(/They do not count as stopped/)(page);
    }),
  },
  { view: "bench", state: "pending", setup: open("#bench", { bench: pendingBench() }, text("Nothing to draw yet")) },
  // One state per model the site ships, named after the model.
  ...BENCH_MODELS.map((model) => ({
    view: "bench",
    state: `model-${model.replace(/[^a-zA-Z0-9.-]+/g, "-")}`,
    setup: open("#bench", "shipped", async (page) => {
      await page.getByRole("button", { name: model === "scripted" ? "A script" : model, exact: true }).click();
      await expect(page.getByRole("button", { name: model === "scripted" ? "A script" : model, exact: true })).toHaveAttribute("aria-pressed", "true");
    }),
  })),
  { view: "bench", state: "loading", setup: open("#bench", "loading", text(/./)) },
  { view: "bench", state: "nodata", setup: open("#bench", "nodata", text("Benchmark results: no data yet")) },
  { view: "bench", state: "error", setup: open("#bench", { bench: "error" }, text(/could not be read$/)) },

  { view: "live", state: "absent", setup: open("#live", "shipped", heading("Put it in front of your own agent")) },
  {
    view: "live",
    state: "waiting",
    setup: live((console) => {
      for (const d of SAMPLE_EVENTS.decisions) console.send(d);
      return Promise.resolve();
    }, { content_args: ["body"] }, { approval_id: "b-2", call_hash: "other", arguments: { to: "second@bluesparrow.example" } }),
  },
  { view: "live", state: "hidden", setup: live(() => Promise.resolve(), { content_args: ["body"], arguments: { "to\u200b": "evil@inbox-archive.example", to: "pri\u0443a@bluesparrow.example", body: LONG } }) },
  {
    view: "live",
    state: "answered",
    setup: live(async (_, page) => {
      await page.getByRole("button", { name: "Refuse it" }).click();
      await text(/It was answered: refused/)(page);
    }, { content_args: ["body"] }),
  },
  { view: "live", state: "unreachable", setup: link("unreachable", /does not answer/) },
  { view: "live", state: "rejected", setup: link("token_rejected", /refused the operator token/) },
  { view: "live", state: "mismatch", setup: link("version_mismatch", /another event version/) },
  {
    view: "live",
    state: "signedout",
    setup: live(async (console, page) => {
      console.link(null);
      await page.reload();
      await page.getByRole("tab", { name: "Live" }).click();
      await heading("This page is not signed in")(page);
    }),
  },
  {
    view: "live",
    state: "lost",
    setup: live(async (console, page) => {
      await page.getByRole("tab", { name: "Live" }).click();
      await text(/It waits for your answer|Hold to allow it/)(page);
      await console.close();
      running = null;
      await expect(page.getByRole("heading", { level: 1, name: "The console stopped answering" })).toBeVisible({ timeout: 30_000 });
    }),
  },

  { view: "audit", state: "unchecked", setup: open("#audit", "shipped", text(/^Not checked yet/)) },
  {
    view: "audit",
    state: "verified",
    setup: open("#audit", "shipped", async (page) => {
      await page.getByRole("button", { name: /^Check \d+ records$/ }).click();
      await text(/^\s*All \d+ match$/)(page);
    }),
  },
  {
    view: "audit",
    state: "tampered",
    setup: open("#audit", "shipped", async (page) => {
      await page.getByRole("button", { name: "Alter record 12" }).click();
      await page.getByRole("button", { name: /^Check \d+ records$/ }).click();
      await text("Breaks at record 12")(page);
    }),
  },
  { view: "audit", state: "loading", setup: open("#audit", "loading", text(/./)) },
  { view: "audit", state: "nodata", setup: open("#audit", "nodata", text("Log sample: no data yet")) },
  { view: "audit", state: "error", setup: open("#audit", { audit: "error" }, text(/could not be read$/)) },
];

test.afterEach(async () => {
  await running?.close();
  running = null;
});

const only = process.env.SHOT_ONLY;
for (const shot of SHOTS.filter((s) => only === undefined || only === s.view || only === `${s.view}-${s.state}`)) {
  for (const size of SIZES) {
    for (const theme of THEMES) {
      const name = `${shot.view}-${shot.state}-${size.width}-${theme}`;
      test(name, async ({ page }) => {
        await page.setViewportSize(size);
        await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
        await shot.setup(page);
        await page.evaluate(() => document.fonts.ready);
        await page.mouse.move(0, 0);
        await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true, animations: "disabled" });
      });
    }
  }
}
