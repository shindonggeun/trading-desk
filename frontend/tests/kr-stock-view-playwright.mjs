// #1272 국장 종목 한 화면 — node tests/kr-stock-view-playwright.mjs <origin> <playwright/index.mjs>
// 장중(수 10:00 KST): 실시간 현재가 · 정규장 배지 · 차트 · 투자자 동향 · 시간대별.
// 주말(토 11:00 KST): 같은 화면이 추정가 · 휴장 배지 · 원천 배지로, 시간대별은 직전 거래일.
// 원천 실패: 투자자 · 추정이 503 이어도 차트는 그려지고 비는 구역에 이유. 390 · 1440 모두.
// #1321 차트 읽기 · 내 체결 픽스처: 1440 에서 탭 칸이 옆이어도 가격 캔버스가 600px 이상, 보조 칸은 차트 아래. 크게 보기는 옆 칸.
// 1080(카드 · 크게 보기 내용 폭 1000 남짓): 쌓인 배치에서 읽기 칸은 차트 위.
// #1361 6자리 코드(005930) 경로: 차트 머리줄 · 수동 작도 단위가 원.
// #1340 봉 주기 줄: 1440 · 1100 · 1280 · 1040 카드 · 크게 보기에서 가로로 넘치지 않고 선택된 주기 버튼이 그룹 안에 다 보인다.
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, driver, shotDir] = process.argv.slice(2);
assert.ok(base && driver, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(driver)));
const origin = new URL(base).origin;
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
const TICKER = "005930.KS";

const SCENES = {
  open: { now: "2026-12-02T01:00:00Z", session: "2026-12-02", item: { state: "live", session: "regular", quote_source: "kis", price: 71_200, change_pct: 1.71, close: 70_000, close_date: "2026-12-01", source: null } },
  weekend: { now: "2026-12-05T02:00:00Z", session: "2026-12-04", item: { state: "estimate", session: "closed", quote_source: "binance-estimate", price: 69_300, change_pct: -1, close: 70_000, close_date: "2026-12-04",
    source: { kind: "binance_perp_mark", contract: "SAMSUNGUSDT", basis: null, multiple: 1 } } },
  // 추정 계약이 없는 종목의 주말: 시세판 칸이 비고 마지막 시세(/api/quote)로 채운다
  priceless: { now: "2026-12-05T02:00:00Z", session: "2026-12-04", item: { state: "unavailable", session: "closed", quote_source: null, price: null, change_pct: null, close: null, close_date: null, source: null }, nullFetched: true },
};

function days(n) {
  return Array.from({ length: n }, (_, i) => {
    const d = new Date(Date.UTC(2026, 11, 2 - i));
    const s = (k) => (i % 2 ? -1 : 1) * k * (i + 1);
    return { date: d.toISOString().slice(0, 10), confirmed: i > 0,
      individual: { qty: s(-120_000), amount: s(-120_000) * 70_000 }, foreign: { qty: s(90_000), amount: s(90_000) * 70_000 },
      institution: { qty: s(30_000), amount: null } };
  });
}
// #1321 차트 읽기 칸 · 내 체결 표가 실제로 그려지게 — 둘 다 차트 카드 안 보조 칸이라 가격 차트 폭을 나눠 쓴다
const chartRead = { ticker: TICKER, generated_at: "2026-12-02T00:50:00Z", conflicts: [], summary: "일봉 상승 추세 · 위 저항 71,500", note: "",
  timeframes: [{ timeframe: "1d", price: 70_950, as_of: "2026-12-01",
    levels: { above: [{ price: 71_500, name: "합성 저항", distance_pct: 0.8 }], below: [{ price: 69_000, name: "합성 지지", distance_pct: -2.7 }] } }] };
const fill = (day, side, price) => ({ order_id: `fx-${day}`, symbol: "005930", ticker: TICKER, name: "삼성전자", side, quantity: 10, price, fee: 0,
  currency: "KRW", filled_at: `2026-11-${day}T01:00:00Z`, plan: null, alignment: "no_plan", entry_gap_pct: null, outcome: null, realized: null });
