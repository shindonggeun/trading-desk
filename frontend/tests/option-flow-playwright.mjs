// node tests/option-flow-playwright.mjs <vite-origin> <playwright/index.mjs>
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath, only] = process.argv.slice(2);
assert.ok(base && playwrightPath, "supply a Vite origin and Playwright index.mjs");
assert.ok(!only || only === "comparison", "Unknown options scenario");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const at = "2026-11-30T10:30:00+09:00";
const openAt = "2026-11-30T08:46:00+09:00";
const previousAt = "2026-11-27T15:44:00+09:00";
const closeAt = "2026-11-30T15:44:00+09:00";
const front = { code: "FIXTURE", expiry: "2026-12-10", days_left: 10 };
const options = {
  as_of: at,
  call: {
    foreign: { net_contracts: -12, net_value_mn: -300 },
    individual: { net_contracts: 4, net_value_mn: 200 },
  },
  put: {
    foreign: { net_contracts: 1234, net_value_mn: 600 },
    institution: { net_contracts: 0, net_value_mn: 0 },
  },
  foreign_put_minus_call_mn: 900,
  institution_put_minus_call_mn: null,
};
const comparison = {
  trade_date: "2026-11-30",
  intraday: { baseline_as_of: openAt, foreign_delta_mn: 100, institution_delta_mn: null },
  previous_session: { baseline_as_of: previousAt, foreign_delta_mn: -20, institution_delta_mn: 0 },
};
const normal = {
  front, market_open: true, supported: true, fetched_at: at,
  price: { ...front, price: 604.2, change: 3, open_interest: 123456, open_interest_change: 1270 },
  investors: { foreign: { net_contracts: 800, net_value_mn: 2000 } },
  investors_unit: { value: "백만원", qty: "계약" },
  options: { ...options, comparison },
};
const reason = "옵션 투자자별 동향을 받지 못했습니다";
const closedOptions = { ...normal.options, as_of: closeAt };
const crossCases = [
  {
    name: "flat OI / call amount leads",
    interest: 123456, interestChange: 0, interestText: "123,456계약 (0계약)", interestTone: "muted",
    call: { net_contracts: -25, net_value_mn: 400 }, put: { net_contracts: 17, net_value_mn: -200 },
    difference: -600, cells: ["+4억-25계약", "-2억+17계약"], tones: ["up", "down"],
    lean: /외국인 풋 − 콜 -6억\s+· 콜 쪽 순매수가 더 많아요/,
  },
  {
    name: "falling OI / zero option flow",
    interest: 122000, interestChange: -1456, interestText: "122,000계약 (-1,456계약)", interestTone: "muted down",
    call: { net_contracts: 0, net_value_mn: 0 }, put: { net_contracts: 0, net_value_mn: 0 },
    difference: 0, cells: ["0원0계약", "0원0계약"], tones: ["", ""],
    lean: /외국인 풋 − 콜 0원\s+· 콜 · 풋이 비슷합니다/,
  },
  {
    name: "missing OI / put amount leads",
    interest: null, interestChange: null, interestText: "— (—)", interestTone: "muted",
    call: { net_contracts: 12, net_value_mn: -300 }, put: { net_contracts: null, net_value_mn: 0 },
    difference: 300, cells: ["-3억+12계약", "0원—"], tones: ["down", ""],
    lean: /외국인 풋 − 콜 \+3억\s+· 풋 쪽 순매수가 더 많아요/,
  },
];

async function texts(row) {
  return row.getByRole("cell").allTextContents();
}

