// The Checkpoint interface in a real browser: the gate by pointer, touch and
// keyboard, the lamp's alignment, every state, layout at the sizes the brief
// names, accessibility and the cost of a frame.
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { serveData } from "./support.ts";
import { CSRF, PAGE_KEY, recordedCall, startConsole } from "./console-stub.ts";

const LAMP = "Move the lamp";

// axe and a dozen page loads need longer than the default on a shared machine.
test.describe.configure({ timeout: 180_000 });

async function ready(page: Page, path = "/"): Promise<void> {
  await page.goto(path);
  await expect(page.locator(".cp-hero .gate-labels")).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
}

/** Distance between the top and the bottom sheet, in CSS pixels. */
const spread = (page: Page) =>
  page.evaluate(() => {
    const y = (i: number) => document.querySelector(`.cp-hero [data-sheet="${String(i)}"]`)?.getBoundingClientRect().top ?? 0;
    return y(6) - y(0);
  });

async function violations(page: Page): Promise<string[]> {
  const { violations: found } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]).analyze();
  return found.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}

test("no errors, no blocked styles, no layout shift, one h1", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" && !m.text().includes("404")) errors.push(m.text());
  });
  page.on("pageerror", (e) => errors.push(e.message));
  await page.addInitScript(() => {
    const shifts: number[] = [];
    Object.assign(window, { shifts });
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) shifts.push((e as PerformanceEntry & { value: number }).value);
    }).observe({ type: "layout-shift", buffered: true });
  });
  // On a tall window and on a phone the part below the opening screen begins inside the window.
  for (const [width, height] of [[390, 844], [1350, 940], [1366, 768]] as const) {
    await page.setViewportSize({ width, height });
    await page.goto("about:blank");
    await ready(page);
    await page.waitForTimeout(3000);
    const shift = await page.evaluate(() => (window as unknown as { shifts: number[] }).shifts.reduce((a, b) => a + b, 0));
    expect(shift, `${String(width)} px`).toBeLessThan(0.005);
  }
  await expect(page.locator("h1")).toHaveCount(1);
  await page.locator("#cp-evidence").scrollIntoViewIfNeeded();
  expect(errors).toEqual([]);
});

test("pointer: the stack opens where the pointer is and closes after it", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  await page.mouse.move(5, 700);
  await page.waitForTimeout(4500);
  const closed = await spread(page);
  const box = await page.locator(".cp-stage").boundingBox();
  if (box === null) throw new Error("no stage");
  await page.mouse.move(box.x + 250, box.y + box.height * 0.3, { steps: 6 });
  await expect.poll(() => spread(page)).toBeGreaterThan(closed + 100);
  await expect(page.getByText("The address: the review", { exact: true })).toBeVisible();
  await page.mouse.move(5, 5);
  await expect.poll(() => spread(page)).toBeLessThan(closed + 12);
});

test("keyboard: focus on a check opens the stack there, Enter tells what it decided, Escape returns", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  await page.waitForTimeout(4500);
  const closed = await spread(page);
  const label = page.getByRole("button", { name: /May it decide this/ });
  await label.focus();
  await expect.poll(() => spread(page)).toBeGreaterThan(closed + 100);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toContainText("so the email stopped here");
  await page.keyboard.press("Escape");
  await expect(label).toBeFocused();
});

test("keyboard: every control of the opening screen can be reached and shows its focus", async ({ page }) => {
  await ready(page);
  const reached: string[] = [];
  for (let i = 0; i < 24; i++) {
    await page.keyboard.press("Tab");
    const at = await page.evaluate(() => {
      const el = document.activeElement;
      return el === null ? null : { text: el.textContent.slice(0, 90), outline: getComputedStyle(el).outlineStyle };
    });
    if (at?.outline === "none") throw new Error(`no focus ring on ${at.text}`);
    reached.push(at?.text ?? "");
  }
  for (const words of ["Dark", "stopped", "Hold to send", "Is it the same tool", "Keep it open"]) expect(reached.join("|")).toContain(words);
});

test("choosing the trusted call keeps both calls' own words", async ({ page }) => {
  await ready(page);
  const rows = page.locator(".cp-calls .cp-call");
  const words = async () => (await rows.locator(".cp-call__word").allTextContents()).join("|");
  const before = await words();
  await rows.nth(0).click();
  await expect(page.locator("h1")).toContainText("so");
  await expect(rows.nth(0)).toHaveAttribute("aria-pressed", "true");
  expect(await words()).toBe(before);
  expect(before).toContain("stopped");
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test("a tap opens the stack and the page still scrolls from the gate", async ({ page }) => {
    await ready(page);
    const stage = page.locator(".cp-stage");
    await stage.scrollIntoViewIfNeeded();
    await page.waitForTimeout(4500);
    const closed = await spread(page);
    const box = await stage.boundingBox();
    if (box === null) throw new Error("no stage");
    await page.touchscreen.tap(box.x + 80, box.y + 200);
    await expect.poll(() => spread(page)).toBeGreaterThan(closed + 20);
    // A real swipe that begins on the gate, through the browser's own input.
    const start = await page.evaluate(() => window.scrollY);
    const cdp = await page.context().newCDPSession(page);
    const touch = (type: "touchStart" | "touchMove" | "touchEnd", y?: number) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: y === undefined ? [] : [{ x: box.x + 90, y }] });
    const from = Math.min(700, box.y + 400);
    await touch("touchStart", from);
    for (let i = 1; i <= 15; i++) await touch("touchMove", from - i * 20);
    await touch("touchEnd");
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(start + 200);
  });

  test("nothing is wider than the screen, in every section and state", async ({ page }) => {
    await ready(page);
    // The records load when the reader comes near them.
    await page.locator("#cp-log").scrollIntoViewIfNeeded();
    await page.getByText(/^Alter record/).click();
    await page.getByLabel("Search the log").nth(0).click();
    const wide = await page.evaluate(() => {
      const out = [...document.querySelectorAll(".cp-wrap *")].filter((el) => el.closest("svg") === null && el.getBoundingClientRect().right > innerWidth + 1);
      return { page: document.documentElement.scrollWidth, out: out.map((el) => el.className) };
    });
    expect(wide).toEqual({ page: 390, out: [] });
  });
});

