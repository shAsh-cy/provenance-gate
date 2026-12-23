// What surrounds the page: the links of the header, the tags for a shared
// link with its image, the icons, and the page for an address that is wrong.
import { expect, test } from "@playwright/test";
import { statSync } from "node:fs";
import { join } from "node:path";

const PUBLIC = join(import.meta.dirname, "..", "public");
const SITE = "https://shash-cy.github.io/provenance-gate";
const GUIDE = "https://github.com/shAsh-cy/provenance-gate/blob/main/docs/BEGINNERS_GUIDE.md";

for (const ui of ["checkpoint", "minimal"] as const) {
  for (const [width, height] of [
    [1500, 900],
    [1366, 768],
    [390, 844],
    [360, 740],
    [320, 640],
  ] as const) {
    test(`${ui} at ${String(width)}: the guide and the source are in the header, whole and beside the other controls`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.goto(`/?view=${ui}`);
      const header = page.locator("header").nth(0);
      const guide = header.getByRole("link", { name: "Guide" });
      const source = header.getByRole("link", { name: "GitHub" });
      await expect(guide).toHaveAttribute("href", GUIDE);
      await expect(source).toHaveAttribute("href", "https://github.com/shAsh-cy/provenance-gate");
      await expect(guide).toBeInViewport({ ratio: 1 });
      await expect(source).toBeInViewport({ ratio: 1 });
      await expect(header.getByText("It checks where each value came from before your AI agent can use it.")).toBeVisible({ visible: width >= 1500 || (ui === "checkpoint" && width > 600) });
      const middle = async (part: string) => {
        const box = await header.locator(part).boundingBox();
        return (box?.y ?? 0) + (box?.height ?? 0) / 2;
      };
      // In Checkpoint the links take no line of their own on a phone.
      if (ui === "checkpoint" && width >= 360) expect(Math.abs((await middle(".head-links")) - (await middle(".cp-brand")))).toBeLessThan(8);
      const lines = await header.locator(".cp-what, .head-what").evaluate((e) => Math.round(e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight)));
      expect(lines).toBeLessThanOrEqual(2);
      const boxes = await header.evaluate((el) =>
        [...el.querySelectorAll("a, .pgx-glide, .pgx-switch, .cp-what, .head-what, .tabs")]
          .map((e) => e.getBoundingClientRect())
          .filter((r) => r.width > 0)
          .map((r) => [r.left, r.top, r.right, r.bottom] as const),
      );
      for (const [i, a] of boxes.entries()) for (const b of boxes.slice(i + 1)) expect(a[2] <= b[0] + 0.5 || b[2] <= a[0] + 0.5 || a[3] <= b[1] + 0.5 || b[3] <= a[1] + 0.5, JSON.stringify([a, b])).toBe(true);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      if (process.env.SHOTS !== undefined) await page.screenshot({ path: `${process.env.SHOTS}/head-${ui}-${String(width)}.png` });
    });
  }
}

test("a shared link has a title, a description and an image of the stated size", async ({ page, request }) => {
  await page.goto("/");
  const tag = (name: string) => page.locator(`meta[property="${name}"], meta[name="${name}"]`).getAttribute("content");
  for (const name of ["description", "og:title", "og:description", "og:image:alt", "twitter:title", "twitter:description"]) expect((await tag(name))?.length, name).toBeGreaterThan(20);
  expect(await tag("twitter:card")).toBe("summary_large_image");
  expect([await tag("og:image"), await tag("twitter:image")]).toEqual([`${SITE}/share.jpg`, `${SITE}/share.jpg`]);
  expect(statSync(join(PUBLIC, "share.jpg")).size).toBeLessThan(300 * 1024);
  const size = (path: string) =>
    page.evaluate(async (src) => {
      const image = new Image();
      image.src = src;
      await image.decode();
      return [image.naturalWidth, image.naturalHeight];
    }, path);
  expect(await size("/share.jpg")).toEqual([Number(await tag("og:image:width")), Number(await tag("og:image:height"))]);
  expect(await size("/share.jpg")).toEqual([1200, 630]);
  expect(await size("/icon-180.png")).toEqual([180, 180]);
  await expect(page.locator('link[rel="apple-touch-icon"]')).toHaveAttribute("href", "/icon-180.png");
  await expect(page.locator('link[rel="icon"]')).toHaveAttribute("href", "/favicon.svg");
  expect((await request.get("/favicon.svg")).headers()["content-type"]).toContain("image/svg+xml");
});

test("the page for a wrong address keeps to the security rules and leads home", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error") problems.push(m.text());
  });
  await page.goto("/404.html");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("There is no page here");
  // Nothing inline: the style comes from a file of the same site.
  expect(await page.locator("style, script, [style]").count()).toBe(0);
  expect(await page.locator("main").evaluate((el) => getComputedStyle(el).maxWidth)).toBe("576px");
  await page.getByRole("link", { name: "Go to Provenance Gate" }).click();
  await expect(page.locator(".cp-brand")).toBeVisible();
  expect(problems).toEqual([]);
});
