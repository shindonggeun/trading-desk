// Isolated Vite: node tests/chart-tail-playwright.mjs <origin> <playwright/index.mjs>
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath] = process.argv.slice(2);
assert.ok(base && playwrightPath, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
const candle = (at, close) => ({ at, open: close, high: close, low: close, close, volume: 100 });
const original = candle("2026-11-23T14:15:00Z", 100.50);
const estimate = { ...candle("2026-11-23T14:25:00Z", 197.77), estimated: true, volume: 0 };
const actual = candle("2026-11-23T14:20:00Z", 106.37);
const ticker = "SOXL";
const interval = "5m";
let estimated = true;

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: "block" });
  await page.addInitScript(() => {
    window.chartLabels = new Set();
    const fillText = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function (label, ...args) {
      window.chartLabels.add(label);
      return fillText.call(this, label, ...args);
    };
  });
  await page.route("**/api/**", async route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
    if (pathname === "/api/candles") {
      return route.fulfill({ json: { ticker, interval, source: "yahoo", fetched_at: original.at, bars: [original] } });
    }
    if (pathname === "/api/candles/live") {
      const bar = estimated ? estimate : actual;
      return route.fulfill({ json: {
        ticker, interval, bar, state: estimated ? "appended" : "price_only",
        source: estimated ? "binance-estimate" : "kis", estimated, live: true,
        session: estimated ? "pre" : "regular", price: estimated ? estimate.close : 150.50,
        price_at: estimated ? bar.at : "2026-11-23T14:30:00Z", fetched_at: bar.at, delay_sec: 0,
        series_source: "yahoo",
      } });
    }
    return route.fulfill({ status: 503, json: { detail: "synthetic unavailable" } });
  });

  await page.goto(base + "/#/charts?t=SOXL&iv=5m");
  await page.waitForFunction(() => window.chartLabels.has("197.77"));
  await page.evaluate(() => window.chartLabels.clear());
  estimated = false;
  await page.waitForFunction(() => window.chartLabels.has("106.37"), null, { timeout: 12_000 });
  console.log("SOXL restored the earlier source candle after the estimate");
} finally {
  await browser.close();
}
