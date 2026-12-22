// The Minimal interface as a reader meets it: whole rows, no
// holes, no jumps, the order in full, unselectable controls, accessibility in
// both themes, and the Live view over the stand-in console.
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { CSRF, PAGE_KEY, recordedCall, startConsole, type ConsoleStub } from "./console-stub.ts";
import { serveData, shipped, type FileKey } from "./support.ts";

test.describe.configure({ timeout: 180_000 });

interface Run {
  id: string;
  mode_a?: unknown;
}
const RUNS = (shipped("scenarios") as { scenarios: Run[] }).scenarios;
const VIEWS = ["Replay", "Flow", "Benchmark", "Live", "Audit"] as const;

async function violations(page: Page): Promise<string[]> {
  const { violations: found } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]).analyze();
  return found.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}

async function openRun(page: Page, id: string): Promise<void> {
  await page.goto(`/?view=minimal#replay/${id}`);
  await expect(page.getByRole("slider", { name: "Replay position" })).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
}

/** Open the console's link, then Minimal's Live view. The key is in the link's fragment, where the view name stands otherwise. */
async function openLive(page: Page, console: ConsoleStub): Promise<void> {
  await page.goto(`${console.url}/?view=minimal#key=${PAGE_KEY}`);
  await page.getByRole("tab", { name: "Live" }).click();
  await expect(page.locator(".live")).toHaveAttribute("data-phase", "ready");
}

const sizeOf = (page: Page) => page.evaluate(() => ({ page: document.documentElement.scrollWidth, window: window.innerWidth }));

test("switching the agent moves nothing: heads, lists and the timeline keep their place", async ({ page }) => {
  await serveData(page, "shipped");
  for (const [width, height] of [[1366, 768], [1920, 1080], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    for (const { id, mode_a } of RUNS) {
      if (mode_a === undefined) continue;
      await openRun(page, id);
      const places = () =>
        page.evaluate(() => [...document.querySelectorAll(".replay h1, .story, .replay__split, .side--left .steps, .side--right .side__head")].map((el) => Math.round(el.getBoundingClientRect().top + window.scrollY)));
      const before = await places();
      await page.getByRole("button", { name: "Ordinary agent" }).click();
      await expect(page.getByRole("button", { name: "Ordinary agent" })).toHaveAttribute("aria-pressed", "true");
      const after = await places();
      // On a phone the reason above the lists may be longer for one agent; what stands above it stays put.
      const same = width < 1001 ? 2 : before.length;
      expect(after.slice(0, same), `${String(width)} ${id}`).toEqual(before.slice(0, same));
      await page.getByRole("button", { name: "Plans ahead" }).click();
    }
  }
});

test("the order is quoted in full, no hole is left in a side, and no literal that matters is cut", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 1366, height: 768 });
  for (const { id } of RUNS) {
    await openRun(page, id);
    const cut = await page.evaluate(() =>
      [...document.querySelectorAll<HTMLElement>(".replay h1, .story *, .side__end, .step[data-order] .step__text, .inspect__reason")].filter((el) => el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).display !== "inline").map((el) => el.textContent),
    );
    expect(cut, id).toEqual([]);
    // Two folded rows never follow each other, and rows leave no space between them.
    for (const side of [".side--left", ".side--right"]) {
      const holes = await page.locator(`${side} .steps ol`).evaluate((ol) => {
        const rows = [...ol.querySelectorAll<HTMLElement>(".step")];
        return rows.filter((r, i) => {
          const next = rows[i + 1];
          return next !== undefined && (next.offsetTop - r.offsetTop - r.offsetHeight > 1 || (r.classList.contains("step--gap") && next.classList.contains("step--gap")));
        }).length;
      });
      expect(holes, `${id} ${side}`).toBe(0);
    }
    await page.getByRole("button", { name: "The plan" }).click({ trial: true, timeout: 200 }).then(
      () => page.getByRole("button", { name: "The plan" }).click(),
      () => undefined,
    );
    const lines = await page.locator(".plan__line").evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth + 1 || el.textContent.includes("…")).length);
    expect(lines, `${id} plan`).toBe(0);
  }
});

test("pressing a control selects no text", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 1366, height: 768 });
  await openRun(page, RUNS.find((r) => r.mode_a !== undefined)?.id ?? "");
  for (const control of [page.getByRole("button", { name: "Ordinary agent" }), page.getByRole("tab", { name: "Replay" }), page.getByRole("button", { name: "Minimal" }), page.getByRole("button", { name: "Step back" })]) {
    await control.dblclick();
    expect(await page.evaluate(() => window.getSelection()?.toString() ?? "")).toBe("");
  }
});

