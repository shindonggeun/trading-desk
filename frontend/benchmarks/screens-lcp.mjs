// 대시보드 · 차트 밖 화면들의 휴대폰 냉간 첫 방문 LCP 와 그 화면이 받는 JS · CSS 를 잰다 — 고치기 전 · 후를 같은 방식으로.
//   npm run build && node benchmarks/screens-lcp.mjs <playwright/index.mjs> [label] [runs=3] [경로 필터(정규식)] [dist 폴더, 기본 dist]
// vite preview(dist)를 자체 서명 TLS · HTTP/2 로 띄우고 /assets 는 nginx.conf.template 처럼 gzip 5 로 준다(chart-lcp.mjs 와 같은 서버).
// API 는 /api/auth/me(로그인됨)만 답하고 나머지는 즉시 503 — 데이터 대기를 빼고 "코드가 LCP 앞에 얼마나 줄 서는지"만 본다.
// 조건: 390x844 · DPR 3 · 터치, CPU 4배, DevTools Fast 3G(1.44 Mbps · RTT 562.5ms). 새 컨텍스트 = 냉간 첫 방문, runs 회 중앙값.
// before = LCP 시각 전에 응답이 끝난 JS · CSS(그 화면의 LCP 를 막을 수 있는 것), total = 화면이 다 뜰 때까지 받은 JS · CSS(전송 gzip 바이트).
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { gzipSync } from "node:zlib";
import { fileURLToPath, pathToFileURL } from "node:url";
import { preview } from "vite";

const root = fileURLToPath(new URL("../", import.meta.url));
const [driver, label = "run", runsArg, filterArg, distArg] = process.argv.slice(2);
if (!driver) throw new Error("supply Playwright's index.mjs");
const outDir = resolve(distArg ?? join(root, "dist"));
const RUNS = Number(runsArg ?? 3);
const filter = filterArg ? new RegExp(filterArg) : null;
const ROUTES = ["#/live", "#/market-watchboard", "#/flow-board/kr", "#/flow-board/us", "#/futures", "#/sectors", "#/weekly",
  "#/halving", "#/calendar", "#/history", "#/backtest", "#/tips", "#/funds", "#/reports", "#/briefs/morning", "#/charts",
  "#/review", "#/paper", "#/day-call", "#/settings"].filter((r) => !filter || filter.test(r));
const { chromium } = await import(pathToFileURL(resolve(driver)));

const json = (res, v, s = 200) => { res.writeHead(s, { "Content-Type": "application/json", "Cache-Control": "no-store" }); res.end(JSON.stringify(v)); };
function handleApi(req, res) {
  const p = new URL(req.url, "http://x").pathname;
  if (p === "/api/auth/me") return json(res, { username: "fixture", otp_enabled: false });
  return json(res, { detail: "fixture" }, 503);
}
const dir = mkdtempSync(join(tmpdir(), "screens-lcp-"));
execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
  "-keyout", join(dir, "key.pem"), "-out", join(dir, "cert.pem")], { stdio: "ignore" });
const https = { key: readFileSync(join(dir, "key.pem")), cert: readFileSync(join(dir, "cert.pem")) };
const TYPES = { ".js": "text/javascript", ".css": "text/css" };
const gz = new Map();
const server = await preview({ root, configFile: false, logLevel: "error", build: { outDir },
  preview: { port: 4174, host: "127.0.0.1", strictPort: true, https },
  plugins: [{ name: "nginx-like-assets", configurePreviewServer(srv) {
    srv.middlewares.use((req, res, next) => {
      if ((req.url ?? "").startsWith("/api/")) return handleApi(req, res);
      const path = (req.url ?? "").split("?")[0];
      const ext = path.match(/\.(js|css)$/)?.[0];
      if (!path.startsWith("/assets/") || !ext) return next();
      let body = gz.get(path);
      if (!body) {
        try { body = gzipSync(readFileSync(join(outDir, path)), { level: 5 }); } catch { return next(); }
        gz.set(path, body);
      }
      res.writeHead(200, { "Content-Type": TYPES[ext], "Content-Encoding": "gzip", "Content-Length": body.length,
        "Cache-Control": "public, max-age=2592000, immutable", Vary: "Accept-Encoding" });
      res.end(body);
    });
  } }] });