async function fits(card) {
  const overflow = await card.evaluate((container) =>
    [container, ...container.querySelectorAll(".fut-grid, .opt, .opt table, .opt th, .opt td")]
      .filter((element) => element.scrollWidth > element.clientWidth + 1)
      .map((element) => element.textContent));
  assert.deepEqual(overflow, []);
}

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
try {
  for (const width of [390, 1440]) {
    const mobile = width === 390;
    const page = await browser.newPage({ viewport: { width, height: 900 }, isMobile: mobile, hasTouch: mobile, serviceWorkers: "block" });
    await page.route(url => url.origin !== new URL(base).origin, route => route.abort("blockedbyclient"));
    await page.clock.install();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    let response = normal;
    await page.route("**/api/**", async (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
      if (pathname === "/api/runs") return route.fulfill({ json: { items: [] } });
      if (pathname === "/api/market/futures") return route.fulfill({ json: response });
      if (pathname === "/api/market/futures/daily") return route.fulfill({ json: { days: [] } });
      return route.fulfill({ status: 503, json: { detail: "synthetic unavailable" } });
    });

    const section = page.locator('[data-section="flow"]');
    const card = page.locator("#market-flow");
    const interest = card.locator(".fut-grid > div").filter({ has: page.getByText("미결제약정", { exact: true }) }).locator("dd");
    const pane = card.getByRole("region", { name: "코스피200 옵션 투자자별 순매수" });
    const lean = pane.locator(".opt-lean");
    const table = pane.getByRole("table", { name: /^옵션 순매수/ });
    const deltas = pane.getByRole("table", { name: /^풋 − 콜 변화/ });
    async function show(data, first = false) {
      response = data;
      if (first) await page.goto(`${base}/#/`);
      else await page.reload();
      await section.scrollIntoViewIfNeeded();
      const toggle = section.locator(".dash-toggle");
      if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
      await card.getByRole("button", { name: "선물", exact: true }).click();
      await card.locator(".fut-price").waitFor();
      await fits(card);
    }

    await show(normal, true);
    if (only === "comparison") {
      const nextAt = "2026-12-01T09:00:00+09:00";
      const refresh = async (data, ms = 31_000) => {
        const next = page.waitForResponse(res => new URL(res.url()).pathname === "/api/market/futures");
        response = data;
        await page.clock.fastForward(ms);
        await next;
      };
      // Keep reading the same card while a new futures sample and the previous
      // session's option direction arrive together, without an intraday delta.
      await refresh({ ...normal, fetched_at: nextAt, options: { ...closedOptions, comparison: null } });
      await table.getByText(/15:44 마지막 정상값/).waitFor();
      assert.match(await interest.innerText(), /\+1,270계약[\s\S]*비교일 미제공[\s\S]*2026-12-01 09:00/);
      assert.match(await lean.innerText(), /풋 쪽[\s\S]*2026-11-30 15:44 마지막 정상값/);
      await fits(card);

      // A successful HTTP response can still mean the source was disabled.
      await refresh({ ...normal, price: null, supported: false, market_open: false, error: "원천 미지원" });
      await card.getByRole("alert").filter({ hasText: "마지막 값을 보여 줍니다" }).waitFor({ timeout: 3_000 });
      assert.match(await interest.innerText(), /2026-12-01 09:00 마지막 정상값/);
      assert.match(await lean.innerText(), /2026-11-30 15:44 마지막 정상값/);

      const resetAt = "2026-12-01T09:01:00+09:00";
      await refresh({ ...normal, fetched_at: resetAt, price: { ...normal.price, open_interest_change: 0 },
        options: { ...options, as_of: resetAt, foreign_put_minus_call_mn: 0 } }, 301_000);
      await lean.getByText("0원", { exact: true }).waitFor();
      assert.match(await interest.innerText(), /\(0계약\)[\s\S]*비교일 미제공/);
      assert.equal(await card.getByRole("alert").filter({ hasText: "갱신하지 못했습니다" }).count(), 0);
      await refresh({ ...normal, fetched_at: "2026-12-01T09:02:00+09:00",
        price: { ...normal.price, open_interest_change: null }, options: null });
      await card.getByText("옵션 순매수 자료 없음", { exact: true }).waitFor();
      assert.match(await interest.innerText(), /증감 자료 없음/);
      assert.doesNotMatch(await interest.innerText(), /\(0계약\)/);
      await fits(card);
      assert.deepEqual(errors, []);
      await page.close();
      console.log(width + "px · one card across separate observation dates, unsupported source, zero and missing");
      continue;
    }
    const interestAmount = interest.locator(".fut-oi-amount");
    const interestChange = interest.locator(".fut-oi-change");
    assert.equal((await interestAmount.innerText()).replace(/\s+/g, " "), "123,456계약 (+1,270계약)");
    assert.ok((await interestChange.getAttribute("class")).endsWith("muted up"));
    assert.match(await pane.innerText(), /외국인 풋 − 콜 \+9억\s+· 장중 \+1억\s+· 풋 쪽 순매수가 더 많아요/);
    assert.match(await table.innerText(), /2026-11-30 10:30 기준/);
    const foreign = table.getByRole("row", { name: /^외국인/ });
    assert.deepEqual(await texts(foreign), ["-3억-12계약", "+6억+1,234계약"]);
    assert.deepEqual(await foreign.locator("td strong").evaluateAll((nodes) => nodes.map((n) => n.className)), ["down", "up"]);
    assert.deepEqual(await texts(table.getByRole("row", { name: /^기관/ })), ["——", "0원0계약"]);
    assert.equal(await deltas.locator("caption time").getAttribute("datetime"), comparison.trade_date);
    assert.equal(await deltas.locator("thead time").first().getAttribute("datetime"), openAt);
    assert.equal(await deltas.locator("thead time").last().getAttribute("datetime"), previousAt);
    assert.deepEqual(await texts(deltas.getByRole("row", { name: /^외국인/ })), ["+1억", "-2,000만"]);
    assert.deepEqual(await texts(deltas.getByRole("row", { name: /^기관/ })), ["자료 없음", "0원"]);
    const help = pane.getByText("풋 − 콜 값 읽는 법", { exact: true });
    if (mobile) {
      await help.tap();
    } else {
      await help.focus();
      await page.keyboard.press("Enter");
    }
    await pane.getByText(/팔아도 순매수가 음수/).waitFor();
    await fits(card);

    response = {
      ...normal, fetched_at: "2026-11-30T10:31:00+09:00", price: null, investors: null,
      options: null, error: "선물 시세를 받지 못했습니다",
    };
    await page.clock.fastForward(31_000);
    await card.getByRole("alert").filter({ hasText: "갱신하지 못했습니다" }).waitFor();
    assert.match(await table.innerText(), /2026-11-30 10:30 마지막 정상값/);
    assert.equal((await interestAmount.innerText()).replace(/\s+/g, " "), "123,456계약 (+1,270계약)");
    assert.deepEqual(await texts(foreign), ["-3억-12계약", "+6억+1,234계약"]);
    await fits(card);

    const recoveryAt = "2026-11-30T10:32:00+09:00";
    response = { ...normal, fetched_at: recoveryAt, options: { ...normal.options, as_of: recoveryAt } };
    await page.clock.fastForward(31_000);
    await table.getByText("2026-11-30 10:32 기준", { exact: true }).waitFor();
    assert.equal(await card.getByRole("alert").filter({ hasText: "갱신하지 못했습니다" }).count(), 0);

    for (const sample of crossCases) {
      await show({
        ...normal,
        price: { ...normal.price, open_interest: sample.interest, open_interest_change: sample.interestChange },
        options: {
          ...options, call: { ...options.call, foreign: sample.call }, put: { ...options.put, foreign: sample.put },
          foreign_put_minus_call_mn: sample.difference,
        },
      });
      const label = `${width}px ${sample.name}`;
      assert.equal((await interestAmount.innerText()).replace(/\s+/g, " "), sample.interestText, label);
      // React can leave trailing whitespace in the class when the tone is neutral.
      assert.equal((await interestChange.getAttribute("class"))?.replace("fut-oi-change ", "").trim(), sample.interestTone, label);
      assert.deepEqual(await texts(foreign), sample.cells, label);
      assert.deepEqual(await foreign.locator("td strong").evaluateAll((nodes) => nodes.map((n) => n.className)), sample.tones, label);
      assert.match(await pane.innerText(), sample.lean, label);
    }
    const explanation = pane.getByText(/팔아도 순매수가 음수/);
    await help.focus();
    await page.keyboard.press("Enter");
    await explanation.waitFor({ state: "visible" });
    await fits(card);
    await page.keyboard.press("Space");
    await explanation.waitFor({ state: "hidden" });

    await show({ ...normal, fetched_at: "2026-11-30T10:35:00+09:00", options_error: reason });
    assert.match(await pane.innerText(), /10:30 마지막 정상값/);
    await pane.getByText(reason).waitFor();
    assert.equal(await deltas.count(), 1);

    await show({ ...normal, market_open: false, fetched_at: "2026-11-30T16:00:00+09:00", options: closedOptions });
    assert.match(await table.innerText(), /2026-11-30 15:44 마지막 값 · 장외/);
    assert.match(await deltas.innerText(), /거래일 2026-11-30/);

    const cachedAt = "2026-11-30T15:50:00+09:00";
    await show({
      ...normal, market_open: false, fetched_at: cachedAt, freshness: { live: true, fetched_at: cachedAt },
      options: { ...closedOptions, as_of: cachedAt },
    });
    assert.match(await table.innerText(), /2026-11-30 15:50 마지막 정상값 · 새 표본 대기/);
    assert.equal(await lean.locator("time").first().getAttribute("datetime"), comparison.trade_date);

    await show({ ...normal, fetched_at: "2026-12-01T08:45:30+09:00", options: closedOptions });
    assert.match(await table.innerText(), /2026-11-30 15:44 마지막 정상값 · 새 표본 대기/);
    assert.match(await deltas.innerText(), /거래일 2026-11-30/);

    await show({
      ...normal, fetched_at: "2026-12-01T08:45:50+09:00", options: closedOptions, options_error: reason,
      price: { ...normal.price, open_interest: 120000, open_interest_change: -3456 },
    });
    assert.equal((await interestAmount.innerText()).replace(/\s+/g, " "), "120,000계약 (-3,456계약)");
    assert.match(await lean.innerText(), /외국인 풋 − 콜 \+9억\s+· 2026-11-30 장중 \+1억\s+· 풋 쪽 순매수가 더 많아요/);
    assert.equal(await table.locator("caption time").getAttribute("datetime"), closeAt);
    assert.match(await table.innerText(), /2026-11-30 15:44 마지막 정상값/);
    await pane.getByText(reason, { exact: true }).waitFor();

    const nextAt = "2026-12-01T08:46:00+09:00";
    await show({ ...normal, fetched_at: nextAt, options: {
      ...options, as_of: nextAt, foreign_put_minus_call_mn: null, institution_put_minus_call_mn: -300,
      comparison: { trade_date: "2026-12-01", intraday: null, previous_session: null },
    } });
    assert.match(await pane.innerText(), /기관 풋 − 콜 -3억/);
    assert.equal(await deltas.getByRole("cell", { name: "자료 없음", exact: true }).count(), 4);
    assert.equal(await deltas.locator("thead time").count(), 0);

    await show({ ...normal, options });
    await table.waitFor();
    assert.equal(await deltas.count(), 0);
    await show({ ...normal, options: null, options_error: reason });
    await card.getByText(`옵션: ${reason}`, { exact: true }).waitFor();
    assert.equal(await pane.count(), 0);
    await show({ ...normal, options: undefined });
    assert.equal(await pane.count(), 0);
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`${width}px · 미결제약정·옵션 부호/0/결측, 지연·장 경계, 키보드·레이아웃 통과`);
  }
} finally {
  await browser.close();
}
