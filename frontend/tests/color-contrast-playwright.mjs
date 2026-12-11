// #1286 axe color-contrast(serious) 0 on the run view, the dashboard and settings - light and dark, 390 and 1440.
// #1377 also futures · backtest · review: the secondary text inside a pressed chip (.chip-on .muted - trading hours,
// expectancy R, filter counts) sits on --surface-3. Every such node must be judged by axe and PASS; "incomplete"
// (axe skips short text such as a count) or never judged fails too, so a short number cannot slip by again.
//   node tests/color-contrast-playwright.mjs <playwright/index.mjs> [loopback-port]
// axe-core comes from node_modules (CI installs it with Playwright: npm install --no-save axe-core) or AXE_CORE_PATH.
// The run view answers from tests/contrast-run-fixture.json (one DESK_FAKE_RUNS run); every other /api is 503 or
// empty, so the dashboard and settings are checked in their loading · error · empty states.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const axePath = process.env.AXE_CORE_PATH ?? createRequire(import.meta.url).resolve("axe-core/axe.min.js");
const axeSource = readFileSync(axePath, "utf8");

const fixture = JSON.parse(readFileSync(new URL("./contrast-run-fixture.json", import.meta.url), "utf8"));
const { run } = fixture;
const events = fixture.events.map((event) =>
  event.type === "plan" ? { ...event, data: run.plan } : event.type === "outlook" ? { ...event, data: run.outlook } : event);
const stream = events.map((event) => `id: ${event.seq}\ndata: ${JSON.stringify(event)}\n\n`).join("");

const agg = (plans, r) => ({ plans, filled: plans, settled: plans, t2: 0, t1_be: 0, stop: 0, time_stop: 0, flat: 0, open: 0,
  unfilled: 0, fill_rate: 0.5, t1_first_rate: 0.4, median_r: r, expectancy_r: r, expectancy_per_plan_r: r,
  mae_atr_median: 0.8, mfe_atr_median: 1.1 });
const summary = (horizon, label, r) => ({ horizon, label, generated_at: "2026-12-01T00:00:00Z", start: "2024-01-02",
  end: "2026-11-28", tickers: ["SPY", "QQQ"], plans: 120, filled: 60, expectancy_r: r, commit: null, stale: false });
const BACKTEST_LIST = [summary("swing", "스윙", -0.004), summary("intraday", "단타", 0.012)];
const BACKTEST_REPORT = {
  version: 1, horizon: "swing", tickers: ["SPY", "QQQ"], start: "2024-01-02", end: "2026-11-28",
  generated_at: "2026-12-01T00:00:00Z", commit: null, stale: false, costs: { bps_per_side: 5 },
  baseline: agg(120, -0.004), by_setup: { "long:dip_catch": agg(70, 0.02) }, by_regime: {}, by_steps: {},
  by_ticker: { SPY: agg(60, -0.01) }, crash_windows: {},
  split: { cut: "2026-01-02", embargo_days: 5, train: agg(90, 0.01), valid: agg(30, -0.03) },
  equity: { basis: "plan_day", days: ["2025-12-01", "2026-01-05", "2026-02-02"],
    series: { all: [0, 0.4, -0.2], "long:dip_catch": [0, 0.3, 0.5] }, max_dd: { all: 0.6 }, trades: { all: 60 } },
  notes: [],
};
const fill = (order_id, side, alignment) => ({ order_id, symbol: "AAPL", ticker: "AAPL", name: "Apple", side, quantity: 1,
  price: 190, fee: 0, currency: "USD", filled_at: "2026-12-01T15:00:00Z", alignment, entry_gap_pct: null, outcome: null,
  realized: null, plan: alignment === "no_plan" ? null : { run_id: run.id, trade_date: "2026-11-30", rating: "Buy",
    bias: "long", entry_price: 188, stop_loss: 180, price_target: 205 } });
const REVIEW = { supported: true, source: "fixture", fills: [fill("o1", "BUY", "with_plan"), fill("o2", "SELL", "no_plan")],
  summary: { fills: 2, with_plan: 1, against_plan: 0, plan_flat: 0, no_plan: 1,
    outcomes: { target: 0, stop: 0, both: 0, open: 0 }, realized_pnl: {} }, errors: [] };

const server = await startFixturePreview(Number(portArg ?? 15479), (req, res, url) => {
  if (req.method !== "GET") return false;
  const path = url.pathname;
  if (path === `/api/runs/${run.id}`) return fixtureJson(res, run);
  if (path === `/api/runs/${run.id}/stream`) {
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
    res.end(stream);
    return true;
  }
  if (path === "/api/config") return fixtureJson(res, fixture.config);
  if (path === "/api/positioning") return fixtureJson(res, fixture.positioning);
  if (path === "/api/bottom-zone") return fixtureJson(res, fixture.bottomZone);
  if (path === "/api/quote") return fixtureJson(res, fixture.quote);
  if (path === "/api/tips" && url.searchParams.get("ticker")) return fixtureJson(res, fixture.tips);
  if (path === "/api/favorites") return fixtureJson(res, []);
  // #1377 just enough for the chips with a .muted part to render (numbers are made up)
  if (path === "/api/market/futures/quote") return fixtureJson(res, { supported: false, error: "fixture", session: "day", market: "closed" });
  if (path === "/api/backtest/reports") return fixtureJson(res, BACKTEST_LIST);
  if (path === "/api/backtest/reports/swing") return fixtureJson(res, BACKTEST_REPORT);
  if (path === "/api/review") return fixtureJson(res, REVIEW);
  return false;
});

