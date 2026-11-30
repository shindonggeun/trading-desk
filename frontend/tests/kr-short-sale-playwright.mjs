// node tests/kr-short-sale-playwright.mjs <playwright/index.mjs> [loopback-port]
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const pendingDay = "2026-10-08", priorDay = "2026-10-07", balanceDay = "2026-10-06";
const samsung = "005930.KS", hynix = "000660.KS", ecopro = "247540.KQ";
const outage = "999999.KQ", failure = "999998.KQ";
const point = (as_of, ratio_pct, status = "available") => ({ as_of, ratio_pct, status });
const series = (status, latest = null, stale = false) => ({ status, latest, stale });
const unavailable = series("source_unavailable");
const prior = point(priorDay, 1.23);
const zero = point(pendingDay, 0);
const balance = point(balanceDay, 1.25);

function domestic(ticker, trade, history, holdings, source) {
  return {
    ticker, supported: true, reason: trade.status === "source_unavailable" ? trade.status : null,
    short: null, options: null, verdict: null, errors: null,
    sources: trade.latest || holdings.latest ? ["krx"] : [], fetched_at: `${pendingDay}T10:00:00+09:00`,
    kr_short: {
      ticker, market: ticker.endsWith(".KS") ? "KOSPI" : "KOSDAQ", status: trade.status, source,
      trade: { ...trade, history }, balance: holdings,
    },
  };
}

// #980 + #979 observed presentation contract, with synthetic values; #886 injected zero and separate balance date.
const fixtures = new Map([
  [samsung, domestic(samsung, series("not_published", prior), [prior, point(pendingDay, null, "not_published")], unavailable, "kis")],
  [hynix, domestic(hynix, series("available", zero), [point(priorDay, null, "zero_denominator"), zero], series("available", balance), null)],
  [ecopro, domestic(ecopro, unavailable, [], unavailable, null)],
  [outage, domestic(outage, series("source_error", prior, true), [prior, point(pendingDay, null, "source_error")], unavailable, "kis")],
]);

const us = {
  ticker: "NVDA", supported: true, reason: null, verdict: null, errors: null, sources: ["FINRA", "Cboe"],
  fetched_at: `${pendingDay}T21:00:00Z`,
  short: {
    volume_ratio: 42.5, volume_ratio_5d: 41, volume_ratio_20d: 40, as_of: priorDay, days: 20, trend: "steady",
    crowded: false, interest: { pct_float: 2.4, days_to_cover: 1.2, shares: 100, change_pct: null, as_of: balanceDay },
  },
  options: {
    spot: 100, expiries: ["2026-10-16"], put_call_oi: 0.8, put_call_volume: 0.7,
    near: { expiry: "2026-10-16", put_call_oi: 0.8, put_call_volume: 0.7 }, call_oi: 100, put_oi: 80,
    call_walls: [], put_walls: [], max_pain: { expiry: "2026-10-16", strike: null, distance_pct: null },
    implied_move: null, lean: "balanced", source: "Cboe",
  },
};

let state;
const server = await startFixturePreview(Number(portArg ?? 15464), (req, res, url) => {
  if (req.method !== "GET") return;
  if (url.pathname === "/api/positioning") {
    const ticker = url.searchParams.get("ticker");
    state.single.push(ticker);
    if (ticker === samsung && state.hold) {
      const release = state.hold;
      state.hold = null;
      release(res);
      return true;
    }
    const data = fixtures.get(ticker);
    return data ? fixtureJson(res, data) : fixtureJson(res, { detail: "synthetic transport failure" }, 503);
  }
  if (url.pathname === "/api/sectors") {
    return fixtureJson(res, [{ id: 1, position: 0, name: "테스트 미국", tickers: [{ ticker: "NVDA", name: "NVDA" }] }]);
  }
  if (url.pathname === "/api/positioning/batch") {
    const tickers = url.searchParams.get("tickers");
    state.batch.push(tickers);
    return fixtureJson(res, { items: tickers === "NVDA" ? [us] : [] });
  }
});

async function widthMatches(page, width) {
  assert.equal(await page.evaluate(() => innerWidth), width);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "Page overflow");
}

