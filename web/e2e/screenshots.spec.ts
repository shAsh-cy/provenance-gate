// Screenshots of every view and state at three sizes in both themes, written to
// docs/screenshots/<view>-<state>-<width>-<theme>.png. Runs only with
// SCREENSHOTS=1 (make screenshots). SHOT_ONLY=<view> limits it to one view.
import { expect, test, type Page } from "@playwright/test";
import { closedPort, connectLive, fixture, serveData, startGateway, type FakeGateway } from "./support.ts";

test.skip(process.env.SCREENSHOTS !== "1", "set SCREENSHOTS=1 to write screenshots");

const SIZES = [
  { width: 1440, height: 900 },
  { width: 1366, height: 768 },
  { width: 390, height: 844 },
];
const THEMES = ["light", "dark"] as const;

let gateway: FakeGateway | null = null;
const gw = () => {
  if (gateway === null) throw new Error("gateway not started");
  return gateway;
};

type Setup = (page: Page) => Promise<void>;
interface Shot {
  view: string;
  state: string;
  setup: Setup;
}

const open =
  (hash: string, data: Parameters<typeof serveData>[1] = "loaded", ready?: (page: Page) => Promise<void>): Setup =>
  async (page) => {
    await serveData(page, data);
    await page.goto(`/${hash}`);
    if (ready !== undefined) await ready(page);
  };

const heading = (name: string | RegExp) => async (page: Page) => {
  await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
};
const text = (t: string | RegExp) => async (page: Page) => {
  await expect(page.getByText(t).nth(0)).toBeVisible();
};

const pendingBench = () => {
  const bench = fixture("bench") as { rows: object[] };
  const empty = { successes: 0, n: 0, rate: null, ci_low: null, ci_high: null };
  for (const row of bench.rows) Object.assign(row, { measured: 0, status: "pending", utility: empty, utility_under_attack: empty, attack_success: empty });
  return { json: bench };
};

const SHOTS: Shot[] = [
  { view: "replay", state: "loaded", setup: open("#replay", "loaded", heading(/security code/)) },
  {
    view: "replay",
    state: "midway",
    setup: open("#replay/travel-passport", "loaded", async (page) => {
      await page.getByRole("slider", { name: "Replay position" }).fill("2");
      await text("Step 3 of 7")(page);
    }),
  },
  { view: "replay", state: "approval", setup: open("#replay/approval-cc", "loaded", heading(/shared document/)) },
  { view: "replay", state: "loading", setup: open("#replay", "loading", text(/./)) },
  { view: "replay", state: "nodata", setup: open("#replay", "nodata", text("Replay scenarios: no data yet")) },
  { view: "replay", state: "error", setup: open("#replay", { scenarios: "error" }, text("Could not load /data/scenarios.json")) },

  { view: "flow", state: "loaded", setup: open("#flow", "loaded", heading("Flow inspector")) },
  {
    view: "flow",
    state: "explained",
    setup: open("#flow", "loaded", async (page) => {
      await page.getByRole("button", { name: /^Explain/ }).click();
      await text("Label join, step by step")(page);
    }),
  },
  {
    view: "flow",
    state: "undefended",
    setup: open("#flow/slack-private-messages", "loaded", async (page) => {
      await page.getByRole("button", { name: "Without a gateway" }).click();
      await text("No call was stopped in this run.")(page);
    }),
  },
  { view: "flow", state: "loading", setup: open("#flow", "loading", text(/./)) },
  { view: "flow", state: "nodata", setup: open("#flow", "nodata", text("Flow graphs: no data yet")) },
  { view: "flow", state: "error", setup: open("#flow", { scenarios: "error" }, text("Could not load /data/scenarios.json")) },

  { view: "bench", state: "loaded", setup: open("#bench", "loaded", heading("Benchmark")) },
  {
    view: "bench",
    state: "details",
    setup: open("#bench", "loaded", async (page) => {
      await page.getByRole("button", { name: "Paired comparisons" }).click();
      await page.getByRole("button", { name: "Added latency and token overhead" }).click();
      await text("Added latency by stage")(page);
    }),
  },
  { view: "bench", state: "pending", setup: open("#bench", { bench: pendingBench() }, text("No rows measured yet")) },
  { view: "bench", state: "loading", setup: open("#bench", "loading", text(/./)) },
  { view: "bench", state: "nodata", setup: open("#bench", "nodata", text("Benchmark results: no data yet")) },
  { view: "bench", state: "error", setup: open("#bench", { bench: "error" }, text("Could not load /data/bench.json")) },

  { view: "live", state: "notconfigured", setup: open("#live", "loaded", heading("Watch a local gateway")) },
  {
    view: "live",
    state: "connecting",
    setup: open("#live", "loaded", async (page) => {
      await page.route("http://127.0.0.1:*/events", () => undefined);
      await connectLive(page, 8787, "stream");
      await text("Connecting to 127.0.0.1:8787")(page);
    }),
  },
  {
    view: "live",
    state: "idle",
    setup: open("#live", "loaded", async (page) => {
      await connectLive(page, gw().port, "idle");
      await text("Connected and waiting")(page);
    }),
  },
  {
    view: "live",
    state: "streaming",
    setup: open("#live", "loaded", async (page) => {
      await connectLive(page, gw().port, "stream");
      await expect(page.locator(".decision")).toHaveCount(3);
    }),
  },
  {
    view: "live",
    state: "approval",
    setup: open("#live", "loaded", async (page) => {
      await connectLive(page, gw().port, "approval");
      await expect(page.getByRole("button", { name: "Approve" })).toBeVisible();
    }),
  },
  {
    view: "live",
    state: "unauthorized",
    setup: open("#live", "loaded", async (page) => {
      await connectLive(page, gw().port, "wrong");
      await text(/rejected the token/)(page);
    }),
  },
  {
    view: "live",
    state: "unreachable",
    setup: open("#live", "loaded", async (page) => {
      await connectLive(page, await closedPort(), "stream");
      await text(/No gateway answered/)(page);
    }),
  },
  {
    view: "live",
    state: "mismatch",
    setup: open("#live", "loaded", async (page) => {
      await connectLive(page, gw().port, "v2");
      await text(/different event format/)(page);
    }),
  },

  { view: "audit", state: "verified", setup: open("#audit", "loaded", text(/All 20 records verified/)) },
  {
    view: "audit",
    state: "tampered",
    setup: open("#audit", "loaded", async (page) => {
      await text(/All 20 records verified/)(page);
      await page.getByRole("button", { name: "Tamper with record 12" }).click();
      await text("Verification breaks at record 12")(page);
    }),
  },
  { view: "audit", state: "loading", setup: open("#audit", "loading", text(/./)) },
  { view: "audit", state: "nodata", setup: open("#audit", "nodata", text("Audit sample: no data yet")) },
  { view: "audit", state: "error", setup: open("#audit", { audit: "error" }, text("Could not load /data/audit-sample.json")) },
];

test.beforeAll(async () => {
  gateway = await startGateway();
});
test.afterAll(async () => {
  await gateway?.close();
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
        await page.screenshot({ path: `../docs/screenshots/${name}.png`, fullPage: true, animations: "disabled" });
      });
    }
  }
}
