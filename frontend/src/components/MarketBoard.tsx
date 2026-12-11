import "../styles/screens/components_MarketBoard.css"; // #1236 이 화면만 쓰는 전역 규칙 — 다른 import 보다 먼저(원래 순서 유지)
import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { api, batchGet, type BoardLevels, type CloseCandles } from "../api";
import { price } from "../format";
import {
  type BoardMode, loadMarkets, loadMode, loadOpen, MARKETS_CHANGED, type MarketSymbol, saveMode, saveOpen,
} from "../markets";
import { chipText, gapTitle, nearest } from "../gapOdds";
import type { Estimate, GapReport } from "../types";
import DeepRunConfirm from "./DeepRunConfirm";
import FearIndexStrip from "./FearIndexStrip";
import LiquidationPanel from "./LiquidationPanel";
import WhenVisible from "./WhenVisible";
import { TrendStrip } from "./TrendChips";
import { usePoll } from "../poll";

const REFRESH_MS = 60_000;
const BARS: Record<BoardMode, number> = { "1d": 63, "5m": 78 }; // 일봉 약 3개월 · 5분봉 약 하루

/** 추세선(backend desk/trend.py, #73) 중 패널 요약에 쓰는 부분만. */
interface TrendSummary {
  kind: "support" | "resistance";
  price_now: number;
  slope_pct_per_bar?: number;
  /** intact | testing | broken — 이미 깨진 선은 요약에서 뺀다 */
  state?: string;
}

// 바이낸스 주식 무기한 계약은 기업 종목에만 있다 — 지수 · 선물 · 환율 · 코인은 추정가를 묻지 않는다
const NO_ESTIMATE = /^\^|=F$|=X$|\.NYB$|-(USD|USDT|USDC|BTC|ETH)$/i;

function trendLabel(t: TrendSummary): string {
  const slope = t.slope_pct_per_bar ?? 0;
  const dir = slope > 0 ? "상승" : slope < 0 ? "하락" : "수평";
  return `${t.kind === "support" ? "지지" : "저항"} 추세선(${dir})`;
}

interface Tile {
  bars: CloseCandles["bars"];
  last: number | null;
  change: number | null; // 전일 종가 대비 %
  sr: BoardLevels | null;
  est: Extract<Estimate, { supported: true }> | null;
  error: boolean;
}

const EMPTY: Tile = { bars: [], last: null, change: null, sr: null, est: null, error: false };

/** 일봉의 마지막 두 종가로 등락률을 낸다 — 분봉 모드에서도 같은 기준. */
function dailyChange(daily: CloseCandles["bars"]): number | null {
  if (daily.length < 2) return null;
  const prev = daily[daily.length - 2].close;
  return prev ? ((daily[daily.length - 1].close - prev) / prev) * 100 : null;
}

function Spark({ bars, up }: { bars: CloseCandles["bars"]; up: boolean }) {
  if (bars.length < 2) return <span className="spark spark-empty" />;
  const closes = bars.map((b) => b.close);
  const hi = Math.max(...closes);
  const lo = Math.min(...closes);
  const span = hi - lo || 1;
  const w = 120;
  const h = 36;
  const d = closes
    .map((c, i) => `${i === 0 ? "M" : "L"}${((i / (closes.length - 1)) * w).toFixed(1)},${(h - ((c - lo) / span) * h).toFixed(1)}`)
    .join(" ");
  return (
    <svg className={`spark ${up ? "spark-up" : "spark-down"}`} viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" aria-hidden>
      <path d={d} />
    </svg>
  );
}

/** 지금 가격 바로 아래 지지 · 바로 위 저항, 그리고 추세선 하나씩. */
function SrLine({ sr, last }: { sr: Tile["sr"]; last: number | null }) {
  if (!sr || last === null) return null;
  const below = sr.levels.filter((l) => l.price < last).sort((a, b) => b.price - a.price)[0];
  const above = sr.levels.filter((l) => l.price > last).sort((a, b) => a.price - b.price)[0];
  // 추세선이 여럿이면 깨지지 않은 것 중 지금 가격에 가장 가까운 것
  const nearest = (kind: TrendSummary["kind"]) =>
    (sr.trendlines ?? []).filter((t) => t.kind === kind && t.state !== "broken")
      .sort((a, b) => Math.abs(a.price_now - last) - Math.abs(b.price_now - last))[0];
  const support = nearest("support");
  const resistance = nearest("resistance");
  if (!below && !above && !support && !resistance) return null;
  return (
    <span className="mb-sr small">
      {below && <span title={below.basis}>지지 {price(below.price)}</span>}
      {above && <span title={above.basis}>저항 {price(above.price)}</span>}
      {support && <span className="muted">{trendLabel(support)} {price(support.price_now)}</span>}
      {resistance && <span className="muted">{trendLabel(resistance)} {price(resistance.price_now)}</span>}
    </span>
  );
}

