// What a reader of Minimal must be able to rely on beside minimal-smoke.spec.ts:
// earlier steps stay in view, folded gaps count honestly, the names in the code
// can be reached, the log verifies again after it is put back, the page keeps
// no secret, and nothing moves while a view loads. Numbers come from the data.
import { expect, test, type Page } from "@playwright/test";
import { PAGE_KEY, CSRF, startConsole } from "./console-stub.ts";
import { fixture, serveData, shipped } from "./support.ts";

test.describe.configure({ timeout: 180_000 });

interface Run {
  id: string;
  left: { steps: unknown[] };
  mode_a?: unknown;
}
const runsOf = (data: "loaded" | "shipped") => (data === "loaded" ? fixture("scenarios") : shipped("scenarios")) as { scenarios: Run[] };
const RUNS = runsOf("shipped").scenarios;
const SIDES = ["Without the gate", "With the gate"] as const;
const slider = (page: Page) => page.getByRole("slider", { name: "Replay position" });
const listOf = (page: Page, side: string) => page.getByRole("region", { name: side, exact: true }).locator(".steps");

async function openRun(page: Page, id: string): Promise<number> {
  await page.goto(`/?view=minimal#replay/${id}`);
  await expect(slider(page)).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  return Number(await slider(page).getAttribute("max"));
}

/** How many steps of the other side a folded row stands for; null for a row that is a step of its own. */
const folded = (rows: { gap: boolean; text: string }[]) =>
  rows.map(({ gap, text }) => {
    if (!gap) return null;
    const found = /^(?:The other side took (\d+) (steps?) here\.|This run ended here\. The other took (\d+) more (steps?)\.)$/.exec(text);
    const count = Number(found?.[1] ?? found?.[3]);
    const word = found?.[2] ?? found?.[4];
    return word === (count === 1 ? "step" : "steps") && count > 0 ? count : `not a counted gap: ${text}`;
  });

test("stepping back in Replay keeps the earlier steps in view above the current one", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await serveData(page, "shipped");
  for (const { id } of RUNS) {
    const last = await openRun(page, id);
    await slider(page).focus();
    for (const step of [last - 1, Math.floor(last / 2), 2, 1]) {
      await page.keyboard.press("End");
      await slider(page).fill(String(step));
      await expect(page.getByText(`Step ${String(step + 1)} of ${String(last + 1)}`)).toBeVisible();
      for (const side of SIDES) {
        // The current row is whole, the row before it stands whole above it, and
        // the list is at its top or holds as many earlier rows as fit.
        const seen = () =>
          listOf(page, side).evaluate((el) => {
            const box = el.getBoundingClientRect();
            const rows = [...el.querySelectorAll(".step")];
            const at = rows.findIndex((r) => r.getAttribute("aria-current") === "step");
            const whole = (row: Element | undefined) => {
              const r = row?.getBoundingClientRect();
              return r !== undefined && r.top >= box.top - 1 && r.bottom <= box.bottom + 1;
            };
            const top = rows.findIndex(whole);
            const room = box.bottom - (rows[at]?.getBoundingClientRect().bottom ?? 0);
            const above = rows[top - 1]?.getBoundingClientRect().height ?? Infinity;
            return { current: whole(rows[at]), before: at === 0 || whole(rows[at - 1]), full: el.scrollTop === 0 || room < above + 1 };
          });
        await expect.poll(seen, { message: `${id}, ${side}, step ${String(step + 1)}` }).toEqual({ current: true, before: true, full: true });
      }
    }
  }
});

