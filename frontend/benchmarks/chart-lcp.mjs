// #1342 차트 화면(#/chart/NVDA · #/chart/005930.KS) 첫 그리기 측정 — 고치기 전 · 후를 같은 방식으로 잰다.
//   npm run build && node benchmarks/chart-lcp.mjs <playwright/index.mjs> [label] [runs=3] [dist 폴더, 기본 dist]
// vite preview(dist)에 픽스처 API 를 붙여 Playwright(PLAYWRIGHT_CHANNEL, 기본 chrome)로 연다. 백엔드는 띄우지 않는다.
// /assets 는 nginx.conf.template 처럼 gzip 5 · Cache-Control immutable(vite preview 는 압축하지 않아 대역폭에 묶인다).
// BENCH_PROTO=h2(기본): 자체 서명 TLS · HTTP/2 — 운영 인그레스처럼 요청을 한 연결에 다중화한다. 믿지 않는 인증서에서는
//   Chrome 이 디스크 캐시를 쓰지 않는다. 재방문은 BENCH_CERT_DIR(key.pem · cert.pem 을 만들어 두고 다시 쓰는 폴더)의 인증서를
//   NSS 에 믿음으로 넣고(certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n chart-lcp -i <폴더>/cert.pem) HTTP/2 로 재거나,
//   BENCH_PROTO=h1(평문 HTTP/1.1, 호스트당 연결 6개)로 잰다.
// 글꼴(/assets/*.woff2)도 nginx 처럼 immutable 로 준다 — 빠지면 재방문마다 글꼴 재검증(304)이 HTTP/1.1 연결을 차지해 API 가 밀린다.
// 390: 모바일 에뮬레이션 DPR 3 · CPU 4배 · Fast 4G(9 / 1.5 Mbps, RTT 165ms). 1440: 제한 없음.
// 첫 방문 = 새 컨텍스트, 재방문 = 같은 컨텍스트에서 두 번째. 각 값은 runs 회 중앙값.
// ready = 가격 캔버스와 차트 읽기 칸이 모두 생긴 시각, read = 차트 읽기 칸에 그 주기 설명(.chart-read-head)이 생긴 시각,
// head = 국장 머리줄 등락(.krs-change)에 글이 들어간 시각(ms, 탐색 시작부터). 국장 LCP 는 차트가 아직 없을 때 화면 안에 든
// 아래쪽 글(krs-foot)이 되기도 해 head · read 를 함께 본다.
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { gzipSync } from "node:zlib";
import { fileURLToPath, pathToFileURL } from "node:url";
import { preview } from "vite";

