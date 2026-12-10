// node tests/push-flow-market-playwright.mjs <playwright/index.mjs> [loopback-port]
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";
import { armShown } from "./push-shown.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const date = "2026-11-30";
const turn = {
  trade_date: date, market: "kosdaq", kind: "buy_turn", t: `${date}T10:01:00+09:00`, value: 42,
  text: "합성 코스닥 현물 순매수 전향",
};
const unified = {
  ...turn, kind: "flow_turn", rule: turn.kind, who: "foreign", severity: "caution",
  prev: null, pushed: true, tone: "positive",
};
const target = "/#/?flow=intraday&flowMarket=kosdaq";
const payload = {
  title: "외국인 수급 전향", body: turn.text, tag: "flow-kosdaq", url: target, market: turn.market, kind: turn.kind,
};
const dates = ["09:55", "10:00"].map((time) => `${date}T${time}:00+09:00`);
const spot = dates.map((t, i) => ({
  t, foreign: 10 + i, institution: -6, individual: -4, foreign_delta: 1, institution_delta: 0, individual_delta: -1,
}));
const futures = dates.map((t, i) => ({
  t, foreign_contracts: 10 + i, institution_contracts: -6, individual_contracts: -4,
  foreign_delta: 1, institution_delta: 0, individual_delta: -1, price: 420,
}));
const legacyPath = "/api/alerts/flow";
let showTurn = false;
const server = await startFixturePreview(Number(portArg ?? 15474), (req, res, { pathname }) => {
  if (req.method !== "GET") return;
  if (pathname === legacyPath) return fixtureJson(res, { date, items: showTurn ? [turn, turn] : [] });
  if (pathname === "/api/alerts/today") return fixtureJson(res, { date, items: showTurn ? [unified, unified] : [] });
  if (pathname === "/api/market/flow/intraday") {
    return fixtureJson(res, { supported: true, date, bucket_min: 5, market_open: false,
      spot: { kospi: spot, kosdaq: spot }, futures, turns: showTurn ? [turn] : [] });
  }
});
const { origin } = server;
const market = (page, name) => page.getByRole("group", { name: "현물 시장" }).getByRole("button", { name, exact: true });
const legacyResponse = (page) => page.waitForResponse((response) => new URL(response.url()).pathname === legacyPath);

async function waitForMarket(page, name) {
  await page.getByRole("group", { name: "현물 시장" })
    .getByRole("button", { name, exact: true, pressed: true }).waitFor();
  assert.equal(await market(page, name).getAttribute("aria-pressed"), "true");
}

let browser;
try {
  browser = await chromium.launch({ channel: "chrome", args: ["--disable-features=NativeNotifications"] });
  const context = await browser.newContext({ serviceWorkers: "allow", viewport: { width: 1280, height: 800 } });
  try {
    await context.grantPermissions(["notifications"], { origin });
    await context.route("**/*", (route) => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort("blockedbyclient"));
    const toastTab = await context.newPage();
    const cdp = await context.newCDPSession(toastTab);
    let registrationId;
    cdp.on("ServiceWorker.workerRegistrationUpdated", ({ registrations }) => {
      registrationId = registrations.find(({ scopeURL, isDeleted }) => scopeURL === `${origin}/` && !isDeleted)?.registrationId
        ?? registrationId;
    });
    await cdp.send("ServiceWorker.enable");
    const open = async (page, id) => {
      await page.clock.install({ time: new Date(`${date}T10:00:00+09:00`) });
      await page.bringToFront();
      await Promise.all([legacyResponse(page), page.goto(`${origin}/#/?flow=intraday&view=flow&fixtureTab=${id}`)]);
      await page.waitForFunction(() => navigator.serviceWorker.controller?.scriptURL.endsWith("/sw.js"));
      await waitForMarket(page, "코스피");
    };
    await open(toastTab, "toast");
    const pushTab = await context.newPage();
    await open(pushTab, "push");

    await toastTab.bringToFront();
    await market(toastTab, "코스닥").click();
    assert.equal(await market(pushTab, "코스피").getAttribute("aria-pressed"), "true",
      "Tabs should start with independent visible spot choices");
    showTurn = true;
    await Promise.all([legacyResponse(toastTab), toastTab.clock.fastForward(60_000)]);
    const toast = toastTab.locator(".flow-toast").getByRole("link", { name: turn.text, exact: true });
    await toast.waitFor();
    assert.equal(await toast.count(), 1, "Replayed and unified copies should not duplicate the turn toast");
    assert.equal(await toast.getAttribute("href"), target.slice(1));
    await market(toastTab, "코스피").click();
    await toast.click();
    await waitForMarket(toastTab, "코스닥");

    await pushTab.bringToFront();
    // The toast's selection may have changed shared storage. Even a full worker navigation
    // must apply the notified market over the stored default.
    await market(pushTab, "코스닥").click();
    await market(pushTab, "코스피").click();
    await waitForMarket(pushTab, "코스피");
    for (let tries = 0; !registrationId && tries < 50; tries++) await delay(100);
    assert.ok(registrationId, "Chrome did not report the worker registration");
    const worker = context.serviceWorkers().find((candidate) => candidate.url() === `${origin}/sw.js`);
    assert.ok(worker, "The product worker did not start");
    await armShown(worker, payload.tag);
    const [, click] = await Promise.all([
      cdp.send("ServiceWorker.deliverPushMessage", { origin, registrationId, data: JSON.stringify(payload) }),
      worker.evaluate(async ({ tag, targetUrl }) => {
        // #1329 Read once, after the product handler's showNotification() settled (armShown).
        await self.waitShownForTest();
        const [item] = await self.registration.getNotifications({ tag });
        if (!item) throw new Error("Chrome did not keep the local test notification");
        const focus = WindowClient.prototype.focus;
        const pending = [];
        const event = new NotificationEvent("notificationclick", { notification: item });
        event.waitUntil = (promise) => pending.push(promise);
        let focused;
        try {
          // A synthetic click cannot focus a window. Bridge just that privilege and keep real navigation.
          WindowClient.prototype.focus = async function () {
            if (!this.url.includes("fixtureTab=push")) throw new Error("Use the designated fixture tab");
            focused = this.url;
            return this;
          };
          const url = item.data?.url;
          self.dispatchEvent(event);
          await Promise.all(pending);
          return { url, focused, targetUrl, handlers: pending.length };
        } finally {
          WindowClient.prototype.focus = focus;
        }
      }, { tag: payload.tag, targetUrl: origin + target }),
    ]);
    assert.equal(click.url, click.targetUrl);
    assert.match(click.focused, /fixtureTab=push$/);
    assert.equal(click.handlers, 1);
    await waitForMarket(pushTab, "코스닥");
    assert.equal(context.pages().length, 2, "Notification click should reuse an existing tab");

    await toastTab.bringToFront();
    const [replayResponse] = await Promise.all([legacyResponse(toastTab), toastTab.clock.fastForward(60_000)]);
    await replayResponse.finished();
    await toastTab.evaluate(() => new Promise((resolve) => requestAnimationFrame(resolve)));
    assert.equal(await toast.count(), 0, "Polling the same turn after clicking must not display it again");
    console.log("두 탭 · 동일 코스닥 전향 토스트 중복 억제 · 제품 워커와 토스트 클릭 대상 일치");
  } finally {
    await context.close();
  }
} finally {
  await browser?.close();
  await server.close();
}
