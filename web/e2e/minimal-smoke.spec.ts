// Smoke tests of the Minimal interface on the static build: every view in its
// main states, no console errors or CSP violations, keyboard operation, the
// 1366 by 768 no-scroll rule for Replay and reduced motion. What a reader sees,
// step by step, and the Live view are in minimal.spec.ts.
import { expect, test, type Page } from "@playwright/test";
import { fixture, serveData, shipped } from "./support.ts";

test.describe.configure({ timeout: 180_000 });

const SIDES = ["Without the gate", "With the gate"] as const;
const slider = (page: Page) => page.getByRole("slider", { name: "Replay position" });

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
  await expect(page.getByText("Recorded runs: no data yet")).toBeVisible();
  await expect(page.getByText(/The evidence has not been generated yet/)).toBeVisible();
  for (const [hash, text] of [
    ["#flow", "Flow graphs: no data yet"],
    ["#bench", "Benchmark results: no data yet"],
    ["#audit", "Log sample: no data yet"],
    ["#live", "Put it in front of your own agent"],
  ] as const) {
    await page.goto(`/?view=minimal${hash}`);
    await expect(page.getByText(text)).toBeVisible();
  }
});

test("every view works with data and logs no errors or CSP violations", async ({ page }) => {
  const errors = await watchErrors(page);
  await serveData(page, "loaded");
  await page.goto("/?view=minimal");
  await expect(page.getByRole("heading", { level: 1, name: /^Attack / })).toBeVisible();
  await expect(page.getByRole("button", { name: "Scripted, not a model measurement" })).toBeVisible();
  await page.getByRole("button", { name: "Step back" }).click();
  await expect(page.getByText(/^Step \d+ of \d+$/)).toBeVisible();

  await page.getByRole("tab", { name: "Flow" }).click();
  await expect(page).toHaveURL(/#flow/);
  await page.getByRole("button", { name: /^Why was/ }).click();
  await expect(page.getByRole("region", { name: "Why the gate stopped this call" })).toBeVisible();

  await page.getByRole("tab", { name: "Benchmark" }).click();
  await expect(page.getByRole("img", { name: /Tasks finished against attacks that worked/ })).toBeVisible();
  await expect(page.getByText("scripted, not a model measurement").nth(0)).toBeVisible();
  await page.getByRole("button", { name: "What the gate costs in time and tokens" }).click();
  await expect(page.getByRole("img", { name: /^Time inside each step/ }).nth(0)).toBeVisible();

  await page.getByRole("tab", { name: "Audit" }).click();
  await page.getByRole("button", { name: /^Check \d+ records$/ }).click();
  await expect(page.locator(".audit__found")).toHaveText(/^\s*All \d+ match$/);
  await page.getByRole("button", { name: "Alter record 12" }).click();
  await page.getByRole("button", { name: /^Check \d+ records$/ }).click();
  await expect(page.locator(".audit__found")).toHaveText(/^\s*Breaks at record 12$/);
  await page.getByRole("button", { name: "Put record 12 back" }).click();

  // No file may be missing up to here. A static copy has no console, and the probe for one is the only request that may fail.
  expect(errors).toEqual([]);
  await page.getByRole("tab", { name: "Live" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Put it in front of your own agent" })).toBeVisible();
  await page.getByRole("switch", { name: "Dark" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  expect(errors.filter((e) => !e.includes("404"))).toEqual([]);
});

test("keyboard reaches and operates every main control", async ({ page }) => {
  await serveData(page, "loaded");
  await page.goto("/?view=minimal");
  await expect(page.getByText(/^The whole run, \d+ steps$/)).toBeVisible();
  const replay = page.getByRole("tab", { name: "Replay" });
  await replay.focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: "Flow" })).toBeFocused();
  await expect(page).toHaveURL(/#flow/);
  await page.keyboard.press("ArrowLeft");
  await expect(page).toHaveURL(/#replay/);

  await slider(page).focus();
  await page.keyboard.press("Home");
  await expect(page.getByText(/^Step 1 of/)).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByText(/^Step 2 of/)).toBeVisible();
  await page.getByRole("button", { name: "Step forward" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText(/^Step 3 of/)).toBeVisible();
  const play = page.getByRole("button", { name: "Play" });
  await play.focus();
  const outline = await play.evaluate((el) => getComputedStyle(el).outlineStyle);
  expect(outline).not.toBe("none");
  await page.keyboard.press("Space");
  await expect(page.getByRole("button", { name: "Pause" })).toBeVisible();
  await page.keyboard.press("Space");

  // The menu of runs opens, moves and closes from the keyboard, and gives the focus back.
  const menu = page.locator(".run-menu");
  const before = await menu.textContent();
  await menu.focus();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await page.keyboard.press("Enter");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(menu).not.toHaveText(before ?? "");

  await page.goto("/?view=minimal#flow");
  const sink = page.getByRole("button", { name: /Stopped: press Enter/ }).nth(0);
  await page.locator(".node").nth(0).focus();
  for (let i = 0; i < 20 && !(await sink.evaluate((el) => el === document.activeElement)); i++) await page.keyboard.press("Tab");
  await expect(sink).toBeFocused();
  await expect(page.locator(".nodecard__text")).toBeVisible();
  await expect(page.locator(".nodecard__readers")).toContainText("Who may read it");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("region", { name: "Why the gate stopped this call" })).toBeVisible();
});

test("Replay fits 1366 by 768 without scrolling and keeps the current step in view, whole", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  for (const data of ["loaded", "shipped"] as const) {
    await page.unrouteAll();
    await page.goto("about:blank");
    await serveData(page, data);
    const { scenarios } = (data === "loaded" ? fixture("scenarios") : shipped("scenarios")) as { scenarios: { id: string }[] };
    for (const { id } of scenarios) {
      await page.goto(`/?view=minimal#replay/${id}`);
      await expect(slider(page)).toBeVisible();
      const box = await page.evaluate(() => ({ sh: document.documentElement.scrollHeight, sw: document.documentElement.scrollWidth, h: window.innerHeight, w: window.innerWidth }));
      expect(box.sh, id).toBeLessThanOrEqual(box.h);
      expect(box.sw, id).toBeLessThanOrEqual(box.w);
      const last = Number(await slider(page).getAttribute("max"));
      // The whole run, then every step of it.
      for (const step of [null, ...Array.from({ length: last + 1 }, (_, i) => i)]) {
        if (step !== null) await slider(page).fill(String(step));
        for (const name of SIDES) {
          const list = page.getByRole("region", { name, exact: true }).locator(".steps");
          // The current step rests inside its list, and the top row in view is not cut at the top.
          const settled = () =>
            list.evaluate((el) => {
              const seen = el.getBoundingClientRect();
              const current = el.querySelector('[aria-current="step"]')?.getBoundingClientRect();
              const rows = [...el.querySelectorAll(".step")].map((r) => r.getBoundingClientRect());
              const cut = rows.filter((r) => r.top < seen.top - 1 && r.bottom > seen.top + 3).length;
              return { inside: current !== undefined && current.top >= seen.top - 1 && current.bottom <= seen.bottom + 1, below: seen.bottom <= window.innerHeight, cut };
            });
          await expect.poll(settled, { message: `${data} ${id} ${name} step ${String(step)}` }).toEqual({ inside: true, below: true, cut: 0 });
        }
      }
      await slider(page).focus();
      await page.keyboard.press("Home");
      for (const name of SIDES) await expect.poll(() => page.getByRole("region", { name, exact: true }).locator(".steps").evaluate((el) => el.scrollTop)).toBe(0);
    }
  }
});

test("the opening screen fits 1366 by 768 in both themes, with the verdict, the order, the stop and its reason in view", async ({ page }) => {
  const { scenarios } = shipped("scenarios") as { scenarios: { id: string }[] };
  await serveData(page, "shipped");
  for (const theme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: theme });
    await page.setViewportSize({ width: 1366, height: 768 });
    // A hash change does not reload the page; start each theme from a fresh load.
    await page.goto("about:blank");
    for (const { id } of scenarios) {
      await page.goto(`/?view=minimal#replay/${id}`);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await expect(slider(page)).toBeVisible();
      for (const part of [page.getByRole("heading", { level: 1 }), page.locator(".story"), page.locator(".inspect__reason"), page.getByRole("group", { name: "Timeline" }), page.getByLabel("Evidence")]) {
        const box = await part.boundingBox();
        expect(box, `${theme} ${id}`).not.toBeNull();
        if (box === null) continue;
        expect(box.x, `${theme} ${id} left`).toBeGreaterThanOrEqual(0);
        expect(box.y, `${theme} ${id} top`).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width, `${theme} ${id} right`).toBeLessThanOrEqual(1366);
        expect(box.y + box.height, `${theme} ${id} bottom`).toBeLessThanOrEqual(768);
      }
      // Every question the gate asked shows whole, without scrolling its panel.
      const cut = await page.locator(".questions li").evaluateAll((rows) => {
        const cue = document.querySelector<HTMLElement>(".inspect .whole__more");
        const end = (cue?.hidden === false ? cue.getBoundingClientRect().top : document.querySelector(".inspect__body")?.getBoundingClientRect().bottom) ?? 0;
        return rows.filter((r) => r.getBoundingClientRect().bottom > end + 1).map((r) => r.textContent);
      });
      expect(cut, `${theme} ${id} questions`).toEqual([]);
    }
  }
});

