import "../styles/screens/pages_WeeklyMap.css"; // #1236 이 화면만 쓰는 전역 규칙 — 다른 import 보다 먼저(원래 순서 유지)
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { api } from "../api";
import InstrumentSearch, { type Picked } from "../components/InstrumentSearch";
import ChunkFailed from "../components/ChunkFailed";
import SectionBoundary from "../components/SectionBoundary";
import WeeklyMapLegend from "../components/WeeklyMapLegend";
import WeeklyPositionHelp from "../components/WeeklyPositionHelp";
import { useFavorites } from "../favorites";
import { price } from "../format";
import type { WeeklyHistoryRow, WeeklyMap as Map, WeeklyMapError } from "../types";
import { sameTicker } from "../ticker";
import { chartsLink, nextLines, WEEKLY_WORDS, weeklyEvidence } from "../weekly";

/**
 * #205 주간 시장 지도(#202) — 지수마다 "지금 어디쯤인지, 어디까지 빠질 수 있고 어디가 바닥 후보인지"를
 * 결론 한 줄 · 주봉 차트 · 숫자 · 과거 기록으로. 맨 아래 용어 풀이와 계획 체크리스트.
 * 한 지수가 실패하면 그 카드만 "불러오지 못함".
 */

// #1401 주봉 차트는 차트 라이브러리 청크(charts, 52KB gz)를 끌고 온다 — 정적으로 두면 이 화면 청크가 그것까지 받아야
// 첫 글을 그려 휴대폰 LCP 가 그 뒤로 밀린다. 따로 받고, 화면이 그려지면 바로 받기 시작한다(WeeklyMap 의 effect).
const loadChart = () => import("../components/WeeklyMapChart");
const WeeklyMapChart = lazy(loadChart);

/** 차트를 받는 동안 같은 크기의 자리 — 숫자 · 글이 밀리지 않게 */
function ChartSlot() {
  return (
    <div className="wm-chart-box" aria-busy="true">
      <div className="wm-chart" />
      <WeeklyMapLegend />
    </div>
  );
}

