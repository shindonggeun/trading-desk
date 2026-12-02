// Uses an isolated product build: node tests/chart-older-bars-playwright.mjs <origin> <playwright/index.mjs>
// #1265 Opening a chart asks for its first page of bars only. Older bars come when a person drags to the left end.
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath] = process.argv.slice(2);
assert.ok(base && playwrightPath, "supply a Vite origin and Playwright index.mjs");
assert.equal(new URL(base).hostname, "127.0.0.1", "Serve the product build on loopback");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const ticker = "NVDA";
const DAY = 86_400_000;
const last = Date.parse("2026-11-27T00:00:00Z");

function bars(count) {
  return Array.from({ length: count }, (_, i) => {
    const close = 100 + ((count - i) % 17);
    return { at: new Date(last - (count - 1 - i) * DAY).toISOString(), open: close, high: close + 1, low: close - 1, close, volume: 1000 };
  });
}

async function verify(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 900 }, serviceWorkers: "block" });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const counts = [];
  try {
    await page.route(url => url.origin !== new URL(base).origin, route => route.abort("blockedbyclient"));
    await page.route("**/api/**", async route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
      if (url.pathname === "/api/candles") {
        const count = Number(url.searchParams.get("count"));
        counts.push(count);
        return route.fulfill({ json: { ticker, interval: "1d", source: "yahoo", fetched_at: new Date(last).toISOString(), bars: bars(count) } });
      }
      return route.fulfill({ status: 503, json: { detail: "synthetic unavailable" } });
    });
    await page.goto(base + "/#/chart/" + ticker + "?interval=1d");
    const canvas = page.locator("section.price-chart .tv-lightweight-charts canvas").first();
    await canvas.waitFor({ timeout: 15_000 });
    // the first drawing fits every bar, so the left edge is the first bar — that alone must not ask for more
    await page.waitForTimeout(1_500);
    assert.deepEqual(counts, [130], "Opening the chart must ask for the first page only");

    const box = await canvas.boundingBox();
    assert.ok(box, "chart canvas has a box");
    const older = page.waitForRequest(r => new URL(r.url()).pathname === "/api/candles" && new URL(r.url()).searchParams.get("count") === "260",
      { timeout: 8_000 });
    const y = box.y + box.height / 2;
    await page.mouse.move(box.x + box.width * 0.3, y);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.8, y, { steps: 8 });
    await page.mouse.up();
    await older;
    assert.deepEqual(errors, []);
    console.log(width + "px · first page only on open, older bars after dragging to the left end");
  } finally {
    await page.close();
  }
}

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL, args: ["--disable-gpu"] });
try {
  for (const width of [1440, 390]) await verify(browser, width);
} finally {
  await browser.close();
}