const review = { supported: true, source: "fixture", fills: [fill(10, "BUY", 70_400), fill(20, "SELL", 70_900)], summary: null, errors: [] };
const slots = [{ time: "09:30", foreign: 120_000, institution: -40_000 }, { time: "10:00", foreign: 310_000, institution: -20_000 }];

async function scene(width, name, { failSources = false, nameless = false, code = TICKER } = {}) {
  const sc = SCENES[name];
  const page = await browser.newPage({ viewport: { width, height: 900 }, serviceWorkers: "block", colorScheme: width === 390 ? "light" : "dark" });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.clock.setFixedTime(new Date(sc.now));
  const fetched = sc.now;
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort("blockedbyclient");
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const p = url.pathname;
    if (p === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
    if (p === "/api/estimates") return route.fulfill({ json: { items: [{ ticker: TICKER, fetched_at: sc.nullFetched ? null : fetched, ...sc.item }] } });
    if (p === "/api/quote") return route.fulfill({ json: { ticker: TICKER, price: 70_100, currency: "KRW", source: "yahoo", fetched_at: fetched } });
    if (p === "/api/instruments") {
      assert.equal(url.searchParams.get("q"), "005930");
      return route.fulfill({ json: [{ symbol: "005930", ticker: "005930.KS", name: "삼성전자", market: "KOSPI", security_type: "stock" }] });
    }
    if (failSources && (p.startsWith("/api/stock/investors") || p === "/api/estimate")) {
      return route.fulfill({ status: 503, json: { detail: "fixture down" } });
    }
    if (p === "/api/estimate") {
      return route.fulfill({ json: { ticker: TICKER, supported: true, estimate: 69_300, change_pct: -1, last_close: 70_000, last_close_date: "2026-12-04",
        close_at: "2026-12-04T06:30:00Z", contract: "xyz:SMSN", market_state: "closed", fetched_at: fetched, method: "hyperliquid_perp_mark",
        basis: null, multiple: 1, beta_samples: null, beta_window: null } });
    }
    if (p === "/api/stock/investors") {
      assert.ok([TICKER, code].includes(url.searchParams.get("ticker")), url.searchParams.get("ticker"));
      return route.fulfill({ json: { ticker: "005930", source: "kis", unit: "KRW", as_of: fetched, days: days(20) } });
    }
    if (p === "/api/stock/investors/intraday") {
      return route.fulfill({ json: { ticker: "005930", source: "kis", provisional: true, session: sc.session, as_of: fetched, unit: "shares", slots } });
    }
    if (p === "/api/candles") {
      const interval = url.searchParams.get("interval");
      const bars = Array.from({ length: 60 }, (_, i) => {
        const close = 68_000 + i * 50;
        return { at: new Date(Date.UTC(2026, 9, 1 + i)).toISOString(), open: close - 100, high: close + 300, low: close - 300, close, volume: 1_000 };
      });
      return route.fulfill({ json: { ticker: TICKER, interval, source: "kis", fetched_at: fetched, bars } });
    }
    if (p === "/api/chart-read") return route.fulfill({ json: chartRead });
    if (p === "/api/review") {
      assert.ok([TICKER, code].includes(url.searchParams.get("ticker")), url.searchParams.get("ticker"));
      return route.fulfill({ json: review });
    }
    if (p === "/api/runs") return route.fulfill({ json: { items: [], total: 0 } });
    return route.fulfill({ status: 503, json: { detail: "fixture unavailable" } });
  });
  await page.goto(`${origin}/#/chart/${code}?${nameless ? "" : `name=${encodeURIComponent("삼성전자")}&`}interval=1d`);
  const head = page.locator("header.krs-head");
  await head.waitFor();
  await head.getByText({ open: "71,200", weekend: "69,300", priceless: "70,100" }[name]).waitFor();
  // 차트는 원천과 상관없이 그려진다
  await page.locator(".price-chart canvas").first().waitFor({ timeout: 15_000 });
  return { page, head, errors };
}