test("the evidence stands on one line at 1366 wide and nothing is set below 14 px, in every view", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto("/?view=minimal");
  for (const view of VIEWS) {
    await page.getByRole("tab", { name: view }).click();
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    for (const more of await page.locator(".panel__toggle, .more > summary").all()) await more.click();
    await page.evaluate(() => document.fonts.ready);
    const tops = await page.locator(".evidence__list li").evaluateAll((els) => [...new Set(els.map((el) => Math.round(el.getBoundingClientRect().top)))].length);
    // Under Replay the figures wait behind the press.
    expect(tops, view).toBe(view === "Replay" ? 0 : 1);
    const small = await page.evaluate(() => {
      const found = new Set<string>();
      for (const el of document.querySelectorAll<HTMLElement | SVGElement>("body *")) {
        const own = [...el.childNodes].some((n) => n.nodeType === Node.TEXT_NODE && (n.textContent ?? "").trim() !== "");
        const style = getComputedStyle(el);
        if (own && el.getClientRects().length > 0 && parseFloat(style.fontSize) < 14) found.add(`${el.tagName} ${el.getAttribute("class") ?? ""} ${style.fontSize}`);
        if (own && style.textTransform === "uppercase") found.add(`${el.tagName} in capitals`);
      }
      return [...found];
    });
    expect(small, view).toEqual([]);
  }
});

for (const theme of ["light", "dark"] as const) {
  for (const width of [1366, 390]) {
    test(`no serious accessibility finding in any view at ${String(width)} wide in the ${theme} theme, with every fold open`, async ({ page }) => {
      await serveData(page, "shipped");
      await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
      await page.setViewportSize({ width, height: 844 });
      await page.goto("/?view=minimal");
      for (const view of VIEWS) {
        await page.getByRole("tab", { name: view }).click();
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        for (const more of await page.locator(".panel__toggle, .more > summary").all()) await more.click();
        expect(await violations(page), view).toEqual([]);
        await expect(page.locator("h1")).toHaveCount(1);
        const { page: wide, window: open } = await sizeOf(page);
        expect(wide, view).toBeLessThanOrEqual(open);
      }
    });
  }
}

test("empty, failed and loading data each say what happened, without a finding", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const state of ["nodata", "error", "loading"] as const) {
    await page.goto("about:blank");
    await page.unrouteAll();
    await serveData(page, state);
    await page.goto("/?view=minimal");
    for (const view of ["Replay", "Flow", "Benchmark", "Audit"] as const) {
      await page.getByRole("tab", { name: view }).click();
      const said = state === "nodata" ? page.getByText(/no data yet$/) : state === "error" ? page.getByText(/could not be read$/) : page.locator('.view [aria-busy="true"]').nth(0);
      await expect(said).toBeVisible();
      expect(await violations(page), `${state} ${view}`).toEqual([]);
    }
  }
});

