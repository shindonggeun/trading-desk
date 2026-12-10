// #1376 economic calendar grid (#/calendar, grid view): axe wcag2a · wcag2aa 0 violations - light and dark, 390 and
// 1440 - and every weekend date number / weekday header, closure tag and node axe could not decide measured directly at
// 4.5:1 or more against the colours behind it.
//   node tests/calendar-a11y-playwright.mjs <playwright/index.mjs> [loopback-port]
// axe-core comes from node_modules (npm install --no-save axe-core) or AXE_CORE_PATH. /api/calendar answers a synthetic
// month for whatever month is asked: a KR holiday, a US early close, events and earnings (weekend days included).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const axePath = process.env.AXE_CORE_PATH ?? createRequire(import.meta.url).resolve("axe-core/axe.min.js");
const axeSource = readFileSync(axePath, "utf8");

const WEEK = ["일", "월", "화", "수", "목", "금", "토"];
function month(ym) {
  const [y, m] = ym.split("-").map(Number);
  const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const days = Array.from({ length: last }, (_, i) => {
    const date = `${ym}-${String(i + 1).padStart(2, "0")}`;
    const weekday = WEEK[new Date(`${date}T00:00:00Z`).getUTCDay()];
    const events = i % 3 === 0 ? [{ id: `cpi-${i}`, at: `${date}T13:30:00Z`, date, time_kst: "22:30", time_local: "08:30",
      market: "us", label: i % 2 ? "소비자물가지수" : "고용보고서", importance: i % 2 ? 2 : 1 }] : [];
    const earnings = i % 4 === 1 ? [{ ticker: i % 8 === 1 ? "005930.KS" : "NVDA", name: i % 8 === 1 ? "삼성전자" : "NVIDIA",
      date, market: i % 8 === 1 ? "kr" : "us", when: "after", eps_estimate: 1.2, market_cap: 1e12, source: "fixture",
      watched: i % 8 === 5 }] : [];
    return { date, weekday, kr: { open: true, holiday: i === 24 ? "성탄절" : null },
      us: { open: true, holiday: null, early_close: i === 23 ? "13:00" : null, close_kst: i === 23 ? "03:00" : null },
      events, earnings };
  });
  return { month: ym, days, sources: { economic: { refreshed_at: null, error: null },
    earnings: { refreshed_at: null, error: null } }, notes: ["시간은 한국 시간입니다."] };
}

const server = await startFixturePreview(Number(portArg ?? 15478), (req, res, url) => {
  if (req.method !== "GET") return false;
  if (url.pathname === "/api/calendar") {
    const asked = url.searchParams.get("month");
    return fixtureJson(res, month(/^\d{4}-\d{2}$/.test(asked ?? "") ? asked : "2026-12"));
  }
  if (url.pathname === "/api/favorites") return fixtureJson(res, []);
  return false;
});

