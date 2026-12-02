import { useId, useRef, useState, type RefObject } from "react";
import { money, tone } from "../format";
import {
  KR_FLOW_METRICS, KR_FLOW_STATE, krFlowHistorySegments, krFlowMatchesStock, krFlowMetricStatus, krFlowMetricValue,
  krFlowPercent, krFlowPriorOwnership, krFlowScatter,
  type KrFlowBoardLinks, type KrFlowBoardResponse, type KrFlowDay, type KrFlowFavorite, type KrFlowMarket,
  type KrFlowMetric, type KrFlowRankedItem, type KrFlowStatus,
} from "../krFlowBoard";
import { KrFlowHistoryPlot, KrFlowScatterPlot } from "./KrFlowBoardCharts";
import "./KrFlowBoardPanel.css";

const MARKET_NAMES = { kospi: "코스피", kosdaq: "코스닥" } as const;
const METRICS = ["participation", "imbalance", "ownership"] as const;
const SOURCE_NAMES: Record<string, string> = {
  krx_open_api: "KRX OPEN API", kis: "한국투자증권", toss: "토스증권",
  // #1219 DESK_BROKER=mock(FAKE 모드 기본)의 예시 수급 — 실제 원천이 아니라고 밝힌다
  mock: "예시 값(mock)",
};
const KST_TIME = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const sourceName = (source: string | null | undefined) => source ? SOURCE_NAMES[source] ?? source : "원천 미확인";

function Basis({ date, source, otherSource, publishedAt }: {
  date: string | null | undefined;
  source: string | null | undefined;
  otherSource?: string | null;
  publishedAt?: string | null;
}) {
  const stamp = publishedAt ? new Date(publishedAt) : null;
  return (
    <p className="kr-flow-basis small">
      {date ? <>기준일 <time dateTime={date}>{date}</time></> : "기준일 없음"}
      {" · "}{sourceName(source)}
      {otherSource && otherSource !== source && ` / ${sourceName(otherSource)}`}
      {stamp && !Number.isNaN(stamp.getTime()) && <>{" · 공표 "}<time dateTime={publishedAt!}>{KST_TIME.format(stamp)} KST</time></>}
    </p>
  );
}

function Quote({ value, signed = false }: { value: number | null | undefined; signed?: boolean }) {
  return <>{value === null || value === undefined || !Number.isFinite(value) ? "자료 없음" : money(value, "KRW", signed)}</>;
}

function TickerLinks({ ticker, name, links }: { ticker: string; name: string; links: KrFlowBoardLinks }) {
  const { chart, analysis, shortSale } = links(ticker);
  return (
    <div className="kr-flow-links" aria-label={`${name} 관련 화면`}>
      <a href={chart} aria-label={`${name} 일봉 차트`}>일봉 차트</a>
      <a href={analysis} aria-label={`${name} 분석`}>분석</a>
      <a href={shortSale} aria-label={`${name} 공매도`}>공매도</a>
    </div>
  );
}

function MarketSummary({ data }: { data: KrFlowBoardResponse }) {
  const { index, flow, status } = data.market_summary;
  const foreign = flow?.investors.foreigner;
  const change = index?.change_pct ?? null;
  // #1219 머리말 상태와 카드 값을 맞춘다 — 예시(mock) 값이면 '예시 값', 받은 것이 없으면 카드 대신 빈 상태 한 줄
  const sample = flow?.source === "mock" || index?.source === "mock";
  const empty = !flow && !index;
  const chip = sample ? "예시 값" : status !== "available" ? KR_FLOW_STATE[status] : null;
  return (
    <section className="kr-flow-section card">
      <div className="kr-flow-heading"><h2>{MARKET_NAMES[data.market]} 시장 전체</h2>{chip && <span className="kr-flow-state small">{chip}</span>}</div>
      {sample && <p className="muted small">실제 원천이 아닌 예시 값입니다(mock 브로커).</p>}
      {empty ? <p className="kr-flow-empty">시장 전체 지수 종가와 수급을 아직 받지 못했습니다.</p> : <div className="kr-flow-summary-grid">
        <article className="kr-flow-metric">
          <h3>지수 종가</h3>
          <strong className="kr-flow-value">{index ? `${index.value.toLocaleString("ko-KR", { maximumFractionDigits: 2 })} 포인트` : "자료 없음"}</strong>
          <p className="small">전 거래일 대비 <b className={tone(change)}>{krFlowPercent(change, true)}</b></p>
          <Basis date={index?.as_of} source={index?.source} publishedAt={index?.published_at} />
        </article>
        <article className="kr-flow-metric">
          <h3>시장 외국인 순매수</h3>
          <strong className={`kr-flow-value ${tone(foreign?.net)}`}><Quote value={foreign?.net} signed /></strong>
          <p className="small">매수 <Quote value={foreign?.buy} /> · 매도 <Quote value={foreign?.sell} /></p>
          <Basis date={flow?.as_of} source={flow?.source} publishedAt={flow?.published_at} />
        </article>
      </div>}
    </section>
  );
}