// 가격 패널 캔버스(차트 상자 안 가장 넓은 캔버스)의 폭
const priceCanvasWidth = (page) => page.locator(".price-chart-box canvas").evaluateAll(
  (cs) => Math.round(Math.max(0, ...cs.map((c) => c.getBoundingClientRect().width))));

// #1340 봉 주기 그룹이 넘치지 않고(scrollWidth ≤ clientWidth) 버튼이 모두 그룹 안에 보이는지 — 선택된 주기 포함
async function assertIntervalsFit(page, label, scope = "") {
  const m = await page.locator(`${scope}[role=group][aria-label="봉 주기"]`).evaluate((g) => {
    const r = g.getBoundingClientRect();
    const out = [...g.querySelectorAll("button")].filter((b) => {
      const x = b.getBoundingClientRect();
      return x.left < r.left - 0.5 || x.right > r.right + 0.5 || x.width < 1;
    }).map((b) => b.textContent.trim());
    const head = g.closest(".price-chart-head");
    const h = head.getBoundingClientRect();
    return { client: g.clientWidth, scroll: g.scrollWidth, out, on: g.querySelector('[aria-pressed="true"]')?.textContent.trim(),
      inHead: r.left >= h.left - 0.5 && r.right <= h.right + 0.5, headOverflow: head.scrollWidth - head.clientWidth };
  });
  assert.ok(m.inHead && m.headOverflow <= 0, `${label}: 봉 주기 줄이 머리줄 밖으로 나간다(넘침 ${m.headOverflow}px)`);
  assert.ok(m.scroll <= m.client, `${label}: 봉 주기 줄이 넘친다 ${m.client}/${m.scroll}px`);
  assert.deepEqual(m.out, [], `${label}: 잘린 주기 버튼`);
  assert.equal(m.on, "일", `${label}: 선택된 주기`);
}

const order = async (page, selectors) => {
  const ys = [];
  for (const s of selectors) ys.push((await page.locator(s).first().boundingBox()).y);
  return ys;
};

