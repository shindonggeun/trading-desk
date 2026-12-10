import assert from "node:assert/strict";
import { test } from "node:test";
import { barScale, estimateSource, flowPath, instrumentName, intradayCaption, investorUnit, isKrStock, provisionalText, sharesShort,
  sumOf, tradingPhase } from "./krStock.ts";
import { isKrxTicker } from "./ticker.ts";

// KST = UTC+9. 2026-12-04 금, 12-05 토
const at = (iso) => Date.parse(iso);
const WED_1000 = at("2026-12-02T01:00:00Z");   // 수 10:00 KST
const WED_1700 = at("2026-12-02T08:00:00Z");   // 수 17:00 KST
const WED_2200 = at("2026-12-02T13:00:00Z");   // 수 22:00 KST
const SAT_1100 = at("2026-12-05T02:00:00Z");   // 토 11:00 KST

test("국장 종목만 이 화면을 쓴다", () => {
  for (const t of ["005930", "005930.KS", "035720.kq", "0001A0.KS"]) assert.equal(isKrStock(t), true, t);
  for (const t of ["SOXL", "NQ=F", "^KS11", "5930.KS", "BTC-USD"]) assert.equal(isKrStock(t), false, t);
});

test("거래 구간 배지: 정규 · NXT · 시간외 · 장외 추정 · 휴장", () => {
  assert.equal(tradingPhase({ state: "live", session: "regular" }, WED_1000).label, "정규장");
  assert.equal(tradingPhase({ state: "live", session: "post", quote_source: "nxt" }, WED_1700).label, "NXT");
  assert.equal(tradingPhase({ state: "live", session: "post", quote_source: "krx-overtime" }, WED_1700).label, "시간외");
  assert.equal(tradingPhase({ state: "estimate", session: "closed" }, WED_2200).label, "장외 추정");
  assert.equal(tradingPhase({ state: "estimate", session: "closed" }, SAT_1100).label, "휴장");
  // 평일 정규장 시간인데 장중이 아니면 공휴일
  assert.equal(tradingPhase({ state: "estimate", session: "closed" }, WED_1000).kind, "holiday");
  assert.equal(tradingPhase({ state: "unavailable", session: "closed" }, WED_2200).label, "장 마감");
  assert.equal(tradingPhase(null, WED_1000), null);
});

test("서버 session 을 먼저 본다: 정규장 중 시세 끊김은 휴장이 아니다", () => {
  assert.equal(tradingPhase({ state: "unavailable", session: "regular" }, WED_1000).kind, "stale");
  assert.equal(tradingPhase({ state: "estimate", session: "regular" }, WED_1000).kind, "stale");
  // 평일 정규장 시간에 closed = 공휴일, 정규장 밖 closed = 장외
  assert.equal(tradingPhase({ state: "unavailable", session: "closed" }, WED_1000).kind, "holiday");
  assert.equal(tradingPhase({ state: "estimate", session: "post" }, WED_1700).kind, "estimate");
  // 가격이 없으면 "마지막 시세" 라고 하지 않는다
  assert.match(tradingPhase({ state: "unavailable", session: "closed" }, SAT_1100, false).title, /가격을 낼 수 없습니다/);
  assert.match(tradingPhase({ state: "unavailable", session: "closed" }, SAT_1100, true).title, /마지막 시세/);
});

test("종목 이름: 접미사를 무시하고 목록에서 찾는다", () => {
  const list = [{ ticker: "005930.KS", symbol: "005930", name: "삼성전자" }, { ticker: "000660.KS", name: "SK하이닉스" }];
  assert.equal(instrumentName(list, "005930"), "삼성전자");
  assert.equal(instrumentName(list, "000660.ks"), "SK하이닉스");
  assert.equal(instrumentName(list, "035720.KQ"), null);
  assert.equal(instrumentName(undefined, "005930.KS"), null);
});