const EXTRAS_AFTER_MS = 2_500;

/** #644 화면(+200px)에 한 번이라도 들어온 타일의 종목 — 아래로 접혀 안 보이는 타일은 묻지 않는다 */
function useSeenTickers(grid: RefObject<HTMLDivElement>, enabled: boolean, key: string): Set<string> {
  const [seen, setSeen] = useState<Set<string>>(() => new Set());
  useEffect(() => {
    const box = grid.current;
    if (!enabled || !box) return;
    if (typeof IntersectionObserver === "undefined") {
      setSeen(new Set(key.split(",")));
      return;
    }
    const io = new IntersectionObserver((entries) => {
      const fresh = entries.filter((e) => e.isIntersecting).map((e) => (e.target as HTMLElement).dataset.ticker ?? "").filter(Boolean);
      if (fresh.length) setSeen((cur) => (fresh.every((t) => cur.has(t)) ? cur : new Set([...cur, ...fresh])));
    }, { rootMargin: "200px 0px" });
    box.querySelectorAll<HTMLElement>("[data-ticker]").forEach((el) => io.observe(el));
    return () => io.disconnect();
  }, [grid, enabled, key]);
  return seen;
}

function useTiles(all: MarketSymbol[], mode: BoardMode, enabled: boolean, seen: Set<string>): Record<string, Tile> {
  const [tiles, setTiles] = useState<Record<string, Tile>>({});
  const markets = all.filter((m) => seen.has(m.ticker));
  const key = markets.map((m) => m.ticker).join(",");
  const priced = useRef<{ mode: BoardMode; tickers: Set<string> }>({ mode, tickers: new Set() });
  // 결과는 훅이 살아 있는 동안 받는다 — 새 타일이 보여 effect 가 다시 돌아도 앞서 보낸 요청의 답을 버리지 않게(#644)
  const mounted = useRef(true);
  const load = useRef<(onlyNew?: boolean) => Promise<unknown>>(() => Promise.resolve());
  // #1219 StrictMode(dev)는 마운트 → 정리 → 다시 마운트한다 — 다시 마운트할 때 true 로 되돌려야 받은 시세를 버리지 않는다
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    if (!enabled) return;
    const asOf = mode;          // 모드를 바꾼 뒤 늦게 온 옛 모드의 봉은 버린다
    const set = (ticker: string, patch: Partial<Tile>) =>
      mounted.current && priced.current.mode === asOf &&
      setTiles((cur) => ({
        ...cur,
        [ticker]: { ...EMPTY, ...cur[ticker], ...patch },
      }));
    // 새로 보인 타일만 바로, 이미 받은 타일은 다음 주기에(주기 · 모드가 바뀌면 다시 전부)
    if (priced.current.mode !== mode) priced.current = { mode, tickers: new Set() };
    // #705 보이는 타일 전부의 봉을 한 번에(예전: 타일마다 1 · 2건) — 일봉은 등락률, 차트는 그 모드의 봉
    const loadPrices = async (onlyNew = false) => {
      const want = markets.map((m) => m.ticker).filter((t) => !(onlyNew && priced.current.tickers.has(t)));
      if (!want.length) return;
      for (const t of want) priced.current.tickers.add(t);
      // #1404 등락률 · 작은 차트 · 마지막 값은 종가만 쓴다 — 봉을 at · close 로만 받는다(일봉 63개 11종목 108 KB → 45 KB)
      const daily = batchGet<CloseCandles>("candles", want, { interval: "1d", count: BARS["1d"], fields: "close" },
        (t) => api.candles(t, "1d", BARS["1d"]));
      const chart = mode === "1d" ? daily
        : batchGet<CloseCandles>("candles", want, { interval: "5m", count: BARS["5m"], fields: "close" }, (t) => api.candles(t, "5m", BARS["5m"]));
      const [d, c] = await Promise.all([daily, chart]);
      for (const t of want) {
        const dd = d[t], cc = c[t];
        if (dd && cc) set(t, { bars: cc.bars, last: cc.bars.length ? cc.bars[cc.bars.length - 1].close : null, change: dailyChange(dd.bars), error: false });
        else set(t, { error: true });
      }
    };
    load.current = loadPrices;
    loadPrices(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, mode, enabled]);
  // #678 이미 받은 타일 전부는 1분마다 usePoll 로(가려진 탭은 쉬고 다시 보이면 건너뛴 차례를 바로) — 첫 차례는 한 주기 뒤.
  // 타일 하나의 실패는 그 타일에만 적고 주기는 그대로(요청 묶음이 끝난 뒤 다음 차례)
  usePoll(enabled && key ? `market-board:${mode}:${key}` : null, () => load.current(), REFRESH_MS, { delay: REFRESH_MS });

  // 지지 · 저항 · 추정가는 차트 주기와 상관없이 타일마다 한 번 — 서버가 캐시한다
  const asked = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    const set = (ticker: string, patch: Partial<Tile>) =>
      mounted.current && setTiles((cur) => ({ ...cur, [ticker]: { ...EMPTY, ...cur[ticker], ...patch } }));
    // #644 타일 아래 한 줄(지지 · 저항 · 장외 추정)은 시세보다 덜 급하다 — 첫 화면이 그려진 뒤 조금 있다가
    const go = () => {
      const fresh = markets.map((m) => m.ticker).filter((t) => !asked.current.has(t));
      if (!alive || !fresh.length) return;
      // #705 지지 · 저항은 새로 보인 타일 전부 한 번에
      // #1405 보드 한 줄이 읽는 필드만(view=board) — 11종목 134 KB → 12 KB. 일괄 경로가 없으면 하나씩 전체를 받는다
      batchGet<BoardLevels>("levels", fresh, { view: "board" }, (t) => api.levels(t)).then((m) => {
        for (const t of fresh) if (m[t]) set(t, { sr: m[t] });
      });
      for (const ticker of fresh) {
        asked.current.add(ticker);
        if (!NO_ESTIMATE.test(ticker))
          api.estimate(ticker).then(
            (e) => set(ticker, { est: e.supported && (e.market_state === "closed" || e.market_state === "nxt") ? e : null }),
            () => {},
          );
      }
    };
    const wait = window.setTimeout(go, asked.current.size ? 0 : EXTRAS_AFTER_MS);
    return () => {
      alive = false;
      window.clearTimeout(wait);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, enabled]);
  return tiles;
}

