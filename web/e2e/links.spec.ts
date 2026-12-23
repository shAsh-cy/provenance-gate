// Links that name a run, a call and a theme, in both interfaces.
import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const file = JSON.parse(readFileSync(join(import.meta.dirname, "..", "public", "data", "scenarios.json"), "utf8")) as { scenarios: { id: string; title: string }[] };
const RUN = file.scenarios.at(-1) ?? { id: "", title: "" };

test.describe.configure({ timeout: 90_000 });

test("Checkpoint opens the run, the call and the theme of a link, and its address follows without a new entry", async ({ page }) => {
  await page.goto(`/?view=checkpoint&scenario=${RUN.id}&call=1&theme=dark`);
  await expect(page.locator(".cp-scenario")).toContainText(RUN.title);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  const entries = await page.evaluate(() => window.history.length);
  await page.locator(".cp-hero .cp-call").last().click();
  await expect(page).toHaveURL(/[?&]call=\d+/);
  const shared = page.url();
  const chosen = await page.locator('.cp-hero .cp-call[aria-pressed="true"]').textContent();
  await page.getByRole("switch").click();
  await expect(page).toHaveURL(/theme=light/);
  expect(await page.evaluate(() => window.history.length)).toBe(entries);
  await page.goto(shared);
  await expect(page.locator('.cp-hero .cp-call[aria-pressed="true"]')).toHaveText(chosen ?? "");
});

test("Minimal opens the same link at the same step, beside its view names", async ({ page }) => {
  await page.goto(`/?view=minimal&scenario=${RUN.id}&call=2&theme=light#replay`);
  await expect(page.locator(".timeline__count")).toContainText("Step 2 of");
  await page.getByRole("button", { name: "Step forward" }).click();
  await expect(page).toHaveURL(/call=3/);
  await page.getByRole("tab", { name: "Flow" }).click();
  await expect(page).toHaveURL(new RegExp(`scenario=${RUN.id}.*#flow$`));
  await page.goBack();
  await expect(page).toHaveURL(/#replay$/);
  await expect(page.locator(".timeline__count")).toContainText("Step 3 of");
});

test("a link with names that nobody knows opens the page as it opens without them", async ({ page }) => {
  const problems: string[] = [];
  page.on("pageerror", (e) => problems.push(e.message));
  await page.goto("/?view=minimal&scenario=nobody&call=77&theme=blue");
  await expect(page.locator(".timeline__count")).toContainText("The whole run");
  await expect(page).not.toHaveURL(/nobody|call=/);
  expect(problems).toEqual([]);
});
