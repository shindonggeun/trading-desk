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

async function separatesHeldFramesFromTheManualWatch(browser, width) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, hasTouch: width === 390, serviceWorkers: "block" });
  try {
    await context.route(url => url.origin !== server.origin, route => route.abort("blockedbyclient"));
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const at = "2026-11-17T14:30:00Z";
    const row = { ticker: "SOXL", trade_date: "2026-11-17", at, recorded_at: "2026-11-17T15:20:25Z", price: 101, line_price: 102 };
    const recent = [
      { ...row, signal_id: 7, timeframe: "30m", event: "touch", rule: "touch_resistance", line_id: "a", text: "SOXL 30분봉 저항 닿음\n선 102" },
      // a signal kind and a frame this build does not know
      { ...row, timeframe: "45m", event: "approach", rule: "approach_resistance", line_id: "b", text: "SOXL 저항 접근\n선 102" },
    ];
    const auto = { always: ["NQ=F"], held: ["SOXL"], holdings_available: true, timeframes: ["1d"], events: { touch: true },
      held_timeframes: ["15m", "30m", "60m", "120m", "240m"], held_events: { touch: true, break: true, retest: false, long: false, approach: true } };
    const allFrames = ["5m", "10m", "15m", "30m", "60m", "120m", "240m", "1d", "1w"];
    const allowed = { ...common.allowed, timeframes: allFrames, events: [...Object.keys(events), "approach"],
      support: { SOXL: { market: "US", supported: allFrames, unsupported: {} } } };
    let view = { ...common, enabled: true, holdings: true, tickers: [], timeframes: ["1d"], allowed, auto, recent };
    await page.route(server.origin + watchPath, async route => {
      if (route.request().method() === "PUT") view = { ...view, ...route.request().postDataJSON() };
      return route.fulfill({ json: view });
    });
    await page.goto(server.origin + "/#/settings");
    const panel = page.locator(".line-watch");
    const held = panel.getByRole("list", { name: "보유 종목 자동 감시 시간봉", exact: true });
    await held.waitFor();
    assert.deepEqual(await held.getByRole("listitem").allTextContents(), ["15분봉", "30분봉", "1시간봉", "2시간봉", "4시간봉"]);
    await panel.getByText(/닿음 · 종가 돌파·이탈 · 새 유형\(approach\)을 알려요/).waitFor();
    await panel.getByText(/항상 보는 종목: NQ=F · 일봉 · 닿음/).waitFor();
    await panel.getByText("직접 고른 감시 종목이 없어요.", { exact: true }).waitFor();
    // the daily frame the owner chose stays a manual choice
    const manual = panel.getByRole("group", { name: "공통 감시 시간봉", exact: true });
    assert.equal(await manual.getByRole("button", { name: "일봉", exact: true }).getAttribute("aria-pressed"), "true");
    assert.equal((await panel.getByRole("group", { name: "공통 알림 유형", exact: true }).getByRole("button").allTextContents())
      .includes("새 유형(approach)"), true);

    const link = panel.getByRole("link", { name: /SOXL 30분봉 저항 닿음/ });
    assert.match(await link.getAttribute("href"), /^#\/charts\?t=SOXL&iv=30m&signal_tf=30m&.*signal_id=7$/);
    await panel.getByRole("link", { name: /SOXL 저항 접근/ }).waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));

    const toggle = panel.getByRole("checkbox", { name: /^보유 종목 자동 포함/ });
    await toggle.click();
    await panel.getByText("보유 종목 자동 포함을 껐어요.", { exact: true }).waitFor();
    await panel.getByText(/^켜면 보유 종목은/).waitFor();

    // a per-ticker daily rule the owner saved still shows and edits as before, with 30m by name
    view = { ...view, holdings: true, rules: [{ ticker: "SOXL", enabled: true, timeframes: ["1d"], events, side: "both" }] };
    await page.reload();
    const frames = panel.getByRole("group", { name: "감시 시간봉", exact: true });
    assert.ok(await frames.getByRole("checkbox", { name: "일봉", exact: true }).isChecked());
    await frames.getByRole("checkbox", { name: "30분봉", exact: true }).check();
    await panel.getByRole("button", { name: "종목별 규칙 저장", exact: true }).click();
    await panel.getByText("종목별 규칙을 저장했어요.", { exact: true }).waitFor();
    assert.deepEqual(view.rules[0].timeframes, ["1d", "30m"]);
    assert.equal(await held.getByRole("listitem").count(), 5);
    assert.deepEqual(errors, []);
    if (process.env.SHOT_DIR) await panel.screenshot({ path: `${process.env.SHOT_DIR}/line-watch-${width}.png` });
  } finally {
    await context.close();
  }
  console.log(width + "px · held frames stay apart from the manual watch and unknown signal kinds still render");
}

async function tellsHoldingsAreWatchedElsewhere(browser, width) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, hasTouch: width === 390, serviceWorkers: "block" });
  try {
    await context.route(url => url.origin !== server.origin, route => route.abort("blockedbyclient"));
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const auto = { always: ["NQ=F"], held: [], holdings_available: true, timeframes: ["1d"], events: { touch: true },
      held_timeframes: ["15m", "30m"], held_events: { touch: true, break: true, retest: false, long: false } };
    let view = { ...common, enabled: true, holdings: true, auto: { ...auto, held_elsewhere: true } };
    await page.route(server.origin + watchPath, route => route.fulfill({ json: view }));
    await page.goto(server.origin + "/#/settings");
    const panel = page.locator(".line-watch");
    const elsewhere = panel.getByText("보유 종목 감시는 서버의 다른 프로그램이 맡고 있어 여기에 목록을 보여 줄 수 없어요. 목록이 비어 보여도 감시가 멈췄다는 뜻은 아니에요.", { exact: true });
    const unread = panel.getByText(/^아직 읽어 온 보유 종목이 없거나/);
    await elsewhere.waitFor();
    assert.equal(await unread.count(), 0);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));

    // an older server does not send the value
    view = { ...view, auto };
    await page.reload();
    await unread.waitFor();
    assert.equal(await elsewhere.count(), 0);
    assert.deepEqual(errors, []);
  } finally {
    await context.close();
  }
  console.log(width + "px · holdings watched in another process are not called unread");
}

try {
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    for (const width of [390, 1440]) await rejectsEnablingCommonWhileDraftIsUnsaved(browser, width);
    await allowsDisablingWhileDraftIsUnsaved(browser);
    for (const width of [390, 1440]) await describesRecordedSignalWithoutPromisingDelivery(browser, width);
    for (const width of [390, 1440]) await separatesHeldFramesFromTheManualWatch(browser, width);
    for (const width of [390, 1440]) await tellsHoldingsAreWatchedElsewhere(browser, width);
  } finally {
    await browser.close();
  }
} finally {
  await server.close();
}