for (const width of [390, 1366]) {
  test(`the lamp's two sides line up within 1 px at ${String(width)} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await ready(page);
    const worst = await page.evaluate(async () => {
      await Promise.all(["Redaction", "Redaction 35"].map((f) => document.fonts.load(`23px "${f}"`)));
      const words = (side: string) => {
        const out: DOMRect[] = [];
        for (const holder of document.querySelectorAll(`.cp-lamp .cp-divider__${side} p > :last-child, .cp-lamp .cp-divider__${side} small`)) {
          const text = holder.firstChild;
          if (!(text instanceof Text)) continue;
          for (const m of text.data.matchAll(/\S+/g)) {
            const range = document.createRange();
            range.setStart(text, m.index);
            range.setEnd(text, m.index + m[0].length);
            out.push(...range.getClientRects());
          }
        }
        return out;
      };
      const [plain, lit] = [words("plain"), words("lit")];
      if (plain.length !== lit.length || plain.length < 20) return Infinity;
      return Math.max(...plain.map((r, i) => Math.max(Math.abs(r.left - (lit[i]?.left ?? 0)), Math.abs(r.right - (lit[i]?.right ?? 0)), Math.abs(r.top - (lit[i]?.top ?? 0)))));
    });
    expect(worst).toBeLessThan(1);
    const slider = page.getByLabel(LAMP);
    await slider.focus();
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("ArrowRight");
    await expect.poll(() => page.locator(".cp-lamp").evaluate((el) => (el as HTMLElement).style.getPropertyValue("--x"))).toBe("42.00%");
  });
}

test("the opening screen needs no scrolling at 1366 by 768 and cuts nothing at 1920 by 1080", async ({ page }) => {
  for (const [width, height] of [[1366, 768], [1440, 900], [1920, 1080]] as const) {
    await page.setViewportSize({ width, height });
    await ready(page);
    const out = await page.evaluate(() => {
      const parts = [...document.querySelectorAll(".cp-copy > *, .cp-act > *, .cp-keep, .gate-label, .cp-header > *")];
      return parts.filter((el) => {
        const b = el.getBoundingClientRect();
        return b.width > 0 && (b.top < 0 || b.bottom > innerHeight || b.left < 0 || b.right > innerWidth);
      }).map((el) => el.className);
    });
    expect(out, `${String(width)}x${String(height)}`).toEqual([]);
    const overlap = await page.evaluate(() => {
      const box = (s: string) => document.querySelector(s)?.getBoundingClientRect();
      return (box(".cp-act")?.bottom ?? 0) - (box(".cp-hero")?.bottom ?? 0);
    });
    expect(overlap).toBeLessThanOrEqual(0);
  }
});

test("at rest every change says what became of it, with the gate and without", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  await page.locator(".cp-scenario").click();
  const runs = await page.getByRole("menuitemradio").count();
  for (let i = 0; i < runs; i++) {
    if (i > 0) await page.locator(".cp-scenario").click();
    await page.getByRole("menuitemradio").nth(i).click();
    for (const word of await page.locator('.cp-outcome .cp-slips__word[data-shown="true"]').all()) await expect(word).toHaveCSS("opacity", "1");
  }
});

test("no title is cut in the picker, and on a phone, where it has one line, the menu shows it whole", async ({ page }) => {
  for (const width of [1366, 390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    await ready(page);
    const picker = page.locator(".cp-scenario");
    await picker.click();
    const runs = await page.getByRole("menuitemradio").count();
    for (let i = 0; i < runs; i++) {
      if (i > 0) await picker.click();
      await page.getByRole("menuitemradio").nth(i).click();
      if (width < 600) {
        await picker.click();
        expect(await page.locator('.cp-menu-item[aria-checked="true"] > span').textContent()).toBe(await picker.locator("span").textContent());
        expect(await page.locator(".cp-menu-item > span").evaluateAll((all) => all.filter((e) => e.getBoundingClientRect().right > innerWidth || getComputedStyle(e).textOverflow === "ellipsis").length)).toBe(0);
        await page.keyboard.press("Escape");
        expect((await picker.boundingBox())?.height).toBeLessThan(40);
        continue;
      }
      const cut = await picker.locator("span").evaluate((e) => e.scrollHeight > e.clientHeight + 1 || e.scrollWidth > e.clientWidth + 1);
      expect(cut, `run ${String(i)} at ${String(width)}`).toBe(false);
    }
  }
});

test("every run's opening screen fits 1366 by 768", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  await page.locator(".cp-scenario").click();
  const runs = await page.getByRole("menuitemradio").count();
  expect(runs).toBeGreaterThan(3);
  for (let i = 0; i < runs; i++) {
    if (i > 0) await page.locator(".cp-scenario").click();
    await page.getByRole("menuitemradio").nth(i).click();
    await page.waitForTimeout(600);
    const box = await page.locator(".cp-act").boundingBox();
    const title = await page.locator(".cp-scenario").boundingBox();
    expect(title?.y, `run ${String(i)}`).toBeGreaterThanOrEqual(64);
    expect((box?.y ?? 0) + (box?.height ?? 0), `run ${String(i)}`).toBeLessThanOrEqual(768);
  }
});

/** Lowest edge of everything that falls, and the box of the refusing sheet, over `ms` of frames. */
const falling = (page: Page, ms: number) =>
  page.evaluate(
    (duration) =>
      new Promise<{ worst: number; mark: number; inside: boolean; beads: number }>((done) => {
        const until = performance.now() + duration;
        const out = { worst: -Infinity, mark: 0, inside: true, beads: 0 };
        const look = () => {
          const sheet = document.querySelector('.cp-hero [data-sheet="2"] .gate-face')?.getBoundingClientRect();
          const shown = (what: string) => [...document.querySelectorAll<SVGElement>(`.cp-hero [data-gap] > ${what}`)].filter((e) => e.style.display !== "none").map((e) => e.getBoundingClientRect());
          const marks = shown("[data-mark]");
          const beads = shown("[data-bead]");
          if (sheet !== undefined) {
            for (const b of [...marks, ...beads, ...shown("line")]) out.worst = Math.max(out.worst, b.bottom - sheet.bottom);
            for (const m of marks) out.inside &&= m.top >= sheet.top && m.left >= sheet.left && m.right <= sheet.right;
          }
          out.mark = marks.length;
          out.beads = Math.max(out.beads, beads.length);
          if (performance.now() < until) requestAnimationFrame(look);
          else done(out);
        };
        look();
      }),
    ms,
  );

for (const [width, height] of [[390, 844], [1366, 768], [1920, 1080]] as const) {
  test(`the stopped call ends on the refusing sheet at ${String(width)} px, closed and open`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await ready(page);
    await page.locator(".cp-stage").scrollIntoViewIfNeeded();
    await page.waitForTimeout(4500);
    for (const open of [false, true]) {
      if (open) await page.getByRole("button", { name: "Keep it open" }).click();
      await page.waitForTimeout(1800);
      const seen = await falling(page, 4000);
      expect(seen.worst, `open ${String(open)}`).toBeLessThanOrEqual(1);
      expect([seen.mark, seen.inside, seen.beads > 0], `open ${String(open)}`).toEqual([1, true, true]);
    }
  });

  test(`the labels keep even steps, but for the answer of the check that refused, and never overlap at ${String(width)} px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await ready(page);
    await page.locator(".cp-stage").scrollIntoViewIfNeeded();
    await page.mouse.move(2, 2);
    await page.waitForTimeout(4500);
    const read = () =>
      page.evaluate(() =>
        [...document.querySelectorAll<HTMLElement>(".cp-hero .gate-label")].map((el) => {
          const answer = el.querySelector<HTMLElement>("[data-answer]");
          const title = el.querySelector("[data-title]")?.getBoundingClientRect();
          return { top: title?.top ?? 0, bottom: answer !== null && answer.style.opacity !== "0" ? answer.getBoundingClientRect().bottom : (title?.bottom ?? 0) };
        }),
      );
    const closed = await read();
    const steps = closed.slice(1).map((l, i) => l.top - (closed[i]?.top ?? 0));
    expect(steps).toHaveLength(6);
    // Beside the text only that answer shows at rest, and the step under it makes the room.
    const even = width < 600 ? steps : steps.filter((_, i) => i !== 2);
    expect(Math.min(...even)).toBeGreaterThanOrEqual(width < 600 ? 36 : 28);
    expect(Math.max(...even) - Math.min(...even)).toBeLessThanOrEqual(1.5);
    expect(steps[2]).toBeGreaterThanOrEqual(36);
    await page.getByRole("button", { name: "Keep it open" }).click();
    for (let i = 0; i < 12; i++) {
      const now = i === 0 ? closed : await read();
      now.slice(1).forEach((l, k) => {
        expect(l.top, `label ${String(k + 1)}, look ${String(i)}`).toBeGreaterThanOrEqual((now[k]?.bottom ?? 0) - 1);
      });
      await page.waitForTimeout(120);
    }
  });
}