function MetricNumber({ value, status, signed }: { value: number | null; status: KrFlowStatus; signed?: boolean }) {
  return <span className={signed ? tone(value) : undefined}>{value === null
    ? KR_FLOW_STATE[status === "available" ? "no_data" : status]
    : krFlowPercent(value, signed)}</span>;
}

function RankDetail({ item, links, onFavorite }: {
  item: KrFlowRankedItem; links: KrFlowBoardLinks; onFavorite: (() => void) | null;
}) {
  const { latest, latest_ownership: ownership } = item;
  const name = item.name ?? item.ticker;
  return (
    <article className="kr-flow-selection" aria-live="polite">
      <h3>{item.rank}위 · {name} <span className="muted small">{item.ticker}</span></h3>
      <dl className="kr-flow-selection-data">
        <div><dt>외국인 참여율</dt><dd><MetricNumber value={krFlowMetricValue(latest, "participation")} status={latest.participation_status} /></dd></div>
        <div><dt>매수·매도 우위</dt><dd><MetricNumber value={krFlowMetricValue(latest, "imbalance")} status={latest.imbalance_status} signed /></dd></div>
        <div><dt>거래대금</dt><dd><Quote value={latest.turnover.value_krw} /></dd></div>
        <div><dt>외국인 순매수</dt><dd><Quote value={latest.foreign_flow.net_krw} signed /></dd></div>
      </dl>
      <Basis date={latest.date} source={latest.turnover.source ?? latest.foreign_flow.source} otherSource={latest.foreign_flow.source} />
      <p className="kr-flow-ownership-inline">외국인 지분율 <b><MetricNumber value={ownership.ratio_pct} status={ownership.status} /></b></p>
      <Basis date={ownership.as_of} source={ownership.source} publishedAt={ownership.published_at} />
      {onFavorite
        ? <button className="kr-flow-history-jump" type="button" onClick={onFavorite}>{name} 관심종목 이력으로 이동</button>
        : <p className="muted small">거래일별 이력은 관심종목에서 제공됩니다.</p>}
      <TickerLinks ticker={item.ticker} name={name} links={links} />
    </article>
  );
}

