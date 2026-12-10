// node tests/run-view-replay-playwright.mjs <playwright/index.mjs> [loopback-port]
// #1343 끝난 run 을 열면 스트림이 지난 이벤트(status · done)를 처음부터 재생해도 본문(GET /api/runs/<id>)은 첫 읽기 1번뿐이다.
// 진행 중 run 은 그대로 done 때 본문을 다시 읽어 결론 줄이 바뀐다.
// The run answers from tests/contrast-run-fixture.json (one DESK_FAKE_RUNS run); the product build serves it (loopback),
// so StrictMode's double effects do not double the counts.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const fixture = JSON.parse(readFileSync(new URL("./contrast-run-fixture.json", import.meta.url), "utf8"));
const done = fixture.run;
const live = { ...done, id: `${done.id}live`, status: "running", plan: null, outlook: null, finished_at: null };
const events = (run) => fixture.events.map((event) => ({
  ...event, run_id: run.id,
  data: event.type === "plan" ? done.plan : event.type === "outlook" ? done.outlook : event.data,
}));
const frame = (event) => `id: ${event.seq}\ndata: ${JSON.stringify(event)}\n\n`;
const statusCount = fixture.events.filter((e) => e.type === "status").length;
assert.ok(statusCount >= 2, "the fixture replays several status events");

let liveFinished = false;
const reads = { [done.id]: 0, [live.id]: 0 };
let finishLive = () => {};
const server = await startFixturePreview(Number(portArg ?? 15482), (req, res, url) => {
  if (req.method !== "GET") return false;
  const path = url.pathname;
  if (path === `/api/runs/${done.id}`) { reads[done.id]++; return fixtureJson(res, done); }
  if (path === `/api/runs/${live.id}`) {
    reads[live.id]++;
    return fixtureJson(res, liveFinished ? { ...done, id: live.id } : live);
  }
  if (path === `/api/runs/${done.id}/stream`) {
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
    res.end(events(done).map(frame).join(""));
    return true;
  }
  if (path === `/api/runs/${live.id}/stream`) {
    // the run is going: the first status events now, the rest (plan · done) when the test says so
    const all = events(live);
    const at = all.findIndex((e) => e.type === "outlook" || e.type === "plan");
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
    res.write(all.slice(0, at).map(frame).join(""));
    finishLive = () => {
      liveFinished = true;
      res.end(all.slice(at).map(frame).join(""));
    };
    return true;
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

    // 끝난 run: 재생된 status · done 으로는 다시 읽지 않는다
    reads[done.id] = 0;
    await page.goto(`${server.origin}/#/runs/${done.id}`);
    await page.locator(".run-head .status.status-done").waitFor({ timeout: 15_000 });
    await page.waitForTimeout(2_000);   // the replayed stream has long been read
    assert.equal(reads[done.id], 1, `${width}: a finished run's body is read once, not again per replayed event`);

    // 진행 중 run: done 이 오면 본문을 다시 읽어 결론 줄이 바뀐다
    liveFinished = false;
    reads[live.id] = 0;
    await page.goto(`${server.origin}/#/runs/${live.id}`);
    await page.locator(".run-head .status.status-running").waitFor({ timeout: 15_000 });
    await page.waitForTimeout(500);
    const before = await page.locator(".run-bar").textContent();
    const readsBefore = reads[live.id];
    finishLive();
    await page.locator(".run-head .status.status-done").waitFor({ timeout: 10_000 });
    await page.waitForFunction((b) => document.querySelector(".run-bar")?.textContent !== b, before, { timeout: 10_000 });
    for (let i = 0; i < 50 && reads[live.id] <= readsBefore; i++) await page.waitForTimeout(100);
    assert.ok(reads[live.id] > readsBefore, `${width}: a run that finishes is read again`);
    await context.close();
  }
  console.log("run-view-replay: ok");
} finally {
  await browser?.close();
  await server.close();
}
