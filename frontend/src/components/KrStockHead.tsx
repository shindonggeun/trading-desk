import { useMemo } from "react";
import { api } from "../api";
import { BOARD_POLL_MS, boardLive } from "../boardLive";
import { price, time } from "../format";
import { estimateSource, tradingPhase } from "../krStock";
import { useLivePoll } from "../livePoll";
import { useNow, usePoll } from "../poll";
import { askedOf } from "../ticker";
import type { BoardItem } from "../types";
import LiveBadge from "./LiveBadge";

/**
 * #1272 국장 종목 머리줄: 종목명 · 현재가 · 등락 · 거래 구간 배지. 장중 · NXT 는 시장 스트림 quote(#764, 없으면 10초 폴링)로,
 * 장외 · 휴장은 같은 칸이 추정가로 바뀌고 원천 배지(바이낸스 · 하이퍼리퀴드 · 지수 베타)가 붙는다.
 * 시세판과 같은 요청 키(board:<티커>)라 같은 종목을 보는 다른 패널과 요청 하나를 나눠 쓴다.
 */
export default function KrStockHead({ ticker, name, onClose }: { ticker: string; name: string; onClose: () => void }) {
  const tickers = useMemo(() => [ticker], [ticker]);
  const spec = useMemo(() => boardLive(tickers), [tickers]);
  const board = useLivePoll(`board:${ticker}`, () => api.board(tickers), BOARD_POLL_MS, {}, spec);
  const item: BoardItem | undefined = board.data?.items.find((it) => askedOf(tickers, it.ticker) === ticker) ?? board.data?.items[0];
  const estimated = item?.state === "estimate";
  // 원천의 자세한 이름(#1271 새 원천 포함)은 /api/estimate 에서 — 추정 중일 때만, 실패하면 시세판 칸의 source 로
  const est = usePoll(estimated ? `estimate:${ticker}` : null, () => api.estimate(ticker), 60_000);
  // 추정도 실시간도 없는 칸(계약 없는 종목의 주말 등): 마지막 시세(/api/quote, 늦을 수 있다)로 채운다
  const priceless = !!item && item.price == null;
  const quote = usePoll(priceless ? `quote:${ticker}` : null, () => api.quote(ticker), 60_000);
  const shown = item?.price ?? (priceless ? quote.data?.price ?? null : null);
  const now = useNow(30_000);
  const phase = tradingPhase(item, now, shown != null);
  const source = estimated ? estimateSource(est.data, item) : null;
  const change = item?.price != null && item.close != null ? item.price - item.close : null;   // 대체 시세는 기준 종가를 모른다
  const pct = item?.change_pct ?? null;
  const tone = pct == null || pct === 0 ? "" : pct > 0 ? "up" : "down";
  const code = ticker.replace(/\.(KS|KQ)$/i, "");
  const failed = board.failing || (!board.data && board.error != null);

  return (
    <header className="krs-head" aria-label={`${name} 시세`}>
      <div className="krs-head-top">
        <button type="button" className="secondary small krs-back" onClick={onClose} aria-label="닫기">←</button>
        <div className="krs-name">
          <h1>{name === ticker ? code : name}</h1>
          {name !== ticker && name !== code && <span className="muted small num">{code}</span>}
        </div>
        {phase && <span className={`krs-phase krs-phase-${phase.kind}`} title={phase.title}>{phase.label}</span>}
        {item && <LiveBadge channel="quote" keys={tickers} on={board.live} />}
      </div>
      <div className="krs-quote">
        <span className={`krs-price num${estimated ? " krs-est" : ""}`}>
          {shown != null ? price(shown) : "—"}
          {shown != null && <span className="krs-won">원</span>}
        </span>
        <span className={`krs-change num ${tone}`}>
          {change != null && `${change > 0 ? "▲" : change < 0 ? "▼" : ""}${price(Math.abs(change))} `}
          {pct != null && `(${pct > 0 ? "+" : ""}${pct.toFixed(2)}%)`}
        </span>
      </div>
      <div className="krs-meta small muted">
        {estimated && (
          <span className="krs-source" title="정규장 · NXT 가 닫힌 동안 해외 계약의 움직임을 마지막 종가에 얹은 추정가입니다">
            추정가{source ? <> · <b>{source.label}</b>{source.detail ? ` ${source.detail}` : ""}</> : ""}
          </span>
        )}
        {item?.close != null && <span>기준 종가 {price(item.close)}{item.close_date ? `(${item.close_date.slice(5)})` : ""}</span>}
        {item?.fetched_at && <span>{time(item.fetched_at)} 갱신</span>}
        {priceless && quote.data && <span>마지막 시세 · {quote.data.source} · {time(quote.data.fetched_at)} — 등락 기준을 몰라 등락은 감춥니다</span>}
        {priceless && !quote.data && (quote.error != null || quote.failing) && <span role="status">현재가 · 추정 원천이 없습니다 — 차트의 마지막 봉이 마지막 값입니다</span>}
        {!item && !failed && <span>시세를 불러오는 중…</span>}
        {failed && <span className="krs-warn" role="status">{item ? "시세 갱신 실패 — 마지막 값입니다" : "시세를 읽지 못했습니다 — 차트는 그대로 봅니다"}</span>}
      </div>
    </header>
  );
}