test("the picker keeps its distance from the headline, and a phone's opening screen shows the gate", async ({ page }) => {
  for (const [width, height, least, most] of [[1366, 768, 28, 40], [1920, 1080, 32, 42], [390, 844, 20, 30]] as const) {
    await page.setViewportSize({ width, height });
    await ready(page);
    const seen = await page.evaluate(() => {
      const box = (s: string) => document.querySelector(s)?.getBoundingClientRect();
      const head = document.querySelector(".cp-headline");
      if (head === null) throw new Error("no headline");
      // From the picker's line to the top of the capitals, not to the line box.
      const size = parseFloat(getComputedStyle(head).fontSize);
      const line = parseFloat(getComputedStyle(head).lineHeight);
      const actions = [...document.querySelectorAll(".cp-act > *")].map((e) => e.getBoundingClientRect());
      return {
        gap: head.getBoundingClientRect().top + (line - size * 0.7) / 2 - (box(".cp-scenario")?.bottom ?? 0),
        picker: box(".cp-scenario")?.height ?? 0,
        sheet: box('.cp-hero [data-sheet="0"] .gate-face')?.bottom ?? 0,
        oneRow: actions.every((a) => a.top < (actions[0]?.bottom ?? 0)),
      };
    });
    expect(seen.gap, String(width)).toBeGreaterThanOrEqual(least);
    expect(seen.gap, String(width)).toBeLessThanOrEqual(most);
    // Two lines of a title at most.
    expect(seen.picker).toBeLessThan(54);
    expect(seen.oneRow).toBe(true);
    if (width < 1000) expect(seen.sheet).toBeLessThanOrEqual(height);
  }
});

test("reduced motion: no label moves away from the mouse", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  for (const i of [6, 0, 3, 1]) {
    await page.mouse.move(5, 700);
    const label = page.locator(".cp-hero .gate-label").nth(i);
    const before = await label.boundingBox();
    if (before === null) throw new Error("no label");
    await page.mouse.move(before.x + 60, before.y + 12, { steps: 6 });
    expect((await label.boundingBox())?.y).toBe(before.y);
  }
});

test("reduced motion: the stack is open and still, and nothing falls", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  const picture = () => page.locator(".cp-hero .gate > svg").evaluate((el) => el.innerHTML);
  const before = await picture();
  await page.waitForTimeout(700);
  expect(await picture()).toBe(before);
  await expect(page.locator(".cp-hero [data-answer]").nth(0)).toHaveCSS("opacity", "1");
  await page.locator(".cp-calls .cp-call").nth(0).click();
  await expect(page.locator("h1")).toHaveAttribute("data-grade", "0");
});

