// node tests/morning-brief-missing-playwright.mjs <playwright/index.mjs> [loopback-port]
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const briefPath = "/api/briefs/morning";
const notifiedDate = "2026-11-26";
const latestDate = "2026-11-30";
const notificationHash = `#/briefs/morning?date=${notifiedDate}`;
const titleFor = (date) => `합성 브리핑 ${date}`;
const brief = (date) => ({
  id: `fixture-${date}`, date, title: titleFor(date), created_at: `${date}T07:00:00+09:00`,
  source: "rules", trigger: "auto", numbers: [], done: [], pending: [], schedule: [],
  good: [], bad: [], missing: [], generating: false,
});
const history = [brief(latestDate), brief("2026-11-27")];
const requestedDates = [];
let notifiedBriefAvailable = false;
let unavailable = false;
const server = await startFixturePreview(Number(portArg ?? 15475), (req, res, { pathname, searchParams }) => {
  if (req.method !== "GET") return;
  if (pathname === `${briefPath}/list`) return fixtureJson(res, { items: history, generating: false });
  if (pathname !== briefPath) return;
  const date = searchParams.get("date");
  requestedDates.push(date);
  if (date === notifiedDate && unavailable) return fixtureJson(res, { detail: "synthetic unavailable" }, 503);
  const item = date === notifiedDate && notifiedBriefAvailable ? brief(date)
    : date === null ? history[0] : history.find((row) => row.date === date);
  return item ? fixtureJson(res, item) : fixtureJson(res, { detail: "No fixture brief for this date" }, 404);
});
const { origin } = server;

let browser;
try {
  browser = await chromium.launch({ channel: "chrome" });
  const context = await browser.newContext({ serviceWorkers: "block" });
  try {
    await context.route("**/*", (route) => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort("blockedbyclient"));
    const page = await context.newPage();
    await page.clock.install({ time: new Date(`${latestDate}T07:05:00+09:00`) });
    const picker = page.getByRole("combobox", { name: "지난 브리핑" });
    const requestedArticle = page.getByRole("article", { name: `${notifiedDate} 아침 시황`, exact: true });
    const latestArticle = page.getByRole("article", { name: `${latestDate} 아침 시황`, exact: true });

    for (const invalid of ["tomorrow", "2026-02-30", ""]) {
      const before = requestedDates.length;
      const badUrl = origin + "/#/briefs/morning?date=" + invalid;
      await page.goto(badUrl);
      await page.reload();
      const invalidAlert = page.getByRole("alert").filter({ hasText: "브리핑 날짜가 올바르지 않습니다." });
      await invalidAlert.or(latestArticle).first().waitFor({ timeout: 5_000 });
      assert.equal(await invalidAlert.count(), 1, "An invalid link must not show the latest briefing");
      assert.equal(requestedDates.length, before, "An invalid link must not fetch a briefing");
      assert.equal(page.url(), badUrl);
    }
    await page.getByRole("link", { name: "최근 브리핑 보기" }).click();
    await latestArticle.waitFor();
    assert.equal(requestedDates.at(-1), null);
    requestedDates.length = 0;
    await page.goto(`${origin}/${notificationHash}`);

    await page.getByRole("status").filter({ hasText: notifiedDate + " 아침 시황이 없어요." }).waitFor();
    await picker.waitFor();
    assert.equal(await picker.inputValue(), notifiedDate, "History must not replace the notification's selection");
    assert.equal(await latestArticle.count(), 0);
    assert.equal(page.url(), `${origin}/${notificationHash}`);
    assert.deepEqual(requestedDates, [notifiedDate]);

    unavailable = true;
    await page.getByRole("button", { name: "다시 확인", exact: true }).click();
    await page.getByRole("alert").filter({ hasText: notifiedDate + " 아침 시황을 불러오지 못했어요." }).waitFor();
    assert.equal(await picker.inputValue(), notifiedDate);
    unavailable = false;
    notifiedBriefAvailable = true;
    await page.getByRole("button", { name: "다시 확인", exact: true }).click();
    await requestedArticle.getByRole("heading", { name: titleFor(notifiedDate), exact: true }).waitFor();
    await requestedArticle.getByRole("button", { name: "접기", expanded: true }).waitFor();
    assert.equal(await picker.inputValue(), notifiedDate);
    assert.equal(page.url(), `${origin}/${notificationHash}`);
    assert.equal(await latestArticle.count(), 0);
    assert.deepEqual(requestedDates, [notifiedDate, notifiedDate, notifiedDate]);

    await picker.selectOption(latestDate);
    await latestArticle.waitFor();
    assert.equal(new URL(page.url()).hash, `#/briefs/morning?date=${latestDate}`);
    assert.deepEqual(requestedDates, [notifiedDate, notifiedDate, notifiedDate, latestDate]);
    console.log("알림 날짜 404·503·재시도·명시적 날짜 선택과 잘못된 날짜의 최근 브리핑 복구 확인");
  } finally {
    await context.close();
  }
} finally {
  await browser?.close();
  await server.close();
}
