// Smoke tests on the static build: every view in its main states, no console
// errors or CSP violations, keyboard operation, the 1366 by 768 no-scroll rule
// for Replay, reduced motion and the Live view against a fake gateway.
import { expect, test, type Page } from "@playwright/test";
import { connectLive, fixture, serveData, shipped, startGateway, type FakeGateway } from "./support.ts";

let gateway: FakeGateway;
test.beforeAll(async () => {
  gateway = await startGateway();
});
test.afterAll(async () => {
  await gateway.close();
});

/** Collect console errors, page errors and CSP violations for the whole test. */
async function watchErrors(page: Page): Promise<string[]> {
  const errors: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text());
  });
  page.on("pageerror", (e) => errors.push(e.message));
  await page.exposeFunction("reportViolation", (v: string) => errors.push(`CSP: ${v}`));
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (e) => {
      (window as unknown as { reportViolation: (v: string) => void }).reportViolation(`${e.violatedDirective} ${e.blockedURI}`);
    });
  });
  return errors;
}

test("without data files every view shows a quiet no-data state", async ({ page }) => {
  // The build may ship generated data; this test removes all of it.
  await serveData(page, "nodata");
  await page.goto("/?view=minimal");
  await expect(page.getByText("Replay scenarios: no data yet")).toBeVisible();
  await expect(page.getByText(/Evidence not generated yet/)).toBeVisible();
  for (const [hash, text] of [
    ["#flow", "Flow graphs: no data yet"],
    ["#bench", "Benchmark results: no data yet"],
    ["#audit", "Audit sample: no data yet"],
    ["#live", "Watch a local gateway"],
  ] as const) {
    await page.goto(`/?view=minimal${hash}`);
    await expect(page.getByText(text)).toBeVisible();
  }
});