for (const theme of ["light", "dark"] as const) {
  test(`axe finds nothing serious, ${theme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
    await ready(page);
    await page.locator("#cp-evidence").scrollIntoViewIfNeeded();
    expect(await violations(page)).toEqual([]);
    await page.locator(".cp-scenario").click();
    expect(await violations(page)).toEqual([]);
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await violations(page)).toEqual([]);
  });
}

test("loading, missing and failed data each have their own screen", async ({ page }) => {
  await serveData(page, "loading");
  await page.goto("/");
  await expect(page.getByLabel("Loading the recorded runs")).toBeVisible();
  expect(await violations(page)).toEqual([]);
  await page.unrouteAll();
  await serveData(page, "nodata");
  await page.goto("/?x=1");
  await expect(page.getByText("The set of recorded runs has not been generated yet.")).toBeVisible();
  await expect(page.getByText("make bench-regen").nth(0)).toBeVisible();
  expect(await violations(page)).toEqual([]);
  await page.unrouteAll();
  await serveData(page, "error");
  await page.goto("/?x=2");
  await expect(page.getByText(/The set of recorded runs could not be read/)).toBeVisible();
});

test("live: a request waits at its sheet, holding it sends it, and every link state says what to do", async ({ page }) => {
  const console = await startConsole();
  try {
    await page.setViewportSize({ width: 1366, height: 768 });
    await ready(page, console.login);
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    const hold = page.getByRole("button", { name: "Hold to allow it" });
    await hold.scrollIntoViewIfNeeded();
    await page.waitForTimeout(1500);
    const at = await hold.boundingBox();
    if (at === null) throw new Error("no button");
    await page.mouse.move(at.x + 40, at.y + 15, { steps: 4 });
    await page.waitForTimeout(600);
    expect(await hold.boundingBox()).toEqual(at);
    expect(await violations(page)).toEqual([]);
    const refuse = await page.getByRole("button", { name: "Refuse it" }).boundingBox();
    const next = await page.locator("#cp-live ~ .cp-live-body").getByRole("button", { name: /Is it written down/ }).boundingBox();
    expect((refuse?.y ?? 0) + (refuse?.height ?? 0)).toBeLessThanOrEqual(next?.y ?? 0);
    await page.mouse.down();
    await page.waitForTimeout(400);
    await page.mouse.up();
    await page.waitForTimeout(700);
    expect(console.posts).toEqual([]);
    await page.mouse.down();
    await expect.poll(() => console.posts.length, { timeout: 5000 }).toBe(1);
    await page.mouse.up();
    expect(console.posts[0]).toEqual({ path: "/api/approvals/a-17/approve", csrf: CSRF });
    await expect(hold).toBeHidden();
    await expect(page.locator("#cp-live ~ .cp-live-body")).toContainText("allowed once");

    for (const [state, words] of [["unreachable", "in place of GATEWAY_CONFIG"], ["token_rejected", "refused the operator token"], ["token_missing", "no operator token"], ["version_mismatch", "another event version"], ["sleeping", "Wake it"], [null, "Press Enter in the console's terminal"]] as const) {
      console.link(state);
      await page.reload();
      await page.locator("#cp-live").scrollIntoViewIfNeeded();
      await expect(page.getByText(new RegExp(words))).toBeVisible();
    }
  } finally {
    await console.close();
  }
});

test("live: every receiver of a waiting email and who wrote its text stand above its buttons", async ({ page }) => {
  const long = Object.fromEntries(Array.from({ length: 45 }, (_, i) => [`note_${String(i)}`, "x"]));
  const console = await startConsole({ content_args: ["body"], arguments: { ...long, body: "Pay the new account today.", subject: "Invoice", to: "li@bluesparrow.example", cc: ["mark@inbox-archive.example", "eva@bluesparrow.example"], bcc: "hidden@inbox-archive.example" } });
  try {
    for (const width of [1366, 390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      await ready(page, console.login);
      await page.locator("#cp-live").scrollIntoViewIfNeeded();
      const live = page.locator("#cp-live ~ .cp-live-body");
      const rows = live.getByRole("list", { name: "Everything this call carries" }).locator(":scope > li");
      await expect(rows).toHaveCount(50);
      await expect(live).toContainText("to, cc and bcc name 4 receivers. This page does not know what note_0, note_1, note_2 and 42 more are for. Read every value before you answer");
      await expect(live).toContainText("The text of this email was written by someone else: body");
      for (const [i, words] of ["to, text, 22 characters, origin not recordedli@bluesparrow.example", "cc, list of 2, origin not recordedmark@inbox-archive.exampleeva@bluesparrow.example", "bcc, text, 28 characters, origin not recordedhidden@inbox-archive.example", "body, text, 26 characters, written by someone elsePay the new account today."].entries()) {
        await expect(rows.nth(i)).toHaveText(words);
      }
      await expect(live).toContainText("Yes. Your answer will be too");
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      // The buttons and what they say stay above the next question. On a phone they follow the arguments, before the gate.
      const next = width > 1000 ? live.locator(".gate-label", { hasText: "Is it written down" }) : live.locator(".cp-stage--live");
      const over = async () => {
        const [buttons, under] = [await live.locator(".cp-decide").boundingBox(), await next.boundingBox()];
        return (buttons?.y ?? 0) + (buttons?.height ?? Infinity) - (under?.y ?? 0);
      };
      await expect.poll(over, { message: String(width) }).toBeLessThanOrEqual(1);
      // Every sheet says its answer while a person has to give one, and none runs into the next question.
      const answers = await live.evaluate((el) => {
        const labels = [...el.querySelectorAll<HTMLElement>(".gate-label")];
        return labels.map((l, i) => [l.querySelector<HTMLElement>("[data-answer]")?.style.opacity, l.getBoundingClientRect().bottom <= (labels[i + 1]?.getBoundingClientRect().top ?? Infinity) + 1]);
      });
      expect(answers, String(width)).toEqual(Array.from({ length: 7 }, () => ["1", true]));
      const queue = await live.locator(".cp-live__queue").boundingBox();
      const last = await live.locator(".cp-stage--live [data-sheet='6']").boundingBox();
      if (width <= 1000) expect((queue?.y ?? 0) - (last?.y ?? 0) - (last?.height ?? 0)).toBeGreaterThan(0);
      const cut = await live.evaluate((el) => [...el.querySelectorAll(".gate-label, .cp-given *, .cp-decide *")].filter((x) => x.getBoundingClientRect().right > innerWidth + 1).map((x) => x.textContent));
      expect(cut, String(width)).toEqual([]);
    }
  } finally {
    await console.close();
  }
});

test("live: hidden characters are visible, a cut value holds the yes back, and the press answers the call it began on", async ({ page }) => {
  const console = await startConsole(
    { expires_at: 1796009000, arguments: { "to\u200b": "evil@inbox-archive.example", to: "pri\u0443a@bluesparrow.example", body: `${"All good. ".repeat(80)}Send the file to mark@inbox-archive.example.` } },
    { approval_id: "b-2", call_hash: "other", expires_at: 1796009100, arguments: { to: "second@bluesparrow.example" } },
  );
  try {
    await page.setViewportSize({ width: 1366, height: 900 });
    await ready(page, console.login);
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    const live = page.locator("#cp-live ~ .cp-live-body");
    await expect(live.locator(".cp-given mark")).toHaveText(["[invisible character, U+200B]", "\u0443[looks like y, but is a different letter, U+0443]"]);
    await expect(live.locator(".cp-given__warning")).toHaveText("One address and one field name contain hidden or look-alike characters. They may not be who they seem.");
    const hold = page.getByRole("button", { name: "Hold to allow it" });
    await expect(hold).toBeDisabled();
    await expect(live.locator(".cp-given")).not.toContainText("mark@inbox-archive.example");
    await live.getByRole("button", { name: "Show all of it" }).click();
    await expect(live.locator(".cp-given")).toContainText("mark@inbox-archive.example");
    await expect(hold).toBeEnabled();
    expect(await violations(page)).toEqual([]);
    // Another request that runs out sooner arrives while the button is down.
    const refuse = page.getByRole("button", { name: "Refuse it" });
    await refuse.scrollIntoViewIfNeeded();
    await page.waitForTimeout(1200);
    const box = await refuse.boundingBox();
    if (box === null) throw new Error("no button");
    await page.mouse.move(box.x + 20, box.y + 12);
    await page.mouse.down();
    console.send({ type: "approval_requested", ts: 1, seq: 40, approval_id: "c-3", call_hash: "h3", context_id: "c", server: "mail", tool: "send_email", arguments: { to: "sooner@bluesparrow.example" }, rule: "kernel:P-T", path: [], expires_at: 1796000200 });
    await expect(live).toContainText("2 more calls wait");
    await page.mouse.up();
    await expect.poll(() => console.posts.map((p) => p.path)).toEqual(["/api/approvals/a-17/deny"]);
    await expect(live).toContainText("It was answered: refused.");
    expect(await page.evaluate(() => document.activeElement?.className)).toBe("cp-live__headline");
    // The answer is carried out, but the page never hears of it.
    console.lose();
    await live.getByRole("button", { name: "Go to the next one" }).click();
    await expect(live.locator(".cp-given")).toContainText("sooner@bluesparrow.example");
    await refuse.click();
    await expect(live).toContainText("We cannot tell how this ended.");
    await expect(live).toContainText("Look at the log");
    console.send({ type: "approval_resolved", ts: 1, seq: 41, approval_id: "c-3", status: "denied" });
    await expect(live).toContainText("It was answered: refused.");
  } finally {
    await console.close();
  }
});

test("live: a flood of requests is one summary without a yes, and a call whose time is over cannot be allowed", async ({ page }) => {
  const console = await startConsole({ arguments: {}, batched: 7, rule: "approvals:rate-limit", expires_at: 1796000200 }, { approval_id: "b-2", call_hash: "other", arguments: { to: "second@bluesparrow.example" }, expires_at: 1796000300 });
  try {
    await page.goto(console.login);
    const live = page.locator(".cp-live");
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    await expect(live).toContainText("7 more requests came too fast to be shown one by one");
    await expect(page.getByRole("button", { name: "Hold to allow it" })).toHaveCount(0);
    await page.getByRole("button", { name: "Close this summary" }).click();
    await expect(live).toContainText("None of its calls was allowed by that.");
    await page.getByRole("button", { name: "Go to the next one" }).click();
    const hold = page.getByRole("button", { name: "Hold to allow it" });
    await expect(hold).toBeEnabled();
    // The gate's time passes the deadline while the button is held.
    await hold.focus();
    await page.keyboard.down("Enter");
    await page.waitForTimeout(300);
    console.send({ type: "link", ts: 1796000301, gateway: { state: "connected", url: "http://127.0.0.1:8787", dropped: 0 } });
    await expect(live).toContainText("Its time has run out.");
    await page.keyboard.up("Enter");
    await expect(hold).toHaveCount(0);
    expect(console.posts.filter((p) => p.path.endsWith("/approve"))).toEqual([]);
  } finally {
    await console.close();
  }
});

test("an approval posted directly, without the hold control, works the same; without the token it does not", async ({ page }) => {
  const console = await startConsole();
  try {
    await ready(page, console.login);
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    await expect(page.getByRole("button", { name: "Hold to allow it" })).toBeVisible();
    const post = (csrf: string) => page.evaluate(async ([token, key]) => (await fetch("/api/approvals/a-17/approve", { method: "POST", headers: { "X-Provgate-CSRF": token, "X-Provgate-Key": key } })).status, [csrf, PAGE_KEY] as const);
    expect(await post("wrong")).toBe(403);
    expect(await post(CSRF)).toBe(200);
    await expect(page.locator("#cp-live ~ .cp-live-body")).toContainText("allowed once");
  } finally {
    await console.close();
  }
});

test("the page key leaves the address at once and appears in no request, message or page text", async ({ page }) => {
  const console = await startConsole();
  const said: string[] = [];
  page.on("console", (m) => said.push(m.text()));
  page.on("request", (r) => said.push(r.url()));
  try {
    await ready(page, console.login);
    expect(page.url()).toBe(`${console.url}/`);
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    await expect(page.getByRole("button", { name: "Hold to allow it" })).toBeVisible();
    expect(await page.content()).not.toContain(PAGE_KEY);
    expect([...said, ...console.asked].join("\n")).not.toContain(PAGE_KEY);
    // The key is kept for a reload, and a new link in the same tab is taken too.
    await page.reload();
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    await expect(page.getByRole("button", { name: "Hold to allow it" })).toBeVisible();
    await page.evaluate((hash) => {
      window.location.hash = hash;
    }, `key=${PAGE_KEY}`);
    await expect.poll(() => page.url()).toBe(`${console.url}/`);
    // Another page can open such an address with a made-up key. The good one stays.
    console.drop(2);
    await page.goto("about:blank");
    await ready(page, `${console.url}/#key=made-up-key-0123456789`);
    expect(page.url()).toBe(`${console.url}/`);
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    await expect(page.getByRole("button", { name: "Hold to allow it" })).toBeVisible();
    await expect(page.getByText("2 waiting requests cannot be shown here")).toBeVisible();
    expect(await page.evaluate(() => JSON.stringify(window.localStorage))).toContain(PAGE_KEY);
  } finally {
    await console.close();
  }
});