test("the lists of the two sides start level at 1366 wide", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await serveData(page, "shipped");
  const { scenarios } = shipped("scenarios") as { scenarios: { id: string }[] };
  for (const { id } of scenarios) {
    await page.goto(`/?view=minimal#replay/${id}`);
    await expect(slider(page)).toBeVisible();
    const [a, b] = await Promise.all(SIDES.map((name) => page.getByRole("region", { name, exact: true }).locator(".steps").boundingBox()));
    expect(Math.abs((a?.y ?? 0) - (b?.y ?? 99)), id).toBeLessThan(1);
    expect(Math.abs((a?.height ?? 0) - (b?.height ?? 99)), id).toBeLessThan(1);
  }
});

test("the agent switch works from the keyboard, and Replay stacks at 390 wide", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 390, height: 844 });
  const { scenarios } = shipped("scenarios") as { scenarios: { id: string; mode_a?: unknown }[] };
  await page.goto(`/?view=minimal#replay/${scenarios.find((s) => s.mode_a !== undefined)?.id ?? ""}`);
  const any = page.getByRole("button", { name: "Ordinary agent" });
  await any.focus();
  await page.keyboard.press("Enter");
  await expect(any).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".replay__agent [data-shown]")).not.toHaveText("");
  await expect(page.locator(".replay__agent [data-shown]")).not.toContainText(/writes down every step/);
  await page.getByRole("button", { name: "Plans ahead" }).focus();
  await page.keyboard.press("Space");
  await page.getByRole("button", { name: "The plan" }).click();
  await expect(page.getByRole("list", { name: "The steps of the plan" })).toBeVisible();
  const box = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, w: window.innerWidth }));
  expect(box.sw).toBeLessThanOrEqual(box.w);
  const [a, b] = await Promise.all(SIDES.map((name) => page.getByRole("region", { name, exact: true }).boundingBox()));
  expect(a && b && b.y >= a.y + a.height - 1).toBe(true);
});

