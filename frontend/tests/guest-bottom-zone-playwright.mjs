// node tests/guest-bottom-zone-playwright.mjs <product-build-origin> <playwright/index.mjs>
// #1403 the dashboard's bottom zones (3 indices + 24 favourites). The product build: StrictMode's double effects would
// double the request counts.
//  1. the owner, and an account the page knows nothing of yet: one request with all 27, as before.
//  2. a guest: the indices first and drawn while the favourites are still being read, then 8 at a time, one after
//     another; nothing is left out of what the owner's one request asks.
//  3. what the page learns: a status without the diagnostics or the account's 403 says guest, for the next first look;
//     the end of the session forgets it.
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath] = process.argv.slice(2);
assert.ok(base && playwrightPath, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });

const KEY = "desk.guestView";
const INDEX = ["^KS11", "^NDX", "^SOX"];
const FAVORITES = Array.from({ length: 24 }, (_, i) => `FAV${i + 1}`);
const NEAR = "FAV24";    // the only favourite near its bottom, in the last part
const zone = (ticker) => ({ ticker, supported: true, score: 50, drawdown_pct: 20, ladder: [],
  stage: ticker === NEAR ? "approach" : "none" });

async function open({ stored = null, role = true, portfolio = 404, signedIn = true, hold = false, fail = "" } = {}) {
  const context = await browser.newContext({ viewport: { width: 1920, height: 1080 }, serviceWorkers: "block" });
  const page = await context.newPage();
  if (stored) {
    await page.addInitScript(([key, value]) => {
      if (!sessionStorage.getItem("seeded")) localStorage.setItem(key, value);
      sessionStorage.setItem("seeded", "1");
    }, [KEY, stored]);
  }
  const seen = { asked: [], now: 0, most: 0, release: () => {} };
  const gate = hold ? new Promise((r) => { seen.release = r; }) : Promise.resolve();
  await page.route("**/api/**", async (route) => {
    const { pathname, searchParams } = new URL(route.request().url());
    if (pathname === "/api/auth/me") {
      return signedIn ? route.fulfill({ json: { username: "fixture", otp_enabled: false } })
        : route.fulfill({ status: 401, json: { detail: "login required" } });
    }
    if (pathname === "/api/favorites") {
      return route.fulfill({ json: FAVORITES.map((ticker) => ({ ticker, name: ticker, created_at: "2026-12-01T00:00:00Z" })) });
    }
    if (pathname === "/api/status") {
      return route.fulfill({ json: { now: new Date().toISOString(), jobs: [], cooldowns: {}, ...(role ? { role: "all" } : {}) } });
    }
    if (pathname.startsWith("/api/portfolio")) return route.fulfill({ status: portfolio, json: { detail: "fixture" } });
    if (pathname === "/api/batch/bottom-zone") {
      const tickers = searchParams.get("tickers").split(",");
      seen.asked.push(tickers);
      seen.most = Math.max(seen.most, ++seen.now);
      if (seen.asked.length > 1) await gate;
      await new Promise((r) => setTimeout(r, 50));
      seen.now -= 1;
      if (fail && tickers.includes(fail)) return route.fulfill({ status: 503, json: { detail: "fixture" } });
      return route.fulfill({ json: { kind: "bottom-zone", items: Object.fromEntries(tickers.map((t) => [t, zone(t)])) } });
    }
    return route.fulfill({ status: 404, json: { detail: "Not Found" } });
  });
  await page.goto(`${base}/#/`);
  return { context, page, seen };
}
const rows = (page) => page.locator(".bz-rows li");
const kept = (page) => page.evaluate((key) => localStorage.getItem(key), KEY);
const learned = (page, value) => page.waitForFunction(([key, want]) => localStorage.getItem(key) === want, [KEY, value]);
const all = [...INDEX, ...FAVORITES];

try {
  {
    const { context, page, seen } = await open();
    await rows(page).nth(3).waitFor({ timeout: 20_000 });
    await page.waitForTimeout(500);    // a further part would have gone out by now
    assert.deepEqual(seen.asked, [all], "the owner's page asks every ticker in one request");
    assert.equal(await kept(page), null);
    await context.close();
  }
  {
    const { context, page, seen } = await open({ stored: "account", hold: true });
    await rows(page).nth(2).waitFor({ timeout: 20_000 });
    assert.equal(await rows(page).count(), 3, "the indices are drawn before the favourites come");
    await page.getByText("즐겨찾기 종목을 살펴보는 중").waitFor();
    seen.release();
    await rows(page).filter({ hasText: NEAR }).waitFor({ timeout: 10_000 });
    await page.getByText("즐겨찾기 종목을 살펴보는 중").waitFor({ state: "detached" });
    assert.deepEqual(seen.asked.map((part) => part.length), [3, 8, 8, 8]);
    assert.deepEqual(seen.asked.flat(), all, "the parts are the same tickers in the same order");
    assert.equal(seen.most, 1, "one part at a time");
    assert.equal(await kept(page), "account", "a legacy status, full for every account, does not undo the account's 403");
    await context.close();
  }
  {
    const { context, page, seen } = await open({ role: false });
    await learned(page, "status");
    // this first look, in one part or four, is over before the count starts again
    await rows(page).filter({ hasText: NEAR }).waitFor({ timeout: 20_000 });
    seen.asked.length = 0;
    await page.reload();
    await rows(page).filter({ hasText: NEAR }).waitFor({ timeout: 20_000 });
    assert.deepEqual(seen.asked.map((part) => part.length), [3, 8, 8, 8], "the next first look asks in parts");
    await context.close();
  }
  {
    const { context, page, seen } = await open({ stored: "account", fail: "FAV9" });
    await rows(page).filter({ hasText: NEAR }).waitFor({ timeout: 20_000 });
    assert.deepEqual(seen.asked.map((part) => part.length), [3, 8, 8, 8], "a part that fails does not stop the next");
    await context.close();
  }
  {
    const { context, page } = await open({ portfolio: 403 });
    await learned(page, "account");
    await context.close();
  }
  {
    const { context, page } = await open({ stored: "account", signedIn: false });
    await learned(page, null);
    await context.close();
  }
  console.log("guest bottom zones OK");
} finally {
  await browser.close();
}
