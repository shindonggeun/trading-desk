import { useEffect, useMemo, useState } from "react";
import { api, batchGet, type CloseCandles } from "../api";
import { byAsked } from "../ticker";
import { boardBadge, boardBadgeClass, boardReason, quoteSourceShort } from "../korean";
import { clearFavoriteError, moveFavorite, removeFavorite, useFavorites } from "../favorites";
import { price, time } from "../format";
import { boardStatus, boardStatusText, boardStatusTitle, failureReason, type BoardFailure } from "../quoteBoardStatus";
import type { BoardItem, EstimatedCandles, LongShortItem } from "../types";
import { LongShortBar, LongShortToggle, useLongShort, useLongShortShown } from "./LongShortBar";
import EarningsPreviewCard from "./EarningsPreviewCard";
import { addDays, addMonths, todayKst } from "../calendar";

const EARN_SOON_DAYS = 3;     // #294 실적 발표가 이 날 수 안이면 타일에 D-n 배지

/** #294 즐겨찾기 종목의 가까운 실적 발표일(이번 달 캘린더, D-3 범위가 다음 달에 걸칠 때만 다음 달도 — #705). 실패하면 배지만 없다. */
function useEarningsSoon(key: string): Record<string, number> {
  const [soon, setSoon] = useState<Record<string, number>>({});
  useEffect(() => {
    if (!key) return;
    let alive = true;
    const today = todayKst();
    const month = today.slice(0, 7);
    const months = addDays(today, EARN_SOON_DAYS).slice(0, 7) === month ? [month] : [month, addMonths(month, 1)];
    Promise.allSettled(months.map((m) => api.marketMonth(m))).then((rs) => {
      if (!alive) return;
      const want = new Set(key.split(","));
      const out: Record<string, number> = {};
      const t0 = Date.parse(today);
      for (const r of rs) {
        if (r.status !== "fulfilled") continue;
        for (const d of r.value.days) {
          const days = Math.round((Date.parse(d.date) - t0) / 86_400_000);
          if (days < 0 || days > EARN_SOON_DAYS) continue;
          for (const e of d.earnings) if (want.has(e.ticker) && !(e.ticker in out)) out[e.ticker] = days;
        }
      }
      setSoon(out);
    });
    return () => { alive = false; };
  }, [key]);
  return soon;
}
import StockProfileCard from "./StockProfileCard";
import { fundBadgeText, fundHref, useFundChanges } from "../fundBadges";
import type { FundChangeItem } from "../types";
import { useNow, usePoll } from "../poll";
import { splitView } from "../changeSplit";
import { useLivePoll } from "../livePoll";
import { agoText, BOARD_POLL_MS, boardLive } from "../boardLive";

const SPARK_MS = 120_000;    // 작은 차트는 2분마다
const MAX_QUOTES = 30;       // /api/estimates 한 번에 30종목
const FOLD = 8;              // #636 넓은 화면 3열에서 처음 보이는 수 — 30개면 가운데 열만 1,800px 로 길어진다(styles.css 와 같이)

type Line = { real: number[]; est: number[] };

/** #644 이 요소가 화면(+ 여백)에 한 번이라도 들어왔는가 — 접혀 숨은 타일(display:none) · 화면 밖 타일은 false */
function useSeen<T extends Element>(): [(el: T | null) => void, boolean] {
  const [el, setEl] = useState<T | null>(null);
  const [seen, setSeen] = useState(typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (seen || !el) return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) setSeen(true);
    }, { rootMargin: "300px 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [el, seen]);
  return [setEl, seen];
}

type SparkData = [CloseCandles | null, EstimatedCandles | { ticker: string; supported: false } | null];
// #705 같은 순간(50ms 안)에 보인 작은 차트들은 종목마다 2건 대신 일괄 2건으로 — 같은 주기라 다음 차례도 함께 모인다
let sparkBatch: { tickers: Set<string>; p: Promise<Record<string, SparkData>> } | null = null;
function sparkData(ticker: string): Promise<SparkData> {
  if (!sparkBatch) {
    const tickers = new Set<string>();
    const p = new Promise((r) => window.setTimeout(r, 50)).then(async () => {
      sparkBatch = null;
      const list = [...tickers];
      const [real, est] = await Promise.all([
        batchGet<CloseCandles>("candles", list, { interval: "5m", count: 78, fields: "close" }, (t) => api.candles(t, "5m", 78)),
        batchGet<SparkData[1]>("estimate-candles", list, { interval: "5m" }, (t) => api.estimateCandles(t, "5m")),
      ]);
      return Object.fromEntries(list.map((t) => [t, [real[t] ?? null, est[t] ?? null] as SparkData]));
    });
    sparkBatch = { tickers, p };
  }
  sparkBatch.tickers.add(ticker);
  return sparkBatch.p.then((all) => all[ticker] ?? [null, null]);
}

