import { LineStyle, type Time, type UTCTimestamp } from "lightweight-charts";
import { type RefObject, useEffect, useRef, useState } from "react";
import { api, type CandleLive } from "../../api";
import { price } from "../../format";
import { withAlpha } from "../chartBands";
import { css } from "../../chartColors";
import { usePoll } from "../../poll";
import { chartTailBar, chartTailSource, LIVE_NOTE, LIVE_SOURCE_KO, liveLabel, liveMs, useInView } from "../../liveBar";
import { type DrawingQuote } from "../ChartDrawingPanel";
import { sameTicker } from "../../ticker";
import { Interval, INTRADAY, kstDay, kstStamp, Key, Row, Drawn, ohlc, ShownTail, STEP_SEC } from "./model";

/**
 * #654 마지막 봉 · 현재가를 몇 초마다(GET /api/candles/live, #653) — 차트가 화면에 보이고 탭이 보일 때만 묻는다.
 * 차트를 다시 만들지 않고 series.update 로 마지막 봉만: 진행 중 봉은 반투명 몸통 + 테두리, 새 봉이 열리면 앞 봉은 보통 색으로.
 * 추정 값이 실제 봉 칸에 들면(price_only) 봉은 그대로 두고 "추정" 점선만. 실패(503)면 그린 봉 그대로 둔다.
 * 이 이름표만 몇 초마다 다시 그려진다(큰 차트 컴포넌트는 그대로).
 */