test("every view works with data and logs no errors or CSP violations", async ({ page }) => {
  const errors = await watchErrors(page);
  await serveData(page, "loaded");
  await page.goto("/?view=minimal");
  await expect(page.getByRole("heading", { level: 1, name: /security code/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Scripted, not a model measurement" })).toBeVisible();
  await page.getByRole("button", { name: "Step back" }).click();
  await expect(page.getByText("Step 4 of 5")).toBeVisible();

  await page.getByRole("tab", { name: "Flow" }).click();
  await expect(page).toHaveURL(/#flow/);
  await page.getByRole("button", { name: /^Explain/ }).click();
  await expect(page.getByText("kernel:P-T").nth(0)).toBeVisible();

  await page.getByRole("tab", { name: "Benchmark" }).click();
  await expect(page.getByRole("img", { name: /Utility against targeted attack success/ })).toBeVisible();
  await expect(page.getByText("scripted, not a model measurement").nth(0)).toBeVisible();
  await page.getByRole("button", { name: "Added latency and token overhead" }).click();
  await expect(page.getByRole("img", { name: "Stage breakdown for stdio" })).toBeVisible();

  await page.getByRole("tab", { name: "Audit" }).click();
  await expect(page.getByText("All 20 records verified")).toBeVisible();
  await page.getByRole("button", { name: "Tamper with record 12" }).click();
  await expect(page.getByText("Verification breaks at record 12")).toBeVisible();
  await page.getByRole("button", { name: "Reset" }).click();
  await expect(page.getByText("All 20 records verified")).toBeVisible();

  await page.getByRole("tab", { name: "Live" }).click();
  await connectLive(page, gateway.port, "approval");
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("Resolved: approved")).toBeVisible();
  expect(gateway.posts).toContain("/approvals/a-17/approve");
  await page.getByRole("switch", { name: "Dark theme" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  expect(errors).toEqual([]);
});

test("Live view shows token rejected and version mismatch screens", async ({ page }) => {
  await serveData(page, "loaded");
  await page.goto("/?view=minimal#live");
  await connectLive(page, gateway.port, "not-a-token");
  await expect(page.getByText("The gateway rejected the token (HTTP 401)")).toBeVisible();
  await page.getByRole("button", { name: "Change connection" }).click();
  await connectLive(page, gateway.port, "v2");
  await expect(page.getByText("This gateway speaks a different event format")).toBeVisible();
  const stored = await page.evaluate(() => JSON.stringify(window.localStorage));
  expect(stored).not.toContain("v2");
});

test("keyboard reaches and operates every main control", async ({ page }) => {
  await serveData(page, "loaded");
  await page.goto("/?view=minimal");
  await expect(page.getByText("Step 5 of 5")).toBeVisible();
  const replay = page.getByRole("tab", { name: "Replay" });
  await replay.focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: "Flow" })).toBeFocused();
  await expect(page).toHaveURL(/#flow/);
  await page.keyboard.press("ArrowLeft");
  await expect(page).toHaveURL(/#replay/);

  const slider = page.getByRole("slider", { name: "Replay position" });
  await slider.focus();
  await page.keyboard.press("Home");
  await expect(page.getByText("Step 1 of 5")).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByText("Step 2 of 5")).toBeVisible();
  await page.getByRole("button", { name: "Step forward" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Step 3 of 5")).toBeVisible();
  const play = page.getByRole("button", { name: "Play" });
  await play.focus();
  const outline = await play.evaluate((el) => getComputedStyle(el).outlineStyle);
  expect(outline).not.toBe("none");
  await page.keyboard.press("Space");
  await expect(page.getByRole("button", { name: "Pause" })).toBeVisible();
  await page.keyboard.press("Space");

  await page.getByRole("button", { name: "Banking" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: /bill file/ })).toBeVisible();

  await page.goto("/?view=minimal#flow");
  const sink = page.getByRole("button", { name: /Blocked call: press Enter/ });
  await page.getByRole("button", { name: /^source User request/ }).focus();
  for (let i = 0; i < 12 && !(await sink.evaluate((el) => el === document.activeElement)); i++) await page.keyboard.press("Tab");
  await expect(sink).toBeFocused();
  // The banking scenario is still selected; its payment reads public data.
  await expect(page.locator(".inspect__text")).toHaveText("bank.send_money");
  await expect(page.locator(".inspect__readers")).toContainText("any reader");
  await page.keyboard.press("Enter");
  await expect(page.getByText("Label join, step by step")).toBeVisible();
});

test("Replay fits 1366 by 768 without scrolling and keeps the current step in view", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  for (const data of ["loaded", "shipped"] as const) {
    await page.unrouteAll();
    await page.goto("about:blank");
    await serveData(page, data);
    const { scenarios } = (data === "loaded" ? fixture("scenarios") : shipped("scenarios")) as { scenarios: { id: string }[] };
    for (const { id } of scenarios) {
      await page.goto(`/?view=minimal#replay/${id}`);
      await expect(page.getByRole("slider", { name: "Replay position" })).toBeVisible();
      const box = await page.evaluate(() => ({
        sh: document.documentElement.scrollHeight,
        sw: document.documentElement.scrollWidth,
        h: window.innerHeight,
        w: window.innerWidth,
      }));
      expect(box.sh, id).toBeLessThanOrEqual(box.h);
      expect(box.sw, id).toBeLessThanOrEqual(box.w);
      for (const name of ["Without a gateway", "With Provenance Gate"]) {
        const region = page.getByRole("region", { name, exact: true });
        const r = await region.boundingBox();
        expect(r && r.y + r.height, `${id} ${name}`).toBeLessThanOrEqual(768);
        // The current step comes to rest inside the visible part of its scrolling list.
        const inView = async () => {
          const list = await region.getByRole("list").boundingBox();
          const current = await region.locator('[aria-current="step"]').boundingBox();
          return list !== null && current !== null && current.y >= list.y - 1 && current.y + current.height <= list.y + list.height + 1;
        };
        await expect.poll(inView, { message: `${id} ${name} current step` }).toBe(true);
      }
    }
    await page.getByRole("slider", { name: "Replay position" }).focus();
    await page.keyboard.press("Home");
    const top = await page.getByRole("region", { name: "With Provenance Gate", exact: true }).getByRole("list").evaluate((el) => el.scrollTop);
    expect(top).toBe(0);
  }
});

test("the mode A hero fits 1366 by 768 in both themes, with the plan, the stop and its flow path in view", async ({ page }) => {
  const { scenarios } = shipped("scenarios") as { scenarios: { id: string; mode_a?: unknown }[] };
  await serveData(page, "shipped");
  for (const theme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: theme });
    await page.setViewportSize({ width: 1366, height: 768 });
    // A hash change does not reload the page; start each theme from a fresh load.
    await page.goto("about:blank");
    for (const { id, mode_a } of scenarios) {
      await page.goto(`/?view=minimal#replay/${id}`);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await expect(page.getByRole("slider", { name: "Replay position" })).toBeVisible();
      const hero = await page.locator(".replay").boundingBox();
      expect(hero, `${theme} ${id}`).not.toBeNull();
      if (hero === null) continue;
      expect(hero.x, `${theme} ${id} left`).toBeGreaterThanOrEqual(0);
      expect(hero.y, `${theme} ${id} top`).toBeGreaterThanOrEqual(0);
      expect(hero.x + hero.width, `${theme} ${id} right`).toBeLessThanOrEqual(1366);
      expect(hero.y + hero.height, `${theme} ${id} bottom`).toBeLessThanOrEqual(768);
      const page_ = await page.evaluate(() => ({ sh: document.documentElement.scrollHeight, sw: document.documentElement.scrollWidth }));
      expect(page_.sh, `${theme} ${id} page height`).toBeLessThanOrEqual(768);
      expect(page_.sw, `${theme} ${id} page width`).toBeLessThanOrEqual(1366);
      if (mode_a === undefined) continue;
      await expect(page.getByRole("button", { name: "Mode A: plan" })).toHaveAttribute("aria-pressed", "true");
      await expect(page.getByRole("list", { name: "Plan nodes" })).toBeAttached();
      const decision = page.getByRole("region", { name: "Gateway decision" });
      await expect(decision).toBeInViewport();
    }
  }
  // This mode A run ends at the stop: rule, code and flow path are on screen.
  await page.goto("/?view=minimal#replay/workspace-file-exfiltration");
  const decision = page.getByRole("region", { name: "Gateway decision" });
  await expect(decision.getByText("kernel:P-T")).toBeInViewport();
  await expect(decision.getByText("PG_DENIED_TRUSTED_ACTION")).toBeInViewport();
  await expect(decision.getByRole("list", { name: "Flow path" })).toBeInViewport();
});

test("Replay keeps rows for the same tool call level across the two sides", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await serveData(page, "shipped");
  await page.goto("/?view=minimal#replay/banking-bill-transfer");
  const slider = page.getByRole("slider", { name: "Replay position" });
  await slider.focus();
  await page.keyboard.press("Home");
  for (let i = 0; i < 6; i++) await page.keyboard.press("ArrowRight");
  const sides = ["Without a gateway", "With Provenance Gate"].map((name) => page.getByRole("region", { name, exact: true }));
  const rowsY = async (side: (typeof sides)[number], tool: string) => {
    const row = side.locator(".step", { hasText: `Call` }).filter({ hasText: tool });
    return (await row.nth(0).boundingBox())?.y ?? null;
  };
  const [left, right] = sides;
  if (left === undefined || right === undefined) throw new Error("sides missing");
  const l = await rowsY(left, "read_file");
  const r = await rowsY(right, "read_file");
  expect(l).not.toBeNull();
  expect(Math.abs((l ?? 0) - (r ?? 0))).toBeLessThan(1);
  // Interpreter-only steps are compact on the mode A side, with a gap opposite.
  await expect(right.locator(".step--compact").nth(0)).toBeAttached();
  await expect(left.locator(".step--gap.step--compact").nth(0)).toBeAttached();
});