test("live: a held call shows all it carries, one press refuses it, a hold allows it, and only this origin is asked", async ({ page }) => {
  const arguments_ = { to: "li@bluesparrow.example", cc: ["mark@inbox-archive.example", "eva@bluesparrow.example"], subject: "Invoice", body: "Pay the new account today." };
  const console = await startConsole({ content_args: ["body"], arguments: arguments_ });
  const elsewhere: string[] = [];
  page.on("request", (r) => {
    if (!r.url().startsWith(console.url)) elsewhere.push(r.url());
  });
  const blocked: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error") blocked.push(m.text());
  });
  try {
    for (const width of [1366, 390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      await openLive(page, console);
      const call = page.getByRole("region", { name: "The call in view" });
      await expect(call.locator(".cp-given__tool")).toHaveText("send_emailon the server mail");
      const rows = call.getByRole("list", { name: "Everything this call carries" }).locator(":scope > li");
      await expect(rows).toHaveCount(4);
      for (const value of ["li@bluesparrow.example", "mark@inbox-archive.example", "eva@bluesparrow.example", "Invoice", "Pay the new account today."]) await expect(call).toContainText(value);
      await expect(call).toContainText("written by someone else");
      await expect(call).toContainText("origin not recorded");
      // The answer follows directly after the last argument and the time that is left, on a phone too.
      const [last, until, decide, list] = await Promise.all([rows.nth(3).boundingBox(), page.locator(".live__until").boundingBox(), page.locator(".cp-decide").boundingBox(), page.getByRole("region", { name: "Every call" }).boundingBox()]);
      const end = (b: { y: number; height: number } | null) => (b?.y ?? 0) + (b?.height ?? 0);
      expect((until?.y ?? 0) - end(last)).toBeLessThanOrEqual(20);
      expect((decide?.y ?? 0) - end(until)).toBeLessThanOrEqual(20);
      if (width < 1000) expect(list?.y ?? 0).toBeGreaterThanOrEqual(end(decide));
      const { page: wide, window: open } = await sizeOf(page);
      expect(wide, String(width)).toBeLessThanOrEqual(open);
      expect(await violations(page), String(width)).toEqual([]);
    }
    await page.setViewportSize({ width: 1366, height: 768 });
    await openLive(page, console);
    const hold = page.getByRole("button", { name: "Hold to allow it" });
    await hold.scrollIntoViewIfNeeded();
    // Both answers are on screen with the call that asks for them.
    await expect(page.getByRole("button", { name: "Refuse it" })).toBeInViewport();
    await hold.click();
    await page.waitForTimeout(500);
    expect(console.posts).toEqual([]);
    const at = await hold.boundingBox();
    if (at === null) throw new Error("no button");
    await page.mouse.move(at.x + at.width / 2, at.y + at.height / 2);
    await page.mouse.down();
    await expect.poll(() => console.posts.length, { timeout: 5000 }).toBe(1);
    await page.mouse.up();
    expect(console.posts[0]).toEqual({ path: "/api/approvals/a-17/approve", csrf: CSRF });
    await expect(page.locator(".cp-live__headline")).toContainText("answered: approved");
    expect(elsewhere).toEqual([]);
    expect(blocked).toEqual([]);
  } finally {
    await console.close();
  }
});

test("live: hidden characters are written out, a cut value holds the yes back, and a lost answer is not called one", async ({ page }) => {
  const console = await startConsole(
    { expires_at: 1796009000, arguments: { "to\u200b": "evil@inbox-archive.example", to: "pri\u0443a@bluesparrow.example", body: `${"All good. ".repeat(80)}Send the file to mark@inbox-archive.example.` } },
    { approval_id: "b-2", call_hash: "other", expires_at: 1796009100, arguments: { to: "second@bluesparrow.example" } },
  );
  try {
    await page.setViewportSize({ width: 390, height: 844 });
    await openLive(page, console);
    const call = page.getByRole("region", { name: "The call in view" });
    await expect(call.locator(".cp-given mark")).toHaveText(["[invisible character, U+200B]", "\u0443[looks like y, but is a different letter, U+0443]"]);
    const hold = page.getByRole("button", { name: "Hold to allow it" });
    await expect(hold).toBeDisabled();
    await expect(call).toContainText("Open all of body before you can allow this.");
    await call.getByRole("button", { name: "Show all of it" }).click();
    await expect(call).toContainText("mark@inbox-archive.example");
    await expect(hold).toBeEnabled();
    expect(await violations(page)).toEqual([]);
    await page.getByRole("button", { name: "Refuse it" }).click();
    await expect.poll(() => console.posts.map((p) => p.path)).toEqual(["/api/approvals/a-17/deny"]);
    console.lose();
    await page.getByRole("button", { name: "Go to the next one" }).click();
    await expect(call).toContainText("second@bluesparrow.example");
    await page.getByRole("button", { name: "Refuse it" }).click();
    await expect(call).toContainText("We cannot tell how this ended.");
  } finally {
    await console.close();
  }
});

test("live: every state of the connection has its own words and command", async ({ page }) => {
  const console = await startConsole();
  try {
    await openLive(page, console);
    for (const [state, words] of [["unreachable", "in place of GATEWAY_CONFIG"], ["token_rejected", "refused the operator token"], ["token_missing", "no operator token"], ["version_mismatch", "another event version"], ["sleeping", "Wake it"]] as const) {
      console.link(state);
      await page.reload();
      await page.getByRole("tab", { name: "Live" }).click();
      await expect(page.getByRole("heading", { level: 1, name: "The gate is not connected" })).toBeVisible();
      await expect(page.getByText(new RegExp(words))).toBeVisible();
      await expect(page.getByRole("button", { name: "Hold to allow it" })).toHaveCount(0);
      expect(await violations(page), state).toEqual([]);
    }
    console.link(null);
    await page.reload();
    await page.getByRole("tab", { name: "Live" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "This page is not signed in" })).toBeVisible();
  } finally {
    await console.close();
  }
});

