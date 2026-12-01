// Uses an isolated product build: node tests/chart-tail-playwright.mjs <origin> <playwright/index.mjs>
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath, only] = process.argv.slice(2);
assert.ok(base && playwrightPath, "supply a Vite origin and Playwright index.mjs");
assert.equal(new URL(base).hostname, "127.0.0.1", "Serve the product build on loopback");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const interval = "5m";
const candle = (at, close) => ({ at, open: close, high: close, low: close, close, volume: 100 });
const original = candle("2026-11-23T14:15:00Z", 100.50);
const regular = candle("2026-11-23T14:15:00Z", 101.31);
const estimate = { ...candle("2026-11-23T14:25:00Z", 197.77), estimated: true, volume: 0 };
const actual = candle("2026-11-23T14:20:00Z", 106.37);
const returned = candle("2026-11-23T14:25:00Z", 108.31);

async function verify(browser, ticker, width) {
  const page = await browser.newPage({ viewport: { width, height: 900 }, serviceWorkers: "block" });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  try {
    await page.route(url => url.origin !== new URL(base).origin, route => route.abort("blockedbyclient"));
    await page.addInitScript(() => {
      window.chartLabels = new Set();
      const fillText = CanvasRenderingContext2D.prototype.fillText;
      CanvasRenderingContext2D.prototype.fillText = function (label, ...args) {
        window.chartLabels.add(label);
        return fillText.call(this, label, ...args);
      };
    });
    let stage = "regular";
    let lastResponse;
    const feed = ticker === "NQ=F" ? "yahoo" : ticker === "SOXL" ? "kis" : "toss";
    const delayed = ticker === "NQ=F";
    const quote = (bar, fields) => ({
      ticker, interval, bar, state: "updated", source: feed, price: bar.close, estimated: false,
      live: !delayed, session: "regular", price_at: bar.at, fetched_at: bar.at,
      delay_sec: delayed ? 612 : 0, series_source: "yahoo", ...fields,
    });
    const responses = {
      regular: quote(regular),
      estimate: quote(estimate, { state: "appended", estimated: true, live: true,
        source: "binance-estimate", session: "closed", delay_sec: 0 }),
      reopen: quote(actual, { state: delayed ? "updated" : "price_only",
        price: 150.50, price_at: "2026-11-23T14:30:00Z" }),
      returned: quote(returned),
    };
    await page.route("**/api/**", async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
      if (pathname === "/api/candles") {
        return route.fulfill({ json: { ticker, interval, source: "yahoo", fetched_at: original.at, bars: [original] } });
      }
      if (pathname === "/api/candles/live") {
        lastResponse = stage;
        if (responses[stage]) return route.fulfill({ json: responses[stage] });
      }
      return route.fulfill({ status: 503, json: { detail: "synthetic unavailable" } });
    });
    await page.clock.install();
    await page.goto(base + "/#/charts?" + new URLSearchParams({ t: ticker, iv: interval }));
    const chart = page.locator("section.price-chart").first();
    const tail = chart.locator(".chart-tail-tag");
    const live = chart.locator(".chart-live-tag");
    const feedName = delayed ? "야후" : feed === "kis" ? "실시간 · 한투" : "토스";
    const advance = async (next, elapsed = 3_100) => {
      const response = page.waitForResponse(r => new URL(r.url()).pathname === "/api/candles/live");
      stage = next;
      await page.clock.fastForward(elapsed);
      await response;
    };
    const drawn = close => page.waitForFunction(value => window.chartLabels.has(value), close, { timeout: 18_000 });
    const readTail = async (bar) => {
      if (!await tail.count()) return null;
      const snapshot = await page.waitForFunction(({ close, at }) => {
        const el = document.querySelector("section.price-chart")?.querySelector(".chart-tail-tag");
        const price = close.toLocaleString(undefined, { maximumFractionDigits: 2 });
        const text = el?.textContent?.trim();
        return el?.title === at && text?.includes("마지막 봉 " + price + " ·") ? { text, at } : null;
      }, bar, { timeout: 4_000 });
      try { return await snapshot.jsonValue(); } finally { await snapshot.dispose(); }
    };
    const tag = async (snapshot, bar, source) => {
      const formatted = await page.evaluate(value => value.toLocaleString(undefined, { maximumFractionDigits: 2 }), bar.close);
      const expected = "· 마지막 봉 " + formatted + " · " + source;
      assert.deepEqual(snapshot, { text: expected, at: bar.at },
        "Candle must have its own label. Quote displayed: " + await live.innerText());
    };

    await drawn("101.31");
    const regularTail = await readTail(regular);
    if (delayed) assert.match(await live.innerText(), /약 10분 지연/);
    await advance("estimate");
    await drawn("197.77");
    const estimatedTail = await readTail(estimate);
    assert.match(await live.innerText(), /장 마감/);

    await advance("unavailable");
    await chart.locator(".chart-live-stale").waitFor({ timeout: 8_000 });
    assert.equal(lastResponse, "unavailable");
    const staleTail = await readTail(estimate);
    assert.match(await live.innerText(), /다시 시도 중/);

    await page.evaluate(() => window.chartLabels.clear());
    await advance("reopen", 6_100);
    await drawn("106.37");
    await tag(await readTail(actual), actual, "야후");
    await tag(regularTail, regular, feedName);
    await tag(estimatedTail, estimate, "추정(바이낸스)");
    await tag(staleTail, estimate, "추정(바이낸스)");
    assert.match(await live.innerText(), /시세 150.5/);
    assert.ok((await live.innerText()).includes(feedName));
    assert.equal(await page.evaluate(() => window.chartLabels.has("197.77")), false);
    assert.doesNotMatch(await live.innerText(), /다시 시도 중/);

    await advance("returned");
    await drawn("108.31");
    await tag(await readTail(returned), returned, feedName);
    assert.deepEqual(errors, []);
    console.log(ticker + " " + width + "px · regular, estimated, failed, and restored tails match the canvas");
  } finally {
    await page.close();
  }
}

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL, args: ["--disable-gpu"] });
try {
  const tickers = ["SOXL", "NQ=F", "KORU", "005930.KS"];
  assert.ok(!only || tickers.includes(only), "Unknown ticker");
  for (const ticker of only ? [only] : tickers) {
    await verify(browser, ticker, ticker === "KORU" || ticker === "005930.KS" ? 390 : 1440);
  }
} finally {
  await browser.close();
}