/** 대시보드 위 "시장" 패널(#75): 지수 · 선물 · 환율 미니 차트, 누르면 확인 뒤 분석을 시작한다. */
/** ``embedded``: 대시보드 구역(#100)이 제목 · 접기를 맡는다 — 자기 제목 · 접기를 빼고 늘 펼친다. */
export default function MarketBoard({ embedded = false }: { embedded?: boolean } = {}) {
  const [savedOpen, setOpen] = useState(loadOpen);
  const open = embedded || savedOpen;
  const [mode, setMode] = useState<BoardMode>(loadMode);
  const [markets, setMarkets] = useState<MarketSymbol[]>(loadMarkets);
  const [picked, setPicked] = useState<MarketSymbol | null>(null);
  const gridRef = useRef<HTMLDivElement>(null);
  const seen = useSeenTickers(gridRef, open, markets.map((m) => m.ticker).join(","));
  const tiles = useTiles(markets, mode, open, seen);
  // #578 선물 칸의 열린 갭 칩 — 서버가 30분 캐시 · 미리 데움(NQ=F · ES=F)
  const [gapOf, setGapOf] = useState<Record<string, GapReport>>({});
  const futures = markets.filter((m) => m.ticker.endsWith("=F")).map((m) => m.ticker).join(",");
  useEffect(() => {
    if (!open || !futures) return;
    let alive = true;
    // #705 선물 칸 갭은 한 번에
    batchGet<GapReport>("gaps", futures.split(","), {}, (t) => api.gaps(t)).then((m) => {
      if (!alive) return;
      const got = Object.fromEntries(Object.entries(m).filter((e): e is [string, GapReport] => e[1] != null));
      setGapOf((g) => ({ ...g, ...got }));
    });
    return () => { alive = false; };
  }, [open, futures]);

  useEffect(() => {
    const reload = () => setMarkets(loadMarkets());
    window.addEventListener(MARKETS_CHANGED, reload);
    window.addEventListener("storage", reload); // 다른 탭에서 설정을 바꿨을 때
    return () => {
      window.removeEventListener(MARKETS_CHANGED, reload);
      window.removeEventListener("storage", reload);
    };
  }, []);

  const cancel = useCallback(() => setPicked(null), []);

  const toggle = () => {
    saveOpen(!open);
    setOpen(!open);
  };
  const switchMode = (m: BoardMode) => {
    saveMode(m);
    setMode(m);
  };

  // #539 칸을 누르면 차트 분석(쿼터 없음, 지금 고른 주기 그대로). 에이전트 토론 상세 분석은 칸 아래 버튼으로만
  const chartHref = (m: MarketSymbol) =>
    `#/chart/${encodeURIComponent(m.ticker)}?interval=${mode}&name=${encodeURIComponent(m.name)}`;

  return (
    <section className={`card market-board${open ? "" : " market-board-closed"}`}>
      <div className="mb-head">
        {embedded ? (
          <span className="muted small">{markets.length}종목 · 누르면 차트</span>
        ) : (
          <h2>
            시장 <span className="muted small">{markets.length}종목 · 누르면 차트</span>
          </h2>
        )}
        {open && (
          <div className="chips" role="group" aria-label="차트 주기">
            {(["1d", "5m"] as const).map((m) => (
              <button key={m} type="button" className={`chip ${mode === m ? "chip-on" : ""}`} aria-pressed={mode === m}
                onClick={() => switchMode(m)}>
                {m === "1d" ? "3개월 일봉" : "최근 5분봉"}
              </button>
            ))}
          </div>
        )}
        {!embedded && (
          <button type="button" className="link" aria-expanded={open} onClick={toggle}>
            {open ? "접기" : "펼치기"}
          </button>
        )}
      </div>
      {/* #461 지수별 지금 추세(코스피 · 나스닥100 · S&P500 · 반도체) */}
      {open && <TrendStrip />}
      {open && <FearIndexStrip />}
      {/* #1269 비트코인 청산(총 · 롱 · 숏 · 비중) — 화면에 보일 때 받는다 */}
      {open && <WhenVisible placeholderPx={150}><LiquidationPanel /></WhenVisible>}
      {open && markets.length === 0 && (
        <p className="muted small">표시할 종목이 없습니다. 설정에서 추가하세요.</p>
      )}
      {open && markets.length > 0 && (
        <div className="mb-grid" ref={gridRef}>
          {markets.map((m) => {
            const t = tiles[m.ticker];
            const up = (t?.change ?? 0) >= 0;
            return (
              <div key={m.ticker} className="mb-cell" data-ticker={m.ticker}>
              <a className={`mb-tile${picked?.ticker === m.ticker ? " mb-tile-on" : ""}`} href={chartHref(m)}
                title={`${m.name} 차트 분석 열기(지지 · 저항 · 추세선 · 보조지표)`}>
                <span className="mb-name">
                  <strong>{m.name}</strong> <span className="muted small">{m.ticker}</span>
                </span>
                <span className="mb-price">
                  <span>{t?.last != null ? price(t.last) : t?.error ? "—" : "…"}</span>
                  {t?.change != null && (
                    <span className={`small ${up ? "up" : "down"}`}>
                      {up ? "+" : ""}
                      {t.change.toFixed(2)}%
                    </span>
                  )}
                </span>
                <Spark bars={t?.bars ?? []} up={up} />
                {t?.est && (
                  <span className="small muted" title={t.est.market_state === "nxt" ? "NXT(넥스트레이드) 프리 · 애프터마켓 마지막 체결가 — 20:00 이 지나면 추정가로 바뀝니다" :
                    `바이낸스 ${t.est.contract} 무기한 선물로 낸 추정가 — 실제 체결가가 아닙니다` +
                    (t.est.anchor_source === "nxt" && t.est.anchor_price != null
                      ? ` · NXT 애프터마켓 마지막 체결 ${price(t.est.anchor_price)} 에서 계약 움직임만 얹음` : "")}>
                    {t.est.market_state === "nxt" ? "NXT" : "추정가"} {price(t.est.estimate)} ({t.est.change_pct > 0 ? "+" : ""}
                    {t.est.change_pct.toFixed(2)}%)
                  </span>
                )}
                {/* #464 타일은 이름 · 값 · 등락 · 미니 차트만 — 지지 · 저항은 눌렀을 때 아래 확인 칸에 */}
                {t?.error && <span className="small error">시세를 못 읽었습니다</span>}
                {(() => {
                  const g = nearest(gapOf[m.ticker]);
                  return g ? (
                    <span className={`mb-gap small ${g.direction === "up" ? "mb-gap-up" : "mb-gap-down"}`} title={gapTitle(gapOf[m.ticker], g)}>
                      {chipText(g)} · 5일 {g.odds.p5 == null ? "–" : `${Math.round(g.odds.p5 * 100)}%`}{g.odds.few ? "(표본 적음)" : ""}
                    </span>
                  ) : null;
                })()}
              </a>
              <button type="button" className="link small mb-deep" onClick={() => setPicked(m)}
                aria-controls="mb-confirm" aria-expanded={picked?.ticker === m.ticker}
                title="에이전트들이 토론해 타점을 내는 상세 분석(확인 한 번 · 구독 사용량 차감)">
                <span aria-hidden="true">🤖 </span>상세 분석<span className="sr-only"> — {m.name}</span>
              </button>
              </div>
            );
          })}
        </div>
      )}
      {open && picked && (
        <DeepRunConfirm ticker={picked.ticker} name={picked.name} onCancel={cancel}
          extra={<SrLine sr={tiles[picked.ticker]?.sr ?? null} last={tiles[picked.ticker]?.last ?? null} />} />
      )}
    </section>
  );
}
