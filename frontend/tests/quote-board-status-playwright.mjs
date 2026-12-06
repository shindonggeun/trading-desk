// node tests/quote-board-status-playwright.mjs <playwright/index.mjs> [loopback-port] [scenario]
// #1287 시세판 머리 줄: 원천 없음 · 실패 · 볼 종목 없음이 25초 뒤에도 "불러오는 중" 에 멈추지 않고, 정상이면 갱신 시각을 보인다(390 · 1440).
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg, only] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

// 평일(수) 한국 시각 21:00 — 주말 묶음이 저절로 뜨지 않는 날
const NOW = Date.parse("2026-12-02T21:00:00+09:00");
const iso = (time) => new Date(time).toISOString();
const unavailable = (ticker) => ({
  ticker, state: "unavailable", price: null, change_pct: null, close: null, close_date: null, source: null,
  session: "closed", quote_source: null, fetched_at: null,
});
const estimate = (ticker) => ({
  ticker, state: "estimate", price: 101, change_pct: 1, close: 100, close_date: "2026-12-02",
  source: { kind: "binance_perp_mark", contract: "TESTUSDT", basis: null, multiple: 1 },
  session: "closed", quote_source: "binance-estimate", fetched_at: iso(NOW - 30_000),
});

const SCENARIOS = {
  "no-source": { favorites: ["NVDA"], status: "empty", text: /^시세 원천 없음/ },
  failed: { favorites: ["NVDA"], status: "failed", text: /불러오지 못함 — 서버에서 오류가 났습니다\./ },
  "no-watch": { favorites: [], status: "idle", text: /^볼 종목 없음$/ },
  ok: { favorites: ["NVDA"], status: "updated", text: /갱신$/ },
  // 값을 받은 뒤 실패: 마지막 값의 시각 + 실패 꼬리, 사유는 툴팁
  "stale-fail": { favorites: ["NVDA"], status: "updated", text: /갱신 · .+ 갱신 실패 — 마지막 값$/, title: "서버에서 오류가 났습니다." },
};
assert.ok(!only || SCENARIOS[only], "Unknown quote-board-status scenario");

let state;
const server = await startFixturePreview(Number(portArg ?? 15470), (req, res, url) => {
  if (!state || req.method !== "GET") return;
  if (url.pathname === "/api/favorites") return fixtureJson(res, state.favorites.map((ticker) => ({ ticker, name: ticker })));
  if (url.pathname === "/api/estimates") {
    state.requests += 1;
    if (state.name === "failed" || (state.name === "stale-fail" && state.requests > 1)) {
      return fixtureJson(res, { detail: "synthetic failure" }, 500);
    }
    const keys = (url.searchParams.get("tickers") ?? "").split(",").filter(Boolean);
    return fixtureJson(res, { items: keys.map(state.name === "no-source" ? unavailable : estimate) });
  }
  return false;
});

async function eventually(probe, label) {
  const limit = Date.now() + 8_000;
  while (Date.now() < limit) {
    if (await probe()) return;
    await delay(25);
  }
  throw new Error(`Timed out: ${label}`);
}

async function verify(browser, width, name) {
  const want = SCENARIOS[name];
  state = { name, favorites: want.favorites, requests: 0 };
  const mobile = width === 390;
  const context = await browser.newContext({
    viewport: { width, height: 900 }, isMobile: mobile, hasTouch: mobile, serviceWorkers: "block",
  });
  try {
    await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    // 주말 · 장 마감 묶음은 접어 둔다 — 머리 줄이 지금 묶음(관심 종목)만 말하는지 본다
    await page.addInitScript(() => localStorage.setItem("desk.board.weekend.open", "false"));
    await page.clock.install({ time: NOW - 1_000 });
    await page.clock.pauseAt(NOW);
    await page.goto(`${server.origin}/#/live`);
    const board = page.getByRole("region", { name: "시세판" });
    const head = board.locator(".qb-status");
    await eventually(async () => {
      await page.clock.runFor(100);
      return await head.count() > 0;
    }, `${width}px ${name}: board head`);
    // 원천 없음 · 실패에서도 25초 뒤 "불러오는 중" 이 아니다(점검에서 멈췄던 시간)
    await page.clock.runFor(25_000);
    await eventually(async () => {
      await page.clock.runFor(100);
      return await head.getAttribute("data-status") === want.status && want.text.test((await head.textContent())?.trim() ?? "");
    }, `${width}px ${name}: status ${want.status}, saw ${await head.getAttribute("data-status")} "${await head.textContent()}"`);
    const text = (await head.textContent())?.trim() ?? "";
    assert.match(text, want.text, `${width}px ${name}: "${text}"`);
    assert.ok(!text.includes("불러오는 중"), `${width}px ${name}: still loading after 25s`);
    if (want.title) assert.equal(await head.getAttribute("title"), want.title);
    if (name !== "no-watch") assert.ok(state.requests > 0, "The board should have asked /api/estimates");
    // 관심 종목이 없으면 내용 없는 "관심 종목" 묶음 머리를 남기지 않는다
    const watchHead = board.locator(".qb-group-head", { hasText: "관심 종목" });
    assert.equal(await watchHead.count(), want.favorites.length ? 1 : 0, `${width}px ${name}: 관심 종목 head`);
    // 머리 줄이 좁은 화면에서도 카드 밖으로 넘치지 않는다
    const box = await head.boundingBox();
    const card = await board.boundingBox();
    assert.ok(box && card && box.x >= card.x - 1 && box.x + box.width <= card.x + card.width + 1, `${width}px ${name}: head overflows`);
    assert.equal(await page.evaluate(() => innerWidth), width);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "Page overflow");
    assert.deepEqual(errors, []);
    console.log(`${width}px · ${name}: ${text}`);
  } finally {
    await context.close();
  }
}

try {
  for (const width of [390, 1440]) {
    const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL, args: ["--disable-gpu"] });
    try {
      for (const name of only ? [only] : Object.keys(SCENARIOS)) await verify(browser, width, name);
    } finally {
      await browser.close();
    }
  }
} finally {
  await server.close();
}