export function LiveBarTag({ drawn, ticker, interval, watch, fallback, onStale, onQuote }: {
  drawn: Drawn | null;
  ticker: string;
  interval: Exclude<Interval, "10m">;
  /** 이 요소가 화면 밖이면 쉰다 */
  watch: RefObject<HTMLElement | null>;
  /** 실시간 값이 아직 없을 때 적을 봉 원천 */
  fallback: string;
  /** 봉 한 칸보다 오래 쉬었다 돌아왔다 — 봉을 다시 받아 달라 */
  onStale: () => void;
  onQuote: (drawn: Drawn, quote: DrawingQuote | null) => void;
}) {
  const inView = useInView(watch);
  const [received, setReceived] = useState<CandleLive | null>(null);
  const poll = usePoll(drawn?.alive.current && inView ? `candle-live:${ticker}:${interval}` : null, () => api.candlesLive(ticker, interval),
    liveMs(INTRADAY.has(interval)), { onData: setReceived });
  const live = received && drawn?.alive.current && received.interval === interval
    && sameTicker(ticker, received.ticker) && sameTicker(drawn.ticker, received.ticker) ? received : null;
  useEffect(() => {
    if (!drawn?.alive.current || !live) return;
    const quote = live.price;
    if (quote == null || !Number.isFinite(quote) || quote <= 0) return;
    const label = live.estimated ? "추정 시세" : poll.failing ? "마지막 확인 시세"
      : live.delay_sec ? "지연 시세" : live.live === false ? "마지막 거래 가격" : "시세";
    onQuote(drawn, { price: quote, label, observedAt: live.price_at });
    return () => onQuote(drawn, null);
  }, [drawn, live, poll.failing, onQuote]);
  const painted = useRef<{ drawn: Drawn; key: Key; bar: Row["bar"] } | null>(null);
  const [shownTail, setShownTail] = useState<ShownTail | null>(null);
  const beforeEstimate = useRef<{
    drawn: Drawn;
    painted: typeof painted.current;
    tail: ShownTail | null;
    candles: ReturnType<Drawn["series"]["data"]>;
    volume: ReturnType<Drawn["volume"]["data"]>;
  } | null>(null);
  // 마지막으로 값을 받은 때(차트를 새로 그린 때부터) — 화면 밖 · 가린 탭에서는 묻지 않으므로 오래 비면 쉬다 온 것
  const heard = useRef<{ drawn: Drawn | null; at: number }>({ drawn: null, at: 0 });
  if (heard.current.drawn !== drawn) heard.current = { drawn, at: Date.now() };
  useEffect(() => {
    if (!drawn?.alive.current || !live) return;
    const away = Date.now() - heard.current.at > STEP_SEC[drawn.interval] * 1000;
    heard.current = { drawn, at: Date.now() };
    const { series, volume, rows, intraday } = drawn;
    const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
    let prev = painted.current?.drawn === drawn ? painted.current : null;
    const bar = chartTailBar(live, intraday);
    const key = bar ? (intraday ? kstStamp(bar.at) : kstDay(bar.at)) : null;
    const saved = beforeEstimate.current?.drawn === drawn ? beforeEstimate.current : null;
    if (!saved) beforeEstimate.current = null;
    if (saved && !live.estimated) {
      // #653 장외 추정이 끝나면 추정봉을 걷고 원천 봉이 이어질 시간축을 복원한다.
      series.setData([...saved.candles]);
      volume.setData([...saved.volume]);
      prev = saved.painted;
      painted.current = prev;
      beforeEstimate.current = null;
      setShownTail(saved.tail);
    }
    if (away) {   // 그 사이 끝난 봉들이 빠진다 — 이어 붙이지 말고 봉을 다시 받는다
      onStale();
      return;
    }
    // 체결이 멈췄다(장 마감 · 추정만) — 진행 중으로 칠했던 봉을 보통 색으로(같은 봉이면 서버의 마지막 값으로)
    if (prev && (!bar || (live.state === "price_only" && key !== null && key < prev.key))) {
      const finalBar = live.bar && (intraday ? kstStamp(live.bar.at) : kstDay(live.bar.at)) === prev.key ? live.bar : null;
      try {
        series.update({ time: time(prev.key), ...ohlc(finalBar ?? prev.bar) });
        if (finalBar) setShownTail({ drawn, bar: finalBar, source: finalBar.estimated ? live.source : live.series_source ?? null });
      } catch {
        /* 이번만 버린다 */
      }
      painted.current = null;
    }
    if (bar && key !== null && rows.length) {
      const lastKey = prev?.key ?? rows[rows.length - 1].key;
      if (key >= lastKey) {   // 더 앞 봉이면(원천이 막 바뀐 때 등) 건드리지 않는다 — update 가 throw 한다
        try {
          if (prev && prev.key < key) series.update({ time: time(prev.key), ...ohlc(prev.bar) }, true);
          if (bar.estimated && !beforeEstimate.current) {
            beforeEstimate.current = { drawn, painted: prev, tail: shownTail?.drawn === drawn ? shownTail : null,
              candles: series.data(), volume: volume.data() };
          }
          const c = css(bar.close >= bar.open ? "--up" : "--down");
          const overlay = live.state !== "price_only" && live.live !== false;
          series.update({ time: time(key), ...ohlc(bar), color: overlay ? withAlpha(c, 0.35) : c,
            borderColor: c, wickColor: c });
          setShownTail({ drawn, bar, source: chartTailSource(live) });
          if (bar.volume > 0) volume.update({ time: time(key), value: bar.volume, color: withAlpha(c, 0.33) });
          painted.current = { drawn, key, bar };
        } catch {
          /* 시간축과 맞지 않는 값은 이번만 버린다 */
        }
      }
    }
    if (live.state === "price_only" && live.estimated && live.price != null) {
      const line = series.createPriceLine({ price: live.price, title: "추정", color: css("--muted"), lineWidth: 1,
        lineStyle: LineStyle.Dashed, axisLabelVisible: true });
      return () => {
        if (drawn.alive.current) series.removePriceLine(line);
      };
    }
    // onStale 은 부모의 useCallback — 값이 올 때만 다시 본다
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drawn, live]);
  const last = drawn?.rows.at(-1)?.bar;
  const tail = shownTail && shownTail.drawn === drawn ? shownTail
    : last ? { bar: last, source: drawn?.source ?? null } : null;
  const source = tail?.source ? LIVE_SOURCE_KO[tail.source] ?? tail.source : "원천 미확인";
  const real = live && live.live !== false && !live.estimated;
  return (
    <>
      {tail ? <span className="chart-tail-tag" title={tail.bar.at}>{` · 마지막 봉 ${price(tail.bar.close)} · ${source}`}</span>
        : fallback ? ` · ${fallback}` : null}
      {(live || poll.failing) && (
        <span className={`chart-live-tag${real ? "" : " chart-live-est"}${poll.failing ? " chart-live-stale" : ""}`} title={LIVE_NOTE}>
          {live && `시세 ${price(live.price)} · ${liveLabel(live)}`}
          {poll.failing && (live ? " · 다시 시도 중" : "시세 확인 실패 · 다시 시도 중")}
        </span>
      )}
    </>
  );
}