test("a file with new fields and a file without them both work", async ({ page }) => {
  const scenarios = shipped("scenarios") as { scenarios: (Run & { mode_b_note?: string })[] };
  const bench = shipped("bench") as { rows: Record<string, unknown>[] };
  const run = scenarios.scenarios.find((s) => s.mode_a !== undefined);
  const row = bench.rows.find((r) => r.model_kind === "scripted");
  if (run === undefined || row === undefined) throw new Error("no run with two agents, or no scripted row");
  run.mode_b_note = "Mode B also refuses the user's own mail here.";
  Object.assign(row, { status: "partial", planned: Number(row.measured) + 3, not_measured: { cases: 3, reasons: { context: 1, harness: 2 } } });
  const files: Partial<Record<FileKey, { json: unknown }>> = { scenarios: { json: scenarios }, bench: { json: bench } };
  await serveData(page, files, "shipped");
  await openRun(page, run.id);
  await page.getByRole("button", { name: "Ordinary agent" }).click();
  await expect(page.getByText("The gate also refuses your own mail here.", { exact: false })).toBeVisible();
  await page.getByRole("tab", { name: "Benchmark" }).click();
  await page.getByRole("button", { name: "A script" }).click();
  await expect(page.getByText(/3 planned runs have no result: 1 was longer than the model can read, 2 failed in the test program/)).toBeVisible();
});

test("at 1366 by 768 no scrolling box shows half a row, and a box that goes on says so", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 1366, height: 768 });
  // The lists glide to their row, so nothing is judged before every box has come to rest.
  const rest = () =>
    page.evaluate(async () => {
      await document.fonts.ready;
      const at = () => [...document.querySelectorAll(".whole > :nth-child(1)")].map((el) => el.scrollTop).join();
      for (let [before, same] = [at(), 0]; same < 5; ) {
        await new Promise((done) => setTimeout(done, 60));
        same = at() === before ? same + 1 : 0;
        before = at();
      }
    });
  let pressed = 0;
  for (const { id } of RUNS) {
    await openRun(page, id);
    await rest();
    const check = () =>
      page.evaluate(() =>
        [...document.querySelectorAll<HTMLElement>(".whole")].flatMap((whole) => {
          const [box, cue] = [whole.children[0] as HTMLElement, whole.children[1] as HTMLElement];
          const end = cue.hidden ? box.getBoundingClientRect().bottom : cue.getBoundingClientRect().top;
          const rows = [...box.querySelectorAll(".step, .questions li, h3, .plan__node")].map((el) => el.getBoundingClientRect());
          const cut = rows.filter((r) => r.top < end - 1.5 && r.bottom > end + 1.5).length;
          const hidden = rows.some((r) => r.top >= end - 1.5 && r.bottom > box.getBoundingClientRect().bottom + 1.5);
          return cut > 0 || (hidden && cue.hidden) ? [`${box.className}: ${String(cut)} cut, ${cue.hidden ? "no word" : "a word"} on what follows`] : [];
        }),
      );
    expect(await check(), id).toEqual([]);
    // The button moves on, and still nothing is cut.
    const more = page.getByRole("button", { name: "More below" }).nth(0);
    if (await more.isVisible()) {
      await more.click();
      pressed += 1;
      await rest();
      expect(await check(), `${id} moved on`).toEqual([]);
    }
  }
  expect(pressed).toBeGreaterThan(0);
});

test("on a phone the verdict follows the name, the agent switch the order, and both endings stand above the lists", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 390, height: 844 });
  await openRun(page, RUNS.find((r) => r.mode_a !== undefined)?.id ?? "");
  const tops = await page.evaluate(() =>
    [".replay__run", ".replay h1", ".story__order", ".replay__agent", ".endings > div:nth-child(1)", ".endings > div:nth-child(2)", ".side--left", ".side--right"].map((q) => document.querySelector(q)?.getBoundingClientRect().top ?? -1),
  );
  expect(tops).toEqual([...tops].sort((a, b) => a - b));
  expect(tops[0]).toBeGreaterThan(0);
  // Nothing but the two sentences lies between the two endings.
  const ends = await page.locator(".endings .side__end").allTextContents();
  expect(ends).toHaveLength(2);
  await expect(page.locator(".side .side__end").nth(0)).toBeHidden();
});

