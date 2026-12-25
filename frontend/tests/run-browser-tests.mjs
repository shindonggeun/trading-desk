// #1237 every browser test (tests/*-playwright.mjs) in the run its header asks for, one at a time:
//   npm run build && node tests/run-browser-tests.mjs <playwright/index.mjs> [name filter]
// "dev"      - an isolated Vite dev server (the tests/*.html fixtures only exist there);
// "build"    - the product build served by vite preview (dist/; no StrictMode double effects, no dev chunks);
// "loopback" - the test serves dist/ itself (tests/fixture-preview.mjs) on the port given.
// Every test answers /api with fixtures (page.route or fixture-preview): no backend. The browser is the one each test
// launches - PLAYWRIGHT_CHANNEL where it reads it; the push tests and morning-brief-missing ask for channel "chrome".
// Ports: BROWSER_TESTS_PORT (default 15480) and the next ones. VITE_CACHE_DIR moves the dev server's dependency cache.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createServer, preview } from "vite";

const root = fileURLToPath(new URL("../", import.meta.url));
const [playwrightPath, filter] = process.argv.slice(2);
assert.ok(playwrightPath, "supply Playwright's index.mjs (and optionally a test name filter)");
assert.ok(existsSync(`${root}dist/index.html`), "build first: npm run build");

const TESTS = [
  ["calendar-a11y", "loopback"],
  ["chart-a11y", "dev"],
  ["chart-switch", "dev"],
  ["chart-older-bars", "build"],
  // the build: StrictMode's double effects on the dev server would double the request counts (#1342)
  ["chart-prefetch", "build"],
  // the build: the page-first-chart mark is module state, so measure the production bundle the LCP comes from (#1342)
  ["chart-first-draw", "build"],
  ["chart-read-tags", "dev"],
  ["chart-tail", "build"],
  ["chat-model-fallback", "loopback"],
  ["color-contrast", "loopback"],
  ["daily-resistance-context", "dev"],
  ["estimate-stream", "loopback"],
  ["extreme-fear", "dev"],
  ["feature-navigation", "dev"],
  // the build: the test counts the requests (#1403)
  ["guest-bottom-zone", "build"],
  ["history-keyboard", "loopback"],
  ["kr-flow-board", "dev"],
  ["kr-flow-board", "dev", "--menu"],
  ["kr-sector-flow", "loopback"],
  ["kr-short-sale", "loopback"],
  ["kr-stock-view", "dev"],
  ["line-alert-chart", "dev"],
  ["liquidations", "dev"],
  ["line-watch-settings", "loopback"],
  ["market-diagnosis", "dev"],
  ["market-watchboard", "dev"],
  ["market-watchboard", "dev", "--menu"],
  // the build: the dev server's StrictMode runs the summary poll twice, and the test counts the requests (#1309)
  ["mobile-summary-mini", "build"],
  ["morning-brief-missing", "loopback"],
  // the build: on the dev server the lazy MarketFlowPanel chunk can stay pending after a reload under page.clock
  ["option-flow", "build"],
  // #1410 the qrcode chunk name only exists in the build
  ["otp-qr-chunk", "loopback"],
  ["push-acceptance", "loopback"],
  ["push-flow-market", "loopback"],
  ["push-state", "loopback"],
  ["pwa-product", "loopback"],
  ["quote-board-status", "loopback"],
  ["run-explain-refresh", "loopback"],
  ["run-view-replay", "loopback"],
  // the build: StrictMode's double effects on the dev server would double the stream and request counts (#1308)
  ["sse-pause", "build"],
  ["stock-futures", "loopback"],
  ["stock-social", "dev"],
  // the build: the dev server's StrictMode runs the options effect twice, and the test counts the requests
  ["us-flow-board", "build"],
  ["weekly-map-chart", "loopback"],
];
const TIMEOUT_MS = 240_000;

const host = "127.0.0.1";
const first = Number(process.env.BROWSER_TESTS_PORT ?? 15480);
const picked = TESTS.filter(([name, , extra]) => !filter || `${name} ${extra ?? ""}`.includes(filter));
assert.ok(picked.length, `no browser test matches ${filter}`);

function run(args) {
  return new Promise((done) => {
    // async: the Vite servers live in this process and must keep answering while the test runs
    const child = spawn(process.execPath, args, { cwd: root, env: process.env, stdio: ["ignore", "pipe", "pipe"] });
    let out = "";
    child.stdout.on("data", (d) => { out += d; });
    child.stderr.on("data", (d) => { out += d; });
    const timer = setTimeout(() => child.kill(), TIMEOUT_MS);
    child.on("close", (code, signal) => { clearTimeout(timer); done({ code, signal, out }); });
  });
}

let dev = null, built = null;
const results = [];
try {
  if (picked.some(([, how]) => how === "dev")) {
    dev = await createServer({ root, logLevel: "warn", clearScreen: false, cacheDir: process.env.VITE_CACHE_DIR,
      server: { host, port: first, strictPort: true } });
    await dev.listen();
  }
  if (picked.some(([, how]) => how === "build")) {
    built = await preview({ root, logLevel: "warn", preview: { host, port: first + 1, strictPort: true } });
  }
  for (const [index, [name, how, extra]] of picked.entries()) {
    const file = `tests/${name}-playwright.mjs`;
    const args = how === "loopback" ? [file, playwrightPath, String(first + 2 + index)]
      : [file, `http://${host}:${how === "dev" ? first : first + 1}`, playwrightPath, ...(extra ? [extra] : [])];
    const started = Date.now();
    const { code, signal, out } = await run(args);
    const row = { test: extra ? `${name} ${extra}` : name, how, ok: code === 0, sec: Math.round((Date.now() - started) / 1000) };
    results.push(row);
    console.log(`${row.ok ? "PASS" : "FAIL"}  ${row.test.padEnd(28)} ${how.padEnd(8)} ${row.sec}s${signal ? ` (${signal})` : ""}`);
    // the end of the output: the error and where it was thrown
    if (!row.ok) console.log(out.split("\n").filter((line) => line.trim()).slice(-20).map((line) => `      ${line}`).join("\n"));
  }
} finally {
  await dev?.close();
  await new Promise((done) => (built ? built.httpServer.close(() => done()) : done()));
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} passed${failed.length ? ` - failed: ${failed.map((r) => r.test).join(", ")}` : ""}`);
process.exitCode = failed.length ? 1 : 0;