const origin = "https://127.0.0.1:4174";
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL ?? "chrome" });
const LCP_INIT = () => { window.__lcp = []; new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__lcp.push({ t: e.startTime, el: e.element ? `${e.element.tagName.toLowerCase()}.${e.element.className}`.slice(0, 60) : "" }); }).observe({ type: "largest-contentful-paint", buffered: true }); };
const short = (n) => n.replace(/^\/assets\//, "").replace(/-[\w-]{8}\.(js|css)$/, ".$1");

async function visit(route) {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true, serviceWorkers: "block", ignoreHTTPSErrors: true });
  await ctx.addInitScript(LCP_INIT);
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  await cdp.send("Network.enable");
  await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 562.5, downloadThroughput: 1.6e6 / 8 * 0.9, uploadThroughput: 750e3 / 8 * 0.9 });
  await cdp.send("Emulation.setCPUThrottlingRate", { rate: 4 });
  const assets = new Map();   // requestId → { path, end(ms, 탐색 기준), bytes }
  let navStart = null;
  cdp.on("Network.requestWillBeSent", (e) => { if (navStart === null && e.type === "Document") navStart = e.timestamp; const u = new URL(e.request.url); if (u.pathname.startsWith("/assets/") && /\.(js|css)$/.test(u.pathname)) assets.set(e.requestId, { path: u.pathname }); });
  cdp.on("Network.loadingFinished", (e) => { const a = assets.get(e.requestId); if (a && navStart !== null) { a.end = Math.round((e.timestamp - navStart) * 1000); a.bytes = e.encodedDataLength; } });
  await page.goto(`${origin}/${route}`, { waitUntil: "load", timeout: 120000 });
  await page.waitForLoadState("networkidle", { timeout: 60000 }).catch(() => {});
  await page.waitForTimeout(2500);   // 늦은 LCP 후보 · 늦게 받는 청크를 기다린다
  const lcp = await page.evaluate(() => window.__lcp.at(-1) ?? null);
  await ctx.close();
  const list = [...assets.values()].filter((a) => a.end !== undefined);
  const t = lcp ? Math.round(lcp.t) : null;
  const before = list.filter((a) => t !== null && a.end <= t);
  const kb = (xs) => Math.round(xs.reduce((s, a) => s + a.bytes, 0) / 1024);
  return { lcp: t, el: lcp?.el ?? "", beforeKB: kb(before), totalKB: kb(list), beforeN: before.length, totalN: list.length,
    chunks: list.sort((a, b) => a.end - b.end).map((a) => `${short(a.path)}:${Math.round(a.bytes / 1024)}K@${a.end}${t !== null && a.end <= t ? "" : "*"}`) };
}
const median = (xs) => { const s = xs.filter((x) => x !== null).sort((a, b) => a - b); return s.length ? s[Math.floor(s.length / 2)] : null; };
const rows = [];
for (const route of ROUTES) {
  const runs = [];
  for (let i = 0; i < RUNS; i++) runs.push(await visit(route));
  const m = median(runs.map((r) => r.lcp));
  const mid = runs.find((r) => r.lcp === m) ?? runs[0];
  const row = { route, lcp: m, runs: runs.map((r) => r.lcp), el: mid.el, beforeKB: median(runs.map((r) => r.beforeKB)), totalKB: median(runs.map((r) => r.totalKB)), beforeN: mid.beforeN, totalN: mid.totalN, chunks: mid.chunks };
  rows.push(row);
  console.log(label, JSON.stringify(row));
}
console.log(`\n| 화면 | LCP 중앙값(ms) | ${RUNS}회 | LCP 요소 | LCP 전 JS·CSS (KB gz, 개) | 전체 JS·CSS (KB gz, 개) |\n|---|---|---|---|---|---|`);
for (const r of rows) console.log(`| \`${r.route}\` | ${r.lcp} | ${r.runs.join(" / ")} | \`${r.el}\` | ${r.beforeKB} (${r.beforeN}) | ${r.totalKB} (${r.totalN}) |`);
await browser.close(); await new Promise((r) => server.httpServer.close(r));