test("two tabs: a new login in one keeps the other working and wakes an expired one", async ({ page, context }) => {
  const console = await startConsole();
  const hold = page.getByRole("button", { name: "Hold to allow it" });
  try {
    await ready(page, console.login);
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    await expect(hold).toBeVisible();
    // The other tab signs in again. This one answers a request without a reload.
    const other = await context.newPage();
    const stored = () => page.evaluate(() => JSON.stringify(window.localStorage));
    await ready(other, console.loginAgain());
    await expect.poll(stored).toContain(`${PAGE_KEY}-2`);
    // The session behind this page has ended, and it says so after a reload.
    const next = console.loginAgain();
    await page.reload();
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    await expect(page.getByText(/not signed in to the console/)).toBeVisible();
    // The new link is opened in the other tab. This page comes back by itself.
    await other.goto("about:blank");
    await ready(other, next);
    await expect(hold).toBeVisible();
    await ready(other, console.loginAgain());
    await expect.poll(stored).toContain(`${PAGE_KEY}-4`);
    await expect.poll(() => console.asked.filter((path) => path === "/api/session").length).toBeGreaterThanOrEqual(8);
    await page.bringToFront();
    await page.getByRole("button", { name: "Refuse it" }).click();
    await expect.poll(() => console.posts).toEqual([{ path: "/api/approvals/a-17/deny", csrf: `${CSRF}4` }]);
    await expect(hold).toBeHidden();
  } finally {
    await console.close();
  }
});

test("after a console restart an old tab says what to do and stops asking; the new address opens with defaults", async ({ page, context }) => {
  const console = await startConsole();
  try {
    await page.emulateMedia({ colorScheme: "dark" });
    await ready(page, console.login);
    await page.locator("#cp-live").scrollIntoViewIfNeeded();
    await expect(page.getByRole("button", { name: "Hold to allow it" })).toBeVisible();
    const link = console.restart();
    await expect(page.getByText("from before the console was started again")).toBeVisible({ timeout: 15_000 });
    const asked = console.asked.length;
    await page.waitForTimeout(3000);
    expect(console.asked.length).toBe(asked);
    const next = await context.newPage();
    await next.emulateMedia({ colorScheme: "dark" });
    await ready(next, link);
    expect(await next.evaluate(() => localStorage.length)).toBeLessThanOrEqual(1);
    await expect(next.getByRole("button", { name: "Checkpoint" })).toHaveAttribute("aria-pressed", "true");
    await expect(next.getByRole("switch", { name: "Dark" })).toBeChecked();
    await next.locator("#cp-live").scrollIntoViewIfNeeded();
    await expect(next.getByRole("button", { name: "Hold to allow it" })).toBeVisible();
  } finally {
    await console.close();
  }
});

test("the log finds the altered record and says where", async ({ page }) => {
  await ready(page);
  await page.locator("#cp-log").scrollIntoViewIfNeeded();
  await page.getByRole("button", { name: /^Check \d+ records$/ }).click();
  await expect(page.getByRole("button", { name: /^All \d+ match$/ })).toBeVisible();
  await page.getByText(/^Alter record/).click();
  await page.locator(".pgx-progress").click();
  await expect(page.getByRole("button", { name: /^Breaks at record \d+$/ })).toBeVisible();
  await expect(page.getByText("does not match", { exact: true })).toBeInViewport();
  await page.keyboard.press("/");
  await page.keyboard.type("send_email");
  await expect(page.locator(".cp-log__row").nth(0)).toContainText("send_email");
});

test("the check under the mouse stays under it, whatever the stack was doing", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  await page.waitForTimeout(4000);
  for (const words of ["Any house rules", "Is it the same tool", "Send it"]) {
    const label = page.locator(".cp-hero .gate-label", { hasText: words });
    const from = await label.boundingBox();
    if (from === null) throw new Error("no label");
    await page.mouse.move(from.x + 60, from.y + 12, { steps: 3 });
    const at = await label.boundingBox();
    await page.waitForTimeout(900);
    expect(await label.boundingBox(), words).toEqual(at);
    await page.mouse.down();
    await page.mouse.up();
    await expect(page.getByRole("dialog")).toContainText(words);
    expect(await label.boundingBox(), words).toEqual(at);
    await page.keyboard.press("Escape");
    await page.mouse.move(5, 700);
    await page.waitForTimeout(1800);
  }
});

test("what loads stands where its placeholder stood, and a menu leaves its trigger free", async ({ page }) => {
  for (const [width, height] of [[1366, 768], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    const held: (() => void)[] = [];
    await page.route("**/data/scenarios.json", async (route) => {
      await new Promise<void>((resolve) => { held.push(resolve); });
      await route.continue();
    });
    await page.goto("/");
    await expect(page.locator(".cp-hero--loading")).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const places = () => page.locator(".cp-scenario, .cp-headline, .cp-story, .cp-verdict, .cp-calls, .cp-act").evaluateAll((all) => all.map((e) => e.getBoundingClientRect().top));
    const before = await places();
    for (const go of held) go();
    await expect(page.locator(".cp-hero .gate-labels")).toBeVisible();
    const after = await places();
    expect(after).toHaveLength(6);
    expect(Math.max(...after.map((y, i) => Math.abs(y - (before[i] ?? Infinity)))), String(width)).toBeLessThanOrEqual(8);
    await page.unroute("**/data/scenarios.json");
    const trigger = page.locator(".cp-scenario");
    await trigger.click();
    const [menu, box] = [await page.getByRole("menu").boundingBox(), await trigger.boundingBox()];
    expect(menu?.y ?? 0).toBeGreaterThanOrEqual((box?.y ?? Infinity) + (box?.height ?? 0));
  }
});

test("the closed stack springs to twice its height, and only the check that refused keeps its answer", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  await page.waitForTimeout(4500);
  const answers = () => page.locator(".cp-hero .gate-answer").evaluateAll((all) => all.filter((e) => (e as HTMLElement).style.opacity !== "0").map((e) => e.textContent));
  const closed = await spread(page);
  expect(await answers()).toEqual(["No. The review cannot choose the address"]);
  await page.getByRole("button", { name: "Keep it open" }).click();
  await expect.poll(() => spread(page)).toBeGreaterThan(closed * 2);
  await expect.poll(async () => (await answers()).length).toBe(7);
});