async function verify(browser, width) {
  let hold;
  const held = new Promise((resolve) => { hold = resolve; });
  state = { single: [], batch: [], hold };
  const mobile = width === 390;
  const context = await browser.newContext({ viewport: { width, height: 900 }, isMobile: mobile, hasTouch: mobile, serviceWorkers: "block" });
  try {
    await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const initialRequest = page.waitForRequest((req) => {
      const url = new URL(req.url());
      return url.pathname === "/api/positioning" && url.searchParams.get("ticker") === samsung;
    });
    await page.goto(`${server.origin}/#/?flow=short&shortTicker=${samsung}`);
    await initialRequest;
    const card = page.getByRole("region", { name: "국내 공매도" });
    const data = card.locator(".kr-short-data");
    await data.getByText("공매도 자료를 불러오는 중…", { exact: true }).waitFor();
    assert.equal(await data.getAttribute("aria-busy"), "true");
    assert.equal(await data.locator(".kr-short-ratio").count(), 0);
    fixtureJson(await held, fixtures.get(samsung));

    const trade = card.locator(".kr-short-metric").filter({ hasText: "공매도 거래대금 비중" });
    const holdings = card.locator(".kr-short-metric").filter({ hasText: "공매도 순보유잔고 비중" });
    await trade.getByText("1.23%", { exact: true }).waitFor();
    assert.equal(await data.getAttribute("aria-busy"), "false");
    assert.match(await trade.innerText(), /최신 공표일 2026-10-07[\s\S]*미공표/);
    assert.match(await holdings.innerText(), /—[\s\S]*잔고 기준일 —[\s\S]*공급자 미제공/);
    await card.getByText("출처: 한국투자증권 공매도 일별추이(KRX 시장 기준)", { exact: true }).waitFor();
    const summary = card.getByText("거래일별 비중과 공표 상태", { exact: true });
    await summary.press("Enter");
    const today = card.getByRole("row", { name: `${pendingDay} — 미공표` });
    await today.waitFor();
    assert.equal(await today.getByRole("cell", { name: "0%", exact: true }).count(), 0);
    await widthMatches(page, width);

    const quick = card.getByRole("group", { name: "국내 공매도 종목 빠른 선택" });
    await quick.getByRole("button", { name: "삼성전자", exact: true }).focus();
    await page.keyboard.press("Tab");
    const sk = quick.getByRole("button", { name: "SK하이닉스", exact: true });
    assert.ok(await sk.evaluate((button) => document.activeElement === button));
    await page.keyboard.press("Space");
    await trade.getByText("0%", { exact: true }).waitFor();
    assert.equal(await sk.getAttribute("aria-pressed"), "true");
    assert.match(await trade.innerText(), /최신 공표일 2026-10-08/);
    assert.match(await holdings.innerText(), /1\.25%[\s\S]*잔고 기준일 2026-10-06/);
    await summary.press("Space");
    await card.getByRole("row", { name: `${priorDay} — 분모 0` }).waitFor();
    await card.getByRole("row", { name: `${pendingDay} 0% 공표` }).waitFor();

    await quick.getByRole("button", { name: "에코프로비엠", exact: true }).press("Enter");
    await trade.getByText("원천 미구성", { exact: true }).waitFor();
    assert.match(await trade.innerText(), /—[\s\S]*최신 공표일 —/);
    assert.match(await holdings.innerText(), /—[\s\S]*원천 미구성/);
    assert.equal(await card.locator(".kr-short-history").count(), 0);
    assert.equal(await card.getByText(/출처:/).count(), 0);

    const search = card.getByRole("combobox", { name: "국내 종목 검색" });
    await search.fill("NVDA");
    await search.press("Enter");
    await card.getByRole("alert").getByText(/코스피·코스닥 종목을 선택/).waitFor();
    await search.fill(outage);
    await search.press("Enter");
    await trade.getByText("지연 · 원천 조회 오류", { exact: true }).waitFor();
    assert.match(await trade.innerText(), /1\.23%[\s\S]*최신 공표일 2026-10-07/);
    await search.fill(failure);
    await search.press("Enter");
    await data.getByText("공매도 자료를 불러오지 못했습니다.", { exact: true }).waitFor();
    assert.equal(await data.getAttribute("aria-busy"), "false");
    assert.equal(await data.locator(".kr-short-ratio").count(), 0);
    await widthMatches(page, width);

    await page.goto(`${server.origin}/#/sectors`);
    const stock = page.locator(".sector-tile").filter({ hasText: "NVDA" });
    await stock.press("Enter");
    const sheet = page.getByRole("dialog", { name: "NVDA 요약" });
    await sheet.getByText(/42\.5%/).waitFor();
    assert.match(await sheet.innerText(), /공매도 거래 비중[\s\S]*공매도 잔고 유통주식의 2\.4%[\s\S]*풋\/콜 미결제약정[\s\S]*0\.8[\s\S]*FINRA · Cboe/);
    assert.equal(await card.count(), 0);
    assert.ok(state.single.every((ticker) => [samsung, hynix, ecopro, outage, failure].includes(ticker)));
    assert.ok(state.batch.includes("NVDA"));
    await widthMatches(page, width);
    await page.keyboard.press("Escape");
    await sheet.waitFor({ state: "hidden" });
    assert.ok(await stock.evaluate((button) => document.activeElement === button));
    assert.deepEqual(errors, []);
    console.log(`${width}px · domestic publication, zero/missing, balance date, loading/error, keyboard and US positioning passed`);
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ channel: "chrome" });
  for (const width of [390, 1440]) await verify(browser, width);
} finally {
  try {
    await browser?.close();
  } finally {
    await server.close();
  }
}
