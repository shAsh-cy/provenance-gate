// The pictures of docs/screenshots: a short chosen list of both interfaces,
// named <interface>-<view>-<theme>-<width>. Those of Checkpoint are JPEG files,
// because its soft colours make a PNG two to four times as large. Runs only with SCREENSHOTS=1
// (make screenshots). SHOT_DIR=<folder> writes every view and state of Minimal
// at three sizes in both themes to that folder instead, and SHOT_ONLY=<view>
// limits that to one view. Views show the data the site ships (web/public/data);
// a waiting call is one that the real gateway made, served by the stand-in
// console. Only states of the full set that need a broken file are synthetic.
import { expect, test, type Page } from "@playwright/test";
import { PAGE_KEY, recordedCall, startConsole, type ConsoleStub, type LinkState } from "./console-stub.ts";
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
const EVERYTHING = process.env.SHOT_DIR;
const CHOSEN_DIR = "../docs/screenshots";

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

/** The opening screen of Checkpoint, at rest once its entrance is over. */
const hero: Setup = async (page) => {
  await page.goto("/");
  await expect(page.locator(".cp-hero .gate-labels")).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(4500);
};
/** One section of Checkpoint fills the window, which grows with it up to `most` pixels. */
const fill = async (page: Page, id: string, most: number) => {
  const section = page.locator(`section[aria-labelledby="${id}"]`);
  await section.scrollIntoViewIfNeeded();
  await page.waitForTimeout(1500);
  const height = Math.ceil((await section.boundingBox())?.height ?? 0);
  await page.setViewportSize({ width: page.viewportSize()?.width ?? 0, height: Math.min(most, height) });
  await section.evaluate((el) => { window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY, behavior: "instant" }); });
  await page.waitForTimeout(1500);
};
const section =
  (id: string, most: number, prepare?: Setup): Setup =>
  async (page) => {
    await hero(page);
    await page.locator(`#${id}`).scrollIntoViewIfNeeded();
    await prepare?.(page);
    await fill(page, id, most);
  };
const WARNING = /^This email holds private data in body/;
const waitingInCheckpoint: Setup = async (page) => {
  running = await startConsole(recordedCall("mode_a"));
  await page.goto(running.login);
  await page.locator("#cp-live").scrollIntoViewIfNeeded();
  await text(WARNING)(page);
  await fill(page, "cp-live", 1900);
};
const waitingInMinimal = live(async (_, page) => { await text(WARNING)(page); }, recordedCall("mode_a"));

interface Chosen {
  name: string;
  setup: Setup;
  sizes: readonly (readonly [theme: (typeof THEMES)[number], width: 1366 | 390])[];
  /** The gate keeps its motion, so that the picture shows it at rest or under the pointer. */
  moves?: true;
  /** The window only, not the whole page. */
  screen?: true;
}
const CHOSEN: readonly Chosen[] = [
  { name: "checkpoint-hero", setup: hero, sizes: [["light", 1366], ["dark", 1366]], moves: true, screen: true },
  {
    name: "checkpoint-hero-open",
    setup: async (page) => {
      await hero(page);
      const stage = await page.locator(".cp-stage").boundingBox();
      if (stage === null) throw new Error("the opening screen has no gate");
      await page.mouse.move(stage.x + 250, stage.y + stage.height * 0.3, { steps: 6 });
      await page.waitForTimeout(1500);
    },
    sizes: [["light", 1366]],
    moves: true,
    screen: true,
  },
  {
    // Tall enough for the check that stops the call and for its answer.
    name: "checkpoint-stopped",
    setup: async (page) => {
      await page.setViewportSize({ width: 390, height: 1334 });
      await hero(page);
    },
    sizes: [["light", 390], ["dark", 390]],
    screen: true,
  },
  { name: "checkpoint-outcome", setup: section("cp-outcome", 1200), sizes: [["light", 1366]], screen: true },
  { name: "checkpoint-lamp", setup: section("cp-lamp", 1200), sizes: [["light", 1366]], screen: true },
  { name: "checkpoint-evidence", setup: section("cp-evidence", 1505), sizes: [["light", 1366]], screen: true },
  {
    name: "checkpoint-log",
    setup: section("cp-log", 1000, async (page) => {
      await page.getByRole("button", { name: /^Check \d+ records$/ }).click();
      await expect(page.getByRole("button", { name: /^All \d+ match$/ })).toBeVisible();
    }),
    sizes: [["light", 1366]],
    screen: true,
  },
  { name: "checkpoint-live-warning", setup: waitingInCheckpoint, sizes: [["light", 1366], ["light", 390]], screen: true },
  { name: "minimal-replay", setup: open(`#replay/${OPENING.id}`, "shipped", heading(/attack/i)), sizes: [["light", 1366], ["dark", 1366], ["light", 390]] },
  { name: "minimal-flow", setup: open(`#flow/${OPENING.id}`, "shipped", heading(/^Where every value/)), sizes: [["light", 1366], ["light", 390]] },
  { name: "minimal-bench", setup: open("#bench", "shipped", heading(/attacks worked/)), sizes: [["light", 1366], ["dark", 1366]] },
  { name: "minimal-live-warning", setup: waitingInMinimal, sizes: [["light", 1366], ["light", 390]] },
  {
    name: "minimal-audit",
    setup: open("#audit", "shipped", async (page) => {
      await page.getByRole("button", { name: /^Check \d+ records$/ }).click();
      await text(/^\s*All \d+ match$/)(page);
    }),
    sizes: [["light", 1366]],
    screen: true,
  },
];

async function take(page: Page, path: string, fullPage: boolean): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  // The address must not hold the key of a console when a picture is taken.
  expect(page.url()).not.toContain(PAGE_KEY);
  await page.screenshot({ path, fullPage, animations: "disabled", ...(path.endsWith(".jpg") ? { quality: 88 } : {}) });
}

if (EVERYTHING === undefined) {
  for (const { name, setup, sizes, moves, screen } of CHOSEN) {
    for (const [theme, width] of sizes) {
      test(`${name}-${theme}-${String(width)}`, async ({ page }) => {
        await page.setViewportSize({ width, height: width === 390 ? 844 : 768 });
        await page.emulateMedia({ colorScheme: theme, reducedMotion: moves === true ? "no-preference" : "reduce" });
        await setup(page);
        await take(page, `${CHOSEN_DIR}/${name}-${theme}-${String(width)}.${name.startsWith("checkpoint") ? "jpg" : "png"}`, screen !== true);
      });
    }
  }
} else {
  const only = process.env.SHOT_ONLY;
  for (const shot of SHOTS.filter((s) => only === undefined || only === s.view || only === `${s.view}-${s.state}`)) {
    for (const size of SIZES) {
      for (const theme of THEMES) {
        const name = `${shot.view}-${shot.state}-${String(size.width)}-${theme}`;
        test(name, async ({ page }) => {
          await page.setViewportSize(size);
          await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
          await shot.setup(page);
          await page.mouse.move(0, 0);
          await take(page, `${EVERYTHING}/${name}.png`, true);
        });
      }
    }
  }
}
