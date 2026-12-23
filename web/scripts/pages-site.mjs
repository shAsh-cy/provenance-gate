// Prepares web/dist for a host that sends no headers of ours and serves the site
// from a folder (GitHub Pages): node scripts/pages-site.mjs /folder/
// Run it after `vite build --base=/folder/`. The content policy goes into a tag of
// every page, and the page for a wrong address gets the folder in its addresses,
// because the build copies that page as it is. A tag cannot say who may frame the
// page, and nosniff and the opener policy have no tag: those three are lost.
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../..", import.meta.url).pathname;
const base = process.argv[2] ?? "";
if (!/^\/[\w.-]+\/$/.test(base)) throw new Error(`the folder must look like /name/, not "${base}"`);

const headers = readFileSync(join(root, "deploy/cloudflare/_headers"), "utf8");
const header = (name) => {
  const found = new RegExp(`^\\s*${name}: (.+)$`, "m").exec(headers)?.[1];
  if (found === undefined) throw new Error(`deploy/cloudflare/_headers has no ${name}`);
  return found.trim();
};
const policy = header("Content-Security-Policy")
  .split("; ")
  .filter((rule) => !rule.startsWith("frame-ancestors"))
  .join("; ");
const tags = [
  `<meta http-equiv="Content-Security-Policy" content="${policy}" />`,
  `<meta name="referrer" content="${header("Referrer-Policy")}" />`,
];

const dist = join(root, "web/dist");
const pages = readdirSync(dist).filter((f) => f.endsWith(".html"));
for (const page of pages) {
  const charset = '<meta charset="UTF-8" />';
  let html = readFileSync(join(dist, page), "utf8");
  if (html.split(charset).length !== 2) throw new Error(`${page}: no place for the tags`);
  if (page === "404.html") html = html.replaceAll(/(href|src)="\//g, `$1="${base}`);
  html = html.replace(charset, [charset, ...tags].join("\n    "));
  for (const [, address] of html.matchAll(/(?:href|src)="(\/[^"]*)"/g)) {
    if (!address.startsWith(base)) throw new Error(`${page}: ${address} is outside ${base}`);
    const file = address.slice(base.length).split(/[?#]/)[0];
    if (file !== "" && !existsSync(join(dist, file))) throw new Error(`${page}: ${address} does not exist`);
  }
  writeFileSync(join(dist, page), html);
}
console.log(`pages-site: ${pages.join(", ")} ready for ${base}`);
