// #1361 국장 6자리 코드(005930)도 접미사 코드(005930.KS)와 같은 국장 판정 · 한국 거래일을 받는다
//   node --test tests/chart-kr-day.test.mjs   (model.ts 는 확장자 없는 import 라 Vite 로 불러온다)
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const root = fileURLToPath(new URL("../", import.meta.url));
let server, m;
before(async () => {
  server = await createServer({ root, logLevel: "error", server: { middlewareMode: true, hmr: false } });
  m = await server.ssrLoadModule("/src/components/priceChart/model.ts");
});
after(() => server?.close());

const bar = (at) => ({ at, open: 1, high: 1, low: 1, close: 1, volume: 1 });

test("isKorean 은 6자리 코드 · .KS · .KQ 를 국장으로, 미장 · 지수는 아니게 본다", () => {
  for (const t of ["005930", "005930.KS", "035720.kq", "0001A0", " 005930 "]) assert.equal(m.isKorean(t), true, t);
  for (const t of ["AAPL", "BRK.B", "^IXIC", "NQ=F", "12345", "1234567", "AAPL.KS2"]) assert.equal(m.isKorean(t), false, t);
});

test("marketDay: 6자리 코드는 한국 날짜, 미장은 뉴욕 날짜", () => {
  // 한국 2026-11-05 09:30 = 뉴욕 2026-11-04 19:30
  const iso = "2026-11-05T09:30:00+09:00";
  assert.equal(m.marketDay(iso, "005930"), "2026-11-05");
  assert.equal(m.marketDay(iso, "005930.KS"), "2026-11-05");
  assert.equal(m.marketDay(iso, "AAPL"), "2026-11-04");
});

test("fillBar: 6자리 코드의 장중 체결은 체결 시각이 든 분봉에 붙는다", () => {
  // 1시간봉 — 행은 서버가 돌려준 005930.KS 로 만든다
  const bars = ["2026-11-04T00:00:00Z", "2026-11-04T01:00:00Z", "2026-11-05T00:00:00Z", "2026-11-05T01:00:00Z"].map(bar);
  const rows = m.toRows(bars, true, "005930.KS");
  const fill = { filled_at: "2026-11-05T10:10:00+09:00" };
  const want = rows.find((r) => r.bar.at === "2026-11-05T01:00:00Z").key;
  assert.equal(m.fillBar(fill, rows, true, "005930"), want);
  assert.equal(m.fillBar(fill, rows, true, "005930.KS"), want);
  // 장 전(08:10) 체결은 그날 첫 봉 — 전 거래일 봉이 아니다
  const early = { filled_at: "2026-11-05T08:10:00+09:00" };
  const first = rows.find((r) => r.bar.at === "2026-11-05T00:00:00Z").key;
  assert.equal(m.fillBar(early, rows, true, "005930"), first);
});

test("fillBar: 5분봉 · 일봉도 6자리 코드와 접미사 코드가 같은 봉", () => {
  const five = ["2026-11-05T00:00:00Z", "2026-11-05T00:05:00Z", "2026-11-05T00:10:00Z"].map(bar);
  const rows5 = m.toRows(five, true, "005930.KS");
  const f = { filled_at: "2026-11-05T09:07:00+09:00" };
  assert.equal(m.fillBar(f, rows5, true, "005930"), rows5[1].key);
  const daily = ["2026-11-03T15:00:00Z", "2026-11-04T15:00:00Z"].map(bar);
  const rowsD = m.toRows(daily, false, "005930.KS");
  assert.equal(m.fillBar(f, rowsD, false, "005930"), m.fillBar(f, rowsD, false, "005930.KS"));
  assert.equal(m.fillBar(f, rowsD, false, "005930"), "2026-11-05");
});
