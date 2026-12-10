// node tests/run-explain-refresh-playwright.mjs <playwright/index.mjs> [loopback-port]
// #1341 `쉽게 보기` 의 `다시 쓰기` 는 서버가 준 can_refresh 를 따른다: false 면 그리지 않고 이유를 보인다. 다시 쓰기가 403 이면
// 이미 그린 해설은 그대로 두고 권한 문구를, 다른 실패면 그 이유를 버튼 옆(role="status")에 보인다.
// The run view answers from tests/contrast-run-fixture.json (one DESK_FAKE_RUNS run); the explanation is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const fixture = JSON.parse(readFileSync(new URL("./contrast-run-fixture.json", import.meta.url), "utf8"));
const { run } = fixture;
const events = fixture.events.map((event) =>
  event.type === "plan" ? { ...event, data: run.plan } : event.type === "outlook" ? { ...event, data: run.outlook } : event);
const stream = events.map((event) => `id: ${event.seq}\ndata: ${JSON.stringify(event)}\n\n`).join("");

const HOOK = "합성 해설: 지금 사도 될까요?";
const explain = {
  version: 1, hook: HOOK, source: "rules", closing: "정한 가격을 지키는 것이 가장 중요해요.",
  sections: [{ title: "결론", body: "합성 본문입니다.", highlight: "합성 강조", term: { name: "손절", explain: "합성 용어" },
    chart: { kind: "none" } }],
  stages: [], checklist: [],
};
const DENIED = "이 계정으로는 이 분석의 해설을 다시 쓸 수 없어요.";

let canRefresh;        // undefined: an older server without the field
let refreshAnswer = 200;
const refreshes = [];
const server = await startFixturePreview(Number(portArg ?? 15481), (req, res, url) => {
  if (req.method !== "GET") return false;
  const path = url.pathname;
  if (path === `/api/runs/${run.id}`) return fixtureJson(res, run);
  if (path === `/api/runs/${run.id}/stream`) {
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
    res.end(stream);
    return true;
  }
  if (path === `/api/runs/${run.id}/explain`) {
    const body = canRefresh === undefined ? explain : { ...explain, can_refresh: canRefresh };
    if (!url.searchParams.get("refresh")) return fixtureJson(res, body);
    refreshes.push(refreshAnswer);
    if (refreshAnswer === 403) return fixtureJson(res, { detail: "cannot change this analysis" }, 403);
    if (refreshAnswer !== 200) return fixtureJson(res, { detail: "synthetic unavailable" }, refreshAnswer);
    return fixtureJson(res, { ...body, hook: `${HOOK} (다시 씀)` });
  }
  if (path === "/api/config") return fixtureJson(res, fixture.config);
  if (path === "/api/favorites") return fixtureJson(res, []);
  return false;
});

let browser;
try {
  browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
  for (const width of [1440, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, serviceWorkers: "block" });
    await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    const page = await context.newPage();
    const open = async () => {
      await page.goto(`${server.origin}/#/runs/${run.id}`);
      await page.locator("#run-tab-easy").click();
      await page.getByText(HOOK, { exact: true }).waitFor({ timeout: 15_000 });
    };
    const button = page.getByRole("button", { name: "다시 쓰기" });
    const note = page.locator(".easy-view [role=status].ev-refresh-note");

    // 다시 쓸 수 없는 계정: 버튼 없이 이유만
    canRefresh = false;
    refreshes.length = 0;
    await open();
    assert.equal(await button.count(), 0, `${width}: no rewrite button for an account the server says cannot`);
    assert.equal((await note.textContent()).trim(), DENIED, `${width}: the reason is said`);
    assert.equal(refreshes.length, 0, `${width}: nothing asked to rewrite`);

    // 다시 쓸 수 있다던 계정이 403(그 사이 권한이 바뀜): 해설은 그대로, 버튼 대신 권한 문구
    canRefresh = true;
    refreshAnswer = 403;
    await page.reload();
    await open();
    assert.equal((await note.textContent()).trim(), "", `${width}: no note before a rewrite`);
    await button.click();
    await note.filter({ hasText: DENIED }).waitFor({ timeout: 5_000 });
    assert.deepEqual(refreshes, [403], `${width}: one rewrite asked`);
    assert.equal(await page.getByText(HOOK, { exact: true }).count(), 1, `${width}: the shown explanation stays`);
    assert.equal(await button.count(), 0, `${width}: after a 403 the button goes`);

    // 다른 실패(503): 버튼은 남고 이유를 말한다
    refreshAnswer = 503;
    refreshes.length = 0;
    await page.reload();
    await open();
    await button.click();
    await note.filter({ hasText: "다시 쓰지 못했습니다" }).waitFor({ timeout: 5_000 });
    assert.equal(await button.count(), 1, `${width}: a passing failure keeps the button`);
    assert.equal(await page.getByText(HOOK, { exact: true }).count(), 1, `${width}: the shown explanation stays`);

    // 필드가 없는 옛 서버: 지금처럼 버튼을 그리고, 다시 쓰면 새 해설로 바뀐다
    canRefresh = undefined;
    refreshAnswer = 200;
    await page.reload();
    await open();
    await button.click();
    await page.getByText(`${HOOK} (다시 씀)`, { exact: true }).waitFor({ timeout: 5_000 });
    assert.equal((await note.textContent()).trim(), "", `${width}: a rewrite that works says nothing`);
    await context.close();
  }
  console.log("run-explain-refresh: ok");
} finally {
  await browser?.close();
  await server.close();
}