const root = fileURLToPath(new URL("../", import.meta.url));
const [driver, label = "run", runsArg, distArg] = process.argv.slice(2);
const outDir = resolve(distArg ?? join(root, "dist"));
if (!driver) throw new Error("supply Playwright's index.mjs");
const RUNS = Number(runsArg ?? 3);
const { chromium } = await import(pathToFileURL(resolve(driver)));
const json = (res, v, s = 200) => { res.writeHead(s, { "Content-Type": "application/json", "Cache-Control": "no-store" }); res.end(JSON.stringify(v)); };
const bars = (n, iv) => Array.from({ length: n }, (_, i) => { const c = 100 + Math.sin(i / 9) * 8 + i * 0.05; return { at: new Date(Date.UTC(2026, 0, 1) + i * 86400e3).toISOString(), open: c - 0.5, high: c + 1.5, low: c - 1.5, close: c, volume: 1e6 + i, rsi: 50 }; });
function handleApi(req, res) {
  const u = new URL(req.url, "http://x"); const p = u.pathname; const t = u.searchParams.get("ticker") ?? "NVDA";
  if (p === "/api/auth/me") return json(res, { username: "fixture", otp_enabled: false });
  if (p === "/api/runs") return json(res, { items: [], total: 0 });
  if (p === "/api/candles") return json(res, { ticker: t, interval: u.searchParams.get("interval"), source: "fixture", fetched_at: new Date().toISOString(), bars: bars(Math.min(Number(u.searchParams.get("count") ?? 300), 400)), indicators: (u.searchParams.get("indicators") ?? "").split(",").filter(Boolean) });
  // trend_follow 가 있어야 운영처럼 접힌 차트 읽기에 한 줄(.chart-read-trend)이 뜬다 — 이슈의 LCP 요소
  if (p === "/api/chart-read") return json(res, { ticker: t, generated_at: "2026-12-10T00:00:00Z", conflicts: [], summary: "일봉 상승 추세 · 위 저항 110", note: "",
    trend_follow: { ticker: t, timeframe: "1d", status: "in_progress", reason: null,
      instrument: { kind: "stock", unit: t.endsWith(".KS") ? "KRW" : "USD", symbol: t, provider: "fixture", rollover: null, note: null },
      observed_at: "2026-12-10T00:00:00Z", as_of: "2026-12-09", last_bar: { at: "2026-12-09T00:00:00Z", open: 104, high: 106, low: 103, close: 105 },
      trend: { state: "up", basis: "고점과 저점이 함께 높아지는 중" }, stage: { state: "awaiting_confirmation", signal: null, confirmed_at: null, basis: "저항 위 마감 확인 전" },
      key_prices: { hold: { price: 100, label: "지지", distance_pct: -4.8 }, break: { price: 110, label: "저항", distance_pct: 4.7 } },
      conditions: [{ id: "c1", kind: "confirm", text: "110 위 일봉 마감", price: 110, met: false }], evidence: [], note: "관찰이지 매매 신호가 아닙니다." },
    timeframes: ["5m", "15m", "60m", "240m", "1d"].map((tf) => ({ timeframe: tf, price: 105, as_of: "2026-12-09", trend: { state: "up", text: "상승 추세가 이어지고 있습니다 — 고점과 저점이 함께 높아지는 중" },
      levels: { above: [{ price: 110, name: "저항", distance_pct: 4.7 }], below: [{ price: 100, name: "지지", distance_pct: -4.8 }] } })) });
  if (p === "/api/levels") return json(res, { ticker: t, reference_price: 105, reference: "close", atr: 2, as_of: "2026-12-09", levels: [], computed_at: "2026-12-10T00:00:00Z", trendlines: [], gaps: [], patterns: [], hs: [] });
  if (p === "/api/lines") return json(res, { ticker: t, interval: u.searchParams.get("tf"), timeframe: u.searchParams.get("tf"), source: "fixture", as_of: null, reference_price: 105, atr: 2, channels: [], trendlines: [], long_lines: [], events: [], note: "", backtest: null });
  if (p === "/api/gaps") return json(res, { ticker: t, name: null, basis: { ticker: t, symbol: t, leverage: null, note: null }, as_of: "2026-12-09", last_close: 105, since: "2020-01-01", gaps_counted: 0, open: [], table: null, calendar_from: null });
  // 국장 머리줄 · 수급 칸(kr-stock-view 시험과 같은 모양) — 없으면 실패 문구가 늦게 떠 LCP 가 된다
  const at = new Date().toISOString();
  if (p === "/api/estimates") return json(res, { items: [{ ticker: "005930.KS", fetched_at: at, state: "live", session: "regular", quote_source: "kis", price: 71200, change_pct: 1.71, close: 70000, close_date: "2026-12-09", source: null }] });
  if (p === "/api/quote") return json(res, { ticker: t, price: 71200, currency: "KRW", source: "kis", fetched_at: at });
  if (p === "/api/instruments") return json(res, [{ symbol: "005930", ticker: "005930.KS", name: "삼성전자", market: "KOSPI", security_type: "stock" }]);
  if (p === "/api/stock/investors") return json(res, { ticker: "005930", source: "kis", unit: "KRW", as_of: at, days: Array.from({ length: 20 }, (_, i) => ({
    date: new Date(Date.UTC(2026, 11, 9 - i)).toISOString().slice(0, 10), confirmed: i > 0, individual: { qty: -1000 * (i + 1), amount: -7e7 * (i + 1) },
    foreign: { qty: 800 * (i + 1), amount: 5.6e7 * (i + 1) }, institution: { qty: 200 * (i + 1), amount: null } })) });
  if (p === "/api/stock/investors/intraday") return json(res, { ticker: "005930", source: "kis", provisional: true, session: "2026-12-10", as_of: at, unit: "shares",
    slots: [{ time: "09:30", foreign: 120000, institution: -40000 }, { time: "10:00", foreign: 310000, institution: -20000 }] });
  if (p === "/api/review") return json(res, { supported: false, source: "fixture", fills: [], summary: null, errors: [] });
  return json(res, { detail: "fixture" }, 503);
}
const h2 = (process.env.BENCH_PROTO ?? "h2") === "h2";
let https;
if (h2) {
  const dir = process.env.BENCH_CERT_DIR ? resolve(process.env.BENCH_CERT_DIR) : mkdtempSync(join(tmpdir(), "chart-lcp-"));
  // 만료된 인증서는 Chrome 이 디스크 캐시를 끄므로(ignoreHTTPSErrors 라 조용히) 다시 만든다 — 그때는 NSS 에 다시 넣는다
  const fresh = () => { try { execFileSync("openssl", ["x509", "-checkend", "3600", "-noout", "-in", join(dir, "cert.pem")], { stdio: "ignore" }); return existsSync(join(dir, "key.pem")); } catch { return false; } };
  if (!fresh()) {
    if (process.env.BENCH_CERT_DIR) console.error(`새 인증서를 만들었다 — NSS 에 다시 넣는다: ${join(dir, "cert.pem")}`);
    mkdirSync(dir, { recursive: true });
    execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", "/CN=127.0.0.1",
      "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", join(dir, "key.pem"), "-out", join(dir, "cert.pem")], { stdio: "ignore" });
  }
  https = { key: readFileSync(join(dir, "key.pem")), cert: readFileSync(join(dir, "cert.pem")) };
}
const TYPES = { ".js": "text/javascript", ".css": "text/css" };
const gz = new Map();
const server = await preview({ root, configFile: false, logLevel: "error", build: { outDir },
  preview: { port: 4173, host: "127.0.0.1", strictPort: true, https },
  plugins: [{ name: "nginx-like-assets", configurePreviewServer(srv) {
    srv.middlewares.use((req, res, next) => {
      if ((req.url ?? "").startsWith("/api/")) return handleApi(req, res);
      const path = (req.url ?? "").split("?")[0];
      if (path.startsWith("/assets/") && path.endsWith(".woff2")) {
        let font;
        try { font = readFileSync(join(outDir, path)); } catch { return next(); }
        res.writeHead(200, { "Content-Type": "font/woff2", "Content-Length": font.length, "Cache-Control": "public, max-age=2592000, immutable" });
        return res.end(font);
      }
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
const origin = `${h2 ? "https" : "http"}://127.0.0.1:4173`;
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL ?? "chrome" });
const LCP_INIT = () => { window.__lcp = []; new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__lcp.push({ t: e.startTime, el: e.element ? (e.element.className || e.element.tagName) : "" }); }).observe({ type: "largest-contentful-paint", buffered: true });
  window.__seen = {}; const mo = new MutationObserver(() => { for (const [k, sel] of [["canvas", ".price-chart-box canvas"], ["read", ".chart-read-head"], ["head", ".krs-change"]]) if (!window.__seen[k] && (k === "canvas" ? document.querySelector(sel) : document.querySelector(sel)?.textContent.trim())) window.__seen[k] = Math.round(performance.now()); });
  document.addEventListener("DOMContentLoaded", () => mo.observe(document.body, { childList: true, subtree: true, characterData: true })); };
async function visit(ctx, url, mobile) {
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  if (mobile) {
    await cdp.send("Network.enable");
    await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 165, downloadThroughput: 9e6 / 8, uploadThroughput: 1.5e6 / 8 });
    await cdp.send("Emulation.setCPUThrottlingRate", { rate: 4 });
  }
  const reqs = []; const t0 = Date.now();
  page.on("request", (r) => { const u = new URL(r.url()); reqs.push({ path: u.pathname + u.search, at: Date.now() - t0 }); });
  await page.goto(url, { waitUntil: "load" });
  await page.locator(".price-chart canvas").first().waitFor({ timeout: 30000 });
  await page.waitForTimeout(3000);   // 늦은 LCP 후보 · 요청을 기다린다
  const lcp = await page.evaluate(() => window.__lcp.at(-1) ?? null);
  const seen = await page.evaluate(() => window.__seen);
  const ready = Math.max(seen.canvas ?? 0, seen.read ?? 0);
  const read = seen.read ?? null;
  const head = seen.head ?? null;
  await page.close();
  const apis = reqs.filter((r) => r.path.startsWith("/api/"));
  const first = (re) => reqs.find((r) => re.test(r.path))?.at ?? null;
  return { lcp: lcp && Math.round(lcp.t), ready, read, head, el: lcp?.el, api: apis.length,
    counts: Object.fromEntries(["candles?", "chart-read", "levels", "lines", "gaps"].map((k) => [k, apis.filter((r) => r.path.startsWith(`/api/${k}`) && !r.path.startsWith("/api/candles/live")).length])),
    priceChunk: first(/assets\/PriceChart-/), readChunk: first(/assets\/ChartReadSection-/), candles: first(/^\/api\/candles\?/), readReq: first(/^\/api\/chart-read/) };
}
const median = (xs) => { const s = [...xs].sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; };
const out = {};
for (const [w, mobile] of [[390, true], [1440, false]]) for (const tk of ["NVDA", "005930.KS"]) {
  const first = [], again = [];
  for (let i = 0; i < RUNS; i++) {
    const ctx = await browser.newContext(mobile ? { viewport: { width: 390, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true, serviceWorkers: "block", ignoreHTTPSErrors: true }
      : { viewport: { width: 1440, height: 900 }, serviceWorkers: "block", ignoreHTTPSErrors: true });
    await ctx.addInitScript(LCP_INIT);
    first.push(await visit(ctx, `${origin}/#/chart/${tk}`, mobile));
    again.push(await visit(ctx, `${origin}/#/chart/${tk}`, mobile));
    await ctx.close();
  }
  const key = `${w} ${tk}`;
  out[key] = { first: median(first.map((r) => r.lcp)), again: median(again.map((r) => r.lcp)), readyFirst: median(first.map((r) => r.ready)), readFirst: median(first.map((r) => r.read)), headFirst: median(first.map((r) => r.head)), headAgain: median(again.map((r) => r.head)), readAgain: median(again.map((r) => r.read)), readyAgain: median(again.map((r) => r.ready)), apiFirst: median(first.map((r) => r.api)), firstRuns: first.map((r) => r.lcp), againRuns: again.map((r) => r.lcp), sample: first[0] };
  console.log(label, key, JSON.stringify(out[key]));
}
await browser.close(); await new Promise((r) => server.httpServer.close(r));
