// node tests/market-diagnosis-playwright.mjs <vite-origin> <playwright/index.mjs> [backend-responses.json]
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { watchboardFixtures } from "./market-watchboard-data.mjs";

const [origin, playwrightPath, backendResponses] = process.argv.slice(2);
assert.ok(origin && playwrightPath, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const weeks = ["2024-01-01", "2026-11-16", "2026-11-23", "2026-11-30"];
const point = (i, value) => ({
  week: weeks[i], as_of: value === null ? null : ["2024-01-05", "2026-11-20", "2026-11-27", "2026-11-30"][i],
  value, partial: i === 3, coverage: { observed_days: value === null ? 0 : i === 3 ? 1 : 5, expected_days: 5 },
});
const breadthPoint = (i, value) => ({ ...point(i, value),
  high_pct: value === null ? null : value + 2, low_pct: value === null ? null : 2,
  sample_size: value === null ? 0 : 810, eligible_members: 920,
});
const baseline = {
  start: "2024-01-01", end: "2026-11-23", count: 145, mean: 1.06, sd: 0.2,
  minus_1sd: 0.86, plus_1sd: 1.26, minus_2sd: 0.66, plus_2sd: 1.46, reason: null,
};
const missingBaseline = {
  start: null, end: null, count: 0, mean: null, sd: null,
  minus_1sd: null, plus_1sd: null, minus_2sd: null, plus_2sd: null, reason: "insufficient_weeks",
};
function fixture(index, range) {
  const kr = index === "kospi";
  const breadthSeries = kr ? [breadthPoint(0, 2), breadthPoint(1, 1), breadthPoint(2, null), breadthPoint(3, 0)]
    : [breadthPoint(1, -1), breadthPoint(2, -2)];
  const pbrSeries = [point(0, 1.01), point(1, 1.1), point(2, 1.2), point(3, 1.34)];
  const window = (series) => range === "1y" ? series.filter(({ week }) => week >= "2025-11-30") : series;
  return { index, range, as_of: "2026-11-30",
    breadth: {
      status: kr ? "ok" : "stale", reason: kr ? null : "최근 확정 주간 자료의 갱신이 지연됐습니다.",
      unit: "pp", source: kr ? "합성 KRX 표본" : "합성 미국 지수 표본", method: "일별 차이의 주간 산술평균",
      latest: breadthSeries.at(-1), series: window(breadthSeries),
      interpretation: kr ? "신고가와 신저가 비율이 같습니다." : "신저가 비율이 더 높습니다.",
      constituents: kr ? null : {   // #1034 비공식 구성 이력 기준(합성 값)
        basis: "unofficial", label: "비공식 구성 이력 기준",
        source: "unliftedq/index-constitution (MIT) · Wikipedia (CC BY-SA 4.0)", revision: "0".repeat(40),
        as_of: "2026-12-21", valid_before: "2027-03-22", members: 503, judged: 498, missing: 3, short_history: 2,
        coverage_pct: 99, min_coverage_pct: 90, day: "2026-11-30",
      },
    },
    pbr: {
      status: kr ? "ok" : "unsupported", reason: kr ? null : "승인된 PBR 원천이 없습니다.", unit: "x", pending: !kr,
      source: kr ? "합성 지수 PBR" : null, method: "일별 PBR의 주간 평균",
      latest: kr ? pbrSeries.at(-1) : null, series: kr ? window(pbrSeries) : [],
      interpretation: kr ? "PBR은 이 지수의 과거 평균보다 높습니다." : null, baseline: kr ? baseline : missingBaseline,
    },
  };
}

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
try {
  for (const width of [390, 1440]) {
    const mobile = width === 390;
    const page = await browser.newPage({ viewport: { width, height: 960 }, hasTouch: mobile, isMobile: mobile });
    const requests = [];
    const pageErrors = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    let badSpx = true;
    let releaseLate;
    let lateRequest;
    const late = new Promise((resolve) => { releaseLate = resolve; });
    await page.route("**/api/**", async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
      if (url.pathname === "/api/market/watchboard") return route.fulfill({ json: watchboardFixtures.semiconductors });
      if (url.pathname !== "/api/market/diagnosis") return route.fulfill({ status: 503, json: { detail: "fixture" } });

      const index = url.searchParams.get("index");
      const range = url.searchParams.get("range");
      requests.push([index, range]);
      if (index === "kospi" && range === "max") {
        lateRequest = late.then(() => route.fulfill({ json: fixture(index, range) })).catch(() => {});
        await lateRequest;
      } else if (index === "sp500" && badSpx) {
        badSpx = false;
        await route.fulfill({ json: fixture("nasdaq100", range) });
      } else {
        await route.fulfill({ json: fixture(index, range) });
      }
    });

    await page.goto(`${origin}/#/market-watchboard`);
    await page.getByRole("heading", { name: "시장 모니터", exact: true }).waitFor();
    const section = page.getByRole("region", { name: "시장 위치 진단" });
    const breadth = section.getByRole("article", { name: "52주 신고가·신저가 차이" });
    const pbr = section.getByRole("article", { name: "주가순자산비율 (PBR)" });
    await breadth.getByText("0%p", { exact: true }).first().waitFor();
    assert.match(await breadth.innerText(), /진행 중인 주[\s\S]*합성 KRX 표본[\s\S]*810 \/ 920/);
    assert.match(await pbr.innerText(), /1\.34배[\s\S]*과거 평균보다 높습니다[\s\S]*2024-01-01 ~ 2026-11-23/);
    assert.equal(await breadth.locator('[data-line="0 기준선"]').getAttribute("data-value"), "0");
    const references = () => pbr.locator("[data-line]").evaluateAll((lines) => lines.map((line) => [line.dataset.line, line.dataset.value]));
    const fixed = await references();
    assert.deepEqual(fixed, [["−2σ", "0.66"], ["−1σ", "0.86"], ["평균", "1.06"], ["+1σ", "1.26"], ["+2σ", "1.46"]]);

    const slider = breadth.getByRole("slider", { name: "신고가·신저가 조회할 주" });
    await slider.focus();
    await page.keyboard.press("ArrowLeft");
    assert.match(await slider.getAttribute("aria-valuetext"), /2026-11-23 주, 결측/);
    assert.match(await breadth.locator(".diagnosis-point").innerText(), /신고가\s+결측[\s\S]*0 \/ 5일/);
    await page.keyboard.press("ArrowLeft");
    assert.match(await breadth.locator(".diagnosis-point").innerText(), /2026-11-20[\s\S]*3%[\s\S]*2%/);

    await section.getByRole("button", { name: "1년", exact: true }).focus();
    await page.keyboard.press("Space");
    await pbr.locator(".diagnosis-plot").waitFor();
    assert.equal(await slider.getAttribute("max"), "2");
    assert.deepEqual(await references(), fixed);
    assert.match(await pbr.locator(".diagnosis-baseline").innerText(), /2024-01-01 ~ 2026-11-23/);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    if (process.env.DIAGNOSIS_SCREENSHOTS) {
      await section.screenshot({ path: join(process.env.DIAGNOSIS_SCREENSHOTS, `diagnosis-${width}.png`) });
    }

    const pendingKospi = page.waitForRequest((request) => request.url().includes("/api/market/diagnosis?index=kospi&range=max"));
    await section.getByRole("button", { name: "최대", exact: true }).click();
    await pendingKospi;
    await section.getByRole("status").waitFor();
    await section.getByRole("button", { name: "코스피", exact: true }).focus();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await breadth.getByText("신저가 비율이 더 높습니다.", { exact: true }).waitFor();
    releaseLate();
    await lateRequest;
    assert.match(await breadth.innerText(), /갱신 지연[\s\S]*합성 미국 지수 표본/);
    assert.doesNotMatch(await section.innerText(), /합성 KRX 표본/);
    assert.match(await pbr.innerText(), /미제공[\s\S]*승인된 PBR 원천이 없습니다/);
    assert.match(await pbr.innerText(), /값 없음[\s\S]*승인된 PBR 원천이 없습니다/);          // #1290 "결측" 대신 이유
    assert.doesNotMatch(await pbr.innerText(), /원천 준비 중|연결하는 중/);                // #1034 미제공은 준비 중이 아니다
    assert.match(await breadth.innerText(),
      /비공식 구성 이력 기준[\s\S]*구성 503 중 498종목 판정\(일봉 없음 3 · 연속 일봉 252거래일 미만 2\) · 구성 기준일 2026-12-21[\s\S]*unliftedq\/index-constitution/);
    assert.equal(await breadth.locator("svg").count(), 1);
    assert.equal(await pbr.locator("svg").count(), 0);

    await section.getByRole("button", { name: "S&P 500", exact: true }).click();
    await section.getByRole("alert").getByText("요청한 지수·기간과 응답이 다릅니다.").waitFor();
    await section.getByRole("button", { name: "진단 다시 시도" }).click();
    await breadth.locator(".diagnosis-plot").waitFor();
    assert.ok(requests.some(([index, range]) => index === "kospi" && range === "1y"));
    assert.ok(requests.some(([index, range]) => index === "nasdaq100" && range === "max"));
    assert.equal(requests.filter(([index]) => index === "sp500").length, 2);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    assert.deepEqual(pageErrors, []);
    console.log(`${width}px: index/range, fixed references, zero/null, partial/stale, keyboard and stale requests passed`);
    await page.close();
  }
  if (backendResponses) {
    const backend = JSON.parse(await readFile(backendResponses, "utf8"));
    const page = await browser.newPage();
    await page.route("**/api/**", async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
      if (url.pathname === "/api/market/watchboard") return route.fulfill({ json: watchboardFixtures.semiconductors });
      if (url.pathname === "/api/market/diagnosis") {
        return route.fulfill({ json: backend[url.searchParams.get("index")][url.searchParams.get("range")] });
      }
      return route.fulfill({ status: 503, json: { detail: "fixture" } });
    });
    await page.goto(`${origin}/#/market-watchboard`);
    const section = page.getByRole("region", { name: "시장 위치 진단" });
    const pbr = section.getByRole("article", { name: "주가순자산비율 (PBR)" });
    const pbrResponse = backend.kospi["3y"].pbr;
    await pbr.getByText(pbrResponse.source, { exact: true }).waitFor();
    assert.equal(Number(await pbr.locator('[data-line="평균"]').getAttribute("data-value")), pbrResponse.baseline.mean);
    await section.getByRole("button", { name: "나스닥100", exact: true }).click();
    await pbr.getByText(backend.nasdaq100["3y"].pbr.reason, { exact: true }).waitFor();
    assert.equal(await pbr.locator("svg").count(), 0);
    assert.equal(await section.locator(".diagnosis-header time").count(), 0);
    await page.close();
    console.log("Captured #1034 API: rendered KOSPI PBR and the unsupported Nasdaq-100 state");
  }
} finally {
  await browser.close();
}