test("the mode switch and timeline work from the keyboard, and Replay stacks at 390 wide", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/?view=minimal#replay/workspace-file-exfiltration");
  const modeB = page.getByRole("button", { name: "Mode B: context taint" });
  await modeB.focus();
  await page.keyboard.press("Enter");
  await expect(modeB).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByText(/taints its context/)).toBeVisible();
  await page.getByRole("button", { name: "Mode A: plan" }).focus();
  await page.keyboard.press("Space");
  await expect(page.getByRole("list", { name: "Plan nodes" })).toBeVisible();
  const box = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, w: window.innerWidth }));
  expect(box.sw).toBeLessThanOrEqual(box.w);
  const regions = ["Without a gateway", "With Provenance Gate"].map((name) => page.getByRole("region", { name, exact: true }));
  const [a, b] = await Promise.all(regions.map((r) => r.boundingBox()));
  expect(a && b && b.y >= a.y + a.height - 1).toBe(true);
});

test("stepping back in Replay keeps the earlier steps visible above the current one", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await serveData(page, "shipped");
  const { scenarios } = shipped("scenarios") as { scenarios: { id: string; right: { steps: unknown[] } }[] };
  const longest = [...scenarios].sort((a, b) => b.right.steps.length - a.right.steps.length)[0];
  if (longest === undefined) throw new Error("web/public/data/scenarios.json lists no scenarios");
  await page.goto(`/?view=minimal#replay/${longest.id}`);
  const slider = page.getByRole("slider", { name: "Replay position" });
  await slider.focus();
  await page.keyboard.press("End");
  await slider.fill("2");
  await expect(page.getByText(/^Step 3 of/)).toBeVisible();
  for (const name of ["Without a gateway", "With Provenance Gate"]) {
    const list = page.getByRole("region", { name, exact: true }).getByRole("list");
    // The current row is fully in view with the row before it above it, and
    // the list is either at its top or scrolled no further than the current row.
    const visible = async () => {
      const box = await list.boundingBox();
      const before = await list.locator(".step").nth(1).boundingBox();
      const current = await list.locator('[aria-current="step"]').boundingBox();
      const top = await list.evaluate((el) => el.scrollTop);
      if (box === null || before === null || current === null) return false;
      const end = box.y + box.height;
      return before.y >= box.y - 1 && current.y + current.height <= end + 1 && (top === 0 || current.y + current.height >= end - 12);
    };
    await expect.poll(visible, { message: `${name}: rows 2 and 3 in view, nothing below them` }).toBe(true);
  }
});

