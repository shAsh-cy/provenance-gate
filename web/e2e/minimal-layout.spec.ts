// The lines and cues of the Minimal replay: what stands above in a list that
// opens in its middle, the bars in line with the content, both lists in step,
// the result on a phone without scrolling, and the lines of the flow clear of
// its boxes.
import { expect, test, type Page } from "@playwright/test";
import { serveData, shipped } from "./support.ts";

test.describe.configure({ timeout: 180_000 });

const RUNS = (shipped("scenarios") as { scenarios: { id: string }[] }).scenarios;

/** Open a run and wait until its lists have come to rest. */
async function openRun(page: Page, id: string): Promise<void> {
  await page.goto(`/?view=minimal#replay/${id}`);
  await expect(page.getByRole("slider", { name: "Replay position" })).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  const at = () => page.locator(".steps").evaluateAll((els) => els.map((el) => el.scrollTop).join());
  let before = "";
  await expect
    .poll(async () => {
      const now = await at();
      const same = now === before;
      before = now;
      return same;
    }, { intervals: [150] })
    .toBe(true);
}

test("a list of steps that opens in its middle says how many steps stand above, and a press goes to the start", async ({ page }) => {
  await serveData(page, "shipped");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1366, height: 768 });
  let seen = 0;
  for (const { id } of RUNS) {
    await openRun(page, id);
    const lists = await page.locator(".side--left .whole, .side--right .whole").evaluateAll((els) =>
      els.map((whole) => {
        const [box, cue] = [whole.querySelector(".steps"), whole.querySelector<HTMLElement>(".whole__more--above")];
        if (box === null || cue === null) return null;
        const start = cue.hidden ? box.getBoundingClientRect().top : cue.getBoundingClientRect().bottom;
        const rows = [...box.querySelectorAll(".step")];
        return {
          cut: rows.filter((r) => r.getBoundingClientRect().top < start - 1.5 && r.getBoundingClientRect().bottom > start + 1.5).length,
          above: rows.filter((r) => !r.classList.contains("step--gap") && r.getBoundingClientRect().bottom <= start + 1.5).length,
          said: cue.hidden ? 0 : parseInt(cue.textContent, 10),
          covered: cue.hidden || rows.every((r) => r.getAttribute("aria-current") === null || r.getBoundingClientRect().top >= start - 1.5),
        };
      }),
    );
    expect(lists).toHaveLength(2);
    for (const list of lists) {
      expect(list, id).toMatchObject({ cut: 0, covered: true });
      expect(list?.said, id).toBe(list?.above);
    }
    const back = page.locator(".side--left .whole__more--above");
    if (!(await back.isVisible())) continue;
    seen += 1;
    await back.click();
    await expect.poll(() => page.locator(".side--left .steps").evaluate((el) => el.scrollTop)).toBe(0);
    await expect(back).toBeHidden();
  }
  expect(seen).toBeGreaterThan(0);
});

test("the header, the content and the footer keep the same lines, and both lists stay in step", async ({ page }) => {
  await serveData(page, "shipped");
  for (const [width, height] of [[1366, 768], [1440, 900], [1920, 1080], [2560, 1300]] as const) {
    await page.setViewportSize({ width, height });
    await openRun(page, RUNS[0]?.id ?? "");
    const at = await page.evaluate(() => {
      const inner = (q: string) => {
        const el = document.querySelector(q);
        if (el === null) return null;
        const [box, style] = [el.getBoundingClientRect(), getComputedStyle(el)];
        return [Math.round(box.left + parseFloat(style.paddingLeft)), Math.round(box.right - parseFloat(style.paddingRight))];
      };
      const rows = (side: string) => [...document.querySelectorAll<HTMLElement>(`.side--${side} .step`)].map((r) => r.offsetTop);
      return { bars: [".topbar", ".evidence"].map(inner), content: inner(".view--replay"), left: rows("left"), right: rows("right"), high: document.documentElement.scrollHeight };
    });
    for (const bar of at.bars) expect(bar, String(width)).toEqual(at.content);
    expect(at.left, String(width)).toEqual(at.right);
    expect(at.high, String(width)).toBeLessThanOrEqual(height);
  }
});

test("on a phone both endings show without scrolling, before the stranger's order in the page as well", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 390, height: 844 });
  let quoted = 0;
  for (const { id } of RUNS) {
    await openRun(page, id);
    // The story holds what the reader asked and, where a stranger wrote one, the order.
    const at = await page.evaluate(() => {
      const [endings, story] = [document.querySelector(".endings"), document.querySelector(".story")];
      if (endings === null || story === null) return null;
      return {
        bottom: endings.getBoundingClientRect().bottom,
        story: story.getBoundingClientRect().top,
        before: (endings.compareDocumentPosition(story) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0,
        order: story.querySelector(".story__order") !== null,
      };
    });
    expect(at?.bottom, id).toBeLessThanOrEqual(844);
    expect(at?.story, id).toBeGreaterThan(at?.bottom ?? Infinity);
    expect(at?.before, id).toBe(true);
    if (at?.order === true) quoted += 1;
  }
  expect(quoted).toBeGreaterThan(0);
});

test("in the flow no line that skips a row runs behind a box it does not join, and the drawing holds all of it", async ({ page }) => {
  await serveData(page, "shipped");
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto(`/?view=minimal#flow/${RUNS[0]?.id ?? ""}`);
  await expect(page.locator(".graph")).toBeVisible();
  const found = await page.locator(".graph").evaluate((svg) => {
    const view = (svg as unknown as SVGSVGElement).viewBox.baseVal;
    const boxes = [...svg.querySelectorAll<SVGGElement>(".node")].map((g) => {
      const at = g.transform.baseVal.getItem(0).matrix;
      const shape = g.querySelector<SVGRectElement>(".node__shape");
      return { x: at.e, y: at.f, w: shape?.width.baseVal.value ?? 0, h: shape?.height.baseVal.value ?? 0 };
    });
    let [behind, outside] = [0, 0];
    for (const path of svg.querySelectorAll<SVGPathElement>(".edge")) {
      const length = path.getTotalLength();
      const points = Array.from({ length: 101 }, (_, i) => path.getPointAtLength((length * i) / 100));
      if (points.some((p) => p.x < view.x || p.x > view.x + view.width)) outside += 1;
      if (boxes.some((b) => points.some((p) => p.x > b.x + 1 && p.x < b.x + b.w - 1 && p.y > b.y + 1 && p.y < b.y + b.h - 1))) behind += 1;
    }
    return { behind, outside };
  });
  expect(found).toEqual({ behind: 0, outside: 0 });
});