test("추정 원천 배지: 알아보는 원천만, 새 필드는 느슨하게", () => {
  const base = { ticker: "005930.KS", supported: true, contract: "SAMSUNGUSDT" };
  assert.deepEqual(estimateSource({ ...base, method: "binance_perp_mark" }), { kind: "binance", label: "바이낸스", detail: "SAMSUNGUSDT" });
  // #1271 새 원천(필드 이름이 정해지기 전) — source_kind · source · venue 어느 것이든
  assert.equal(estimateSource({ ...base, method: "binance_perp_mark", source_kind: "hyperliquid_perp" }).label, "하이퍼리퀴드");
  assert.equal(estimateSource({ ...base, source: { kind: "hyperliquid" } }).label, "하이퍼리퀴드");
  // #1271 실제 계약: method 이름 · 베타는 multiple · 표본 수
  assert.deepEqual(estimateSource({ ...base, method: "hyperliquid_perp_mark", contract: "xyz:SMSN" }), { kind: "hyperliquid", label: "하이퍼리퀴드", detail: "xyz:SMSN" });
  const beta = estimateSource({ ticker: "000660.KS", supported: true, method: "index_beta", contract: "KODEX200USDT", basis: "069500.KS", multiple: 1.234, beta_samples: 118 });
  assert.deepEqual(beta, { kind: "index_beta", label: "지수 베타", detail: "KODEX 200 · β 1.23 · 118일 표본" });
  assert.equal(estimateSource(null, { source: { kind: "index_beta", contract: "xyz:KR200", basis: "069500.KS", multiple: 0.9 } }).detail, "KODEX 200 · β 0.90");
  // 추정 응답이 없으면 시세판 칸의 source
  assert.equal(estimateSource(null, { source: { kind: "proxy", contract: "X", basis: "EWY", multiple: 1 } }).detail, "EWY 계약");
  // 모르는 원천 · 계약 없음 → 감춘다
  assert.equal(estimateSource({ ...base, method: "mystery" }), null);
  assert.equal(estimateSource({ ticker: "005930.KS", supported: false }), null);
});

test("수량 단위: 주 · 만주 · 억주, 부호", () => {
  assert.equal(sharesShort(1234), "+1,234주");
  assert.equal(sharesShort(-352_000), "-35만주");
  assert.equal(sharesShort(123_000_000), "+1.2억주");
  assert.equal(sharesShort(0), "0주");
  assert.equal(sharesShort(null), "—");
  assert.equal(sharesShort(5000, false), "5,000주");
});

const day = (date, confirmed, i, f, o) => ({
  date, confirmed,
  individual: { qty: i[0], amount: i[1] }, foreign: { qty: f[0], amount: f[1] }, institution: { qty: o[0], amount: o[1] },
});

test("일별 순매수: 금액 우선 · 합계 · 막대 · 잠정", () => {
  const days = [
    day("2026-12-04", false, [-100, -5e9], [80, 4e9], [20, null]),
    day("2026-12-03", true, [50, 2.5e9], [-70, -3.5e9], [20, 1e9]),
  ];
  assert.equal(investorUnit(days), "amount");
  assert.equal(sumOf(days, "individual", "amount"), -2.5e9);
  assert.equal(sumOf(days, "institution", "amount"), 1e9);   // null 은 건넌다
  assert.deepEqual(barScale(days, "amount"), { individual: 5e9, foreign: 4e9, institution: 1e9 });
  assert.equal(provisionalText(days[0]), "잠정");
  assert.equal(provisionalText(days[1]), null);
  const qtyOnly = [day("2026-12-04", true, [1, null], [2, null], [3, null])];
  assert.equal(investorUnit(qtyOnly), "qty");
  assert.equal(sumOf([], "foreign", "qty"), null);
});

test("시간대별: 오늘 · 직전 거래일 · 비었을 때 이유", () => {
  const slots = [{ time: "09:30", foreign: 1000, institution: -500 }];
  assert.deepEqual(intradayCaption({ session: "2026-12-02", slots }, WED_1000), { head: "오늘 12-02", empty: null, past: false });
  const sat = intradayCaption({ session: "2026-12-04", slots }, SAT_1100);
  assert.equal(sat.head, "직전 거래일 12-04");
  assert.equal(sat.past, true);
  assert.match(intradayCaption({ session: "2026-12-02", slots: [] }, WED_1000).empty, /09:30/);
  assert.match(intradayCaption({ session: "2026-12-02", slots: [], error: "KIS 키가 없어" }, WED_1000).empty, /KIS 키가 없어/);
});

test("시간대별 선: 09:00 의 0 에서 받은 구간까지", () => {
  const d = flowPath([{ time: "09:30", foreign: 100, institution: -50 }, { time: "10:00", foreign: -100, institution: null }], "foreign", 120, 100, 0);
  assert.equal(d, "M0.0,50.0 L24.0,0.0 L48.0,100.0");
  // 값이 없는 구간은 건넌다
  assert.equal(flowPath([{ time: "10:00", foreign: 1, institution: null }], "institution", 120, 100, 0), "M0.0,50.0");
});

test("#1342 the chart prefetch's KRX check (ticker.ts) agrees with isKrStock", () => {
  for (const t of ["005930", "005930.KS", "005930.kq", " 0080G0.KS ", "005930.KX", "00593", "AAPL", "NQ=F", "BTC-USD", "", "5930.KS", "A05930"]) {
    assert.equal(isKrxTicker(t), isKrStock(t), t);
  }
});
