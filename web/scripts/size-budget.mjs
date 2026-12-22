// Bundle budgets, checked after `npm run build`:
//   initial load of each interface: JavaScript (shell plus interface) <= 120 KB gzip
//   CSS of each interface                                            <= 25 KB gzip
//   Checkpoint's own JavaScript, beyond the shell                    <= 60 KB gzip
//   self-hosted fonts Checkpoint declares, all together              <= 140 KB
// Exits non-zero when a budget is exceeded or the build output is missing.
import { existsSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const KB = 1024;
const dist = join(new URL("..", import.meta.url).pathname, "dist");
const manifestPath = join(dist, ".vite", "manifest.json");
if (!existsSync(manifestPath)) {
  console.error(`size: ${manifestPath} not found; run npm run build before this check`);
  process.exit(1);
}
const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));

/** Files of a chunk and everything it imports statically. */
function closure(key, files = new Set(), css = new Set(), assets = new Set()) {
  const chunk = manifest[key];
  if (chunk === undefined) {
    console.error(`size: the manifest has no chunk ${key}`);
    process.exit(1);
  }
  if (files.has(chunk.file)) return { files, css, assets };
  files.add(chunk.file);
  for (const c of chunk.css ?? []) css.add(c);
  for (const a of chunk.assets ?? []) assets.add(a);
  for (const dep of chunk.imports ?? []) closure(dep, files, css, assets);
  return { files, css, assets };
}

const gz = (file) => gzipSync(readFileSync(join(dist, file)), { level: 9 }).length;
const sum = (files, size) => [...files].reduce((n, f) => n + size(f), 0);
let failed = false;
function check(name, bytes, budget, unit) {
  const over = bytes === 0 || bytes > budget;
  failed ||= over;
  console.log(`${over ? "FAIL" : "ok  "} ${name}: ${(bytes / KB).toFixed(1)} KB${unit} (budget ${budget / KB} KB)`);
}

// The component gallery is a separate page and not counted.
const shell = closure("index.html");
const INTERFACES = { Checkpoint: "src/checkpoint/CheckpointApp.tsx", Minimal: "src/minimal/MinimalApp.tsx" };
for (const [name, key] of Object.entries(INTERFACES)) {
  const own = closure(key);
  const js = new Set([...shell.files, ...own.files].filter((f) => f.endsWith(".js")));
  check(`${name}, JavaScript of the initial load`, sum(js, gz), 120 * KB, " gzip");
  check(`${name}, CSS`, sum(new Set([...shell.css, ...own.css]), gz), 25 * KB, " gzip");
  if (name !== "Checkpoint") continue;
  check(
    "Checkpoint, its own chunk",
    sum([...own.files].filter((f) => f.endsWith(".js") && !shell.files.has(f)), gz),
    60 * KB,
    " gzip",
  );
  const fonts = new Set([...shell.assets, ...own.assets].filter((f) => /\.(woff2?|ttf|otf)$/.test(f)));
  for (const css of new Set([...shell.css, ...own.css])) {
    for (const [, url] of readFileSync(join(dist, css), "utf8").matchAll(/url\(([^)]+\.woff2)\)/g)) fonts.add(join("assets", url.split("/").at(-1)));
  }
  check("Checkpoint, fonts", sum(fonts, (f) => statSync(join(dist, f)).size), 140 * KB, "");
}
process.exit(failed ? 1 : 0);