try {
  for (const width of [1440, 390]) {
    // 장중
    {
      const { page, head, errors } = await scene(width, "open");
      assert.equal(await head.locator(".krs-phase").innerText(), "정규장");
      assert.match(await head.locator(".krs-change").innerText(), /▲1,200 \(\+1\.71%\)/);
      assert.equal(await head.getByText(/추정가/).count(), 0, "장중에는 추정 배지가 없다");
      const side = page.getByRole("region", { name: "삼성전자 수급" });
      const table = side.getByRole("table", { name: "일별 투자자 순매수" });
      await table.waitFor();
      assert.equal(await table.locator("tbody tr").count(), 20);
      assert.equal(await table.locator("tbody tr").first().locator(".krs-tag").innerText(), "잠정");
      assert.equal(await table.locator("tbody tr").nth(1).locator(".krs-tag").count(), 0);
      assert.match(await table.locator("tbody tr").first().innerText(), /-84억/);   // 개인 -120,000주 × 70,000원
      if (shotDir) await side.screenshot({ path: `${shotDir}/kr-investors-${width}.png` });
      await side.getByRole("tab", { name: "시간대별" }).click();
      await side.getByText("오늘 12-02", { exact: false }).waitFor();
      assert.match(await side.getByRole("table", { name: "시간대별 누적 순매수" }).innerText(), /10:00\s+\+31만주\s+-2만주/);
      if (width === 390) {
        const [h, c, s] = await order(page, [".krs-head", ".price-chart", ".krs-side"]);
        assert.ok(h < c && c < s, "390: 머리줄 → 차트 → 탭");
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "390: 가로 스크롤 없음");
      } else {
        const chart = await page.locator(".price-chart").boundingBox();
        const sideBox = await page.locator(".krs-side").boundingBox();
        assert.ok(sideBox.x > chart.x + chart.width - 1 && Math.abs(sideBox.y - chart.y) < 4, "1440: 탭은 차트 옆");
        // #1321 탭 칸이 옆에 있어 차트 카드가 좁으면 카드 안 보조 칸(체결 표 · 차트 읽기)은 차트 아래로 — 가격 차트가 찌그러지지 않는다
        const read = page.locator(".chart-read");
        const fillsTable = page.locator(".fills-table");
        await read.waitFor();
        await fillsTable.getByText("내 체결 2건").waitFor();
        assert.ok(await priceCanvasWidth(page) >= 600, `1440: 가격 캔버스 폭 ${await priceCanvasWidth(page)}px`);
        await assertIntervalsFit(page, "1440");
        const box = await page.locator(".price-chart-box").boundingBox();
        for (const [label, loc] of [["체결 표", fillsTable], ["차트 읽기", read]]) {
          const b = await loc.boundingBox();
          assert.ok(b.y >= box.y + box.height - 1, `1440: ${label}는 차트 아래`);
        }
      }
      if (shotDir) await page.screenshot({ path: `${shotDir}/kr-open-${width}.png`, fullPage: width === 390 });
      // 크게 보기: 차트만 화면을 채우고, 닫으면(Esc) 이 화면 그대로(주소 · 머리줄)
      const hash = await page.evaluate(() => location.hash);
      await page.getByRole("button", { name: "차트 크게 보기" }).click();
      await page.locator(".price-chart-expanded").waitFor();
      if (width === 1440) {
        // 크게 보기는 창 전체 폭이라 미국 종목 큰 차트처럼 차트 읽기 · 체결 표가 옆 칸으로 돌아간다
        await page.waitForFunction(() => {
          const box = document.querySelector(".price-chart-expanded .price-chart-box")?.getBoundingClientRect();
          const read = document.querySelector(".price-chart-expanded .chart-read")?.getBoundingClientRect();
          return box && read && read.x >= box.right - 1 && Math.abs(read.y - box.y) < 40;
        });
        assert.ok(await priceCanvasWidth(page) >= 600, "1440 크게 보기: 가격 캔버스 폭");
        await assertIntervalsFit(page, "1440 크게 보기", ".price-chart-expanded ");
      }
      await page.keyboard.press("Escape");
      await page.locator(".price-chart-expanded").waitFor({ state: "detached" });
      assert.equal(await page.evaluate(() => location.hash), hash);
      assert.ok(await head.isVisible(), "크게 보기를 닫으면 국장 화면으로 돌아온다");
      assert.deepEqual(errors, []);
      await page.close();
    }
    // 주말
    {
      const { page, head, errors } = await scene(width, "weekend");
      assert.equal(await head.locator(".krs-phase").innerText(), "휴장");
      await head.getByText("하이퍼리퀴드").waitFor();   // #1271 method: hyperliquid_perp_mark
      assert.match(await head.locator(".krs-change").innerText(), /▼700 \(-1\.00%\)/);
      const side = page.getByRole("region", { name: "삼성전자 수급" });
      await side.getByRole("tab", { name: "시간대별" }).click();
      await side.getByText("직전 거래일 12-04", { exact: false }).waitFor();
      if (shotDir) await page.screenshot({ path: `${shotDir}/kr-weekend-${width}.png`, fullPage: width === 390 });
      assert.deepEqual(errors, []);
      await page.close();
    }
    // 원천 실패: 차트 · 시세는 그대로, 구역에 이유, 원천 배지는 시세판 칸으로
    {
      const { page, head, errors } = await scene(width, "weekend", { failSources: true });
      await head.getByText("바이낸스").waitFor();
      const side = page.getByRole("region", { name: "삼성전자 수급" });
      await side.getByText(/투자자 동향을 읽지 못했습니다/).waitFor();
      await side.getByRole("tab", { name: "시간대별" }).click();
      await side.getByText(/시간대별 동향을 읽지 못했습니다/).waitFor();
      assert.deepEqual(errors, []);
      await page.close();
    }
  }
  // #1321 창 1100 바로 아래(카드 · 크게 보기 모두 내용 폭 1000 남짓): 쌓인 배치에서 읽기 칸은 차트 위, 차트는 옆 칸에 밀리지 않는다
  {
    const { page, errors } = await scene(1080, "open");
    await page.locator(".chart-read").waitFor();
    await page.locator(".fills-table").getByText("내 체결 2건").waitFor();
    for (const mode of ["card", "expanded"]) {
      if (mode === "expanded") {
        await page.getByRole("button", { name: "차트 크게 보기" }).click();
        await page.locator(".price-chart-expanded .chart-read").waitFor();
      }
      const scope = mode === "expanded" ? ".price-chart-expanded " : "";
      const box = await page.locator(`${scope}.price-chart-box`).boundingBox();
      const read = await page.locator(`${scope}.chart-read`).boundingBox();
      assert.ok(await priceCanvasWidth(page) >= 600, `1080 ${mode}: 가격 캔버스 폭 ${await priceCanvasWidth(page)}px`);
      assert.ok(read.y + read.height <= box.y + 1 && Math.abs(read.x - box.x) < 2, `1080 ${mode}: 읽기 칸은 차트 위`);
    }
    assert.deepEqual(errors, []);
    await page.close();
  }
  // #1340 탭 칸이 옆에 서는 가장 좁은 폭(1100)과 그 사이 폭: 봉 주기 줄은 제목 옆 한 줄로 다 보이고, 표시 묶음은 다음 줄
  for (const width of [1100, 1280, 1040]) {
    const { page, errors } = await scene(width, "open");
    await assertIntervalsFit(page, `${width}`);
    const head = await page.locator(".price-chart-head").boundingBox();
    const intervals = await page.locator('[role=group][aria-label="봉 주기"]').boundingBox();
    const presets = await page.locator('[role=group][aria-label="표시 묶음"]').boundingBox();
    assert.ok(intervals.y + intervals.height <= presets.y + 1, `${width}: 표시 묶음은 봉 주기 다음 줄`);
    assert.ok(head.height < 90, `${width}: 머리줄 두 줄 높이 ${head.height}px`);
    if (shotDir) await page.locator(".price-chart-head").screenshot({ path: `${shotDir}/kr-chart-head-${width}.png` });
    if (width === 1100) {
      await page.getByRole("button", { name: "차트 크게 보기" }).click();
      await page.locator(".price-chart-expanded").waitFor();
      await assertIntervalsFit(page, "1100 크게 보기", ".price-chart-expanded ");
    }
    assert.deepEqual(errors, []);
    await page.close();
  }
  // #1361 접미사 없는 6자리 코드로 들어와도 차트 머리줄 · 수동 작도 단위가 원(달러가 아니다)
  for (const width of [1440, 390]) {
    const { page, errors } = await scene(width, "open", { code: "005930" });
    const chartHead = page.locator(".price-chart-head");
    await chartHead.getByText(/마지막 봉/).waitFor();
    const headText = await chartHead.innerText();
    assert.match(headText, /005930(\.KS)? · 원 · /, `${width}: 머리줄 단위 — ${headText}`);
    await page.getByRole("button", { name: "수동 작도" }).click();
    await page.getByRole("group", { name: "수동 작도 도구" }).waitFor();
    assert.doesNotMatch(await page.locator("body").innerText(), /달러/, `${width}: 6자리 코드 화면에 달러 단위`);
    if (shotDir) await page.locator(".price-chart").first().screenshot({ path: `${shotDir}/kr-six-digit-${width}.png` });
    assert.deepEqual(errors, []);
    await page.close();
  }
  // 이름 없이 들어온 경로(섹터 · 알림 …)와 가격 없는 칸: 종목 목록의 이름, 마지막 시세, 이유
  for (const width of [1440, 390]) {
    const { page, head, errors } = await scene(width, "priceless", { nameless: true });
    await head.getByRole("heading", { name: "삼성전자" }).waitFor();
    assert.equal(await head.locator(".krs-phase").innerText(), "휴장");
    await head.getByText(/마지막 시세 · yahoo/).waitFor();
    assert.equal((await head.locator(".krs-change").innerText()).trim(), "", "기준 종가를 모르면 등락을 감춘다");
    assert.deepEqual(errors, []);
    await page.close();
  }
  console.log("kr-stock-view: ok");
} finally {
  await browser.close();
}