async function axeViolations(page) {
  await page.addScriptTag({ content: axeSource });
  return page.evaluate(async () => {
    const result = await window.axe.run(document.querySelector(".cal-page"),
      { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa"] }, resultTypes: ["violations", "incomplete"] });
    const line = (rule, node) => `${rule.id}(${node.impact}) ${node.target.join(" ")}`;
    return {
      violations: result.violations.flatMap((rule) => rule.nodes.map((node) => line(rule, node))),
      // color-contrast nodes axe could not decide (opacity, overlap) - measured below instead of trusted
      undecided: result.incomplete.filter((rule) => rule.id === "color-contrast").flatMap((rule) => rule.nodes.map((n) => n.target.join(" "))),
    };
  });
}

/** Text colour composited over the backgrounds behind it, down to the first opaque one - for every node `selectors` match. */
async function measuredContrast(page, selectors) {
  return page.evaluate((selectors) => {
    // computed colours come as rgb()/rgba() (0-255) or, from color-mix(in srgb), color(srgb r g b / a) with 0-1 channels
    const rgba = (s) => {
      const v = (s.match(/[\d.]+(e-?\d+)?/g) ?? []).map(Number);
      if (/^rgba?\(/.test(s)) return { r: v[0], g: v[1], b: v[2], a: v[3] ?? 1 };
      if (s.startsWith("color(srgb ")) return { r: v[0] * 255, g: v[1] * 255, b: v[2] * 255, a: v[3] ?? 1 };
      throw new Error(`unparsed colour ${s}`);
    };
    const over = (top, under) => ({ r: top.r * top.a + under.r * (1 - top.a), g: top.g * top.a + under.g * (1 - top.a),
      b: top.b * top.a + under.b * (1 - top.a), a: 1 });
    const lum = ({ r, g, b }) => [r, g, b].map((c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; })
      .reduce((s, c, i) => s + c * [0.2126, 0.7152, 0.0722][i], 0);
    // opacity of e and its ancestors below `base` (the element with the opaque background everything is composited on)
    const opacity = (e, base) => { let o = 1; for (; e && e !== base; e = e.parentElement) o *= Number(getComputedStyle(e).opacity); return o; };
    const behind = (el) => {
      const layers = [];
      let base = null;
      for (let e = el; e; e = e.parentElement) {
        const bg = rgba(getComputedStyle(e).backgroundColor);
        if (bg.a >= 1) { base = e; layers.push({ ...bg, a: 1 }); break; }
        if (bg.a > 0) layers.push({ e, ...bg });
      }
      const color = layers.reverse().reduce((acc, l) => over(l.e ? { ...l, a: l.a * opacity(l.e, base) } : l, acc),
        { r: 255, g: 255, b: 255, a: 1 });
      return { color, base };
    };
    const nodes = [...new Set(selectors.flatMap((sel) => [...document.querySelectorAll(sel)]))];
    return nodes.map((el) => {
      const { color: bg, base } = behind(el);
      const text = rgba(getComputedStyle(el).color);
      const fg = over({ ...text, a: text.a * opacity(el, base) }, bg);
      const [hi, lo] = [lum(fg), lum(bg)].sort((a, b) => b - a);
      return { text: el.textContent, weekend: !!el.closest(".cal-weekend"), ratio: (hi + 0.05) / (lo + 0.05) };
    });
  }, selectors);
}

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
const failures = [];
try {
  for (const colorScheme of ["light", "dark"]) {
    for (const width of [390, 1440]) {
      const mobile = width === 390;
      const context = await browser.newContext({ colorScheme, viewport: { width, height: 900 }, hasTouch: mobile,
        isMobile: mobile, serviceWorkers: "block", reducedMotion: "reduce" });
      await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
      const page = await context.newPage();
      await page.goto(`${server.origin}/#/calendar?m=2026-12`);
      // phones open the list view; the grid is one button away
      await page.getByRole("button", { name: "달력", exact: true }).click();
      await page.locator(".cal-grid button.cal-cell").first().waitFor({ timeout: 20_000 });
      await page.waitForTimeout(400);
      const tag = `${colorScheme} ${width}`;

      // grid > row > columnheader · gridcell: 1 header row + 5 weeks (2026-12 starts on a Tuesday, 31 days)
      const shape = await page.evaluate(() => {
        const grid = document.querySelector(".cal-grid[role=grid]");
        const rows = [...grid.children];
        return { rows: rows.map((r) => r.getAttribute("role")),
          cells: rows.map((r) => [...r.children].map((c) => c.getAttribute("role")).join(",")) };
      });
      assert.deepEqual(shape.rows, ["row", "row", "row", "row", "row", "row"], `${tag}: grid children`);
      assert.equal(shape.cells[0], Array(7).fill("columnheader").join(","), `${tag}: header row`);
      for (const row of shape.cells.slice(1)) assert.ok(row.split(",").every((r) => r === "gridcell"), `${tag}: week row ${row}`);
      // the rows are layout-free: the 7 columns still line up (Tuesday 1st under 화, Sunday 6th under 일)
      const x = await page.evaluate(() => ({
        tue: document.querySelector(".cal-wd:nth-child(3)").getBoundingClientRect().left,
        first: document.querySelector('[aria-label^="1일 "]').getBoundingClientRect().left,
        sun: document.querySelector(".cal-wd:nth-child(1)").getBoundingClientRect().left,
        sixth: document.querySelector('[aria-label^="6일 "]').getBoundingClientRect().left,
      }));
      assert.ok(Math.abs(x.tue - x.first) < 1 && Math.abs(x.sun - x.sixth) < 1, `${tag}: columns ${JSON.stringify(x)}`);
      // the hidden lead cells leave the accessibility tree: aria-colindex keeps the 1st under its 화 header
      assert.equal(await page.locator('[aria-label^="1일 "]').getAttribute("aria-colindex"), "3", `${tag}: 1st colindex`);
      assert.equal(await page.locator('[aria-label^="6일 "]').getAttribute("aria-colindex"), "1", `${tag}: 6th colindex`);

      const { violations, undecided } = await axeViolations(page);
      // weekend numbers · headers, every closure tag (translucent backgrounds), and whatever axe left undecided
      const measured = await measuredContrast(page, [".cal-cell.cal-weekend .cal-num", ".cal-wd.cal-weekend", ".cal-tag", ...undecided]);
      const low = measured.filter((m) => m.ratio < 4.5);
      assert.ok(measured.filter((m) => m.weekend).length >= 10, `${tag}: weekend nodes measured ${measured.filter((m) => m.weekend).length}`);
      console.log(`${violations.length || low.length ? "FAIL" : "ok  "} ${tag}: axe ${violations.length}, undecided contrast ${undecided.length}, ` +
        `measured min ${Math.min(...measured.map((m) => m.ratio)).toFixed(2)}:1 over ${measured.length}`);
      for (const v of violations) failures.push(`${tag}: ${v}`);
      for (const m of low) failures.push(`${tag}: "${m.text}" ${m.ratio.toFixed(2)}:1`);
      await context.close();
    }
  }
} finally {
  await browser.close();
  await server.close();
}
assert.deepEqual(failures, [], `calendar a11y:\n${failures.join("\n")}`);
console.log("calendar grid: axe wcag2a · wcag2aa 0, weekend numbers · headers · tags 4.5:1+, light · dark, 390 · 1440");
