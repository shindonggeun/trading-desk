// node tests/kr-sector-flow-playwright.mjs <playwright/index.mjs> [loopback-port]   (after npm run build)
// #1453 국장 업종 흐름 카드: 화면에 들어온 뒤에만 요청, 기간 전환 · 정렬, 빈 상태 · 이력 부족 · 오류 안내(390 · 1440).
// KSF_SHOTS=<폴더> 를 주면 화면마다 스크린샷을 남긴다.
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const API = "/api/market/kr-sectors";

const NAMES = ["자동차", "반도체", "헬스케어", "은행", "에너지화학", "철강", "방송통신", "건설", "증권", "기계장비", "보험",
  "운송", "경기소비재", "필수소비재", "K콘텐츠", "정보기술", "유틸리티"];
const BENCH = { "1d": 0.5, "5d": -1.2, "20d": 10.25 };
const round = (x) => Math.round(x * 100) / 100;
const cell = (pct, period) => ({ pct, excess_pct: round(pct - BENCH[period]), reason: null });
const none = (reason) => ({ pct: null, excess_pct: null, reason });

/** 1일은 앞 업종일수록, 5일은 뒤 업종일수록 강하다. 20일은 두 자리 수(가장 넓은 칸) */
function full() {
  return {
    as_of: "2026-12-24", expected: "2026-12-24", stale: false, reason: null, source: "krx",
    benchmark: { name: "KRX 300", returns: Object.fromEntries(Object.entries(BENCH).map(([k, pct]) => [k, { pct, reason: null }])) },
    items: NAMES.map((name, i) => ({
      name, index: `KRX ${name}`,
      returns: { "1d": cell(round(2 - i * 0.25), "1d"), "5d": cell(round(-4 + i * 0.5), "5d"), "20d": cell(round(-30.25 + i * 4), "20d") },
      value: { krw: 1e12, avg20_krw: 8e11, ratio: 1.25, reason: null },
    })),
  };
}
const empty = (reason) => ({ as_of: null, expected: "2026-12-24", stale: true, reason, source: "krx", benchmark: null, items: [] });
function changed(edit) {
  const body = full();
  edit(body);
  return body;
}
const noExcess = (b) => {
  for (const p of Object.keys(BENCH)) {
    b.benchmark.returns[p] = { pct: null, reason: "missing_row" };
    for (const i of b.items) i.returns[p] = { ...i.returns[p], excess_pct: null, reason: "no_benchmark" };
  }
};