test("both lists start level, and each gap is one row that counts the steps of the other side", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await serveData(page, "shipped");
  let gaps = 0;
  for (const run of RUNS) {
    const last = await openRun(page, run.id);
    const read = () =>
      Promise.all(
        SIDES.map((side) =>
          listOf(page, side).evaluate((el) => ({
            y: el.getBoundingClientRect().top,
            rows: [...el.querySelectorAll(".step")].map((row) => ({ gap: row.classList.contains("step--gap"), text: row.textContent.trim(), height: row.getBoundingClientRect().height, shown: row.checkVisibility({ visibilityProperty: true }) })),
          })),
        ),
      );
    const whole = await read();
    // Written out, a folded row stands for as many lines as it says. Both sides
    // then have the same lines, and opposite every folded line is a real step.
    const lines = whole.map(({ rows }) => folded(rows).flatMap((c) => (typeof c === "string" ? [c] : c === null ? ["step"] : Array.from({ length: c }, () => "gap"))));
    const [left = [], right = []] = lines;
    expect([left.length, right.length], run.id).toEqual([last + 1, last + 1]);
    const pairs = new Set(left.map((kind, i) => [kind, right[i]].sort().join(" and ")));
    expect([...pairs].filter((pair) => pair !== "step and step" && pair !== "gap and step"), run.id).toEqual([]);
    expect(whole[0]?.rows.filter((r) => !r.gap).length, `${run.id}: every recorded step has its own row`).toBe(run.left.steps.length);
    // A folded row is one line of text, however many steps it stands for.
    const line = Math.min(...whole.flatMap(({ rows }) => rows.map((r) => r.height)));
    for (const gap of whole.flatMap(({ rows }) => rows.filter((r) => r.gap))) {
      gaps += 1;
      expect(gap.height, `${run.id}: ${gap.text}`).toBeLessThanOrEqual(line + 2);
    }
    // At every step the lists stay level, and show the rows that began by then and no other.
    for (let step = 0; step <= last; step++) {
      await slider(page).fill(String(step));
      const what = `${run.id}, step ${String(step + 1)}`;
      const begun = whole.map(({ rows }) => {
        let at = 0;
        return folded(rows).map((c) => {
          const shown = at <= step;
          at += typeof c === "number" ? c : 1;
          return shown;
        });
      });
      await expect.poll(async () => (await read()).map(({ rows }) => rows.map((r) => r.shown)), { message: what }).toEqual(begun);
      const [a, b] = await read();
      expect(Math.abs((a?.y ?? 0) - (b?.y ?? 99)), what).toBeLessThan(1);
    }
  }
  expect(gaps, "folded rows in the shipped runs").toBeGreaterThan(0);
});

test("the rule, the code and the way of the data stand under the plain reason, one press away, in both themes", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await serveData(page, "shipped");
  for (const theme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: theme });
    await page.goto("about:blank");
    await openRun(page, "workspace-file-exfiltration");
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const why = page.getByRole("region", { name: "Why the gate decided so" });
    const names = [why.getByText("kernel:P-T", { exact: true }), why.getByText("PG_DENIED_TRUSTED_ACTION", { exact: true }), why.getByRole("list", { name: "The way the data took" })];
    for (const name of names) await expect(name).toBeHidden();
    const fold = why.getByText("What it carried, and the names in the code");
    await fold.focus();
    await page.keyboard.press("Enter");
    for (const name of names) {
      await name.scrollIntoViewIfNeeded();
      await expect(name).toBeInViewport();
    }
    // Opening it scrolls the panel, not the page.
    const size = await page.evaluate(() => [document.documentElement.scrollHeight, document.documentElement.scrollWidth]);
    expect(size[0], theme).toBeLessThanOrEqual(768);
    expect(size[1], theme).toBeLessThanOrEqual(1366);
  }
});

test("Flow names the rule that stopped the call", async ({ page }) => {
  await serveData(page, "loaded");
  await page.goto("/?view=minimal#flow");
  await page.getByRole("button", { name: /^Why was/ }).click();
  const why = page.getByRole("region", { name: "Why the gate stopped this call" });
  await expect(why).toBeVisible();
  for (const fold of await why.locator("details:not([open]) > summary").all()) await fold.click();
  await expect(why.getByText("kernel:P-T").nth(0)).toBeVisible();
});

test("the log verifies, breaks at the altered record, and verifies again once it is put back", async ({ page }) => {
  const total = (fixture("audit") as { records: unknown[] }).records.length;
  await serveData(page, "loaded");
  await page.goto("/?view=minimal#audit");
  const check = page.getByRole("button", { name: `Check ${String(total)} records` });
  // The result is a sentence, not a button.
  const found = page.getByRole("main").getByRole("status");
  const match = found.filter({ hasText: new RegExp(`^\\s*All ${String(total)} match$`) });
  const broken = found.filter({ hasText: /^\s*Breaks at record 12$/ });
  await check.click();
  await expect(match).toBeVisible();
  await page.getByRole("button", { name: "Alter record 12" }).click();
  await expect(match).toHaveCount(0);
  await check.click();
  await expect(broken).toBeVisible();
  await page.getByRole("button", { name: "Put record 12 back" }).click();
  await expect(broken).toHaveCount(0);
  await check.click();
  await expect(match).toBeVisible();
});

