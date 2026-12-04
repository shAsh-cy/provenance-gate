// Bundle budgets, checked after `npm run build`:
//   initial JavaScript (entry chunk plus static imports) <= 120 KB gzip
//   CSS (all emitted .css files)                          <= 25 KB gzip
// Exits non-zero when a budget is exceeded or the build output is missing.
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const KB = 1024;
const JS_BUDGET = 120 * KB;
const CSS_BUDGET = 25 * KB;
const dist = join(new URL("..", import.meta.url).pathname, "dist");
const manifestPath = join(dist, ".vite", "manifest.json");
if (!existsSync(manifestPath)) {
  console.error(`size: ${manifestPath} not found; run npm run build before this check`);
  process.exit(1);
}
const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
const initial = new Set();
const css = new Set();
const visit = (key) => {
  const chunk = manifest[key];
  if (chunk === undefined || initial.has(chunk.file)) return;
  initial.add(chunk.file);
  for (const c of chunk.css ?? []) css.add(c);
  for (const dep of chunk.imports ?? []) visit(dep);
};
for (const [key, chunk] of Object.entries(manifest)) if (chunk.isEntry) visit(key);
for (const chunk of Object.values(manifest)) for (const c of chunk.css ?? []) css.add(c);
const gz = (file) => gzipSync(readFileSync(join(dist, file)), { level: 9 }).length;
const kb = (n) => `${(n / KB).toFixed(1)} KB`;
const js = [...initial].filter((f) => f.endsWith(".js")).reduce((n, f) => n + gz(f), 0);
const styles = [...css].reduce((n, f) => n + gz(f), 0);
console.log(`initial JavaScript: ${kb(js)} gzip (budget ${kb(JS_BUDGET)})`);
console.log(`CSS: ${kb(styles)} gzip (budget ${kb(CSS_BUDGET)})`);
if (js === 0) {
  console.error("size: no initial JavaScript found");
  process.exit(1);
}
process.exit(js > JS_BUDGET || styles > CSS_BUDGET ? 1 : 0);