/** 이름 → 확인. 응답은 BODIES, 돌려주는 값은 기대하는 요청 수(없으면 1) */
const SCENARIOS = {
  async full({ card, expectText, rows, press }) {
    await expectText(/전 영업일 마감 · 2026-12-24 · KRX/);
    await expectText(/장중 값이 아니며, .*다음 영업일 오전 8시 30분 이후/);
    assert.equal((await rows()).length, NAMES.length);
    // 1일: 초과 큰 순 — 숫자의 부호와 글자가 색 없이도 방향을 말한다
    let r = await rows();
    assert.deepEqual(r[0], ["자동차", "+2.00% 오름", "+1.50%p 강함", "1.25배"]);
    assert.deepEqual(r[8], ["증권", "0.00% 보합", "−0.50%p 약함", "1.25배"]);
    assert.deepEqual(r.at(-1), ["유틸리티", "−2.00% 내림", "−2.50%p 약함", "1.25배"]);
    await press("5일");
    r = await rows();
    assert.deepEqual(r[0], ["유틸리티", "+4.00% 오름", "+5.20%p 강함", "1.25배"]);
    assert.deepEqual(r.at(-1).slice(0, 3), ["자동차", "−4.00% 내림", "−2.80%p 약함"]);
    await expectText(/KRX 300 5일 −1\.20% 내림/);
    await press("20일");
    assert.deepEqual((await rows()).at(-1).slice(0, 3), ["자동차", "−30.25% 내림", "−40.50%p 약함"]);
    assert.equal(await card.getByRole("columnheader").nth(1).textContent(), "20일 등락률");
  },
  async notCollected({ card, expectText }) {
    await expectText(/아직 수집 전입니다/);
    assert.equal(await card.getByRole("table").count(), 0);
    assert.equal(await card.getByRole("button").count(), 0);
  },
  async noKey({ card, expectText }) {
    await expectText(/KRX 인증키가 없어/);
    assert.equal(await card.getByRole("table").count(), 0);
  },
  async shortHistory({ card, expectText, rows, press }) {
    assert.deepEqual((await rows())[0], ["자동차", "+2.00% 오름", "+1.50%p 강함", "— 이력 부족"]);
    await expectText(/거래대금 배수를 계산할 수 없습니다 — 쌓인 거래일 이력이 부족합니다/);
    await press("20일");
    await expectText(/20일 등락률을 계산할 수 없습니다 — 쌓인 거래일 이력이 부족합니다/);
    assert.equal(await card.getByRole("table").count(), 0);
    await press("5일");
    assert.equal((await rows()).length, NAMES.length);
  },
  async stale({ card, expectText, rows }) {
    await expectText(/지난 마감 · 2026-12-23 · KRX/);
    await expectText(/2026-12-24 마감 자료가 없어 그 전 값을 보입니다\. KRX 지수 서비스의 이용 승인이 필요합니다/);
    assert.ok(!(await card.textContent()).includes("전 영업일 마감"));
    // 한 업종만 빈 칸이면 0 이 아니라 이유를 적고 맨 뒤로
    assert.deepEqual((await rows()).at(-1), ["자동차", "— 값 없음", "— 값 없음", "1.25배"]);
  },
  async noBenchmark({ expectText, rows, press }) {
    await expectText(/KRX 300 값이 없어 초과 등락률 대신 등락률 순으로/);
    await press("5일");
    assert.deepEqual((await rows())[0], ["유틸리티", "+4.00% 오름", "— KRX 300 없음", "1.25배"]);
  },
  // 값 · 빈 상태를 받은 뒤 갱신이 실패하면 받은 것을 남기고 실패를 알린다
  async refreshFailed({ page, expectText, rows }) {
    assert.equal((await rows()).length, NAMES.length);
    await page.clock.fastForward("31:00");
    await expectText(/갱신 · 다시 시도 중/);
    assert.equal((await rows()).length, NAMES.length);
    return 2;
  },
  async emptyRefreshFailed({ page, expectText }) {
    await expectText(/아직 수집 전입니다/);
    await page.clock.fastForward("31:00");
    await expectText(/아직 수집 전입니다.*갱신 · 다시 시도 중/);
    return 2;
  },
  async failed({ card }) {
    const alert = card.getByRole("alert");
    await alert.waitFor();
    assert.match(await alert.textContent(), /국장 업종 흐름을 불러오지 못했습니다/);
    assert.equal(await card.getByRole("table").count(), 0);
  },
};
const BODIES = {
  full: full(),
  notCollected: empty("not_collected"),
  noKey: empty("no_key"),
  shortHistory: changed((b) => {
    b.benchmark.returns["20d"] = { pct: null, reason: "short_history" };
    for (const i of b.items) { i.returns["20d"] = none("short_history"); i.value = { ...i.value, avg20_krw: null, ratio: null, reason: "short_history" }; }
  }),
  stale: changed((b) => {
    Object.assign(b, { as_of: "2026-12-23", stale: true, reason: "not_approved" });
    b.items[0].returns["1d"] = none("missing_row");
  }),
  noBenchmark: changed(noExcess),
  refreshFailed: [full(), null],
  emptyRefreshFailed: [empty("not_collected"), null],
  failed: null,
};