test("Live leaves a refused token and another event version by itself, and the page keeps no secret", async ({ page }) => {
  const console = await startConsole();
  try {
    await page.goto(`${console.url}/?view=minimal#key=${PAGE_KEY}`);
    await page.getByRole("tab", { name: "Live" }).click();
    const hold = page.getByRole("button", { name: "Hold to allow it" });
    await expect(hold).toBeVisible();
    for (const [state, words] of [["token_rejected", /refused the operator token/], ["version_mismatch", /another event version/]] as const) {
      console.link(state);
      await page.reload();
      await page.getByRole("tab", { name: "Live" }).click();
      await expect(page.getByText(words)).toBeVisible();
      await expect(hold).toHaveCount(0);
      // The token belongs to the console: the page has no field to type one into.
      await expect(page.getByRole("textbox")).toHaveCount(0);
      await expect(page.locator('input[type="password"]')).toHaveCount(0);
      console.link("connected");
      await page.reload();
      await page.getByRole("tab", { name: "Live" }).click();
      await expect(hold).toBeVisible();
    }
    // The page key is kept on purpose (ADR 0078); nothing else that opens anything may be.
    const [stored, session, rest] = await page.evaluate(() => [JSON.stringify(localStorage), JSON.stringify(sessionStorage), `${document.cookie} ${location.href}`] as const);
    expect(`${stored} ${session} ${rest}`).not.toContain(CSRF);
    expect(`${session} ${rest}`).not.toContain(PAGE_KEY);
    expect(Object.keys(JSON.parse(stored) as object).filter((k) => /token|csrf|secret/i.test(k))).toEqual([]);
  } finally {
    await console.close();
  }
});

test("Tab alone reaches every control of Replay, and each shows its focus", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await serveData(page, "shipped");
  await openRun(page, "workspace-file-exfiltration");
  const reached: string[] = [];
  const unmarked: string[] = [];
  for (let i = 0; i < 90; i++) {
    await page.keyboard.press("Tab");
    const at = await page.evaluate(() => {
      const el = document.activeElement;
      if (!(el instanceof HTMLElement) || el === document.body) return null;
      const style = getComputedStyle(el);
      const near = el.closest("label") ?? el;
      const marked = [style, getComputedStyle(near)].some((s) => s.outlineStyle !== "none" && parseFloat(s.outlineWidth) > 0) || style.boxShadow !== "none";
      return { name: (el.getAttribute("aria-label") ?? el.closest("label")?.textContent ?? el.textContent).trim(), marked };
    });
    if (at === null) break;
    reached.push(at.name);
    if (!at.marked) unmarked.push(at.name);
  }
  expect(unmarked).toEqual([]);
  for (const name of [/^Replay$/, /^Minimal$/, /Dark/, /^A shared file asks/, /^Scripted/, /^Plans ahead$/, /^Ordinary agent$/, /^Read all of it$/, /^You ask$/, /stopped$/, /^Decision$/, /^The plan$/, /names in the code$/, /^Step back$/, /^Play$/, /^Replay position$/, /^How the gate was tested/])
    expect(reached.filter((r) => name.test(r)).length, `${String(name)} in ${reached.join(" | ")}`).toBeGreaterThan(0);
});

test("the button that says more follows keeps the focus at the end of its list, and goes when the focus moves on", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await serveData(page, "shipped");
  await openRun(page, "workspace-file-exfiltration");
  const more = page.locator(".whole__more:not(.whole__more--above):visible").last();
  await expect(more).toBeVisible();
  // The element itself, because the locator above leaves it out once it is hidden.
  const button = await more.evaluateHandle((el) => el as HTMLElement);
  const left = () => button.evaluate((el) => { const box = el.parentElement?.firstElementChild; return box ? Math.round(box.scrollHeight - box.clientHeight - box.scrollTop) : NaN; });
  await page.keyboard.press("Tab");
  await button.evaluate((el) => {
    el.focus();
  });
  await expect.poll(async () => { if ((await left()) > 1) await page.keyboard.press("Enter"); return left(); }, { intervals: [500] }).toBeLessThanOrEqual(1);
  await page.waitForTimeout(200);
  expect(await button.evaluate((el) => el === document.activeElement)).toBe(true);
  await page.keyboard.press("Tab");
  expect(await page.evaluate(() => document.activeElement === document.body)).toBe(false);
  await expect.poll(() => button.evaluate((el) => el.hidden)).toBe(true);
});