function Ranking({ ranking, links, favorites, openFavorite }: {
  ranking: KrFlowBoardResponse["ranking"]; links: KrFlowBoardLinks;
  favorites: KrFlowFavorite[]; openFavorite: (ticker: string) => void;
}) {
  const picker = useId();
  const [selection, setSelection] = useState<string | null>(null);
  const scatter = krFlowScatter(ranking.items);
  const plottable = new Set(scatter.points.map(({ item }) => item.ticker));
  const selected = ranking.items.find(({ ticker }) => ticker === selection)
    ?? scatter.points[0]?.item ?? ranking.items[0];
  return (
    <section className="kr-flow-section card">
      <div className="kr-flow-heading"><h2>거래대금 Top 50</h2>{ranking.status !== "available" && <span className="kr-flow-state small">{KR_FLOW_STATE[ranking.status]}</span>}</div>
      <Basis date={ranking.as_of} source={ranking.source} publishedAt={ranking.published_at} />
      {!selected ? <p className="kr-flow-empty">거래대금 순위를 표시할 수 없습니다.</p> : (
        <div className="kr-flow-ranking-grid">
          <div>
            <KrFlowScatterPlot scatter={scatter} selectedTicker={selected.ticker} select={setSelection} />
            <p className="muted small kr-flow-plot-count">
              순위 {ranking.items.length}종목 · 산점도 {scatter.points.length}종목
              {scatter.points.length < ranking.items.length && " · 계산에 필요한 관측이 빠진 종목은 순위 목록에서 확인할 수 있습니다."}
            </p>
          </div>
          <div className="kr-flow-rank-side">
            <label className="small" htmlFor={picker}>산점도 종목 선택</label>
            <select id={picker} value={selected.ticker} onChange={(event) => setSelection(event.target.value)}>
              {ranking.items.map((item) => <option key={item.ticker} value={item.ticker}>
                {item.rank}위 · {item.name ?? item.ticker} ({item.ticker}){!plottable.has(item.ticker) ? " · 산점도 자료 없음" : ""}
              </option>)}
            </select>
            <RankDetail item={selected} links={links} onFavorite={favorites.some((item) => item.ticker === selected.ticker)
              ? () => openFavorite(selected.ticker) : null} />
          </div>
        </div>
      )}
    </section>
  );
}

function DailySources({ day, item }: { day: KrFlowDay; item: KrFlowFavorite }) {
  const { turnover, foreign_flow: flow, ownership } = day;
  const prior = krFlowMetricValue(day, "ownership") === null ? krFlowPriorOwnership(item, day.date) : null;
  return (
    <div className="kr-flow-daily-sources" aria-live="polite">
      <section aria-label="거래대금 원천">
        <h4>거래대금</h4>
        <p className="small"><Quote value={turnover.value_krw} /> · {turnover.venue?.toUpperCase() ?? "거래소 미확인"}
          {turnover.status !== "available" && ` · ${KR_FLOW_STATE[turnover.status]}`}</p>
        <Basis date={turnover.as_of} source={turnover.source} publishedAt={turnover.published_at} />
      </section>
      <section aria-label="외국인 매매 원천">
        <h4>외국인 매매</h4>
        <p className="small">매수 <Quote value={flow.buy_krw} /> · 매도 <Quote value={flow.sell_krw} />
          {" · "}{flow.venue?.toUpperCase() ?? "거래소 미확인"}
          {flow.status !== "available" && ` · ${KR_FLOW_STATE[flow.status]}`}</p>
        <Basis date={flow.as_of} source={flow.source} publishedAt={flow.published_at} />
        {day.participation_status === "scope_mismatch" && <p className="small">거래대금과 외국인 매매의 집계 범위가 달라 참여율을 계산할 수 없습니다.</p>}
      </section>
      <section aria-label="외국인 지분율 원천">
        <h4>외국인 지분율</h4>
        <p className="small">선택 거래일 <MetricNumber value={krFlowMetricValue(day, "ownership")} status={ownership.status} /></p>
        <Basis date={ownership.as_of} source={ownership.source} publishedAt={ownership.published_at} />
        {prior && <>
          <p className="small">이전 지분율 <strong>{krFlowPercent(prior.ratio_pct)}</strong></p>
          <Basis date={prior.as_of} source={prior.source} publishedAt={prior.published_at} />
        </>}
      </section>
    </div>
  );
}

function FavoriteHistory({ item }: { item: KrFlowFavorite }) {
  const picker = useId();
  const [date, setDate] = useState<string | null>(null);
  const day = item.history.find((row) => row.date === date) ?? item.history.at(-1);
  const name = item.name ?? item.ticker;
  return (
    <details className="kr-flow-history">
      <summary>{name} 거래일별 수치</summary>
      {day ? <>
        <div className="kr-flow-filter">
          <label htmlFor={picker} className="small">{name} 거래일</label>
          <select id={picker} value={day.date} onChange={(event) => setDate(event.target.value)}>
            {[...item.history].reverse().map(({ date }) => <option key={date} value={date}>{date}</option>)}
          </select>
        </div>
        <DailySources day={day} item={item} />
        <HistoryTable history={item.history} />
      </> : <p className="kr-flow-empty">표시할 거래일이 없습니다.</p>}
    </details>
  );
}