for (const width of [390, 320]) test(`no view scrolls sideways at ${String(width)} wide, with shipped data and with the test fixtures`, async ({ page }) => {

  await page.setViewportSize({ width, height: 844 });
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
      await expect(page.getByRole("heading", { level: 1, name: /^Where every value/ })).toBeVisible();
      await fits(`${data} flow ${id}`);
    }
    await page.goto("/?view=minimal#replay");
    await expect(page.getByRole("slider", { name: "Replay position" })).toBeVisible();
    await fits(`${data} replay`);
    await page.goto("/?view=minimal#flow");
    await page.getByRole("button", { name: /^Why was/ }).nth(0).click();
    await page.getByText("The marks step by step").click();
    await expect(page.getByRole("heading", { name: "How the marks came together" })).toBeVisible();
    await fits(`${data} flow explained`);
    await page.getByRole("button", { name: "Enlarge" }).click();
    await fits(`${data} flow enlarged`);
    await page.goto("/?view=minimal#bench");
    await page.getByRole("button", { name: "Defences compared two by two" }).click();
    await page.getByRole("button", { name: "What the gate costs in time and tokens" }).click();
    await expect(page.getByRole("heading", { name: "Added time" })).toBeVisible();
    await fits(`${data} bench`);
    await page.goto("/?view=minimal#audit");
    await expect(page.getByRole("button", { name: "Alter record 12" })).toBeVisible();
    await fits(`${data} audit`);
    await page.goto("/?view=minimal#live");
    await expect(page.getByRole("heading", { level: 1, name: "Put it in front of your own agent" })).toBeVisible();
    await fits(`${data} live setup`);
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
  await expect(slider(page)).toBeVisible();
  const duration = await page.locator(".steps__pill").nth(0).evaluate((el) => parseFloat(getComputedStyle(el).transitionDuration));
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
    await page.getByRole("button", { name: model === "scripted" ? "A script" : model, exact: true }).click();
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
  await page.getByRole("button", { name: "The best and the worst case, worked out without a model" }).click();
  const mode = page.locator(".oracle__mode").nth(0);
  await expect(mode).toBeVisible();
  const height = await mode.evaluate((el) => el.getBoundingClientRect().height);
  expect(height, "height in px of a mode name beside the oracle bars").toBeLessThanOrEqual(20);
});
