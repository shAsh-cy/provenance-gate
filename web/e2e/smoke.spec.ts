import { expect, test } from "@playwright/test";

test("static build loads", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("main")).toBeVisible();
});