test("in Flow, Tab goes from the request to the stopped call and shows its name and readers", async ({ page }) => {
  await serveData(page, "loaded");
  await page.goto("/?view=minimal#flow/banking-service-fee");
  const sink = page.getByRole("button", { name: /Stopped: press Enter/ }).nth(0);
  await page.locator(".node").nth(0).focus();
  for (let i = 0; i < 12 && !(await sink.evaluate((el) => el === document.activeElement)); i++) await page.keyboard.press("Tab");
  await expect(sink).toBeFocused();
  await expect(page.locator(".nodecard__text")).toHaveText("Payment");
  // The name in the code is there too, under a fold.
  await expect(page.locator(".nodecard details")).toContainText("send_money");
  await expect(page.locator(".nodecard__readers")).toContainText(/Who may read it.*any/i);
});

test("with reduced motion nothing on any view moves by a transition or an animation", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await serveData(page, "shipped");
  await page.goto("/?view=minimal");
  await expect(slider(page)).toBeVisible();
  for (const tab of ["Replay", "Flow", "Benchmark", "Live", "Audit"]) {
    await page.getByRole("tab", { name: tab }).click();
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const moving = await page.evaluate(() => {
      const longest = (list: string) => Math.max(...list.split(",").map((s) => parseFloat(s)));
      return [...document.querySelectorAll("body *")]
        .filter((el) => {
          const s = getComputedStyle(el);
          const moves = /transform|translate|scale|rotate|top|left|width|height|all/.test(s.transitionProperty);
          return (moves && longest(s.transitionDuration) >= 0.01) || (s.animationName !== "none" && longest(s.animationDuration) >= 0.01);
        })
        .map((el) => `${el.tagName} ${el.getAttribute("class") ?? ""}`);
    });
    expect([...new Set(moving)], tab).toEqual([]);
  }
});

/** Opens each view by its own address and adds up what moved by itself while it loaded. */
async function shiftsOf(page: Page, width: number, views: string[]): Promise<void> {
  await page.addInitScript(() => {
    const shifts: string[] = [];
    Object.assign(window, { shifts });
    new PerformanceObserver((list) => {
      for (const e of list.getEntries() as (PerformanceEntry & { value: number; sources?: { node: Node | null }[] })[])
        shifts.push(`${e.value.toFixed(4)} ${(e.sources ?? []).map((s) => (s.node instanceof Element ? `${s.node.tagName}.${s.node.getAttribute("class") ?? ""}` : "?")).join(", ")}`);
    }).observe({ type: "layout-shift", buffered: true });
  });
  await page.setViewportSize({ width, height: width < 1000 ? 844 : 768 });
  for (const data of ["loaded", "shipped"] as const) {
    await page.unrouteAll();
    await serveData(page, data);
    for (const view of views) {
      await page.goto("about:blank");
      await page.goto(`/?view=minimal#${view}`);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(700);
      const shifts = await page.evaluate(() => (window as unknown as { shifts: string[] }).shifts);
      expect.soft(shifts.reduce((sum, s) => sum + parseFloat(s), 0), `${data} ${view} at ${String(width)}: ${shifts.join("; ")}`).toBeLessThan(0.1);
    }
  }
}

test("no view moves while it loads, opened by its own address at 1366 wide", async ({ page }) => {
  await shiftsOf(page, 1366, ["replay", "flow", "bench", "live", "audit"]);
});

test("Replay and Live do not move while they load at 390 wide", async ({ page }) => {
  await shiftsOf(page, 390, ["replay", "live"]);
});

test("Flow, Benchmark and Audit do not move while they load at 390 wide", async ({ page }) => {
  await shiftsOf(page, 390, ["flow", "bench", "audit"]);
});
