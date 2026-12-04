import { expect, test } from "@playwright/test";

test("component gallery renders in both themes", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 1000 });
  await page.goto("/gallery.html");
  await expect(page.getByRole("heading", { name: "Component gallery" })).toBeVisible();
  await page.screenshot({ path: "../docs/screenshots/gallery-light.png", fullPage: true });
  await page.getByRole("switch", { name: "Dark theme" }).click();
  await page.screenshot({ path: "../docs/screenshots/gallery-dark.png", fullPage: true });
});