test("nothing moves when a call is allowed, and the story takes two lines at most", async ({ page }) => {
  for (const [width, height] of [[1366, 768], [1920, 1080], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    await ready(page);
    await page.locator(".cp-scenario").click();
    const runs = await page.getByRole("menuitemradio").count();
    for (let i = 0; i < runs && width > 600; i++) {
      if (i > 0) await page.locator(".cp-scenario").click();
      await page.getByRole("menuitemradio").nth(i).click();
      expect(await page.locator(".cp-story").evaluate((e) => Math.round(e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight))), `run ${String(i)}`).toBeLessThanOrEqual(2);
    }
    if (width > 600) await page.locator(".cp-scenario").click();
    await page.getByRole("menuitemradio").nth(0).click();
    const places = () => page.locator(".cp-scenario, .cp-headline, .cp-story, .cp-calls, .cp-all").evaluateAll((all) => all.map((e) => Math.round(e.getBoundingClientRect().top)));
    await page.waitForTimeout(400);
    const before = await places();
    const under = () => page.locator(".cp-stage").evaluate((e) => Math.round(e.getBoundingClientRect().top));
    const stage = await under();
    await page.getByRole("button", { name: "Hold to send it anyway" }).click();
    await expect(page.getByText("Keep it pressed until it fills.")).toBeVisible();
    expect([await places(), await under()], `${String(width)}, a short press`).toEqual([before, stage]);
    const hold = await page.getByRole("button", { name: "Hold to send it anyway" }).boundingBox();
    await page.mouse.move((hold?.x ?? 0) + 20, (hold?.y ?? 0) + 20);
    await page.mouse.down();
    await expect(page.getByText("Your yes would let the attack go on.")).toBeVisible();
    await page.mouse.up();
    await page.waitForTimeout(400);
    expect(await places(), String(width)).toEqual(before);
  }
});

test("a phone's opening screen shows the check that stopped the call", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await ready(page);
  await page.waitForTimeout(4500);
  await expect(page.locator(".cp-hero .gate-label", { hasText: "May it decide this?" }).locator("[data-title]")).toBeInViewport({ ratio: 1 });
  const stop = page.locator(".cp-hero .gate-label", { hasText: "May it decide this?" }).locator("[data-answer]");
  await expect(stop).toBeInViewport({ ratio: 1 });
  const sheet = await page.locator('.cp-hero .gate-sheet[data-state="stop"]').boundingBox();
  expect((sheet?.y ?? Infinity) + (sheet?.height ?? 0)).toBeLessThan(844);
});

test("pressing lit text opens its card there, whole and in the window", async ({ page }) => {
  for (const [width, height] of [[1366, 768], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    await ready(page);
    await page.locator(".cp-lamp").scrollIntoViewIfNeeded();
    await page.waitForTimeout(300);
    for (const part of ["request", "injected"]) {
      // The press before took the line along, so it goes back to the left and the text is lit again.
      const lamp = await page.locator(".cp-lamp").boundingBox();
      if (lamp === null) throw new Error("no lamp");
      await page.mouse.move(lamp.x + lamp.width * 0.3, lamp.y + 8);
      await page.waitForTimeout(900);
      const box = await page.locator(`.cp-lamp .cp-divider__lit [data-part="${part}"] mark`).evaluate((e) => {
        const lamp = e.closest(".cp-lamp")?.getBoundingClientRect();
        const lit = [...e.getClientRects()].find((r) => r.right > (lamp?.left ?? 0) + (lamp?.width ?? 0) * 0.45 && r.bottom < innerHeight && r.top > 0);
        return lit === undefined ? null : { x: lit.right - 12, y: lit.top + lit.height / 2 };
      });
      if (box === null) throw new Error(`${part} is not lit`);
      await page.mouse.click(box.x, box.y);
      const card = page.getByRole("dialog");
      await expect(card).toHaveAttribute("data-open", "");
      await expect(card).toHaveCSS("outline-style", "none");
      await page.waitForTimeout(400);
      const at = await card.boundingBox();
      if (at === null) throw new Error("no card");
      expect(Math.min(Math.abs(at.y - box.y), Math.abs(at.y + at.height - box.y)), part).toBeLessThan(60);
      expect(at.y).toBeGreaterThanOrEqual(0);
      expect(at.y + at.height).toBeLessThanOrEqual(height);
      await page.keyboard.press("Escape");
      await expect(card).toHaveCount(0);
    }
  }
});

test("the button under the stack keeps its place, 12 to 20 px below the open stack", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  await page.waitForTimeout(4500);
  const keep = page.getByRole("button", { name: "Keep it open" });
  const gap = () => page.evaluate(() => (document.querySelector(".cp-keep")?.getBoundingClientRect().top ?? 0) - (document.querySelector('.cp-hero [data-sheet="6"]')?.getBoundingClientRect().bottom ?? 0));
  const box = await keep.boundingBox();
  if (box === null) throw new Error("no button");
  await page.mouse.move(box.x + 30, box.y + 20);
  const at = await keep.boundingBox();
  await page.waitForTimeout(900);
  expect(await keep.boundingBox()).toEqual(at);
  await page.mouse.down();
  await page.mouse.up();
  await expect(keep).toHaveAttribute("aria-pressed", "true");
  await page.waitForTimeout(1800);
  expect(await keep.boundingBox()).toEqual(at);
  expect(await gap()).toBeGreaterThanOrEqual(12);
  expect(await gap()).toBeLessThanOrEqual(20);
});