const pct = (v: number | null | undefined) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(1)}%`);
const tone = (v: number | null | undefined) => (v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "");
const isMap = (m: Map | WeeklyMapError): m is Map => !("error" in m);

/** 지난 주 대비: 위치가 바뀌었는지와 종가 변화 */
function useLastWeek(symbol: string): WeeklyHistoryRow | null {
  const [prev, setPrev] = useState<WeeklyHistoryRow | null>(null);
  useEffect(() => {
    let alive = true;
    api.weeklyHistory(symbol, 2).then((h) => alive && setPrev(h.weeks[1] ?? null), () => {});
    return () => { alive = false; };
  }, [symbol]);
  return prev;
}

function Fact({ name, value, sub, cls }: { name: string; value: string; sub?: string; cls?: string }) {
  return (
    <div className="wm-fact">
      <dt className="muted small">{name}</dt>
      <dd><span className="num">{value}</span>{sub && <span className={`small ${cls ?? "muted"}`}> {sub}</span>}</dd>
    </div>
  );
}

function MapCard({ map, focused }: { map: Map; focused: boolean }) {
  const prev = useLastWeek(map.symbol);
  const ref = useRef<HTMLElement>(null);
  useEffect(() => {
    if (focused) ref.current?.scrollIntoView({ block: "start" });
  }, [focused]);
  const weekChange = prev ? ((map.close / prev.close - 1) * 100) : null;
  const zone = map.position;
  const w = WEEKLY_WORDS[zone];
  const lines = nextLines(map);
  const evidence = weeklyEvidence(map);
  return (
    <section ref={ref} id={`wm-${map.symbol}`} className={`card wm-card wm-${map.position}${focused ? " wm-focused" : ""}`}
      aria-labelledby={`wm-title-${map.symbol}`}>
      <div className="wm-head">
        <h3 id={`wm-title-${map.symbol}`}>{map.name}</h3>
        <span className={`wm-pos wm-pos-${zone}`} title={w.where}>{w.name}</span>
        <span className={`wm-candle wm-candle-${map.candle.kind}`}>{map.candle.label}</span>
        <span className="muted small">
          {price(map.close)} · {map.week} 주{!map.week_complete && " (마감 전)"}
          {map.source_symbol && ` · ${map.source_symbol} 로 계산`}
        </span>
        <a className="small wm-charts" href={chartsLink(map.source_symbol ?? map.symbol)}>차트 탭에서 보기 →</a>
      </div>
      <div className={`wm-todo wm-todo-${zone}`}>
        <p><strong>{w.name}</strong> <span className="muted">({w.where})</span> — {w.meaning}</p>
        <p><strong>지금 할 일:</strong> {w.todo}</p>
        {evidence && <p className="muted small">근거: {evidence}</p>}
        <WeeklyPositionHelp position={zone} />
      </div>
      <p className="wm-headline">{map.text.headline}</p>
      {prev && (
        <p className="muted small wm-prev">
          지난주 대비 <span className={tone(weekChange)}>{pct(weekChange)}</span>
          {prev.position !== zone
            ? ` · 위치가 바뀜: ${WEEKLY_WORDS[prev.position].name} → ${w.name}`
            : ` · 위치 그대로(${w.name})`}
        </p>
      )}
      {/* 차트 청크를 못 받으면 화면 전체가 아니라 차트 자리만 — 같은 높이에 새로 고침 안내(lazy 는 실패를 기억해 새로 고침해야 다시 받는다) */}
      <SectionBoundary fallback={<div className="wm-chart-box"><div className="wm-chart"><ChunkFailed /></div></div>}>
        <Suspense fallback={<ChartSlot />}><WeeklyMapChart map={map} /></Suspense>
      </SectionBoundary>
      <dl className="wm-facts">
        <Fact name="검정선(20주)" value={price(map.lines.black.price)} sub={pct(map.lines.black.pct)} cls={tone(map.lines.black.pct)} />
        <Fact name="빨간선(60주)" value={price(map.lines.red.price)} sub={pct(map.lines.red.pct)} cls={tone(map.lines.red.pct)} />
        <Fact name="50주 볼린저" value={`${price(map.bollinger.lower)} ~ ${price(map.bollinger.upper)}`}
          sub={`하단 ${pct(map.bollinger.lower_pct)}`} />
        <Fact name="52주 고 · 저" value={`${price(map.range_52w.high)} / ${price(map.range_52w.low)}`}
          sub={`고점 대비 ${pct(map.range_52w.from_high_pct)}`} />
        <Fact name={`${lines.down.label} — ${lines.down.what}`} value={price(lines.down.price)} sub={lines.down.pctText} cls="down" />
        <Fact name={`${lines.up.label} — ${lines.up.what}`} value={price(lines.up.price)} sub={lines.up.pctText} cls="up" />
        {map.supports.length > 0 && <Fact name="지지(주봉 저점)" value={map.supports.map((p) => price(p)).join(" · ")} />}
        {map.resistances.length > 0 && <Fact name="저항(주봉 고점)" value={map.resistances.map((p) => price(p)).join(" · ")} />}
      </dl>
      <ul className="wm-lines small">
        {map.text.lines.map((l) => <li key={l}>{l}</li>)}
      </ul>
    </section>
  );
}

function ErrorCard({ m }: { m: WeeklyMapError }) {
  return (
    <section className="card wm-card wm-error">
      <div className="wm-head"><h3>{m.name}</h3></div>
      <p className="muted small">불러오지 못함 — {m.error}</p>
    </section>
  );
}

// #229 즐겨찾기 종목 지도 켬 · 끔(이 브라우저에만 — 편의용)
const FAV_KEY = "desk.weekly.favorites";
function loadFavOn(): boolean {
  try {
    return localStorage.getItem(FAV_KEY) === "1";
  } catch {
    return false;
  }
}
function saveFavOn(on: boolean) {
  try {
    localStorage.setItem(FAV_KEY, on ? "1" : "0");
  } catch {
    /* storage blocked: the toggle just is not kept */
  }
}

/** 지수 외 종목 하나의 지도(#229) — 검색한 종목 · 즐겨찾기 종목 */
function useOneMap(symbol: string | null): Map | WeeklyMapError | null {
  const [m, setM] = useState<Map | WeeklyMapError | null>(null);
  useEffect(() => {
    setM(null);
    if (!symbol) return;
    let alive = true;
    api.weeklyMaps(symbol).then(
      (r) => alive && setM(r.maps[0] ?? null),
      () => alive && setM({ symbol, name: symbol, error: "불러오지 못함" }),
    );
    return () => { alive = false; };
  }, [symbol]);
  return m;
}

function OneCard({ symbol, focused, label }: { symbol: string; focused: boolean; label?: string | null }) {
  const got = useOneMap(symbol);
  if (!got) return <section className="card wm-card"><p className="muted small">{label ?? symbol} 주봉을 받는 중…</p></section>;
  // 서버는 지수가 아닌 종목의 이름을 모른다 — 즐겨찾기에 저장된 이름이 있으면 그것으로
  const m = label && got.name === got.symbol ? { ...got, name: `${label} (${symbol})` } : got;
  return isMap(m) ? <MapCard map={m} focused={focused} /> : <ErrorCard m={m} />;
}

export default function WeeklyMap({ query }: { query: URLSearchParams }) {
  const [maps, setMaps] = useState<(Map | WeeklyMapError)[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [search, setSearch] = useState<Picked>({ ticker: "" });
  const [favOn, setFavOn] = useState(loadFavOn);
  const favorites = useFavorites().list ?? [];
  const focus = query.get("symbol")?.toUpperCase() ?? null;
  useEffect(() => { loadChart().catch(() => {}); }, []);   // #1401 첫 그리기 뒤 차트 청크를 데이터와 나란히 받는다
  useEffect(() => {
    let alive = true;
    api.weeklyMaps().then((r) => alive && setMaps(r.maps), () => alive && setFailed(true));
    return () => { alive = false; };
  }, []);
  const first = maps?.find(isMap);
  const indexes = new Set((maps ?? []).map((m) => m.symbol));
  // 주소의 종목이 지수가 아니면(검색한 종목) 그 카드를 맨 위에
  const searched = focus && maps && ![...indexes].some((s) => sameTicker(s, focus)) ? focus : null;
  const favs = favOn ? favorites.map((f) => f.ticker).filter((t) => !indexes.has(t) && !sameTicker(t, searched)) : [];
  const open = (p: Picked) => {
    const t = p.ticker.trim().toUpperCase();
    if (!t) return;
    setSearch({ ticker: "" });
    window.location.hash = `#/weekly?symbol=${encodeURIComponent(t)}`;
  };
  return (
    <div className="page weekly-map">
      <section className="card wm-intro">
        <h1 className="screen-title">주간 시장 지도 <span className="muted small">주봉 기준 · 매주 같은 자리에서 다시 본다</span></h1>
        <p className="small muted">
          검정선(20주선) · 빨간선(60주선) · 50주 볼린저밴드로 지금 위치와 다음 선을 보고, 그 선이 과거에 몇 번 맞았고 몇 번
          예외였는지를 함께 적었습니다. 예측이 아니라 가격이 과거에 멈춘 자리입니다.
        </p>
      </section>
      <section className="card wm-tools">
        <div className="wm-search">
          <label className="sr-only" htmlFor="wm-search">종목 지도 보기</label>
          <InstrumentSearch inputId="wm-search" value={search} onChange={setSearch} onPick={open}
            placeholder="다른 종목 보기 (예: NVDA)" />
          <button type="button" onClick={() => open(search)} disabled={!search.ticker.trim()}>보기</button>
        </div>
        <label className="wm-fav small">
          <input type="checkbox" checked={favOn} onChange={(e) => { setFavOn(e.target.checked); saveFavOn(e.target.checked); }} />
          즐겨찾기 종목의 지도도 보기{favOn && favorites.length === 0 ? " (즐겨찾기가 없습니다)" : ""}
        </label>
      </section>
      {failed && <p className="error small">주간 지도를 불러오지 못했습니다.</p>}
      {!maps && !failed && <p className="muted small">주봉을 받는 중…</p>}
      {searched && <OneCard key={`s-${searched}`} symbol={searched} focused label={favorites.find((f) => sameTicker(f.ticker, searched))?.name} />}
      {maps?.map((m) => (isMap(m) ? <MapCard key={m.symbol} map={m} focused={sameTicker(m.symbol, focus)} /> : <ErrorCard key={m.symbol} m={m} />))}
      {favs.length > 0 && <h3 className="wm-fav-title">즐겨찾기 종목</h3>}
      {favs.map((t) => <OneCard key={`f-${t}`} symbol={t} focused={false} label={favorites.find((f) => sameTicker(f.ticker, t))?.name} />)}
      {first && (
        <div className="wm-help">
          <section className="card">
            <h3>용어 풀이</h3>
            <dl className="wm-glossary small">
              {first.text.glossary.map((g) => (
                <div key={g.term}><dt>{g.term}</dt><dd className="muted">{g.text}</dd></div>
              ))}
            </dl>
          </section>
          <section className="card">
            <h3>사기 전에 — 계획 체크리스트</h3>
            <ol className="wm-checklist small">
              {first.text.checklist.map((q) => <li key={q}>{q}</li>)}
            </ol>
          </section>
        </div>
      )}
    </div>
  );
}