/** 최근 5분봉 종가 + 장외면 그 뒤의 추정 봉 종가.
 *  #644 타일이 보이기 전(접힌 즐겨찾기 · 화면 밖)에는 묻지 않는다 — 30종목이면 첫 화면 요청이 60개 줄어든다 */
function useSpark(ticker: string, order: number, seen: boolean): Line | null | "none" {
  const [line, setLine] = useState<Line | null | "none">(null);
  // #626 작은 차트는 화면에 보인 뒤(#644)부터 2분마다, 카드마다 조금씩 늦춰 시작한다. 가려진 동안 건너뛴 차례는 다시 보일 때 훅이 바로 채운다
  void order;   // #705 예전엔 타일마다 시작을 늦췄다 — 이제 같이 보인 타일은 한 번에 묻는다(sparkData)
  usePoll(seen ? `spark:${ticker}` : null, () => sparkData(ticker), SPARK_MS, {
    onData: ([real, est]) => {
      const bars = real?.bars ?? [];
      const lastAt = bars.length ? new Date(bars[bars.length - 1].at).getTime() : 0;
      const e = est && "bars" in est ? (est as EstimatedCandles) : null;
      const estBars = e && e.market_state === "closed" ? e.bars.filter((b) => new Date(b.at).getTime() > lastAt).slice(-78) : [];
      const next = { real: bars.map((b) => b.close), est: estBars.map((b) => b.close) };
      setLine(next.real.length + next.est.length >= 2 ? next : "none");
    },
  });
  return line;
}

export function Spark({ ticker, tone, order }: { ticker: string; tone: "up" | "down" | ""; order: number }) {
  const [ref, seen] = useSeen<Element>();
  const line = useSpark(ticker, order, seen);
  if (line === null) return <span ref={ref} className="spark spark-empty" />;
  if (line === "none") return <span className="spark spark-empty fav-spark-none muted small">차트 없음</span>;
  const all = [...line.real, ...line.est];
  const lo = Math.min(...all);
  const hi = Math.max(...all);
  const w = 100;
  const h = 36;
  const x = (i: number) => (all.length > 1 ? (i / (all.length - 1)) * w : 0);
  const y = (v: number) => (hi === lo ? h / 2 : h - 2 - ((v - lo) / (hi - lo)) * (h - 4));
  const path = (vals: number[], from: number) => vals.map((v, i) => `${i ? "L" : "M"}${x(from + i).toFixed(2)},${y(v).toFixed(2)}`).join(" ");
  // 추정선은 마지막 실제 점에서 이어 그린다
  const estFrom = Math.max(line.real.length - 1, 0);
  const estVals = line.real.length ? [line.real[line.real.length - 1], ...line.est] : line.est;
  return (
    <svg className={`spark ${tone === "down" ? "spark-down" : "spark-up"}${tone ? "" : " fav-spark-flat"}`} viewBox={`0 0 ${w} ${h}`}
      preserveAspectRatio="none" aria-hidden>
      {line.real.length > 1 && <path d={path(line.real, 0)} />}
      {line.est.length > 0 && <path className="fav-spark-est" d={path(estVals, estFrom)} />}
    </svg>
  );
}

