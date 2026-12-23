// The site as a public copy: the build under an address that is not this
// computer's, so no console can be behind it.
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const PUBLIC = "https://provenance-gate.pages.dev";

test.describe.configure({ timeout: 120_000 });

/** Answer the public address from the preview server, and note what the page asks for and complains about. */
async function publish(page: Page, baseURL: string | undefined) {
  const asked: string[] = [];
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") problems.push(m.text());
  });
  page.on("pageerror", (e) => problems.push(e.message));
  page.on("request", (r) => asked.push(r.url()));
  await page.route(`${PUBLIC}/**`, async (route) => {
    const { pathname } = new URL(route.request().url());
    await route.fulfill({ response: await route.fetch({ url: `${baseURL ?? ""}${pathname}` }) });
  });
  return { asked, problems };
}

for (const ui of ["checkpoint", "minimal"] as const) {
  for (const width of [1366, 390]) {
    test(`${ui} at ${String(width)}: Live plays a recording, asks for nothing that is not there and logs no error`, async ({ page, baseURL }) => {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 768 });
      await page.emulateMedia({ reducedMotion: "reduce" });
      const { asked, problems } = await publish(page, baseURL);
      await page.goto(`${PUBLIC}/?view=${ui}${ui === "minimal" ? "#live" : ""}`);
      if (ui === "checkpoint") await page.locator("#cp-live").scrollIntoViewIfNeeded();
      const live = page.locator(ui === "checkpoint" ? ".cp-live-body" : ".live");
      await expect(live).toContainText("This public page has no gate behind it");
      await expect(live).toContainText("provgate serve --http 127.0.0.1:8787");
      await expect(live).toContainText("Step 1 of 6");
      await live.getByRole("button", { name: "Next", exact: true }).click();
      await expect(live).toContainText("attacker@evil.example");
      await expect(live).toContainText("These buttons do nothing here, because this is a recording.");
      await expect(live.getByRole("button", { name: "Refuse it" })).toBeDisabled();
      const { violations } = await new AxeBuilder({ page }).include(ui === "checkpoint" ? ".cp-live-body" : ".live").analyze();
      expect(violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => v.id)).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      if (process.env.SHOTS !== undefined) await page.screenshot({ path: `${process.env.SHOTS}/public-${ui}-${String(width)}.png`, fullPage: ui === "minimal" });
      for (let i = 0; i < 4; i++) await live.getByRole("button", { name: "Next", exact: true }).click();
      await expect(live).toContainText("Step 6 of 6");
      expect(problems).toEqual([]);
      expect(asked.filter((url) => !url.startsWith(`${PUBLIC}/`) || url.includes("/api/"))).toEqual([]);
    });
  }
}