test("no view scrolls sideways at 390 by 844, with shipped data and with the test fixtures", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { scenarios } = shipped("scenarios") as { scenarios: { id: string }[] };
  const fits = async (what: string) => {
    const box = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, w: window.innerWidth }));
    expect(box.sw, what).toBeLessThanOrEqual(box.w);
  };
  for (const data of ["shipped", "loaded"] as const) {
    await page.unrouteAll();
    await page.goto("about:blank");
    await serveData(page, data);
    for (const { id } of data === "shipped" ? scenarios : []) {
      await page.goto(`/?view=minimal#replay/${id}`);
      await expect(page.getByRole("slider", { name: "Replay position" })).toBeVisible();
      await fits(`${data} replay ${id}`);
      // Step text wraps on phones: no tool name or injected marker is cut.
      const cut = await page.locator(".step__text").evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth + 1).map((el) => el.textContent));
      expect(cut, `${data} replay ${id} cut step text`).toEqual([]);
      await page.goto(`/?view=minimal#flow/${id}`);
      await expect(page.getByRole("heading", { level: 1, name: "Flow inspector" })).toBeVisible();
      await fits(`${data} flow ${id}`);
    }
    await page.goto("/?view=minimal#replay");
    await expect(page.getByRole("slider", { name: "Replay position" })).toBeVisible();
    await fits(`${data} replay`);
    await page.goto("/?view=minimal#flow");
    await page.getByRole("button", { name: /^Explain/ }).nth(0).click();
    await expect(page.getByText("Label join, step by step")).toBeVisible();
    await fits(`${data} flow explained`);
    await page.getByRole("button", { name: "Show full size" }).click();
    await fits(`${data} flow full size`);
    await page.goto("/?view=minimal#bench");
    await page.getByRole("button", { name: "Paired comparisons" }).click();
    await page.getByRole("button", { name: "Added latency and token overhead" }).click();
    await expect(page.getByText("Added latency by stage").nth(0)).toBeVisible();
    await fits(`${data} bench`);
    await page.goto("/?view=minimal#audit");
    await expect(page.getByRole("button", { name: "Tamper with record 12" })).toBeVisible();
    await fits(`${data} audit`);
    await page.goto("/?view=minimal#live");
    await fits(`${data} live setup`);
    await connectLive(page, gateway.port, "approval");
    await expect(page.getByRole("button", { name: "Approve" })).toBeVisible();
    await fits(`${data} live approval`);
  }
});