function HistoryTable({ history }: { history: KrFlowDay[] }) {
  return (
    <div className="kr-flow-history-table">
      <table>
        <thead><tr><th scope="col">거래일</th><th scope="col">참여율</th><th scope="col">매수·매도 우위</th><th scope="col">지분율</th></tr></thead>
        <tbody>{[...history].reverse().map((sample) => <tr key={sample.date}>
          <th scope="row"><time dateTime={sample.date}>{sample.date}</time></th>
          {METRICS.map((metric) => <td key={metric}>
            <MetricNumber value={krFlowMetricValue(sample, metric)} status={krFlowMetricStatus(sample, metric)} signed={metric === "imbalance"} />
          </td>)}
        </tr>)}</tbody>
      </table>
    </div>
  );
}

function FavoriteMetric({ item, sessions, metric }: {
  item: KrFlowFavorite;
  sessions: string[];
  metric: KrFlowMetric;
}) {
  const segments = krFlowHistorySegments(sessions, item.history, metric);
  const last = segments.at(-1)?.at(-1);
  const latest = item.history.at(-1);
  const ownership = metric === "ownership" ? item.latest_ownership : null;
  const value = ownership ? ownership.ratio_pct : last?.value ?? null;
  const date = ownership ? ownership.as_of : last?.sample.date;
  const source = ownership ? ownership.source : last?.sample.foreign_flow.source;
  const turnoverSource = metric === "participation" ? last?.sample.turnover.source : null;
  const status = ownership?.status ?? (latest ? krFlowMetricStatus(latest, metric) : "no_data");
  const missingLatest = latest && krFlowMetricValue(latest, metric) === null && value !== null;
  return (
    <div className="kr-flow-metric kr-flow-favorite-metric">
      <h4>{KR_FLOW_METRICS[metric]}</h4>
      <strong className="kr-flow-value"><MetricNumber value={value} status={status} signed={metric === "imbalance"} /></strong>
      <Basis date={date} source={source ?? turnoverSource} otherSource={turnoverSource}
        publishedAt={ownership ? ownership.published_at : metric === "imbalance" ? last?.sample.foreign_flow.published_at : null} />
      <KrFlowHistoryPlot segments={segments} sessionCount={sessions.length} metric={metric} ticker={item.ticker} />
      {missingLatest && <p className="kr-flow-latest-gap small">최근 거래일 {latest.date} · {KR_FLOW_STATE[krFlowMetricStatus(latest, metric)]}</p>}
    </div>
  );
}

