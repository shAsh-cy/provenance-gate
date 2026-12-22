import { expect, test } from "@playwright/test";

// The pictures of the gallery are written only to a folder that SHOT_DIR names,
// so no run changes docs/screenshots.
const OUT = process.env.SCREENSHOTS === "1" ? process.env.SHOT_DIR : undefined;

test("component gallery renders in both themes", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 1000 });
  await page.goto("/gallery.html");
  await expect(page.getByRole("heading", { name: "Component gallery" })).toBeVisible();
  if (OUT !== undefined) await page.screenshot({ path: `${OUT}/gallery-light.png`, fullPage: true });
  const toggle = page.getByRole("switch", { name: "Dark theme" });
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  if (OUT !== undefined) await page.screenshot({ path: `${OUT}/gallery-dark.png`, fullPage: true });
});