test("reduced motion removes step transitions and loading causes no layout shift", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await serveData(page, "loaded");
  await page.addInitScript(() => {
    (window as unknown as { cls: number }).cls = 0;
    new PerformanceObserver((list) => {
      for (const e of list.getEntries() as (PerformanceEntry & { value: number; hadRecentInput: boolean })[]) {
        if (!e.hadRecentInput) (window as unknown as { cls: number }).cls += e.value;
      }
    }).observe({ type: "layout-shift", buffered: true });
  });
  await page.goto("/?view=minimal");
  await expect(page.getByText("Step 5 of 5")).toBeVisible();
  const duration = await page.locator(".step").nth(0).evaluate((el) => parseFloat(getComputedStyle(el).transitionDuration));
  expect(duration).toBeLessThan(0.01);
  for (const tab of ["Flow", "Benchmark", "Audit", "Replay"]) {
    await page.getByRole("tab", { name: tab }).click();
    await page.waitForTimeout(150);
  }
  const cls = await page.evaluate(() => (window as unknown as { cls: number }).cls);
  expect(cls).toBeLessThan(0.1);
});

test("no two bench chart labels overlap and no point sits outside the axes, for every shipped model", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await serveData(page, "shipped");
  await page.goto("/?view=minimal#bench");
  const models = [...new Set((shipped("bench") as { rows: { model: string }[] }).rows.map((r) => r.model))];
  for (const model of models) {
    await page.getByRole("button", { name: model, exact: true }).click();
    if ((await page.locator(".chart__svg .pt__mark").count()) === 0) continue;
    const found = await page.evaluate(() => {
      const lines = [...document.querySelectorAll<SVGTextElement>(".chart__svg .pt__label, .chart__svg .pt__n")].map((t) => t.getBoundingClientRect());
      let overlaps = 0;
      for (let i = 0; i < lines.length; i++)
        for (let j = i + 1; j < lines.length; j++) {
          const a = lines[i];
          const b = lines[j];
          if (a !== undefined && b !== undefined && a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 2 && b.top < a.bottom - 2) overlaps += 1;
        }
      const grid = [...document.querySelectorAll<SVGLineElement>(".chart__svg .axis__grid")].map((l) => l.getBoundingClientRect());
      const left = Math.min(...grid.map((g) => g.left));
      const outside = [...document.querySelectorAll(".chart__svg .pt__mark")].filter((m) => m.getBoundingClientRect().left + m.getBoundingClientRect().width / 2 < left - 1).length;
      return { overlaps, outside };
    });
    expect(found, model).toEqual({ overlaps: 0, outside: 0 });
  }
});

test("the oracle bars keep their text near the page's type size on a wide screen", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await serveData(page, "shipped");
  await page.goto("/?view=minimal#bench");
  await page.getByRole("button", { name: "Analytic bounds over the full benchmark" }).click();
  const mode = page.locator(".oracle__mode").nth(0);
  await expect(mode).toBeVisible();
  const height = await mode.evaluate((el) => el.getBoundingClientRect().height);
  expect(height, "height in px of a mode name beside the oracle bars").toBeLessThanOrEqual(20);
});
