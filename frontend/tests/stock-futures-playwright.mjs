// node tests/stock-futures-playwright.mjs <playwright/index.mjs> [loopback-port]   (after npm run build)
// #1454 국장 종목 화면 "선물" 탭: 열 때만 요청, 키보드로 탭 이동, 추이 · 표 · 조합 풀이, 빈 상태마다 이유(390 · 1440).
// SF_SHOTS=<폴더> 를 주면 상황마다 스크린샷을 남긴다.
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

/** 최신이 앞인 n 거래일(주말만 뺀다). 큰 종목의 자릿수 — 가장 넓은 칸 */
function items(n) {
  const out = [];
  for (let at = Date.UTC(2026, 11, 23); out.length < n; at -= 86_400_000) {
    const d = new Date(at), i = out.length;
    if (d.getUTCDay() % 6 === 0) continue;
    const date = d.toISOString().slice(0, 10);
    out.push({ date, spot: 171_500 - i * 300, oi: 12_345_678 - i * 10_000, oi_change: i % 3 ? -123_456 : 234_567, change_reason: null, adjusted: false,
      volume: 1_234_567 + i, contracts: 9, expiry: date <= "2026-12-10" ? "2026-12-10" : "2027-01-14",
      settle: 171_850 - i * 300, basis: i % 2 ? -1_250 : 350, basis_pct: i % 2 ? -0.73 : 0.2, rolling: false });
  }
  return out;
}
const body = (edit = {}) => ({ ticker: "005930.KS", name: "삼성전자", status: "ok", reason: null, source: "krx", product: "삼성전자 선물", verified: true,
  as_of: "2026-12-23", expected: "2026-12-23", stale: false, stale_reason: null, items: items(60), ...edit });
const none = (status, reason = null, edit = {}) => body({ status, reason, product: null, verified: false, items: [], ...edit });
const nothing = { as_of: null, stale: true };

const patched = items(60);
Object.assign(patched[0], { oi_change: null, change_reason: "adjusted", adjusted: true, basis: null, basis_pct: null, settle: null });
Object.assign(patched[5], { oi: null, oi_change: null, change_reason: "missing_value", volume: null });

const table = (panel) => panel.getByRole("table", { name: "일별 주식선물" });
/** 이름 → [종목, 응답(null = 500, 배열 = 차례로), 확인]. 빈 상태는 정규식 하나 */
const SCENARIOS = {
  full: ["005930.KS", body(), async ({ panel, says, page }) => {
    await says(/전 영업일 마감 · 2026-12-23 · KRX · 삼성전자 선물/);
    await says(/주가가 오르고 미결제약정도 늘었습니다/);
    await says(/매수 · 매도 주체는 이 자료로 알 수 없으며, 매매 신호가 아닙니다/);
    await says(/최근월물이 바뀐 날/);
    assert.equal(await panel.locator(".sfp-plot").count(), 5);
    const rows = table(panel).locator("tbody tr");
    assert.equal(await rows.count(), 20);
    assert.deepEqual(await rows.first().locator("th, td").evaluateAll((cs) => cs.map((c) => [...c.childNodes].map((n) => n.textContent).join("|"))),
      ["12-23", "171,500", "+234,567|12,345,678", "1,234,567", "+350|+0.20%"]);
    await panel.getByRole("button", { name: "60일 모두 보기" }).click();
    assert.equal(await rows.count(), 60);
    // 날짜 고르기: 키보드와 포인터 모두 다섯 값을 함께 바꾼다
    const charts = panel.getByRole("slider");
    await charts.focus();
    await page.keyboard.press("ArrowLeft");
    assert.match(await charts.getAttribute("aria-valuetext"), /^2026-12-22 주가 종가 171,200원, .*증감 -123,456계약, .*베이시스 -1,250원$/);
    await page.keyboard.press("Home");
    assert.equal(await charts.getAttribute("aria-valuenow"), "0");
    const box = await charts.boundingBox();
    await charts.dispatchEvent("pointerdown", { clientX: box.x + box.width - 2, clientY: box.y + 5, pointerType: "touch" });
    assert.equal(await charts.getAttribute("aria-valuenow"), "59");
    // 터치로 세로 스크롤을 시작하면(pointercancel) 고른 날이 남지 않는다
    await charts.dispatchEvent("pointerdown", { clientX: box.x + 5, clientY: box.y + 5, pointerType: "touch" });
    await panel.getByText("2026-10-01", { exact: true }).waitFor();
    await charts.dispatchEvent("pointercancel", { pointerType: "touch" });
    await says(/2026-12-23 \(가장 최근\)/);
    // 탭이 차트 아래로 내려가는 폭에서도 작은 차트의 높이는 그대로
    const { width } = page.viewportSize();
    if (width === 1440) {
      await page.setViewportSize({ width: 1080, height: 900 });
      const plot = await panel.locator(".sfp-plot").first().boundingBox();
      assert.ok(plot.width > 700 && plot.height < 60, `1080: ${plot.width}×${plot.height}`);
      if (process.env.SF_SHOTS) await panel.screenshot({ path: `${process.env.SF_SHOTS}/full-1080.png` });
      await page.setViewportSize({ width, height: 900 });
    }
  }],
  // 값을 받은 뒤 갱신이 실패하면 받은 값을 남기고 실패를 알린다
  refreshFailed: ["005930.KS", [body({ items: items(30).map((d, i) => ({ ...d, rolling: i < 3 })) }), null], async ({ panel, says, page }) => {
    await says(/최근월물 만기\(2027-01-14\)가 가까워/);
    await page.clock.fastForward("31:00");
    await says(/갱신 · 다시 시도 중/);
    assert.equal(await table(panel).locator("tbody tr").count(), 20);
  }],
  gaps: ["005930.KS", body({ items: patched, verified: false, stale: true, stale_reason: "not_approved", expected: "2026-12-24" }), async ({ panel, says }) => {
    await says(/지난 마감 · 2026-12-23 · KRX/);
    await says(/2026-12-24 마감 자료가 없어 그 전 값을 보입니다\. KRX 주식선물 서비스의 이용 승인이 필요합니다/);
    await says(/주가 종가와 대조하지 못했습니다/);
    await says(/직전 거래일과 비교할 값이 없어/);
    const first = await table(panel).locator("tbody tr").first().innerText();
    assert.match(first, /조정/);
    assert.match(first, /— 계약 조정/);
    assert.match(await table(panel).locator("tbody tr").nth(5).innerText(), /— 값 없음/);
  }],
  oneDay: ["005930.KS", body({ items: [{ ...items(1)[0], oi_change: null, change_reason: "missing_day" }] }), async ({ panel, says }) => {
    await says(/하루치 자료만 있어/);
    assert.equal(await panel.locator("svg").count(), 0);
    assert.equal(await table(panel).locator("tbody tr").count(), 1);
  }],
  noFutures: ["000020.KS", none("no_futures"), /이 종목은 주식선물이 없습니다/],
  kosdaq: ["247540.KQ", none("unmapped", "kosdaq", { as_of: null, expected: null }), /코스닥 종목의 주식선물은 제공 범위 밖입니다\. 선물이 없다는 뜻은 아닙니다/],
  mismatch: ["005930.KS", none("unmapped", "price_mismatch"), /종가와 맞지 않아 값을 표시하지 않습니다/],
  collecting: ["005930.KS", none("collecting", "not_collected", { ...nothing, stale_reason: "not_collected" }), /자료를 모으는 중입니다\. 아직 받지 못했습니다/],
  notApproved: ["005930.KS", none("collecting", "not_approved", { ...nothing, stale_reason: "not_approved" }), /저장된 주식선물 자료가 없습니다\. KRX 주식선물 서비스의 이용 승인/],
  noKey: ["005930.KS", none("no_key", null, { ...nothing, stale_reason: "no_key" }), /KRX 인증키가 없어/],
  failed: ["005930.KS", null, /주식선물을 읽지 못했습니다 — 요청이 실패했습니다/],
};

