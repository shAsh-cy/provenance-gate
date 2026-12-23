#!/usr/bin/env bash
# Lighthouse budgets for the web app (make lighthouse).
#
# Builds web/, serves dist with `vite preview` on a free port, runs the pinned
# Lighthouse three times against a cold load in Playwright's Chromium with the
# desktop preset, and takes the median of each metric. Chromium is started here
# with a fresh profile per run and Lighthouse attaches to it, because
# chrome-launcher looks for a Windows temp directory under WSL. Fails when the median
# Largest Contentful Paint is 1.5 s or more, or the median performance or
# accessibility score is below 95. Writes web/lighthouse/summary.json.
#
# A run whose trace Lighthouse could not record is repeated with a new browser, at
# most twice in all runs together, and the summary counts it. That is decided by
# Lighthouse's own error code. A score, whatever it is, is never measured again,
# and an error that the page can cause (nothing painted, a failed request, a page
# that hangs) ends the script.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WEB="$ROOT/web"
RUNS="${LIGHTHOUSE_RUNS:-3}"
cd "$WEB"

npm run --silent build >/dev/null

PORT="$(node -e 'const s=require("node:net").createServer();s.listen(0,"127.0.0.1",()=>{console.log(s.address().port);s.close()})')"
WORK="$(mktemp -d)"
# Run vite itself, not through npx, so the trap stops the server and not a wrapper.
./node_modules/.bin/vite preview --host 127.0.0.1 --port "$PORT" --strictPort >"$WORK/preview.log" 2>&1 &
PREVIEW=$!
BROWSER=""
cleanup() {
  kill "$PREVIEW" 2>/dev/null || true
  [ -n "$BROWSER" ] && kill "$BROWSER" 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

# Wait for a URL to answer; fail after about 20 s.
wait_for() {
  for _ in $(seq 1 100); do
    if node -e 'fetch(process.argv[1]).then(r=>process.exit(r.ok?0:1),()=>process.exit(1))' "$1"; then return 0; fi
    sleep 0.2
  done
  echo "lighthouse: $1 did not answer" >&2
  return 1
}

URL="http://127.0.0.1:$PORT/"
wait_for "$URL" || { cat "$WORK/preview.log" >&2; exit 1; }

CHROME="$(node -e 'import("@playwright/test").then(m=>console.log(m.chromium.executablePath()))')"
free_port() {
  node -e 'const s=require("node:net").createServer();s.listen(0,"127.0.0.1",()=>{console.log(s.address().port);s.close()})'
}
# One run in a new browser, its report in $WORK/run-$1.json.
measure() {
  local port status=0
  : >"$WORK/error.log"
  port="$(free_port)"
  "$CHROME" --headless=new --no-sandbox --no-proxy-server --no-default-browser-check \
    --user-data-dir="$(mktemp -d "$WORK/profile-XXXXXX")" --remote-debugging-port="$port" about:blank >"$WORK/chrome.log" 2>&1 &
  BROWSER=$!
  wait_for "http://127.0.0.1:$port/json/version" || return 1
  npx lighthouse "$URL" \
    --port="$port" \
    --preset=desktop \
    --only-categories=performance,accessibility \
    --output=json --output-path="$WORK/run-$1.json" --quiet 2>"$WORK/error.log" || status=$?
  kill "$BROWSER" 2>/dev/null || true
  wait "$BROWSER" 2>/dev/null || true
  BROWSER=""
  return "$status"
}

NOT_RECORDED='\((NO_NAVSTART|NO_TRACING_STARTED|NO_RESOURCE_REQUEST)\)'
CRASHES=0
for i in $(seq 1 "$RUNS"); do
  until measure "$i"; do
    cat "$WORK/error.log" >&2
    if [ "$CRASHES" -ge 2 ] || ! grep -qE "$NOT_RECORDED" "$WORK/error.log"; then
      echo "lighthouse: run $i ended without a report" >&2
      exit 1
    fi
    CRASHES=$((CRASHES + 1))
    echo "lighthouse: run $i has no trace, which is a fault of the tool; measuring it again" >&2
  done
done

mkdir -p "$WEB/lighthouse"
node - "$WORK" "$RUNS" "$WEB/lighthouse/summary.json" "$CRASHES" <<'EOF'
const { readFileSync, writeFileSync } = require("node:fs");
const [dir, runs, out, crashes] = process.argv.slice(2);
const reports = Array.from({ length: Number(runs) }, (_, i) => JSON.parse(readFileSync(`${dir}/run-${i + 1}.json`, "utf8")));
const median = (xs) => {
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.floor(s.length / 2)];
};
const pick = (f) => reports.map(f);
const lcp = pick((r) => r.audits["largest-contentful-paint"].numericValue);
const cls = pick((r) => r.audits["cumulative-layout-shift"].numericValue);
const perf = pick((r) => Math.round(r.categories.performance.score * 100));
const a11y = pick((r) => Math.round(r.categories.accessibility.score * 100));
const summary = {
  url_path: "/",
  runs: reports.length,
  repeated_without_trace: Number(crashes),
  preset: "desktop",
  lighthouse: reports[0].lighthouseVersion,
  chromium: reports[0].environment.hostUserAgent,
  median: { lcp_ms: Math.round(median(lcp)), cls: median(cls), performance: median(perf), accessibility: median(a11y) },
  each: { lcp_ms: lcp.map(Math.round), cls, performance: perf, accessibility: a11y },
  accessibility_findings: reports[0].categories.accessibility.auditRefs
    .filter((ref) => ref.weight > 0 && reports[0].audits[ref.id].score !== null && reports[0].audits[ref.id].score < 1)
    .map((ref) => ref.id),
  budgets: { lcp_ms_below: 1500, performance_at_least: 95, accessibility_at_least: 95 },
};
const failures = [];
if (summary.median.lcp_ms >= 1500) failures.push(`LCP ${summary.median.lcp_ms} ms is not below 1500 ms`);
if (summary.median.performance < 95) failures.push(`performance score ${summary.median.performance} is below 95`);
if (summary.median.accessibility < 95) failures.push(`accessibility score ${summary.median.accessibility} is below 95`);
summary.passed = failures.length === 0;
writeFileSync(out, JSON.stringify(summary, null, 2) + "\n");
console.log(`lighthouse: median LCP ${summary.median.lcp_ms} ms, CLS ${summary.median.cls}, performance ${summary.median.performance}, accessibility ${summary.median.accessibility} (${reports.length} runs)`);
for (const f of failures) console.error(`lighthouse: ${f}`);
process.exit(failures.length === 0 ? 0 : 1);
EOF