function Tile({ ticker, name, it, ls, first, last, editing, order, earnIn, onEarn, onInfo, funds, now }: {
  ticker: string; name: string; it: BoardItem | undefined; ls: LongShortItem | undefined; first: boolean; last: boolean;
  editing: boolean; order: number; earnIn?: number; onEarn: () => void; onInfo: (ticker: string) => void; funds?: FundChangeItem[];
  now: number;
}) {
  // #1002 국장 정규장 뒤 장외: 큰 숫자는 합친 하루, 작은 줄에 정규 · 장외
  const sv = splitView(it);
  const ch = sv ? sv.pct : it?.change_pct;
  const tone = ch == null ? "" : ch > 0 ? "up" : ch < 0 ? "down" : "";
  const badge = it ? boardBadge(it) : "…";
  return (
    <div className="qb-cell fav-cell">
      <a className={`qb-tile fav-tile${it?.state === "estimate" ? " qb-est" : ""}`} href={`#/live?t=${encodeURIComponent(ticker)}`}
        aria-label={`${name} 시세판에서 보기`}>
        <span className="qb-top">
          <span className="qb-name">{name}</span>
          <span className={boardBadgeClass(it)} title={(it && boardReason(it)) ?? undefined}>{badge}</span>
        </span>
        <span className="qb-price num">
          {it?.price != null ? price(it.price) : "—"}
          <span className={`small ${tone}`}>{ch != null ? ` ${ch > 0 ? "+" : ""}${ch.toFixed(2)}%` : ""}</span>
        </span>
        {sv && <span className="qb-split muted small" title={sv.title}>{sv.line}</span>}
        <Spark ticker={ticker} tone={tone} order={order} />
        {/* #316 기준 종가는 툴팁으로 — 좁은 카드에서 아래 줄이 잘리지 않게 */}
        <span className="qb-sub muted small"
          title={sv ? sv.title : it?.close != null ? `등락률 기준 종가 ${price(it.close)}${it.close_date ? `(${it.close_date.slice(5)})` : ""}` : undefined}>
          {ticker}
          {it?.quote_source && ` · ${quoteSourceShort(it.quote_source)}`}
          {it?.state === "estimate" && agoText(it.fetched_at, now) && ` · ${agoText(it.fetched_at, now)}`}
        </span>
      </a>
      <LongShortBar it={ls} />
      {/* #433 실적 칩과 종목 정보 링크를 한 줄에 — "정보" 가 홀로 떠 무엇의 정보인지 모호했다 */}
      <div className="fav-foot">
        {earnIn != null && (
          <button type="button" className="fav-earn small" onClick={onEarn} aria-label={`${name} 실적 프리뷰 열기`}>
            실적 {earnIn === 0 ? "오늘" : `D-${earnIn}`}
          </button>
        )}
        {/* #484 유명 기관 최신 13F 에서 이 종목을 사고팔았으면 */}
        {(funds ?? []).map((c) => {
          const text = fundBadgeText(c);
          return text ? <a key={c.fund} className={`fund-badge small fund-chg-${c.change}`} href={fundHref(c)} title={`${text} — 13F 는 최대 4~5개월 늦은 보유`}>{text}</a> : null;
        })}
        <button type="button" className="link small fav-info" aria-label={`${name} 종목 정보`} onClick={() => onInfo(ticker)}>종목 정보 ›</button>
      </div>
      {editing && (
        <span className="fav-tools" role="group" aria-label={`${name} 편집`}>
          <button type="button" className="dash-move" disabled={first} aria-label={`${name} 앞으로`} onClick={() => moveFavorite(ticker, -1)}>←</button>
          <button type="button" className="dash-move" disabled={last} aria-label={`${name} 뒤로`} onClick={() => moveFavorite(ticker, 1)}>→</button>
          <button type="button" className="dash-move" aria-label={`${name} 즐겨찾기 빼기`} onClick={() => removeFavorite(ticker)}>×</button>
        </span>
      )}
    </div>
  );
}

/**
 * 대시보드 "즐겨찾기 시세"(#135): 즐겨찾기마다 가격 · 기준 종가 대비 % · 실시간/추정 배지와 작은 차트(최근 5분봉,
 * 장외면 추정 봉을 점선으로 이어서). 시장 스트림(실시간 · #999 추정)으로 받고 없으면 10초마다 다시 읽는다, 누르면 시세판에서 그 종목 큰 차트.
 */
