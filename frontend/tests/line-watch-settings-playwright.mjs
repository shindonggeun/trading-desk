// node tests/line-watch-settings-playwright.mjs <playwright/index.mjs> [loopback-port]
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const watchPath = "/api/notify/line-watch";
const timeframes = ["60m", "1w"];
const events = { touch: true, break: false, retest: false, long: false };
const common = {
  enabled: false, can_edit: true, tickers: ["NQ=F"], timeframes: ["60m"], events, rules: null,
  allowed: { timeframes, events: Object.keys(events), max_tickers: 10, sides: ["both", "support", "resistance"],
    support: { "NQ=F": { market: "CME", supported: timeframes, unsupported: {} } } },
  limits: { cooldown_min: 30, cooldown_bars: 2, daily_max: 12, per_ticker_max: 6 },
  recent: [],
};
const replacement = { ticker: "NQ=F", enabled: true, timeframes: ["1w"], events, side: "resistance" };
const server = await startFixturePreview(Number(portArg ?? 15467), () => false);

async function withSettings(browser, width, enabled, run) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, hasTouch: width === 390, serviceWorkers: "block" });
  try {
    await context.route(url => url.origin !== server.origin, route => route.abort("blockedbyclient"));
    const page = await context.newPage();
    const writes = [];
    let saved = { ...common, enabled };
    let rejectRules = true;
    await page.route(server.origin + watchPath, async route => {
      const request = route.request();
      if (request.method() === "GET") return route.fulfill({ json: saved });
      assert.equal(request.method(), "PUT");
      const patch = request.postDataJSON();
      writes.push(patch);
      if (rejectRules && Array.isArray(patch.rules)) {
        return route.fulfill({ status: 422, json: { detail: "fixture rejected rules" } });
      }
      saved = { ...saved, ...patch };
      return route.fulfill({ json: saved });
    });
    await page.goto(server.origin + "/#/settings");
    const panel = page.locator(".line-watch");
    const toggle = panel.getByRole("checkbox", { name: /^선 알림 받기/ });
    await panel.getByRole("heading", { name: "공통 설정", exact: true }).waitFor();
    await panel.getByRole("button", { name: "종목별 규칙으로 전환", exact: true }).click();
    const side = panel.getByRole("combobox", { name: "지지·저항", exact: true });
    await side.selectOption("resistance");
    const frames = panel.getByRole("group", { name: "감시 시간봉", exact: true });
    await frames.getByRole("checkbox", { name: "주봉", exact: true }).check();
    await frames.getByRole("checkbox", { name: "1시간봉", exact: true }).uncheck();
    await run({ page, panel, toggle, side, frames, writes, saved: () => saved, acceptRules: () => { rejectRules = false; } });
  } finally {
    await context.close();
  }
}

async function rejectsEnablingCommonWhileDraftIsUnsaved(browser, width) {
  await withSettings(browser, width, false, async ({ page, panel, toggle, side, frames, writes, saved, acceptRules }) => {
    const save = panel.getByRole("button", { name: "종목별 규칙 저장", exact: true });
    await save.click();
    await panel.getByRole("alert").filter({ hasText: /^사용할 종목과 시간봉 또는 지원 범위를 확인해 주세요\.$/ }).waitFor();
    await panel.locator(".line-watch-form:not([disabled])").waitFor();
    assert.equal(await side.inputValue(), "resistance");
    assert.ok(await frames.getByRole("checkbox", { name: "주봉", exact: true }).isChecked());
    assert.equal(saved().rules, null);

    // Observe the real write path on the old UI before asserting the protected state.
    if (await toggle.isEnabled()) {
      const wrote = page.waitForResponse(response => response.url() === server.origin + watchPath && response.request().method() === "PUT");
      await toggle.click();
      await wrote;
    }
    assert.deepEqual(writes, [{ rules: [replacement] }], "an unsaved resistance draft must not enable the stored common watch");
    assert.ok(await toggle.isDisabled());
    assert.equal(saved().enabled, false);
    await panel.getByRole("status").filter({ hasText: /^현재 적용 설정: 공통 설정 · 꺼짐/ }).waitFor();

    acceptRules();
    await save.click();
    await panel.getByText("종목별 규칙을 저장했어요.", { exact: true }).waitFor();
    await toggle.click();
    await panel.getByText("선 알림을 켰어요.", { exact: true }).waitFor();
    assert.deepEqual(writes, [{ rules: [replacement] }, { rules: [replacement] }, { enabled: true }]);
    assert.deepEqual(saved().rules, [replacement]);
    assert.equal(saved().enabled, true);
  });
  console.log(`${width}px · a rejected draft cannot enable the stored common watch`);
}

async function allowsDisablingWhileDraftIsUnsaved(browser) {
  await withSettings(browser, 390, true, async ({ panel, toggle, side, writes, saved }) => {
    await toggle.click();
    await panel.getByText("선 알림을 껐어요.", { exact: true }).waitFor();
    assert.deepEqual(writes, [{ enabled: false }]);
    assert.equal(saved().rules, null);
    assert.equal(await side.inputValue(), "resistance");
    assert.ok(await toggle.isDisabled());
  });
  console.log("390px · an active common watch can be disabled with a pending draft");
}

async function describesRecordedSignalWithoutPromisingDelivery(browser, width) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, hasTouch: width === 390, serviceWorkers: "block" });
  try {
    await context.route(url => url.origin !== server.origin, route => route.abort("blockedbyclient"));
    const page = await context.newPage();
    const signal = {
      signal_id: 42, ticker: "NQ=F", timeframe: "10m", event: "touch", rule: "touch_resistance",
      line_id: "fixture-resistance", trade_date: "2026-11-17", at: "2026-11-17T13:00:00Z",
      recorded_at: "2026-11-17T13:20:25Z", price: 101, line_price: 102,
      text: "저항 · 참고 | NQ=F 10분봉\n선 102 · 관측가 101",
    };
    let recent = [signal];
    await page.route(server.origin + watchPath, route => route.fulfill({ json: { ...common, recent } }));
    await page.route(server.origin + "/api/notify/channels", route => route.fulfill({ status: 503, json: {} }));
    await page.goto(server.origin + "/#/settings");
    const panel = page.locator(".line-watch");
    const link = panel.getByRole("link", { name: /저항 · 참고 \| NQ=F 10분봉/ });
    await link.waitFor();
    assert.match(await link.getAttribute("href"), /[?&]signal_id=42(?:&|$)/);
    await panel.locator(".line-watch-delivery dd").first().filter({ hasText: /^상태 확인 불가$/ }).waitFor();
    const headings = await panel.getByRole("heading").allTextContents();
    assert.ok(headings.includes("최근 기록된 선 신호"), JSON.stringify(headings));
    await panel.getByText("알림 수신 여부는 연결된 채널에서 확인해 주세요.", { exact: true }).waitFor();

    recent = [];
    await page.reload();
    await panel.getByText("아직 기록된 차트 선 신호가 없어요.", { exact: true }).waitFor();
  } finally {
    await context.close();
  }
  console.log(width + "px · a recorded signal does not imply delivery");
}

try {
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    for (const width of [390, 1440]) await rejectsEnablingCommonWhileDraftIsUnsaved(browser, width);
    await allowsDisablingWhileDraftIsUnsaved(browser);
    for (const width of [390, 1440]) await describesRecordedSignalWithoutPromisingDelivery(browser, width);
  } finally {
    await browser.close();
  }
} finally {
  await server.close();
}
