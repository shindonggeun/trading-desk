// node tests/push-acceptance-playwright.mjs <playwright/index.mjs> [loopback-port]
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";
import { armShown } from "./push-shown.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const port = Number(portArg ?? 15462);

const date = "2026-11-30";
const times = ["09:05", "09:10"].map((time) => `${date}T${time}:00+09:00`);
const deltas = { foreign_delta: 12, institution_delta: -8, individual_delta: -4 };
const intraday = {
  supported: true, date, bucket_min: 5, market_open: false, turns: [],
  spot: { kospi: times.map((t, i) => ({ t, foreign: 12 * (i + 1), institution: -8 * (i + 1), individual: -4 * (i + 1), ...deltas })), kosdaq: [] },
  futures: times.map((t, i) => ({ t, foreign_contracts: 12 * (i + 1), institution_contracts: -8 * (i + 1),
    individual_contracts: -4 * (i + 1), price: 420, ...deltas })),
};
const flowPayload = {
  title: "Test fixture: flow turn", body: "Local synthetic push acceptance", tag: `desk-362-test-${randomUUID()}`,
  url: "/#/?flow=intraday&view=flow",
};
const briefPath = "/api/briefs/morning";
const notifiedDate = "2026-11-27";
const expiredDate = "2026-11-26";
const briefs = [
  { date, title: "합성 최신 브리핑" },
  { date: notifiedDate, title: "합성 금요일 브리핑" },
  { date: expiredDate, title: "합성 목요일 브리핑" },
].map(({ date, title }) => ({
  id: `fixture-${date}`, date, title, created_at: new Date(`${date}T07:00:00+09:00`).toISOString(), source: "rules", trigger: "auto",
  model: null, numbers: ["합성 지수 100"], kr_flow: null, done: [], pending: [], schedule: ["합성 다음 거래일 일정"],
  good: [], bad: [], closing: null, day_call: null, missing: [], version: 1, generating: false, next_due: null,
}));
const [latestBrief, notifiedBrief] = briefs;
// Mirrors the payload sent with the backend's morning_brief preference kind.
const briefPayload = {
  title: `아침 시황 · ${notifiedBrief.title}`, body: notifiedBrief.numbers[0], tag: "morning_brief",
  url: `/#/briefs/morning?date=${notifiedDate}`,
};
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const requests = [];
const briefReads = [];
let signedIn = true;
const server = await startFixturePreview(port, (req, res, { pathname, searchParams }) => {
  requests.push([req.method, pathname]);
  if (pathname === "/api/auth/login" && req.method === "POST") {
    signedIn = true;
    return fixtureJson(res, {});
  }
  if (req.method !== "GET") return;
  if (pathname === "/api/auth/me") return signedIn
    ? fixtureJson(res, { username: "fixture", otp_enabled: false })
    : fixtureJson(res, { detail: "synthetic expired session" }, 401);
  if (pathname === "/api/market/flow/intraday") return fixtureJson(res, intraday);
  if (pathname === briefPath) {
    const wanted = searchParams.get("date");
    briefReads.push({ wanted, signedIn });
    if (!signedIn) return fixtureJson(res, { detail: "synthetic expired session" }, 401);
    const brief = wanted === null ? latestBrief : briefs.find(({ date }) => date === wanted);
    return brief ? fixtureJson(res, brief) : fixtureJson(res, { detail: "No fixture brief for this date" }, 404);
  }
  if (pathname === `${briefPath}/list`) {
    const items = briefs.map(({ id, date, created_at, title, source, trigger }) => ({ id, date, created_at, title, source, trigger }));
    return fixtureJson(res, { items, generating: false });
  }
});
const { origin } = server;