const PAGES = [
  // the summary tab: Hold chip (--flat), horizon fit chips, trade map stop (--danger), reference rows
  { name: "run", hash: `#/runs/${run.id}`, ready: ".hz-board .hz-fit-chip" },
  { name: "dashboard", hash: "#/", ready: ".app-main" },
  { name: "settings", hash: "#/settings", ready: ".app-main h1, .app-main h2" },
  // #1377 pressed chips with a .muted part: session hours, expectancy R per report, filter counts.
  // chipMuted = how many .chip-on .muted nodes must be on the page (each judged PASS by axe)
  { name: "futures day", hash: "#/futures?session=day&iv=5m", ready: ".fv-head .chip-on .muted", chipMuted: 1 },
  { name: "futures night", hash: "#/futures?session=night&iv=5m", ready: ".fv-head .chip-on .muted", chipMuted: 1 },
  { name: "backtest", hash: "#/backtest", ready: ".bt-equity .chip-on", chipMuted: 1 },
  { name: "review", hash: "#/review", ready: ".review-filters .chip-on .muted", chipMuted: 1 },
];

async function contrastViolations(page) {
  await page.addScriptTag({ content: axeSource });
  return page.evaluate(async () => {
    const result = await window.axe.run(document, { runOnly: ["color-contrast"], resultTypes: ["violations", "passes", "incomplete"] });
    const seriousNodes = result.violations.flatMap((rule) => rule.nodes
      .filter((node) => node.impact === "serious" || node.impact === "critical").map((node) => ({ rule, node })));
    const found = seriousNodes.map(({ rule, node }) => `${node.target.join(" ")} - ${(node.any[0] ?? {}).message ?? rule.help}`);
    const serious = new Set(seriousNodes.map(({ node }) => document.querySelector(node.target.join(" "))));
    // #1377 the text inside a pressed chip must be judged and pass - incomplete or never judged fails
    const verdict = new Map();
    for (const [kind, list] of [["pass", result.passes], ["violation", result.violations], ["incomplete", result.incomplete]]) {
      for (const rule of list) for (const node of rule.nodes) {
        const el = document.querySelector(node.target.join(" "));
        if (el && !verdict.has(el)) verdict.set(el, kind === "pass" ? "pass" : `${kind}: ${node.any[0]?.message ?? rule.help}`);
      }
    }
    // shown on screen (a clipped 1px .sr-only label is not) and enabled (WCAG exempts disabled controls; axe skips them)
    const shown = (el) => el.checkVisibility({ visibilityProperty: true, contentVisibilityAuto: true })
      && el.getBoundingClientRect().width > 1 && el.getBoundingClientRect().height > 1
      && !el.closest(':disabled, [aria-disabled="true"]');
    const ownText = (el) => [...el.childNodes].filter((n) => n.nodeType === Node.TEXT_NODE).map((n) => n.textContent).join("").trim();
    const pressed = [...document.querySelectorAll(".chip-on")].flatMap((chip) => [chip, ...chip.querySelectorAll("*")])
      .filter((el) => ownText(el) && shown(el));
    for (const el of pressed) {
      if (verdict.get(el) === "pass" || serious.has(el)) continue;   // a serious violation is listed above already
      // a lone mark (✓ · —) that axe skips or calls non-text is not text; a mark judged too short (×) still fails
      if (!/[\p{L}\p{N}]/u.test(ownText(el)) && !(verdict.get(el) ?? "").includes("too short")) continue;
      found.push(`${el.tagName.toLowerCase()}.${[...el.classList].join(".")} "${el.textContent.trim().slice(0, 24)}" in .chip-on - ${verdict.get(el) ?? "not judged"}`);
    }
    return found;
  });
}

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
const failures = [];
try {
  for (const colorScheme of ["light", "dark"]) {
    for (const width of [390, 1440]) {
      const mobile = width === 390;
      const context = await browser.newContext({ colorScheme, viewport: { width, height: 900 }, hasTouch: mobile,
        isMobile: mobile, serviceWorkers: "block", reducedMotion: "reduce" });
      await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
      for (const { name, hash, ready, chipMuted } of PAGES) {
        const page = await context.newPage();
        await page.goto(`${server.origin}/${hash}`);
        await page.locator(ready).first().waitFor({ timeout: 20_000 });
        await page.waitForLoadState("networkidle").catch(() => {});
        await page.waitForTimeout(600);   // fade-ins and late lazy chunks
        if (chipMuted) {
          const n = await page.locator(".chip-on .muted:visible").count();   // a hidden one would be skipped above
          if (n < chipMuted) failures.push(`${colorScheme} ${width} ${name}: ${n} .chip-on .muted, want ${chipMuted}+`);
        }
        const found = await contrastViolations(page);
        console.log(`${found.length ? "FAIL" : "ok  "} ${colorScheme} ${width} ${name}: ${found.length}`);
        for (const line of found) failures.push(`${colorScheme} ${width} ${name}: ${line}`);
        await page.close();
      }
      await context.close();
    }
  }
} finally {
  await browser.close();
  await server.close();
}
assert.deepEqual(failures, [], `axe color-contrast violations:\n${failures.join("\n")}`);
console.log("color contrast: 0 serious violations on run · dashboard · settings · futures · backtest · review, light · dark, 390 · 1440"
  + " - pressed-chip text judged and passing");