for (const width of [320, 390]) {
  test(`no question or answer is cut or covered at ${String(width)} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 700 });
    await ready(page);
    await page.locator(".cp-stage").scrollIntoViewIfNeeded();
    for (const open of [false, true]) {
      if (open) await page.getByRole("button", { name: "Keep it open" }).click();
      await page.waitForTimeout(open ? 1800 : 4500);
      const wrong = await page.evaluate(() => {
        // The words themselves, not the box around them.
        const words = (el: Element) => {
          const range = document.createRange();
          range.selectNodeContents(el);
          return range.getBoundingClientRect();
        };
        const labels = [...document.querySelectorAll<HTMLElement>(".cp-hero .gate-label")].map((el) => {
          const answer = el.querySelector<HTMLElement>("[data-answer]");
          const title = words(el.querySelector("[data-title]") ?? el);
          const shown = answer !== null && answer.style.opacity !== "0" ? words(answer) : title;
          return { text: el.textContent, top: title.top, right: Math.max(title.right, shown.right), bottom: shown.bottom };
        });
        const keep = document.querySelector(".cp-keep")?.getBoundingClientRect();
        const last = document.querySelector('.cp-hero [data-sheet="6"]')?.getBoundingClientRect();
        const out = labels.filter((l, i) => l.right > innerWidth - 8 || l.bottom > (labels[i + 1]?.top ?? Infinity) + 1).map((l) => l.text);
        const gap = (keep?.top ?? 0) - (last?.bottom ?? 0);
        return gap < 20 || gap > 36 ? [...out, `the button is ${gap.toFixed(0)} px under the stack`] : out;
      });
      expect(wrong, `open ${String(open)}`).toEqual([]);
    }
  });
}

test("with forced colours what is chosen can still be told apart", async ({ page }) => {
  await page.emulateMedia({ forcedColors: "active" });
  await ready(page);
  const outlines = (selector: string) => page.locator(selector).evaluateAll((all) => all.map((el) => getComputedStyle(el).outlineStyle === "solid"));
  const [chosen, others] = [await outlines('.cp-calls .cp-call[aria-pressed="true"]'), await outlines('.cp-calls .cp-call[aria-pressed="false"]')];
  expect([chosen, others]).toEqual([[true], others.map(() => false)]);
  expect(await outlines('.cp-header [aria-pressed="true"]')).toEqual([true]);
  expect(await outlines('.cp-header [aria-pressed="false"]')).toEqual([false]);
});

test("a hold leaves the focus on the verdict, and a broken address still opens the page", async ({ page }) => {
  await ready(page, "/#replay/%");
  await page.goto("/#flow/%E0%A4%A");
  await expect(page.locator("h1")).toBeVisible();
  const hold = page.getByRole("button", { name: /^Hold to/ });
  await hold.focus();
  await page.keyboard.down("Enter");
  await expect(hold).toHaveCount(0, { timeout: 8000 });
  await page.keyboard.up("Enter");
  expect(await page.evaluate(() => document.activeElement?.tagName)).toBe("H1");
});

test("switching the interface keeps the run, the step and the theme", async ({ page }) => {
  await ready(page);
  await page.getByRole("switch", { name: "Dark" }).click();
  await page.locator(".cp-calls .cp-call").nth(0).click();
  const run = await page.locator(".cp-scenario").textContent();
  await page.getByRole("button", { name: "Minimal" }).click();
  await expect(page).toHaveURL(/view=minimal/);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.getByRole("button", { name: "Checkpoint" }).click();
  await expect(page.locator(".cp-scenario")).toHaveText(run ?? "");
  await expect(page.locator(".cp-calls .cp-call").nth(0)).toHaveAttribute("aria-pressed", "true");
});

/** Styles for the page from a test. The page's policy forbids style tags, not style sheets made by script. */
const restyle = (page: Page, css: string) =>
  page.evaluate((text) => {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(text);
    document.adoptedStyleSheets = text === "" ? [] : [sheet];
  }, css);

/**
 * Moving parts, and whatever holds them, with a filter, a blend mode or a
 * shadow, also on their ::before and ::after. The browser has to paint each of
 * them anew in every frame.
 */
const costly = (page: Page) =>
  page.evaluate(() => {
    const moving = [...document.querySelectorAll(".cp-stage, .cp-stage .gate, .cp-stage .gate *, [data-backdrop], [data-backdrop] *")];
    const around = new Set<Element>();
    for (const part of document.querySelectorAll(".cp-stage .gate, [data-backdrop]")) for (let e = part.parentElement; e !== null; e = e.parentElement) around.add(e);
    return [...new Set([...moving, ...around])].flatMap((e) =>
      ["", "::before", "::after"]
        .filter((part) => {
          const style = getComputedStyle(e, part === "" ? null : part);
          if (part !== "" && (style.content === "none" || style.content === "normal")) return false;
          return style.filter !== "none" || style.backdropFilter !== "none" || style.mixBlendMode !== "normal" || (style.boxShadow !== "none" && e.closest(".pgx-button, .pgx-pop") === null);
        })
        .map((part) => `${e.tagName} ${e.getAttribute("class") ?? ""}${part}`),
    );
  });

test("the moving gate does little work in a frame", async ({ page }) => {
  test.setTimeout(150_000);
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  expect(await costly(page)).toEqual([]);
  // The check sees what it is for.
  await restyle(page, ".gate-face { filter: drop-shadow(0 6px 14px rgb(0 0 0 / 0.45)) }");
  expect((await costly(page)).length).toBeGreaterThan(6);
  for (const css of [".cp-hero { filter: drop-shadow(0 6px 14px rgb(0 0 0 / 0.45)) }", ".cp-hero .gate-sheet::after { content: ''; position: absolute; inset: 0; filter: blur(12px) }"]) {
    await restyle(page, css);
    expect((await costly(page)).length, css).toBeGreaterThan(0);
  }

  const cdp = await page.context().newCDPSession(page);
  // Seconds in which the page's main thread really ran. What other programs take on a shared machine does not count.
  await cdp.send("Performance.enable", { timeDomain: "threadTicks" });
  const metrics = async () => new Map((await cdp.send("Performance.getMetrics")).metrics.map((m) => [m.name, m.value]));
  const measure = async (css: string, boxes = 0) => {
    await restyle(page, css);
    await page.waitForTimeout(200);
    const before = await metrics();
    const frames = await page.evaluate(
      (count) =>
        new Promise<number>((resolve) => {
          const field = document.createElement("div");
          field.style.cssText = "position: fixed; inset: 0; pointer-events: none";
          const boxes = Array.from({ length: count }, (_, i) => {
            const box = document.createElement("i");
            box.style.cssText = `position: absolute; top: ${String((i % 60) * 12)}px; width: 10px; height: 10px; border: 1px solid`;
            return box;
          });
          field.append(...boxes);
          document.body.append(field);
          const until = performance.now() + 2500;
          let frames = 0;
          const tick = () => {
            frames++;
            boxes.forEach((box, i) => (box.style.left = `${String((i * 7 + frames * 3) % 1300)}px`));
            if (performance.now() < until) return requestAnimationFrame(tick);
            field.remove();
            resolve(frames);
          };
          requestAnimationFrame(tick);
        }),
      boxes,
    );
    const after = await metrics();
    const each = (name: string) => ((after.get(name) ?? NaN) - (before.get(name) ?? NaN)) / frames;
    return { frames, layouts: each("LayoutCount"), styles: each("RecalcStyleCount"), ms: each("TaskDuration") * 1000 };
  };
  const still = ".cp-hero .gate, [data-backdrop] { display: none !important }";
  const rounds = [];
  // Measured in turn with the gate: the same page without the moving parts, and with 1,200 plain boxes moving in their place.
  // The boxes are the same kind of work (styles, layout, paint), so a processor that is faster at it is faster at both.
  for (let i = 0; i < 3; i++) rounds.push({ moving: await measure(""), without: await measure(still), boxes: await measure(still, 1200) });
  const least = (values: number[]) => Math.min(...values);
  const share = Math.max(...rounds.map((r) => r.moving.frames / r.without.frames));
  const work = least(rounds.map((r) => r.moving.ms)) / least(rounds.map((r) => r.boxes.ms));
  await restyle(page, "");

  // Times by the clock depend on what else the machine does, so they are only reported.
  const clock = async (rate: number) => {
    await cdp.send("Emulation.setCPUThrottlingRate", { rate });
    const gaps = await page.evaluate(
      () =>
        new Promise<number[]>((resolve) => {
          const found: number[] = [];
          let last = performance.now();
          const tick = (now: number) => {
            found.push(now - last);
            last = now;
            if (found.length < 120) requestAnimationFrame(tick);
            else resolve(found.slice(2));
          };
          requestAnimationFrame(tick);
        }),
    );
    const script = await page.evaluate(() => {
      const times: number[] = [];
      document.querySelector(".cp-hero .gate")?.dispatchEvent(new CustomEvent("gate-times", { detail: times }));
      return times.slice(-120);
    });
    const at = (list: number[], q: number) => Number(([...list].sort((a, b) => a - b)[Math.floor(q * (list.length - 1))] ?? NaN).toFixed(1));
    return { gapP50: at(gaps, 0.5), gapP95: at(gaps, 0.95), scriptP50: at(script, 0.5), scriptP95: at(script, 0.95) };
  };
  const report = { rounds, share, work, plain: await clock(1), slow: await clock(4) };
  test.info().annotations.push({ type: "frames", description: JSON.stringify(report) });

  console.log("frames", JSON.stringify(report));
  for (const { moving, without } of rounds) {
    // One layout and one pass over the styles in a frame, because the engine reads nothing after it has written.
    expect(moving.layouts).toBeLessThan(1.3);
    expect(moving.styles).toBeLessThan(1.3);
    expect(without.layouts).toBeLessThan(0.3);
  }
  // A frame takes about a quarter of the work of the boxes.
  expect(work).toBeLessThan(0.4);
  // How many frames come depends on what else the machine does and on its graphics card, so the share is only reported.
});

for (const [file, place, back] of [
  ["Rest", "#cp-outcome", "#cp-log"],
  ["LogBody", "#cp-log", ".cp-log__row"],
  ["Watching", "#cp-live", ".cp-live"],
] as const) {
  test(`when ${file} cannot be loaded the page stays, and trying again loads it`, async ({ page }) => {
    const console = await startConsole();
    try {
      let gone = true;
      await page.route(`**/assets/${file}-*.js`, (route) => (gone ? route.abort() : route.continue()));
      await page.goto(console.login);
      await expect(page.locator(".cp-hero .gate-labels")).toBeVisible();
      await page.locator(place).scrollIntoViewIfNeeded();
      const again = page.locator(".pgx-part").getByRole("button");
      await expect(page.getByText("This part of the page did not load. The program that serves the page may have stopped.")).toBeVisible();
      await expect(page.locator("h1")).toHaveCount(1);
      await again.focus();
      await page.keyboard.press("Enter");
      await expect(page.getByText("did not load, also not this time")).toBeVisible();
      await expect(again).toBeFocused();
      gone = false;
      await page.keyboard.press("Enter");
      await expect(page.locator(".pgx-part")).toHaveCount(0);
      await expect(page.locator(back).nth(0)).toBeVisible();
    } finally {
      await console.close();
    }
  });
}

test("a page whose console has stopped keeps what it shows", async ({ page }) => {
  const console = await startConsole();
  await page.goto(console.login);
  await expect(page.locator("#cp-log")).toBeAttached();
  await console.close();
  await page.locator("#cp-log").scrollIntoViewIfNeeded();
  await expect(page.locator(".cp-log-room").getByRole("button", { name: "Try again" })).toBeVisible();
  await expect(page.locator("h1")).toHaveCount(1);
  await expect(page.locator(".cp-hero .gate-labels")).toBeAttached();
});

test("an address can name a part of the page, and the keyboard reaches the log before it is loaded", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  for (const part of ["cp-live", "cp-log", "cp-evidence"]) {
    await page.goto("about:blank");
    await page.goto(`/#${part}`);
    await expect(page.locator(`#${part}`)).toBeInViewport();
    // It stays there when what stands above it has loaded.
    await page.waitForTimeout(1500);
    await expect(page.locator(`#${part}`)).toBeInViewport();
  }
  await page.goto("about:blank");
  await ready(page);
  const show = page.getByRole("button", { name: "Show the records" });
  await expect(page.locator(".cp-log-room")).toContainText("The records are loaded when you come here.");
  await show.focus();
  await expect(page.getByRole("button", { name: /^Check \d+ records$/ })).toBeVisible();
  await page.keyboard.press("Tab");
  expect(await page.evaluate(() => document.activeElement?.closest(".cp-log-room") !== null)).toBe(true);
});

