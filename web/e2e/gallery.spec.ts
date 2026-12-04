import { expect, test } from "@playwright/test";

// The gallery screenshots are written only with SCREENSHOTS=1 (make
// screenshots), so smoke runs leave the working tree clean.
const WRITE = process.env.SCREENSHOTS === "1";

test("component gallery renders in both themes", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 1000 });
  await page.goto("/gallery.html");
  await expect(page.getByRole("heading", { name: "Component gallery" })).toBeVisible();
  if (WRITE) await page.screenshot({ path: "../docs/screenshots/gallery-light.png", fullPage: true });
  const toggle = page.getByRole("switch", { name: "Dark theme" });
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  if (WRITE) await page.screenshot({ path: "../docs/screenshots/gallery-dark.png", fullPage: true });
});