function Favorites({ data, links, query, onQueryChange, headingRef }: {
  data: KrFlowBoardResponse; links: KrFlowBoardLinks; query: string; onQueryChange: (query: string) => void;
  headingRef: RefObject<HTMLHeadingElement>;
}) {
  const { favorites, sessions } = data;
  const search = useId();
  const matches = favorites.items.filter((item) => krFlowMatchesStock(item, query));
  return (
    <section className="kr-flow-section card">
      <div className="kr-flow-heading"><h2 ref={headingRef} tabIndex={-1}>관심종목 22거래일</h2>{favorites.status !== "available" && <span className="kr-flow-state small">{KR_FLOW_STATE[favorites.status]}</span>}</div>
      {sessions.length > 0 && <p className="muted small kr-flow-favorite-range">{sessions[0]} ~ {sessions.at(-1)} · {sessions.length}거래일 · 결측일에서 선을 끊어 표시합니다.</p>}
      {favorites.items.length > 0 && (
        <div className="kr-flow-filter">
          <label htmlFor={search} className="small">관심종목 검색</label>
          <input id={search} type="search" placeholder="종목명 또는 코드" value={query}
            onChange={(event) => onQueryChange(event.target.value)} />
          <p role="status" className="muted small">{matches.length ? `${matches.length}종목` : "검색과 일치하는 관심종목이 없습니다."}</p>
        </div>
      )}
      {!favorites.items.length ? <p className="kr-flow-empty">이 시장에 저장된 관심종목이 없습니다.</p> : (
        <div className="kr-flow-favorites-grid">
          {matches.map((item) => {
            const name = item.name ?? item.ticker;
            return (
              <article className="kr-flow-favorite" key={item.ticker}>
                <div className="kr-flow-heading">
                  <h3>{name} <span className="muted small">{item.ticker}</span></h3>
                  <TickerLinks ticker={item.ticker} name={name} links={links} />
                </div>
                <div className="kr-flow-favorite-metrics">
                  {METRICS.map((metric) => <FavoriteMetric key={metric} item={item} sessions={sessions} metric={metric} />)}
                </div>
                <FavoriteHistory item={item} />
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}

function StockSections({ board, links }: { board: KrFlowBoardResponse; links: KrFlowBoardLinks }) {
  const [query, setQuery] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  return <>
    <Ranking ranking={board.ranking} links={links} favorites={board.favorites.items} openFavorite={(ticker) => {
      setQuery(ticker);
      heading.current?.focus();
    }} />
    <Favorites data={board} links={links} query={query} onQueryChange={setQuery} headingRef={heading} />
  </>;
}

export default function KrFlowBoardPanel({ market, onMarketChange, data, loading, error, onRetry, links }: {
  market: KrFlowMarket;
  onMarketChange: (market: KrFlowMarket) => void;
  data: KrFlowBoardResponse | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  links: KrFlowBoardLinks;
}) {
  const board = data?.market === market ? data : null;
  // #1219 종목별 원천이 하나도 연결되지 않았으면 '최근 확정 거래일'은 달력으로 센 날일 뿐 — 그렇게 밝히고, 빈 순위 · 관심종목 칸은 접는다
  const unwired = !!board && Object.values(board.sources).every(({ status }) => status === "source_unavailable");
  const nothingToList = !!board && board.ranking.items.length === 0 && board.favorites.items.length === 0;
  return (
    <main className="page kr-flow-board">
      <header className="kr-flow-board-header">
        <div>
          <h1>국장 수급 현황판</h1>
          <p className="muted">KRX 확정 거래일의 외국인 매매와 보유 지분을 확인합니다.</p>
        </div>
        <div className="chips kr-flow-tabs" role="group" aria-label="시장 선택">
          {(Object.keys(MARKET_NAMES) as KrFlowMarket[]).map((key) => <button key={key} type="button"
            aria-pressed={key === market} className={`chip${key === market ? " chip-on" : ""}`} onClick={() => onMarketChange(key)}>
            {MARKET_NAMES[key]}
          </button>)}
        </div>
      </header>
      {loading ? <p role="status" className="card muted">수급 현황판을 불러오는 중…</p> : error ? (
        <div className="card" role="alert"><p>{error}</p><button type="button" onClick={onRetry}>다시 시도</button></div>
      ) : board ? (
        <>
          {unwired ? (
            <div className="empty-state kr-flow-unwired" role="status">
              <p><strong>종목별 원천 미연결</strong> — 거래대금 · 외국인 매매 · 지분율 원천(KRX OPEN API · 한국투자증권)이 없어 거래대금 순위와 관심종목 수급을 채울 수 없습니다.</p>
              <p className="small">거래소 달력 기준 최근 확정 거래일은 <time dateTime={board.latest_session}>{board.latest_session}</time> 입니다.</p>
            </div>
          ) : (
            <div className="kr-flow-overview">
              <p>최근 확정 거래일 <strong><time dateTime={board.latest_session}>{board.latest_session}</time></strong></p>
              <p className="muted small">
                거래대금 {KR_FLOW_STATE[board.sources.turnover.status]} · 외국인 매매 {KR_FLOW_STATE[board.sources.foreign_flow.status]} · 지분율 {KR_FLOW_STATE[board.sources.ownership.status]}
              </p>
            </div>
          )}
          <MarketSummary data={board} />
          {!(unwired && nothingToList) && <StockSections key={market} board={board} links={links} />}
        </>
      ) : null}
    </main>
  );
}