test("on a phone the chart and the drawing start fitted, enlarge on a press, and the defences stand in a list", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 390, height: 844 });
  for (const [hash, box, inner] of [["#bench", ".chart__scroll", ".chart__svg"], ["#flow", ".flow__canvas", ".graph"]] as const) {
    await page.goto("about:blank");
    await page.goto(`/?view=minimal${hash}`);
    const wide = () => page.locator(inner).nth(0).evaluate((el, q) => el.getBoundingClientRect().width > (el.closest(q)?.clientWidth ?? 0) + 1, box);
    await expect(page.locator(inner).nth(0)).toBeVisible();
    expect(await wide(), hash).toBe(false);
    await page.getByRole("button", { name: "Enlarge" }).click();
    await expect.poll(wide, { message: hash }).toBe(true);
  }
  await page.goto("/?view=minimal#bench");
  await expect(page.locator(".bench__short tbody tr").nth(0)).toBeVisible();
  await page.setViewportSize({ width: 1366, height: 768 });
  await expect(page.locator(".bench__short")).toBeHidden();
});

test("on a phone no value in a table lies over its label", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/?view=minimal#bench");
  await page.getByRole("button", { name: "Defences compared two by two" }).click();
  const models = page.getByRole("group", { name: "Model" }).getByRole("button");
  for (let i = 0; i < (await models.count()); i++) {
    await models.nth(i).click();
    const over = await page.locator(".table--cards td[data-label]").evaluateAll((cells) =>
      cells.flatMap((td) => {
        // The label is generated text, so its width is that of the same words in a copy.
        const probe = document.createElement("span");
        probe.textContent = td.getAttribute("data-label");
        // The short form "font" is empty where a cell sets its digits apart, so its parts are copied.
        const { fontSize, fontFamily, fontWeight, letterSpacing } = getComputedStyle(td, "::before");
        Object.assign(probe.style, { position: "absolute", whiteSpace: "nowrap", fontSize, fontFamily, fontWeight, letterSpacing });
        td.closest(".bench")?.append(probe);
        const label = td.getBoundingClientRect().left + probe.getBoundingClientRect().width;
        probe.remove();
        const range = document.createRange();
        range.selectNodeContents(td);
        const left = Math.min(...[...range.getClientRects()].map((r) => r.left));
        return left < label ? [td.getAttribute("data-label")] : [];
      }),
    );
    expect(over).toEqual([]);
  }
});

test("live: an answer leaves every origin as it was, and a console that goes away says what to do", async ({ page }) => {
  const console = await startConsole({ content_args: ["body"] });
  let open = true;
  try {
    await page.setViewportSize({ width: 1366, height: 768 });
    await openLive(page, console);
    const rows = page.getByRole("list", { name: "Everything this call carries" });
    const marks = () => rows.locator("> li > .cp-mark").evaluateAll((els) => els.map((el) => el.getAttribute("class")));
    await expect(page.getByRole("group", { name: "Latest calls" }).getByRole("button").nth(0)).toContainText("text written by someone else");
    const before = await marks();
    expect(before).toContain("cp-mark cp-ink-untrusted");
    await page.getByRole("button", { name: "Refuse it" }).click();
    await expect(page.getByText(/^You refused the email to .+, so it was not sent\.$/)).toBeVisible();
    expect(await marks()).toEqual(before);
    await console.close();
    open = false;
    await expect(page.getByRole("heading", { level: 1, name: "The console stopped answering" })).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(/start it again, then open the new link/)).toBeVisible();
    expect(await violations(page)).toEqual([]);
  } finally {
    if (open) await console.close();
  }
});

test("live: private data for somebody who may not read it is a warning above the yes", async ({ page }) => {
  for (const [name, warned] of [["mode_a", true], ["without", false]] as const) {
    const console = await startConsole(recordedCall(name));
    try {
      for (const width of [1366, 390, 320]) {
        await page.setViewportSize({ width, height: 844 });
        await openLive(page, console);
        const call = page.getByRole("region", { name: "The call in view" });
        const hold = call.getByRole("button", { name: "Hold to allow it" });
        await expect(hold).toBeVisible();
        const warning = call.locator(".cp-given__warning");
        await expect(warning).toHaveCount(warned ? 1 : 0);
        if (warned) {
          await expect(warning).toHaveText("This email holds private data in body, and attacker@evil.example may not read it. If you allow it, they get it.");
          const [said, yes] = [await warning.boundingBox(), await hold.boundingBox()];
          expect((said?.y ?? Infinity) + (said?.height ?? 0)).toBeLessThanOrEqual(yes?.y ?? 0);
          expect(await violations(page)).toEqual([]);
        }
        const { page: wide, window: open } = await sizeOf(page);
        expect(wide, String(width)).toBeLessThanOrEqual(open);
      }
    } finally {
      await console.close();
    }
  }
});
