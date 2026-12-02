// Isolated Vite: node tests/chart-switch-playwright.mjs <origin> <playwright/index.mjs> [ticker|interval]
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath, mode] = process.argv.slice(2);
assert.ok(base && playwrightPath && (!mode || mode === "ticker" || mode === "interval"),
  "supply a Vite origin and Playwright index.mjs; optional mode is ticker or interval");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const origin = new URL(base).origin;
const start = { ticker: "SOXL", interval: "5m" };
const other = {
  ticker: { ticker: "KORU", interval: "5m" },
  interval: { ticker: "SOXL", interval: "15m" },
};
const stamp = minute => `2026-11-23T14:${minute}:00Z`;
const candle = (at, close) => ({ at, open: close, high: close, low: close, close, volume: 100 });
const href = ({ ticker, interval }) => `#/charts?t=${ticker}&iv=${interval}`;
const isStartLive = url => url.pathname === "/api/candles/live" && url.searchParams.get("ticker") === start.ticker
  && url.searchParams.get("interval") === start.interval;
const waitPrice = (page, value, timeout = 12_000) =>
  page.waitForFunction(price => window.chartLabels.has(price), value, { timeout });

async function checkSwitch(browser, kind) {
  const second = other[kind];
  const estimate = kind === "ticker";
  const oldPrice = estimate ? 197.77 : 193.77;
  const oldBar = { ...candle(stamp(20), oldPrice), ...(estimate ? { estimated: true, volume: 0 } : {}) };
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: "en-US", serviceWorkers: "block" });
  const releaseOld = Promise.withResolvers();
  const oldSettled = Promise.withResolvers();
  let startReads = 0;
  let returning = false;

  try {
    await page.addInitScript(() => {
      window.chartLabels = new Set();
      const fillText = CanvasRenderingContext2D.prototype.fillText;
      CanvasRenderingContext2D.prototype.fillText = function (label, ...args) {
        window.chartLabels.add(label);
        return fillText.call(this, label, ...args);
      };
    });
    await page.route("**/*", async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort("blockedbyclient");
      if (!url.pathname.startsWith("/api/")) return route.continue();
      if (url.pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
      const ticker = url.searchParams.get("ticker"), interval = url.searchParams.get("interval");
      const isStart = ticker === start.ticker && interval === start.interval;
      if (url.pathname === "/api/candles") {
        const bar = isStart && returning ? candle(stamp(20), 106.37)
          : candle(stamp(15), isStart ? 100.51 : 87.16);
        return route.fulfill({ json: { ticker, interval, source: "yahoo", fetched_at: bar.at, bars: [bar] } });
      }
      if (url.pathname === "/api/candles/live") {
        const held = isStart && ++startReads === 1;
        if (held) await releaseOld.promise;
        // #1241 the reopened chart paints its own base bar first: a live bar of the same minute answered before that
        // paint replaces its close, and 106.37 would never be drawn (the check below then waits for nothing)
        else if (isStart && returning) {
          await page.waitForFunction(() => window.chartLabels.has("106.37"), null, { timeout: 12_000 }).catch(() => {});
        }
        const bar = held ? oldBar : isStart ? candle(stamp(20), 120.53)
          : candle(stamp(interval === "15m" ? 30 : 20), 88.43);
        const estimated = held && estimate;
        try {
          await route.fulfill({ json: {
            ticker, interval, bar, state: "appended", estimated, live: true,
            source: estimated ? "binance-estimate" : "kis", session: estimated ? "pre" : "regular",
            price: bar.close, price_at: bar.at, fetched_at: bar.at, delay_sec: 0, series_source: "yahoo",
          } });
        } catch (error) {
          if (!held) throw error; // The selected chart can abort the held request during cleanup.
        } finally {
          if (held) oldSettled.resolve();
        }
        return;
      }
      return route.fulfill({ status: 503, json: { detail: "synthetic unavailable" } });
    });

    const change = async selection => {
      if (kind === "ticker") {
        await page.evaluate(hash => { window.location.hash = hash; }, href(selection));
      } else {
        const group = page.getByRole("group", { name: "봉 주기" });
        await group.getByRole("button", { name: selection.interval === "5m" ? "5분" : "15분", exact: true }).click();
      }
      await page.waitForURL(url => url.hash === href(selection));
    };
    await Promise.all([
      page.waitForRequest(request => isStartLive(new URL(request.url())), { timeout: 12_000 }),
      page.goto(origin + "/" + href(start)),
    ]);
    await waitPrice(page, "100.51");
    await change(second);
    await waitPrice(page, "88.43");

    returning = true;
    await change(start);
    await waitPrice(page, "106.37");
    // The new selection must fetch and paint its own live price while the first request is still held.
    const updated = await waitPrice(page, "120.53", 6_000).then(() => true, () => false);
    releaseOld.resolve();
    await oldSettled.promise;
    if (!updated) {
      const stalePainted = await waitPrice(page, String(oldPrice), 2_500).then(() => true, () => false);
      assert.fail(`${kind}: reopening the original selection reused its pending live request; stale candle painted: ${stalePainted}`);
    }
    // Let another poll complete after the old request settles. The price-axis recorder catches even transient paints.
    await page.waitForResponse(async response => isStartLive(new URL(response.url())) && response.ok()
      && (await response.json()).price === 120.53, { timeout: 10_000 });
    assert.equal(await page.evaluate(price => window.chartLabels.has(price), String(oldPrice)), false,
      `${kind}: a late previous candle must never paint on the reopened chart`);
    console.log(`${kind}: the reopened chart ignored the delayed ${estimate ? "estimate" : "real"} candle`);
  } finally {
    releaseOld.resolve();
    await page.close();
  }
}

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
try {
  for (const kind of mode ? [mode] : Object.keys(other)) await checkSwitch(browser, kind);
} finally {
  await browser.close();
}