let browser;
try {
  // Use Chrome's browser-side notification store in the ephemeral instance, independent of the Windows toast host.
  browser = await chromium.launch({ channel: "chrome", args: ["--disable-features=NativeNotifications"] });
  const context = await browser.newContext({ serviceWorkers: "allow", viewport: { width: 1280, height: 800 } });
  await context.grantPermissions(["notifications"], { origin });
  await context.route("**/*", (route) => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort("blockedbyclient"));

  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  let registrationId;
  cdp.on("ServiceWorker.workerRegistrationUpdated", ({ registrations }) => {
    const registration = registrations.find(({ scopeURL, isDeleted }) => scopeURL === `${origin}/` && !isDeleted);
    if (registration) registrationId = registration.registrationId;
  });
  await cdp.send("ServiceWorker.enable");
  await page.goto(`${origin}/#/live`);
  await page.waitForFunction(() => navigator.serviceWorker.controller?.scriptURL.endsWith("/sw.js"));
  for (let retries = 0; !registrationId && retries < 50; retries++) await delay(100);
  assert.ok(registrationId, "Chrome did not report the product worker's root registration");
  const worker = context.serviceWorkers().find((candidate) => candidate.url() === `${origin}/sw.js`);
  assert.ok(worker, "The product worker did not start");
  assert.equal(await page.evaluate(() => Notification.permission), "granted");
  assert.equal(await page.evaluate(async () => {
    const registration = await navigator.serviceWorker.ready;
    return await registration.pushManager.getSubscription() === null;
  }), true, "The isolated context should have no push subscription");
  assert.ok(!requests.some(([, path]) => path === "/api/market/flow/intraday"));

  async function observeAndClick({ tag, simulateOpen = false, shown = false }) {
    // #1329 Read once, after the product handler's showNotification() settled (armShown): a read overlapping it can
    // make Chrome delete the notification being shown. Reuse that one Notification object for the click.
    if (!shown) await self.waitShownForTest();
    const [item] = await self.registration.getNotifications({ tag });
    if (!item) throw new Error("Chrome did not keep the notification the product worker showed");
    const notification = { title: item.title, body: item.body, tag: item.tag, data: item.data, icon: item.icon };
    // Dispatch does not grant the window-activation privilege of an OS click. Bridge only focus for this exercise.
    // Real matchAll(), WindowClient.navigate() and Notification.close() remain in use.
    const prototype = WindowClient.prototype;
    const focus = prototype.focus;
    const openWindow = self.clients.openWindow;
    const targets = [];
    const pending = [];
    const event = new NotificationEvent("notificationclick", { notification: item });
    let closeCalls = 0;
    const close = item.close.bind(item);
    item.close = () => { closeCalls++; close(); };
    event.waitUntil = (promise) => pending.push(promise);
    try {
      let focusCalls = 0;
      prototype.focus = async function () { focusCalls++; return this; };
      if (simulateOpen) self.clients.openWindow = async (target) => { targets.push(target); return null; };
      self.dispatchEvent(event);
      await Promise.all(pending);
      return { notification, click: { trusted: event.isTrusted, focusCalls, closeCalls, handlers: pending.length }, targets };
    } finally {
      prototype.focus = focus;
      if (simulateOpen) self.clients.openWindow = openWindow;
    }
  }
  async function deliverAndClick(payload, matchesResponse) {
    await armShown(worker, payload.tag);
    const [, { notification, click }] = await Promise.all([
      matchesResponse && page.waitForResponse((response) => response.ok() && matchesResponse(new URL(response.url()))),
      worker.evaluate(observeAndClick, { tag: payload.tag }),
      cdp.send("ServiceWorker.deliverPushMessage", { origin, registrationId, data: JSON.stringify(payload) }),
    ]);
    assert.deepEqual(notification, {
      title: payload.title, body: payload.body, tag: payload.tag, data: { url: origin + payload.url }, icon: origin + "/icons/icon-192.png",
    });
    assert.deepEqual(click, { trusted: false, focusCalls: 1, closeCalls: 1, handlers: 1 });
    await page.waitForFunction(async (tag) => (await (await navigator.serviceWorker.ready).getNotifications({ tag })).length === 0, payload.tag);
    assert.equal(page.url(), origin + payload.url);
    assert.equal(context.pages().length, 1, "The click should navigate the existing tab");
  }

  await deliverAndClick(briefPayload, ({ pathname, searchParams }) => pathname === briefPath && searchParams.get("date") === notifiedDate);
  await page.getByRole("heading", { name: "아침 시황", exact: true }).waitFor();
  const brief = page.getByRole("article", { name: `${notifiedDate} 아침 시황`, exact: true });
  await brief.getByRole("heading", { name: notifiedBrief.title, exact: true }).waitFor();
  await brief.getByRole("button", { name: "접기", expanded: true }).waitFor();
  await brief.getByText(notifiedBrief.schedule[0], { exact: true }).waitFor();
  assert.equal(await page.getByRole("article", { name: `${date} 아침 시황`, exact: true }).count(), 0);
  assert.ok(!requests.some(([, path]) => path === "/api/market/flow/intraday"), "The briefing click should not load the intraday flow API");
  console.log("Morning briefing notification opened the dated briefing, expanded, in the existing tab");

  await brief.getByRole("combobox", { name: "지난 브리핑" }).selectOption(date);
  await page.getByRole("article", { name: `${date} 아침 시황`, exact: true }).waitFor();
  const selectedUrl = page.url();
  await deliverAndClick(briefPayload);
  await brief.getByRole("heading", { name: notifiedBrief.title, exact: true }).waitFor({ timeout: 5_000 });
  await brief.getByRole("button", { name: "접기", expanded: true }).waitFor();
  assert.equal(selectedUrl, `${origin}/#/briefs/morning?date=${date}`,
    "The selected date must replace the previous notification date in the address");
  console.log("Reopening the same notification restored its date after browsing a different briefing");

  await deliverAndClick(flowPayload, ({ pathname }) => pathname === "/api/market/flow/intraday");
  const flow = page.locator("#market-flow");
  await flow.getByRole("button", { name: "오늘 장중", pressed: true }).waitFor();
  await flow.getByLabel("오늘 장중 현물 수급 차트(억원)").locator("canvas").first().waitFor();

  async function loginAndResume(targetPage, targetDate, targetUrl) {
    await targetPage.getByRole("heading", { name: "로그인", exact: true }).waitFor();
    assert.equal(targetPage.url(), targetUrl);
    const readsBeforeLogin = briefReads.length;
    await targetPage.getByLabel("이메일").fill("fixture@example.test");
    await targetPage.getByLabel("비밀번호").fill("synthetic-password");
    await targetPage.getByRole("button", { name: "로그인", exact: true }).click();
    const article = targetPage.getByRole("article", { name: targetDate + " 아침 시황", exact: true });
    await article.getByRole("button", { name: "접기", expanded: true }).waitFor();
    await targetPage.waitForFunction(() => document.activeElement?.textContent === "아침 시황");
    assert.equal(targetPage.url(), targetUrl);
    assert.deepEqual(briefReads.slice(readsBeforeLogin), [{ wanted: targetDate, signedIn: true }]);
  }

  const expired = { ...briefPayload, tag: "fixture-expired", url: "/#/briefs/morning?date=" + expiredDate };
  signedIn = false;
  await deliverAndClick(expired);
  await loginAndResume(page, expiredDate, origin + expired.url);
  assert.ok(briefReads.some(row => row.wanted === expiredDate && !row.signedIn));
  console.log("A notification on an expired tab resumed the exact date after login");

  signedIn = false;
  await armShown(worker, briefPayload.tag);
  await cdp.send("ServiceWorker.deliverPushMessage", { origin, registrationId, data: JSON.stringify(briefPayload) });
  await worker.evaluate(() => self.waitShownForTest());
  await page.close();
  assert.equal(context.pages().length, 0);
  // The synthetic event has no OS activation. Capture the worker's openWindow target
  // and open that exact loopback URL in Chrome.
  const cold = await worker.evaluate(observeAndClick, { tag: briefPayload.tag, simulateOpen: true, shown: true });
  assert.deepEqual(cold.targets, [origin + briefPayload.url]);
  assert.deepEqual(cold.click, { trusted: false, focusCalls: 0, closeCalls: 1, handlers: 1 });
  const opened = await context.newPage();
  const beforeOpen = briefReads.length;
  await opened.goto(cold.targets[0]);
  await opened.getByRole("heading", { name: "로그인", exact: true }).waitFor();
  assert.equal(briefReads.length, beforeOpen);
  await loginAndResume(opened, notifiedDate, cold.targets[0]);
  console.log("The worker's no-window target resumes the exact date after login");

  assert.ok(!requests.some(([, path]) => path.startsWith("/api/push/")), "The test must never subscribe or send via the API");
} finally {
  try {
    await browser?.close();
  } finally {
    await server.close();
  }
}
