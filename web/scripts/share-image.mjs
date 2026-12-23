// Writes public/share.jpg (1200 x 630) from the opening screen of the built
// page, and public/icon-180.png from public/favicon.svg. Run it again when the
// opening screen has changed: npm run build && node scripts/share-image.mjs
import { spawn } from "node:child_process";
import { readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "@playwright/test";

const web = new URL("..", import.meta.url).pathname;
const port = process.env.PW_PORT ?? "4317";
const base = `http://localhost:${port}`;
/** A desktop screen of the same shape, drawn smaller. */
const SHRINK = 6 / 7;
const MOST = 300 * 1024;

const server = spawn("npx", ["vite", "preview", "--port", port, "--strictPort"], { cwd: web, stdio: "ignore", detached: true });
const browser = await chromium.launch();
try {
  for (let i = 0; ; i++) {
    if (await fetch(base).then((r) => r.ok, () => false)) break;
    if (i > 60) throw new Error(`the preview did not start at ${base}`);
    await new Promise((r) => setTimeout(r, 500));
  }
  const page = await browser.newPage({ viewport: { width: 1200 / SHRINK, height: 630 / SHRINK }, deviceScaleFactor: SHRINK, reducedMotion: "reduce", colorScheme: "light" });
  await page.goto(`${base}/?view=checkpoint`);
  await page.locator(".cp-hero .cp-call").nth(0).waitFor();
  await page.evaluate("document.fonts.ready.then(() => true)");
  await page.waitForTimeout(1500);
  const out = join(web, "public", "share.jpg");
  await page.screenshot({ path: out, type: "jpeg", quality: 86 });
  const size = statSync(out).size;
  if (size > MOST) throw new Error(`share.jpg has ${size} bytes, more than ${MOST}`);

  const icon = await browser.newPage({ viewport: { width: 180, height: 180 } });
  const mark = Buffer.from(readFileSync(join(web, "public", "favicon.svg"))).toString("base64");
  await icon.setContent(`<body style="margin:0;background:#f8f6fe"><img style="display:block;margin:26px" width="128" height="128" src="data:image/svg+xml;base64,${mark}">`);
  await icon.waitForTimeout(200);
  await icon.screenshot({ path: join(web, "public", "icon-180.png") });
  console.log(`share.jpg: ${Math.round(size / 1024)} KB`);
} finally {
  await browser.close();
  process.kill(-server.pid);
}