export default function FavoritesPanel() {
  const { list, error } = useFavorites();
  const [items, setItems] = useState<Record<string, BoardItem>>({});
  const [failure, setFailure] = useState<BoardFailure | null>(null);
  const [editing, setEditing] = useState(false);
  const [all, setAll] = useState(false);       // #636 넓은 화면 3열에서는 앞 FOLD 개만, 누르면 전부
  const [info, setInfo] = useState<string | null>(null);
  const tickers = (list ?? []).slice(0, MAX_QUOTES).map((f) => f.ticker);
  const key = tickers.join(",");
  const [lsShown, flipLs] = useLongShortShown();
  const ls = useLongShort(tickers, lsShown);
  const earnSoon = useEarningsSoon(key);
  const fundCh = useFundChanges(tickers);   // #484 기관 배지
  const [preview, setPreview] = useState<{ ticker: string; name: string } | null>(null);

  // #626 · #1000 10초마다(가려진 탭은 쉰다) — 같은 종목 묶음이면 시세판 · 섹터 · 작은 창과 요청 하나를 함께 쓴다.
  // 스트림이 모든 칸을 덮는 동안은 쉰다(boardLive.ts)
  const liveSpec = useMemo(() => boardLive(key ? key.split(",") : []), [key]);
  const now = useNow(1_000, Object.values(items).some((it) => it.state === "estimate"));
  useLivePoll(key ? `board:${key}` : null, () => api.board(key.split(",")), BOARD_POLL_MS, {
    onData: (r) => {
      setItems((cur) => ({ ...cur, ...byAsked(key.split(","), r.items) }));
      setFailure(null);
    },
    onError: (e) => setFailure({ at: new Date().toISOString(), reason: failureReason(e) }),
  }, liveSpec);
  // #1287 묶음이 바뀌면 앞 묶음의 실패는 지운다
  useEffect(() => setFailure(null), [key]);

  if (list === null) return <p className="empty-state">불러오는 중…</p>;
  // #1287 시세판과 같은 규칙 — 원천 없음 · 실패에서 "불러오는 중" 에 멈추지 않는다(quoteBoardStatus.ts)
  const status = boardStatus(tickers, items, failure);
  const shown = list.slice(0, MAX_QUOTES);
  return (
    <section className={`card fav-panel${all || editing ? " fav-all" : ""}`} aria-label="즐겨찾기 시세">
      {error && (
        <p className="error small">
          {error} <button type="button" className="link small" onClick={clearFavoriteError}>닫기</button>
        </p>
      )}
      {list.length === 0 ? (
        <p className="empty-state">
          즐겨찾기가 없습니다. 분석 화면 · 시세판 · 시장 패널에서 종목 옆 ☆ 를 누르면 여기에 실시간 가격 · 장외 추정가와 차트가 나옵니다.
        </p>
      ) : (
        <>
          <div className="qb-head">
            <span className={`small qb-status ${status.kind === "failed" ? "error" : "muted"}`} data-status={status.kind}
              title={boardStatusTitle(status)}>
              {boardStatusText(status, time)}
              {list.length > MAX_QUOTES && ` · 앞 ${MAX_QUOTES}개만 보입니다(나머지는 시세판 탭에서 보고 뺄 수 있습니다)`}
            </span>
            <span className="qb-head-tools">
              <LongShortToggle shown={lsShown} onFlip={flipLs} />
              <button type="button" className="link small" aria-pressed={editing} onClick={() => setEditing((v) => !v)}>
                {editing ? "편집 끝" : "순서 · 빼기"}
              </button>
            </span>
          </div>
          <div className="qb-grid fav-grid">
            {shown.map((f, i) => (
              <Tile key={f.ticker} ticker={f.ticker} name={f.name ?? f.ticker} it={items[f.ticker]} ls={lsShown ? ls[f.ticker] : undefined}
                first={i === 0} last={i === list.length - 1} editing={editing} order={i}
                earnIn={earnSoon[f.ticker]} onEarn={() => setPreview({ ticker: f.ticker, name: f.name ?? f.ticker })}
                onInfo={(t) => setInfo((cur) => (cur === t ? null : t))} funds={fundCh[f.ticker]} now={now} />
            ))}
          </div>
          {shown.length > FOLD && (
            // 넓은 화면 3열에서만 보인다(CSS) — 그 밖에서는 처음부터 전부
            <button type="button" className="link small fav-more" aria-expanded={all || editing} onClick={() => setAll((v) => !v)}>
              {all || editing ? "접기" : `나머지 ${shown.length - FOLD}개 더 보기`}
            </button>
          )}
          {info && <StockProfileCard ticker={info} name={list?.find((item) => item.ticker === info)?.name} onClose={() => setInfo(null)} />}
          <p className="muted small qb-note">추정가 · 점선은 바이낸스 무기한 선물로 낸 장외 추정이며 실제 체결가가 아닙니다.</p>
        </>
      )}
      {preview && <EarningsPreviewCard ticker={preview.ticker} name={preview.name} onClose={() => setPreview(null)} />}
    </section>
  );
}
