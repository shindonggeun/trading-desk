// node tests/mobile-summary-mini-playwright.mjs <product-build-origin> <playwright/index.mjs>
// #1309 the product build (vite preview; tests/run-browser-tests.mjs): the dev server's StrictMode runs effects twice,
// so the request count below would not hold there.
//  1. 390 dashboard summary row: the three index quotes come from ONE /api/batch/candles request (no per-ticker
//     /api/candles?count=5), and a server without the batch route (404 between deploys) still fills the row one by one.
//  2. #/mini whose screen chunk 404s (an old chunk right after a deploy): the window shows the compact reload notice
//     inside the 640x76 strip instead of going blank, and the reload button fits in the strip.
//  3. the same failure in the Document PiP window (Chrome · Edge): the notice shows inside the PiP.
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath] = process.argv.slice(2);
assert.ok(base && playwrightPath, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });

const INDEX = ["^KS11", "^KQ11", "NQ=F"];
const CLOSES = { "^KS11": [2500, 2550], "^KQ11": [700, 693], "NQ=F": [21000, 21210] };
const candles = (ticker) => ({
  ticker, interval: "1d", source: "fixture", fetched_at: "2026-12-10T00:00:00Z",
  bars: CLOSES[ticker].map((close, i) => ({ at: `2026-12-0${8 + i}`, open: close, high: close, low: close, close, volume: 1 })),
});

async function summaryPage({ batchRoute }) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  const seen = { batch: [], single: [] };
  await page.route("**/api/**", (route) => {
    const { pathname, searchParams } = new URL(route.request().url());
    if (pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
    if (pathname === "/api/runs") return route.fulfill({ json: { items: [] } });
    if (pathname === "/api/batch/candles") {
      const tickers = (searchParams.get("tickers") ?? "").split(",");
      // only the summary row's request (count=5) — a MarketBoard batch (count 63/78) is not this test's business
      if (INDEX.every((t) => tickers.includes(t)) && searchParams.get("count") === "5") {
        seen.batch.push({ tickers, interval: searchParams.get("interval"), count: searchParams.get("count") });
        if (!batchRoute) return route.fulfill({ status: 404, json: { detail: "Not Found" } });
        return route.fulfill({ json: { kind: "candles", items: Object.fromEntries(tickers.map((t) => [t, candles(t)])) } });
      }
    }
    if (pathname === "/api/candles" && INDEX.includes(searchParams.get("ticker")) && searchParams.get("count") === "5") {
      seen.single.push(searchParams.get("ticker"));
      return route.fulfill({ json: candles(searchParams.get("ticker")) });
    }
    // everything else on the dashboard: not this test's business
    return route.fulfill({ status: 404, json: { detail: "Not Found" } });
  });
  await page.goto(`${base}/#/`);
  const row = page.getByRole("group", { name: "시장 요약" });
  await row.waitFor({ timeout: 20_000 });
  for (const name of ["코스피", "코스닥", "나스닥100 선물"]) await row.getByText(name).waitFor({ timeout: 10_000 });
  // the +2.00% / -1.00% / +1.00% from the last two daily closes
  const text = await row.innerText();
  for (const pct of ["+2.00%", "-1.00%", "+1.00%"]) assert.ok(text.includes(pct), `summary row shows ${pct}: ${text}`);
  await page.waitForTimeout(1500);   // a stray per-ticker request would have gone out by now
  return { page, seen };
}

try {
  {
    const { page, seen } = await summaryPage({ batchRoute: true });
    assert.equal(seen.batch.length, 1, `one batch request for the three indices: ${JSON.stringify(seen.batch)}`);
    assert.deepEqual([...seen.batch[0].tickers].sort(), [...INDEX].sort());
    assert.equal(seen.batch[0].interval, "1d");
    assert.equal(seen.batch[0].count, "5");
    assert.deepEqual(seen.single, [], "no per-ticker /api/candles?count=5 for the summary row");
    await page.close();
  }
  {
    // a server without /api/batch/candles (404 between deploys): batchGet falls back to one request per ticker
    const { page, seen } = await summaryPage({ batchRoute: false });
    assert.equal(seen.batch.length, 1);
    assert.deepEqual([...seen.single].sort(), [...INDEX].sort());
    await page.close();
  }
  {
    // #/mini as the popup opens it (640x76 strip), its screen chunk gone after a deploy
    const page = await browser.newPage({ viewport: { width: 640, height: 76 } });
    let chunk = 0;
    await page.route(/\/assets\/MiniWindow-[\w-]+\.js$/, (route) => { chunk++; return route.fulfill({ status: 404, body: "" }); });
    await page.route("**/api/**", (route) => route.fulfill({ status: 404, json: { detail: "Not Found" } }));
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto(`${base}/#/mini`);
    const notice = page.getByRole("alert");
    await notice.waitFor({ timeout: 15_000 });
    assert.ok(chunk >= 1, "the MiniWindow chunk was asked for");
    assert.match(await notice.innerText(), /작은 창을 불러오지 못했습니다/);
    const reload = notice.getByRole("button", { name: "새로 고침" });
    assert.ok(await reload.isVisible());
    const box = await reload.boundingBox();
    assert.ok(box && box.y >= 0 && box.y + box.height <= 76 && box.x + box.width <= 640, `reload button inside the strip: ${JSON.stringify(box)}`);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= 640), true, "no sideways scroll");
    if (process.env.MINI_SHOT) await page.screenshot({ path: process.env.MINI_SHOT });
    // the reload button reloads; once the chunk is back the window draws as usual
    await page.unroute(/\/assets\/MiniWindow-[\w-]+\.js$/);
    await Promise.all([page.waitForEvent("load"), reload.click()]);
    await page.locator(".mini-items, .mini-login").first().waitFor({ timeout: 15_000 });
    assert.equal(await page.locator(".chunk-failed").count(), 0);
    await page.close();
  }
  {
    // Chrome · Edge open the mini window as Document PiP from the header button: its chunk 404 shows the notice inside
    // the PiP (a popup would be blocked — requestWindow used up the click's user activation)
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await page.route(/\/assets\/MiniWindow-[\w-]+\.js$/, (route) => route.fulfill({ status: 404, body: "" }));
    await page.route("**/api/**", (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
      if (pathname === "/api/runs") return route.fulfill({ json: { items: [] } });
      return route.fulfill({ status: 404, json: { detail: "Not Found" } });
    });
    await page.goto(`${base}/#/`);
    if (await page.evaluate(() => typeof window.documentPictureInPicture?.requestWindow === "function")) {
      const popups = [];
      page.on("popup", (p) => popups.push(p));
      await page.getByRole("button", { name: "작은 창 띄우기" }).click();
      await page.waitForFunction(() => window.documentPictureInPicture.window?.document.querySelector(".chunk-failed-compact"),
        null, { timeout: 15_000 });
      const text = await page.evaluate(() => window.documentPictureInPicture.window.document.body.innerText);
      assert.match(text, /작은 창을 불러오지 못했습니다/);
      assert.match(text, /새로 고침/);
      // Playwright reports the PiP window itself as a popup (about:blank); the #/mini popup fallback must not open
      assert.deepEqual(popups.map((p) => p.url()).filter((u) => u.includes("#/mini")), [], "no #/mini popup on top of the PiP");
    } else {
      console.log("this browser has no Document PiP — the PiP chunk-failure case is skipped");
    }
    await page.close();
  }
  console.log("mobile summary + mini chunk failure: ok");
} finally {
  await browser.close();
}