// 종목이 많은 섹터 — 카드가 첫 화면 밖에 있다
const sectors = [{ id: 1, name: "시험 섹터", position: 0,
  tickers: Array.from({ length: 40 }, (_, i) => ({ ticker: `T${String.fromCharCode(65 + (i % 26))}${String.fromCharCode(65 + Math.floor(i / 26))}`, name: `종목 ${i + 1}` })) }];
const server = await startFixturePreview(Number(portArg ?? 15471), (req, res, url) => {
  if (req.method === "GET" && url.pathname === "/api/sectors") return fixtureJson(res, sectors);
  return false;
});

async function verify(browser, width, name) {
  const mobile = width === 390;
  const context = await browser.newContext({
    viewport: { width, height: 900 }, isMobile: mobile, hasTouch: mobile, serviceWorkers: "block",
  });
  try {
    await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    const page = await context.newPage();
    page.setDefaultTimeout(10_000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    let asked = 0;
    await page.route((url) => url.pathname === API, (route) => {
      asked += 1;
      const body = Array.isArray(BODIES[name]) ? BODIES[name][asked - 1] : BODIES[name];
      return route.fulfill(body ? { json: body } : { status: 500, json: { detail: "synthetic failure" } });
    });
    if (Array.isArray(BODIES[name])) await page.clock.install();
    await page.goto(`${server.origin}/#/sectors`);
    // 첫 화면: 종목과 급등락 카드는 그렸지만 업종 자료는 아직 묻지 않는다
    await page.locator("#sector-movers").waitFor({ state: "attached" });
    const waiting = page.locator(".when-visible-wait");
    await waiting.waitFor({ state: "attached" });
    await page.waitForLoadState("networkidle");
    assert.equal(asked, 0, `${width}px ${name}: asked before the card was in view`);
    await waiting.scrollIntoViewIfNeeded();
    const card = page.getByRole("region", { name: "국장 업종 흐름" });
    await card.waitFor();
    // 넓으면 급등락 주범 카드 옆, 좁으면 그 아래
    const [own, movers] = [await card.boundingBox(), await page.locator("#sector-movers").boundingBox()];
    assert.ok(mobile ? own.y >= movers.y + movers.height : own.x >= movers.x + movers.width && own.y === movers.y, `${width}px ${name}: card place`);
    const expectText = (text) => card.getByText(text).first().waitFor();
    const rows = async () => {
      await card.getByRole("table").waitFor();
      return card.locator("tbody tr").evaluateAll((trs) => trs.map((tr) => [...tr.children].map((c) => c.textContent)));
    };
    const fits = async (what) => {
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth) <= width, `${width}px ${name} ${what}: page overflow`);
      assert.ok(await card.evaluate((el) => {
        const { right } = el.getBoundingClientRect();
        return el.scrollWidth <= el.clientWidth && [...el.querySelectorAll("*")].every((c) => c.getBoundingClientRect().right <= right + 0.5);
      }), `${width}px ${name} ${what}: card overflow`);
    };
    const press = async (label) => {
      const button = card.getByRole("button", { name: label, exact: true });
      await button.click();
      assert.equal(await button.getAttribute("aria-pressed"), "true");
      assert.equal(await card.locator("[aria-pressed=true]").count(), 1);
      await fits(label);
    };
    const requests = await SCENARIOS[name]({ page, card, expectText, rows, press }) ?? 1;
    await fits("end");
    assert.equal(asked, requests, `${width}px ${name}: period changes ask nothing`);
    assert.deepEqual(errors, []);
    if (process.env.KSF_SHOTS) await page.screenshot({ fullPage: true, path: `${process.env.KSF_SHOTS}/${name}-${width}.png` });
    console.log(`${width}px · ${name}: ok`);
  } finally {
    await context.close();
  }
}

try {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL, args: ["--disable-gpu"] });
  try {
    for (const name of Object.keys(SCENARIOS)) await Promise.all([390, 1440].map((width) => verify(browser, width, name)));
  } finally {
    await browser.close();
  }
} finally {
  await server.close();
}