const server = await startFixturePreview(Number(portArg ?? 15473), () => false);

async function verify(browser, width, name) {
  const [ticker, answer, check] = SCENARIOS[name];
  const mobile = width === 390;
  const context = await browser.newContext({ viewport: { width, height: 900 }, isMobile: mobile, hasTouch: mobile, serviceWorkers: "block",
    colorScheme: mobile ? "light" : "dark" });
  try {
    await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    const page = await context.newPage();
    page.setDefaultTimeout(10_000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const asked = [];
    await page.route((url) => url.pathname === "/api/stock/futures", (route) => {
      asked.push(new URL(route.request().url()).searchParams.get("ticker"));
      const now = Array.isArray(answer) ? answer[Math.min(asked.length, answer.length) - 1] : answer;
      return route.fulfill(now ? { json: now } : { status: 500, json: { detail: "synthetic failure" } });
    });
    if (Array.isArray(answer)) await page.clock.install();
    await page.goto(`${server.origin}/#/chart/${ticker}?name=${encodeURIComponent("시험종목")}&interval=1d`);
    const side = page.getByRole("region", { name: "시험종목 수급" });
    const tab = (label) => side.getByRole("tab", { name: label, exact: true });
    await tab("투자자 동향").focus();
    // 키보드: 투자자 동향 → 시간대별 → 선물 → (한 바퀴) 투자자 동향 → 선물. 선물을 열기 전에는 묻지 않는다
    await page.keyboard.press("ArrowRight");
    assert.equal(await tab("시간대별").getAttribute("aria-selected"), "true");
    await side.getByRole("tabpanel", { name: "시간대별" }).getByText(/시간대별 동향을 읽지 못했습니다/).waitFor();
    assert.deepEqual(asked, [], `${width}px ${name}: asked before the tab was opened`);
    await page.keyboard.press("ArrowRight");
    const opened = async () => {
      assert.equal(await tab("선물").getAttribute("aria-selected"), "true");
      assert.ok(await tab("선물").evaluate((el) => el === document.activeElement));
    };
    await opened();
    const panel = side.getByRole("tabpanel", { name: "선물" });
    const says = (text) => panel.getByText(text).first().waitFor();
    if (typeof check === "function") await check({ page, panel, says });
    else {
      await says(check);
      assert.equal(await panel.locator("svg, table").count(), 0, `${width}px ${name}: 빈 차트나 표가 남았다`);
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth) <= width, `${width}px ${name}: page overflow`);
    const wide = await side.evaluate((el) => {
      const { right } = el.getBoundingClientRect();
      return [el, ...el.querySelectorAll("*")].filter((c) => c.getBoundingClientRect().right > right + 0.5 || (c.matches("div, table") && c.scrollWidth > c.clientWidth + 1))
        .map((c) => `${c.tagName}.${c.className}`);
    });
    assert.deepEqual(wide, [], `${width}px ${name}: 수급 칸 넘침`);
    if (process.env.SF_SHOTS) await side.screenshot({ path: `${process.env.SF_SHOTS}/${name}-${width}.png` });
    await tab("선물").focus();
    await page.keyboard.press("ArrowRight");
    assert.equal(await tab("투자자 동향").getAttribute("aria-selected"), "true");
    assert.equal(await panel.count(), 0);
    await page.keyboard.press("ArrowLeft");
    await opened();
    assert.ok(asked.length >= 1 && asked.every((t) => t === ticker), `${width}px ${name}: ${asked}`);
    assert.deepEqual(errors, []);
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