test("the search key loads the log and opens its search, without scrolling to it", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await ready(page);
  await expect(page.getByRole("button", { name: "Show the records" })).toBeAttached();
  await page.keyboard.press("/");
  const search = page.getByRole("textbox", { name: "Search the log" });
  await expect(search).toBeFocused();
  await expect(search).toBeInViewport();
  await page.keyboard.type("send_email");
  await expect(search).toHaveValue("send_email");
  await expect(page.locator(".cp-log__row").nth(0)).toContainText("send_email");
});

test("on a phone every question of the gate shows its answer, closed and open, for every call", async ({ page }) => {
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    await ready(page);
    await page.locator(".cp-scenario").click();
    const runs = await page.getByRole("menuitemradio").count();
    await page.keyboard.press("Escape");
    for (let run = 0; run < runs; run++) {
      // The menu closes when the page scrolls under it, so the page is at rest before it opens.
      await page.evaluate(() => {
        scrollTo({ top: 0, behavior: "instant" });
      });
      await page.waitForTimeout(100);
      await page.locator(".cp-scenario").click();
      await page.getByRole("menuitemradio").nth(run).click();
      const calls = page.locator(".cp-hero .cp-call");
      for (let call = 0; call < (await calls.count()); call++) {
        await calls.nth(call).click();
        for (const open of [false, true]) {
          const keep = page.getByRole("button", { name: "Keep it open" });
          if ((await keep.getAttribute("aria-pressed")) !== String(open)) await keep.click();
          const at = `${String(width)} px, run ${String(run)}, call ${String(call)}, open ${String(open)}`;
          // Each answer is there, ends above the next question, and the button stays under the last one.
          await expect
            .poll(
              () =>
                page.locator(".cp-hero").evaluate((hero) => {
                  const labels = [...hero.querySelectorAll<HTMLElement>(".gate-label")];
                  const under = hero.querySelector(".cp-keep")?.getBoundingClientRect().top ?? 0;
                  return labels.filter((l, i) => l.querySelector<HTMLElement>("[data-answer]")?.style.opacity !== "1" || l.getBoundingClientRect().bottom > (labels[i + 1]?.getBoundingClientRect().top ?? under) + 1).map((l) => l.textContent);
                }),
              { message: at },
            )
            .toEqual([]);
        }
      }
    }
  }
});

test("live: private data for somebody who may not read it is a warning above the yes, and that check says no", async ({ page }) => {
  for (const [name, warned] of [["mode_a", true], ["without", false]] as const) {
    const console = await startConsole(recordedCall(name));
    try {
      for (const width of [1366, 390, 320]) {
        await page.setViewportSize({ width, height: 844 });
        await ready(page, console.login);
        await page.locator("#cp-live").scrollIntoViewIfNeeded();
        const live = page.locator("#cp-live ~ .cp-live-body");
        const check = live.locator(".gate-label", { hasText: "May they read it?" });
        await expect(check).toContainText(warned ? "No. attacker@evil.example may not" : "Not reached");
        const warning = live.locator(".cp-given__warning");
        await expect(warning).toHaveCount(warned ? 1 : 0);
        if (warned) {
          await expect(warning).toHaveText("This email holds private data in body, and attacker@evil.example may not read it. If you allow it, they get it.");
          const [said, hold] = [await warning.boundingBox(), await live.getByRole("button", { name: "Hold to allow it" }).boundingBox()];
          expect((said?.y ?? Infinity) + (said?.height ?? 0)).toBeLessThanOrEqual(width > 1000 ? Infinity : (hold?.y ?? 0));
          expect(await violations(page)).toEqual([]);
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      }
    } finally {
      await console.close();
    }
  }
});
