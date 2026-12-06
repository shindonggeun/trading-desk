import { price } from "../../format";
import FillsTable from "../FillsTable";
import EntrySummary from "../EntrySummary";
import { MA_PERIODS, type PaneId } from "../chartIndicators";
import { ALL_ON, KIND_KO, SCALE_KO, STATUS_KO, trendKey, trendLabel } from "../../trendLines";
import TrendLineCard from "../TrendLineCard";
import GapOddsCard from "../GapOddsCard";
import ChannelLineCard from "../ChannelLineCard";
import { isLineTf, TF_KO } from "../../channelLines";
import PatternCard, { patternKey } from "../PatternCard";
import { delayText } from "../../liveBar";
import ChartReadPanel from "../ChartReadPanel";
import ChartDrawingPanel from "../ChartDrawingPanel";
import WeeklyDrawdownGuide from "../WeeklyDrawdownGuide";
import NqWeeklyOversoldPanel from "../NqWeeklyOversoldPanel";
import NqWeeklyOversoldMarkers from "../NqWeeklyOversoldMarkers";
import DailyResistancePanel from "../DailyResistancePanel";
import { isDailyResistanceExample } from "../../dailyResistance";
import TrendFollowPanel from "../TrendFollowPanel";
import { trendSummaryLine } from "../../trendFollow";
import { sameTicker } from "../../ticker";
import AccumulationPanel from "../AccumulationPanel";
import { MARKS } from "../../chartRead";
import {
  Interval,
  INTERVALS,
  ALERT_INTERVALS,
  LOG_SCALE,
  LABEL,
  Show,
  SHOW_LABEL,
  US_TICKER,
  Preset,
  PRESET_LABEL,
  kstDay,
  SrMode,
  SR_LABEL,
  TF_LABEL,
  tfLabel,
  TREND_NAME,
  TREND_STATE,
  PATTERN_STATE,
  patternRecord,
  signed,
  srNote,
  tipPosition,
  type ChartCtxProps,
} from "./model";
import type { useChartExpand } from "./useChartExpand";
import type { useChartDerived } from "./useChartDerived";
import type { useReadingState } from "./useReadingState";
import type { useChartFeeds } from "./useChartFeeds";
import type { useReadOverlays } from "./useReadOverlays";
import type { useChartLayers } from "./useChartLayers";
import type { useChartMeasure } from "./useChartMeasure";
import type { useChartPlanLines } from "./useChartPlanLines";
import type { useChartPicks } from "./useChartPicks";
import type { useChartOutlook } from "./useChartOutlook";
import type { useChartFetch } from "./useChartFetch";
import { OutlookSummary, PaneTag, LineList } from "./parts";
import { LiveBarTag } from "./LiveBarTag";

type Ctx = Pick<ChartCtxProps, "title" | "ticker" | "lineAlert" | "readable" | "notice" | "banner" | "plan" | "outlook" | "onTrendPick" | "lists"> &
  Pick<ReturnType<typeof useReadingState>, "alertFrame" | "interval" | "setBarInterval" | "preset" | "readOn" | "pickRead" | "show" | "weeklyRead" | "nqSelected" | "readMarks" | "readPick" | "chartRead" | "readFailed" | "readFrame" | "readPrefs" | "beginner" | "readId" | "readExpanded" | "setReadExpanded" | "weeklyObservation" | "weeklyLines" | "weeklyOverlay" | "setWeeklyOverlay" | "nqOversold" | "nqMarkersOn" | "setNqMarkersOn" | "setNqPicked" | "nqDetailId" | "outlookPrefs" | "pickOutlook"> &
  Pick<ReturnType<typeof useChartFeeds>, "candles" | "recordDrawingQuote" | "captureDrawing" | "drawn" | "failed" | "drawingActive" | "pickedFill" | "gapPick" | "gapRep" | "closeGap" | "linePick" | "closeLine" | "setLinePick" | "fills" | "osc"> &
  Pick<ReturnType<typeof useReadOverlays>, "reloadBars" | "box" | "nqMarkerPoints" | "pickNqMarker" | "selectedAccumulation" | "trendObservation" | "trendTargets" | "trendActive" | "pickTrendFollow" | "setTrendPractice" | "dailyObservation" | "dailyEvidence" | "dailyTarget" | "dailyActive" | "toggleDailyResistance" | "dailyRead" | "dailyResponse" | "selectAccumulationView"> &
  Pick<ReturnType<typeof useChartLayers>, "pickPreset" | "toggle" | "wantSr" | "saved" | "mode" | "setSrMode" | "entry" | "entryFailed" | "maOn" | "flipMa" | "legendId" | "paneTops" | "paneHelp" | "setPaneHelp" | "hover" | "when" | "projFor" | "projFailed" | "proj" | "allTrends" | "trendFilter" | "setTrendFilter" | "trendLines" | "pickedId" | "pickTrend" | "pickedLine" | "srSource" | "vp" | "srFailed" | "nowSr" | "fib" | "sr" | "patterns" | "patSel" | "setPatSel" | "picked"> &
  Pick<ReturnType<typeof useChartExpand>, "section" | "expanded" | "menu" | "close" | "open"> &
  Pick<ReturnType<typeof useChartMeasure>, "maShown" | "maValues" | "ohlc"> &
  Pick<ReturnType<typeof useChartFetch>, "lines" | "wantLines"> &
  Pick<ReturnType<typeof useChartPlanLines>, "alertAt" | "alertBarIndex"> &
  Pick<ReturnType<typeof useChartPicks>, "markPos" | "pickMark"> &
  Pick<ReturnType<typeof useChartOutlook>, "outlookPeriod" | "outlookOutside" | "outlookFar"> &
  Pick<ReturnType<typeof useChartDerived>, "currency" | "drawingChart" | "product" | "drawingUnit" | "drawingCandles" | "readDrawingQuote" | "focusDrawingChart" | "trendGuided" | "clearTrendPractice" | "oscLines" | "hot" | "limited" | "tableFills" | "rsiOn" | "stochOn" | "hasLevels" | "pickFill" | "trendPractices" | "outOfRange" | "stopWarn">;

/** 차트 카드의 화면 조각 — 상태 · 효과는 use* 훅이 맡고 여기서는 그리기만 한다 */
export default function ChartLayout({ c }: { c: Ctx }) {
  const { section, expanded, title, ticker, currency, alertFrame, candles, interval, drawingChart, reloadBars, recordDrawingQuote, lineAlert, setBarInterval, preset, pickPreset, readable, readOn, pickRead, menu, show, toggle, wantSr, saved, mode, setSrMode, close, open, notice, banner, product, drawingUnit, drawingCandles, readDrawingQuote, focusDrawingChart, captureDrawing, trendGuided, clearTrendPractice, entry, entryFailed, plan, oscLines, hot, limited, maShown, maValues, drawn, maOn, flipMa, tableFills, failed, alertAt, alertBarIndex, box, drawingActive, rsiOn, stochOn, hasLevels, legendId, ohlc, weeklyRead, nqMarkerPoints, nqSelected, pickNqMarker, markPos, readMarks, readPick, pickMark, paneTops, paneHelp, setPaneHelp, hover, when, pickedFill, pickFill, chartRead, readFailed, readFrame, readPrefs, beginner, readId, readExpanded, setReadExpanded, selectedAccumulation, trendObservation, trendTargets, trendActive, pickTrendFollow, trendPractices, setTrendPractice, dailyObservation, dailyEvidence, dailyTarget, dailyActive, toggleDailyResistance, dailyRead, dailyResponse, weeklyObservation, weeklyLines, weeklyOverlay, setWeeklyOverlay, nqOversold, nqMarkersOn, setNqMarkersOn, setNqPicked, nqDetailId, selectAccumulationView, outOfRange, stopWarn, projFor, projFailed, proj, outlook, outlookPeriod, outlookPrefs, pickOutlook, outlookOutside, outlookFar, allTrends, trendFilter, setTrendFilter, trendLines, pickedId, pickTrend, onTrendPick, pickedLine, gapPick, gapRep, closeGap, linePick, lines, closeLine, lists, wantLines, setLinePick, fills, osc, srSource, vp, srFailed, nowSr, fib, sr, patterns, patSel, setPatSel, picked } = c;
  return (
    <section ref={section} data-tour="price-chart" className={`card price-chart${expanded ? " price-chart-expanded" : ""}`}
      {...(expanded ? { role: "dialog", "aria-modal": true, "aria-label": `${title ?? ticker} 큰 차트` } : {})}>
      <div className="price-chart-head">
        <h3>
          {title ?? "가격 차트"}{" "}
          <span className="muted small">{title !== ticker && `${ticker} · `}{currency}</span>
          <span className="muted small">
            {alertFrame ? candles?.source && [candles.source, delayText(candles.delay_sec), "확정 봉"].filter(Boolean).join(" · ")
              : interval !== "10m" && <LiveBarTag key={`${ticker}:${interval}`} drawn={drawingChart} ticker={ticker} interval={interval}
                watch={section} onStale={reloadBars} onQuote={recordDrawingQuote}
                fallback={candles?.interval === interval && sameTicker(ticker, candles.ticker)
                  ? [candles.source, delayText(candles.delay_sec)].filter(Boolean).join(" · ") : ""} />}
          </span>
        </h3>
        <div className="chips chart-intervals" role="group" aria-label="봉 주기">
          {(lineAlert ? [ALERT_INTERVALS[lineAlert.interval], ...INTERVALS] : INTERVALS).map(({ iv, label }) => (
            <button key={iv} type="button" className={`chip ${iv === interval ? "chip-on" : ""}`} aria-pressed={iv === interval} onClick={() => setBarInterval(iv)}>
              {label}
            </button>
          ))}
        </div>
        <div className="chips chart-presets" role="group" aria-label="표시 묶음">
          {(Object.keys(PRESET_LABEL) as Preset[]).map((p) => (
            <button key={p} type="button" className={`chip chip-sub ${p === preset ? "chip-on" : ""}`} aria-pressed={p === preset}
              onClick={() => pickPreset(p)}>
              {PRESET_LABEL[p]}
            </button>
          ))}
        </div>
        {readable && (
          <button type="button" className={`chip chip-sub chart-read-toggle${readOn ? " chip-on" : ""}`} aria-pressed={readOn}
            title="이 차트를 쉬운 말로 — 가까운 위 · 아래 선에 번호를 붙여 차트에도 같은 번호로" onClick={() => pickRead({ on: !readOn })}>
            차트 읽기
          </button>
        )}
        <details ref={menu} className="chart-menu" data-tour="chart-menu">
          <summary>표시</summary>
          <div className="chart-menu-body" role="group" aria-label="차트 표시">
            {(Object.keys(SHOW_LABEL) as (keyof Show)[]).filter((k) => k !== "opt" || US_TICKER.test(ticker)).map((k) => (
              <label key={k} className="chart-menu-item">
                <input type="checkbox" checked={show[k]} onChange={() => toggle(k)} />
                {SHOW_LABEL[k]}
              </label>
            ))}
            {wantSr && (
              <div className="chart-sr-source" role="group" aria-label="지지 · 저항 · 추세선 기준">
                <span className="muted small">선 기준</span>
                <div className="chips">
                  {(["plan", "now"] as SrMode[]).filter((m) => m !== "plan" || saved).map((m) => (
                    <button key={m} type="button" className={`chip chip-sub ${m === mode ? "chip-on" : ""}`} aria-pressed={m === mode} onClick={() => setSrMode(m)}>
                      {SR_LABEL[m]}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </details>
        <button type="button" className="secondary chart-expand" aria-label={expanded ? "크게 보기 닫기 (Esc)" : "차트 크게 보기"}
          onClick={() => (expanded ? close() : open())}>
          {expanded ? "닫기" : "크게"}
        </button>
      </div>
      {notice && <p className="error small chart-limit">{notice}</p>}
      {banner}
      {drawingChart && (
        <ChartDrawingPanel key={JSON.stringify([product, interval])} ticker={product} interval={interval} currency={drawingUnit}
          drawingChart={drawingChart} candles={drawingCandles} currentQuote={readDrawingQuote}
          focusChart={focusDrawingChart} onPlacement={captureDrawing} guided={trendGuided} onGuidedStart={clearTrendPractice} />
      )}
      {show.entry && <EntrySummary entry={entry} failed={entryFailed} fromRun={!!plan}
        elapsed={interval === "1d" ? candles?.session_elapsed ?? null : null} />}
      {oscLines.length > 0 && (
        <div className={`small chart-limit chart-osc-lines ${hot ? "error" : "muted"}`} role="status">
          {oscLines.map((t) => <p key={t} className="chart-osc">{hot && t.includes("과열") ? "⚠ " : ""}{t}</p>)}
        </div>
      )}
      {limited != null && <p className="muted small chart-limit chart-history-limit">야후 보관 한도로 {LABEL[interval]}봉은 최근 {limited}일만 제공됩니다.</p>}
      {maShown && maValues && drawn && (
        <div className="ma-legend" role="group" aria-label="이동평균선 켜고 끄기">
          {MA_PERIODS.map((n) => {
            const v = maValues[n][drawn.rows.length - 1];
            return (
              <button key={n} type="button" className={`ma-chip ma-${n}${maOn[n] ? " on" : ""}`} aria-pressed={maOn[n]} onClick={() => flipMa(n)}
                title={`${n}봉 단순 이동평균${drawn.intraday ? "(분봉은 같은 개수의 봉)" : ""} — 눌러 켜고 끄기`}>
                <span className="ma-sw" aria-hidden />MA{n} <b>{v != null ? price(v) : "—"}</b>
              </button>
            );
          })}
          {drawn.intraday && <span className="muted small">분봉은 같은 개수의 봉 기준</span>}
        </div>
      )}
      <div className={`chart-read-wrap${readOn ? " on" : ""}`}>
      <div className={`chart-and-fills${tableFills.length > 0 ? " has-fills" : ""}`}>
      {alertFrame && lineAlert && (failed || (candles && (!candles.bars.length || (drawn && Number.isFinite(alertAt) && alertBarIndex < 0)))) && (
        <p className="muted small" role="status">
          {(candles?.bars.length && !failed) ? "알림 시각의 " : ""}{LABEL[interval]}봉 공급을 확인할 수 없습니다.{" "}
          <a href={lineAlert.fallbackHref}>{lineAlert.fallbackLabel}으로 보기</a>
        </p>
      )}
      {failed ? (
        !alertFrame && <p className="muted small">시세를 불러오지 못했습니다.</p>
      ) : candles && candles.bars.length === 0 ? (
        !alertFrame && <p className="muted small">표시할 봉이 없습니다.</p>
      ) : (
        <div
          ref={box}
          tabIndex={-1}
          className={`price-chart-box ${drawingActive ? "chart-drawing-capture " : ""}${rsiOn || stochOn ? "with-rsi" : ""}${rsiOn && stochOn ? " with-osc2" : ""}`}
          role="img"
          aria-label={`${ticker} ${LABEL[interval]}봉 가격 차트${rsiOn ? "와 RSI" : ""}${stochOn ? " · 스토캐스틱" : ""}${drawn ? `, 마지막 종가 ${price(drawn.lastClose)}` : ""}`}
          aria-describedby={hasLevels && show.levels ? legendId : undefined}
        >
          {!candles && <p className="muted small">불러오는 중…</p>}
          <div ref={ohlc} className="chart-ohlc small" aria-hidden />
          {weeklyRead && <NqWeeklyOversoldMarkers drawn={drawn} markers={nqMarkerPoints}
            selected={nqSelected} disabled={drawingActive} onSelect={pickNqMarker} />}
          {markPos.map(({ n, x, y }) => {
            const m = readMarks.find((r) => r.n === n);
            if (!m) return null;
            return (
              <button key={n} type="button" className={`read-mark read-${m.side}${readPick === n ? " on" : readPick != null ? " dim" : ""}`}
                style={{ left: x, top: y }} aria-pressed={readPick === n} title={`${m.level.name} ${price(m.level.price)}`}
                aria-label={`${MARKS[n]} ${m.level.name} ${price(m.level.price)}`} onClick={() => pickMark(readPick === n ? null : n, "chart")}>
                {MARKS[n]}
              </button>
            );
          })}
          {drawn && (Object.keys(paneTops) as PaneId[]).map((id) => (
            <PaneTag key={id} id={id} top={paneTops[id] as number} rows={drawn.rows} open={paneHelp === id}
              bottomPane={id === "stoch" || (id === "rsi" && paneTops.stoch == null)}
              elapsed={interval === "1d" ? candles?.session_elapsed ?? null : null}
              onHelp={() => setPaneHelp((cur) => (cur === id ? null : id))} />
          ))}
          {hover && (
            <div className="sr-tip" style={tipPosition(hover, box.current)}>
              {hover.type === "sr" ? (
                <>
                  <strong>{hover.level.kind === "support" ? "지지" : "저항"} {price(hover.level.price)}</strong>{" "}
                  <span className="muted">{TF_LABEL[hover.level.timeframe] ?? hover.level.timeframe} · 강도 {hover.level.strength}</span>
                  <div>{hover.level.basis}</div>
                  {hover.level.zone && (
                    <div>
                      구역 {price(hover.level.zone[0])} ~ {price(hover.level.zone[1])}
                      {hover.level.touches ? ` · 과거 ${hover.level.touches}번 중 ${hover.level.held}번 ${hover.level.kind === "support" ? "반등" : "저지"}` : " · 반응 기록 없음"}
                    </div>
                  )}
                  {hover.level.buy_zone && (
                    <div className={hover.level.buy_zone.ok ? undefined : "muted"}>
                      저가매수 구간 {price(hover.level.buy_zone.lo)} ~ {price(hover.level.buy_zone.hi)} · 손절 {price(hover.level.buy_zone.stop)}(구역 하단 밖)
                      {hover.level.buy_zone.target != null && ` · 첫 목표 ${price(hover.level.buy_zone.target)}`}
                      {hover.level.buy_zone.rr != null && ` · 손익비 ${hover.level.buy_zone.rr}`}
                      {` · 표본 ${hover.level.buy_zone.n}`}
                      {hover.level.buy_zone.why.length > 0 && ` · ${hover.level.buy_zone.why.join(" · ")}`}
                      {hover.level.buy_zone.note && ` — ${hover.level.buy_zone.note}`}
                    </div>
                  )}
                </>
              ) : hover.type === "vp" ? (
                <>
                  <strong>매물대 POC {price(hover.vp.poc)}</strong>{" "}
                  <span className="muted">가장 많이 거래된 가격 · 최근 {hover.vp.bars}봉{hover.vp.interval ? `(${tfLabel(hover.vp.interval)})` : ""}</span>
                  <div>거래량 70% 구간(가치 영역) {price(hover.vp.value_area.low)} ~ {price(hover.vp.value_area.high)}</div>
                  {hover.vp.nodes.some((n) => n.kind === "thick") && (
                    <div>두꺼운 매물대 {hover.vp.nodes.filter((n) => n.kind === "thick").map((n) => price(n.price)).join(" · ")}</div>
                  )}
                </>
              ) : hover.type === "trend" ? (
                <>
                  <strong>{hover.line.scale ? `${SCALE_KO[hover.line.scale]} ` : ""}{TREND_NAME[hover.line.kind]} {price(hover.here)}</strong>{" "}
                  <span className="muted">{tfLabel(hover.line.timeframe)} · 터치 {hover.line.touches.length}회</span>
                  <div>
                    {when} 선 {price(hover.line.price_now)} · 가격은 선에서 {signed(hover.line.distance_atr)} ATR · {hover.line.status ? STATUS_KO[hover.line.status] : TREND_STATE[hover.line.state]}
                  </div>
                  {hover.line.scenarios && <div className="muted">눌러서 돌파 · 거절 시나리오 보기</div>}
                </>
              ) : (
                <>
                  <strong>피보나치 {hover.level.ratio} {price(hover.level.price)}</strong>{" "}
                  <span className="muted">{hover.fib.direction === "up" ? "상승" : "하락"} {price(hover.fib.from.price)} → {price(hover.fib.to.price)} 되돌림</span>
                  {hover.level.confluence && <div>지지 · 저항 {price(hover.level.confluence.price)}(강도 {hover.level.confluence.strength})와 겹침</div>}
                </>
              )}
            </div>
          )}
        </div>
      )}
      {tableFills.length > 0 && <FillsTable fills={tableFills} picked={pickedFill} onPick={pickFill} />}
      </div>
      {readOn && (
        <ChartReadPanel read={chartRead} failed={readFailed} frame={readFrame} interval={interval}
          onInterval={(tf) => setBarInterval(tf as Interval)} marks={readMarks} picked={readPick} onPick={(n) => pickMark(n, "panel")}
          beginner={readPrefs.beginner} applied={beginner} onBeginner={(b) => pickRead({ beginner: b })} idPrefix={readId}
          open={readExpanded} onToggle={setReadExpanded} selectedAccumulation={selectedAccumulation}
          trendLine={trendObservation ? `${interval !== "1d" ? "일봉 " : ""}${trendSummaryLine(trendObservation)}` : null}
          trendFollow={trendObservation ? (
            <TrendFollowPanel observation={trendObservation} interval={interval} intervalKo={TF_KO[interval] ?? interval}
              focus={{
                available: (key) => trendTargets.has(key),
                coverage: (key) => {
                  const t = trendTargets.get(key);
                  return t ? { shown: t.target.anchors.length, total: t.total } : null;
                },
                active: trendActive,
                onPick: pickTrendFollow,
                canPractice: (id) => trendPractices.has(id),
                onPractice: (id) => {
                  const practice = trendPractices.get(id);
                  if (practice) setTrendPractice({ key: `${id}:${Date.now()}`, ticker, interval, practice });
                },
              }} />
          ) : undefined}
          dailyResistance={dailyObservation ? (
            <DailyResistancePanel observation={dailyObservation}
              focus={dailyEvidence ? { available: dailyTarget !== null, active: dailyActive, onToggle: toggleDailyResistance } : undefined} />
          ) : dailyRead && isDailyResistanceExample(ticker) && (readFailed || dailyResponse) ? (
            <p className="muted small" role="status">일봉 저항 반응 자료를 받지 못했어요. 차트 읽기를 다시 확인해 주세요.</p>
          ) : undefined}
          weeklyDrawdown={weeklyRead && (readFailed || sameTicker(ticker, chartRead?.ticker)) ? (
            <WeeklyDrawdownGuide observation={weeklyObservation ?? {
              status: "unavailable", reason: readFailed ? "차트 읽기 자료를 다시 받아야 합니다." : null,
            }} overlay={weeklyLines.length ? { enabled: weeklyOverlay, onChange: setWeeklyOverlay } : undefined} />
          ) : undefined}
          weeklyOversold={weeklyRead && <NqWeeklyOversoldPanel state={nqOversold}
            markersOn={nqMarkersOn} onMarkers={setNqMarkersOn} selectedWeek={nqSelected} onSelectWeek={setNqPicked} detailId={nqDetailId} />}
          accumulation={chartRead && (
            <AccumulationPanel read={chartRead} selected={selectedAccumulation} onSelect={(view) => {
              selectAccumulationView(view);
              const target = chartRead.accumulation?.[view];
              if (target && target.error === undefined) setBarInterval(target.timeframe);
            }} />
          )} />
      )}
      </div>
      {plan && hasLevels && show.levels && (
        <p id={legendId} className="muted small price-chart-legend">
          <span className="lg lg-entry" /> 진입 {price(plan.entry_price)} · <span className="lg lg-stop" /> 손절 {price(plan.stop_loss)} ·{" "}
          <span className="lg lg-target" /> 목표 {price(plan.price_target)}
          {outOfRange && " · 현재가와 너무 먼 선은 축 범위에서 뺐습니다"}
          {stopWarn && (
            <span className="stop-warn">
              {" "}· 구역 안 손절 — 지지 {price(stopWarn.level.zone![0])}~{price(stopWarn.level.zone![1])} 안이라 꼬리에 털릴 수 있음, 제안 손절 {price(stopWarn.suggest)}
            </span>
          )}
        </p>
      )}
      {show.proj && (
        <p className="muted small proj-note" aria-live="polite">
          {!projFor ? "예상도는 일봉 · 1시간봉 · 5분봉에서만 그립니다."
            : projFailed ? "예상도를 계산하지 못했습니다."
              : !proj ? "예상도 계산 중…"
                : proj.timeframe !== interval ? `예상도는 ${proj.timeframe} 봉으로 계산되어 이 주기 차트에는 그리지 않습니다.`
                  : (
                    <>
                      <strong>예상도</strong>{" "}
                      {proj.note_ko}{" "}
                      <span>({proj.note_source === "ai" ? "AI 설명 · 숫자는 데스크 계산" : proj.note_pending ? "데스크 계산 · AI 설명 준비 중" : "데스크 계산"})</span>
                      {proj.calibration?.coverage68_valid != null && (
                        <> · 과거 검증 68% 범위 적중 {proj.calibration.coverage68_valid}%{proj.calibration.n ? `(n ${proj.calibration.n.toLocaleString()})` : ""}</>
                      )}
                      {" · "}<strong>예측이 아니라 확률 범위 · 시나리오입니다.</strong>
                    </>
                  )}
        </p>
      )}
      {outlook && <OutlookSummary outlook={outlook} period={outlookPeriod} on={outlookPrefs.on} onPick={pickOutlook} daily={interval === "1d"} outside={outlookOutside} far={outlookFar} />}
      {/* #531 추세선 범례 — 짧은 · 중간 · 긴 · 지지 · 저항 켜고 끄기(이 브라우저에 기억), 선을 누르면 시나리오 */}
      {show.trend && allTrends.length > 0 && (
        <div className="trend-legend small" role="group" aria-label="추세선 켜고 끄기">
          <span className="muted">추세선</span>
          {allTrends.some((t) => t.scale) && (["short", "mid", "long"] as const).map((k) => (
            <button key={k} type="button" className={`chip${trendFilter[k] ? " chip-on" : ""}`} aria-pressed={trendFilter[k]}
              onClick={() => setTrendFilter({ ...trendFilter, [k]: !trendFilter[k] })}>
              <i className={`tl-sw tl-sw-${k}`} aria-hidden="true" />{SCALE_KO[k]}
            </button>
          ))}
          {(["support", "resistance"] as const).map((k) => (
            <button key={k} type="button" className={`chip${trendFilter[k] ? " chip-on" : ""}`} aria-pressed={trendFilter[k]}
              onClick={() => setTrendFilter({ ...trendFilter, [k]: !trendFilter[k] })}>
              <i className={`tl-sw tl-sw-${k}`} aria-hidden="true" />{KIND_KO[k]}
            </button>
          ))}
          {Object.values(trendFilter).some((v) => !v) && <button type="button" className="link small" onClick={() => setTrendFilter(ALL_ON)}>모두 켜기</button>}
          {/* 선 바로 고르기 — 축 밖에 있는 먼 선 · 키보드로도 카드를 열게 */}
          {trendLines.some((t) => t.scenarios) && (
            <span className="trend-pick-row" role="group" aria-label="선 고르기">
              {trendLines.filter((t) => t.scenarios).map((t) => (
                <button key={trendKey(t)} type="button" className={`chip chip-small trend-pick-${t.kind}${trendKey(t) === pickedId ? " chip-on" : ""}`}
                  aria-pressed={trendKey(t) === pickedId} onClick={() => pickTrend(trendKey(t) === pickedId ? null : t)}>
                  {trendLabel(t)}{t.status === "far" ? " (멀리)" : ""}
                </button>
              ))}
            </span>
          )}
          <span className="muted">
            {trendLines.length}개{allTrends.length > trendLines.length ? ` (꺼 둔 ${allTrends.length - trendLines.length}개)` : ""}
            {trendLines.some((t) => t.scenarios) ? " · 선을 누르면 돌파 · 거절 시나리오, Esc 로 닫기" : ""}
            {trendLines.some((t) => t.status === "far") ? " · 점선은 지금가에서 먼 선" : ""}
          </span>
        </div>
      )}
      {!onTrendPick && pickedLine && <TrendLineCard line={pickedLine} when={when} onClose={() => pickTrend(null)} />}
      {gapPick && gapRep && <GapOddsCard rep={gapRep} gap={gapPick} onClose={closeGap} />}
      {linePick && lines && <ChannelLineCard rep={lines} pick={linePick} onClose={closeLine} />}
      {/* #1217 굵은 긴 추세선은 비율(로그 가격) 기준 직선 — 일봉의 일반 눈금에서는 휘어 보여 따로 그린 선처럼 읽혔다 */}
      {show.long && interval === "1d" && drawn?.interval === "1d" && (lines?.long_lines?.length ?? 0) > 0 && (
        <p className="muted small long-line-note">
          굵은 장기 지지 · 저항선은 몇 달 · 몇 년을 같은 비율(%)로 이은 선이라 일반 가격 눈금에서는 살짝 휘어 보여요(로그 눈금이면 직선).
        </p>
      )}
      {lists && (show.chan || show.ltrend) && !isLineTf(interval) && (
        <p className="muted small">평행 채널 · 짧은 추세선은 5분 · 15분 · 1시간 · 4시간 · 일봉 차트에서 보여요.</p>
      )}
      {lists && wantLines && lines && lines.timeframe === interval && (
        <LineList lines={lines} chan={show.chan} ltrend={show.ltrend} onPick={setLinePick} />
      )}
      {((show.fills && fills.length > 0) || rsiOn || stochOn || (drawn && LOG_SCALE.has(interval))) && (
        <p className="muted small price-chart-legend">
          {[
            show.fills && fills.length > 0 ? `내 체결 ${fills.length}건` : null,
            rsiOn ? "RSI 70 이상 과열 · 30 이하 과매도" : null,
            stochOn ? "스토캐스틱 80 이상 과열 · 20 이하 침체(실선 %K · 점선 %D)" : null,
            show.osc && osc && !LOG_SCALE.has(interval) && !["5m", "15m", "30m", "60m", "240m"].includes(interval)
              ? "점 = 과거 RSI 과열(위) · 침체(아래)와 그 뒤 20봉 등락" : null,
            drawn && LOG_SCALE.has(interval) ? "가격축은 로그 눈금" : null,
          ].filter(Boolean).join(" · ")}
        </p>
      )}
      {show.vp && srSource && !vp && (
        <p className="muted small price-chart-legend">
          {srSource.volume_profile_error
            ? "매물대를 계산하지 못했습니다."
            : mode === "plan" && srSource.volume_profile === undefined
              ? "매물대: 이 분석에는 기록이 없습니다 — 표시 메뉴의 \"지금\" 기준으로 보세요."
              : "매물대: 거래량이 없는 종목(지수 등)은 그리지 않습니다."}
        </p>
      )}
      {vp && (
        <p className="muted small price-chart-legend">
          매물대(오른쪽 막대) · <span className="lg lg-poc" /> POC {price(vp.poc)} · 가치 영역 {price(vp.value_area.low)} ~ {price(vp.value_area.high)} · 강조 막대는 두꺼운 매물대
        </p>
      )}
      {wantSr && srFailed && mode === "now" ? (
        <p className="muted small">지지 · 저항 · 추세선을 계산하지 못했습니다.</p>
      ) : wantSr && mode === "now" && !nowSr ? (
        <p className="muted small">지지 · 저항 · 추세선 계산 중…</p>
      ) : null}
      {lists && srSource && (show.sr || show.trend || show.pattern || !!fib) && (
        <details className="level-list">
          <summary>레벨 목록 <span className="muted small">지지 · 저항 · 추세선{fib ? " · 피보나치" : ""}</span></summary>
      {show.sr && (
        sr.length > 0 ? (
          <>
            <ul className="sr-list" aria-label="지지 · 저항 구역">
              {sr.map((lv) => (
                <li key={`${lv.kind}-${lv.price}`} className={`sr-${lv.kind}`}>
                  <span className="sr-kind">{lv.kind === "support" ? "지지" : "저항"}</span>
                  <strong className="num">{price(lv.price)}</strong>
                  <span className="muted small">{TF_LABEL[lv.timeframe]} · 강도 {lv.strength}</span>
                  <span className="small">{lv.basis}</span>
                </li>
              ))}
            </ul>
            <p className="muted small sr-note">{srNote(mode, srSource)}</p>
          </>
        ) : null
      )}
      {show.trend && (
        trendLines.length > 0 ? (
          <ul className="sr-list trend-list" aria-label="추세선">
            {trendLines.map((t) => (
              <li key={trendKey(t)} className={`sr-${t.kind} trend-${t.state}${trendKey(t) === pickedId ? " trend-picked" : ""}`}>
                <span className="sr-kind">{t.scale ? `${SCALE_KO[t.scale]} ` : ""}{t.kind === "support" ? "지지" : "저항"}</span>
                <strong className="num">{price(t.price_now)}</strong>
                <span className="muted small">{tfLabel(t.timeframe)} · 터치 {t.touches.length}회</span>
                <span className="small">
                  {TREND_NAME[t.kind]} · {kstDay(t.anchors[0].at)}부터 · {when} 가격 {signed(t.distance_atr)} ATR ·{" "}
                  <strong className="trend-state">{t.status ? STATUS_KO[t.status] : TREND_STATE[t.state]}</strong>
                  {t.distance_pct != null && <> · {mode === "plan" ? "그때 가격" : "지금가"} 대비 {t.distance_pct > 0 ? "+" : ""}{t.distance_pct}%</>}
                </span>
                {t.scenarios && <button type="button" className="link small" onClick={() => pickTrend(trendKey(t) === pickedId ? null : t)}>{trendKey(t) === pickedId ? "닫기" : "시나리오"}</button>}
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted small">
            {srSource.trend_error
              ? "추세선을 계산하지 못했습니다."
              : srSource.trendlines === undefined
                ? "이 분석에는 추세선 기록이 없습니다 — '지금' 기준으로 보세요."
                : "조건(터치 3회 이상 · 종가 이탈 없음)을 채운 추세선이 없습니다."}
          </p>
        )
      )}
      {show.pattern && srSource && (
        patterns.length > 0 ? (
          <ul className="sr-list pattern-list" aria-label="삼각수렴 · 쐐기">
            {patterns.map((p) => (
              <li key={patternKey(p)} className={`pattern-${p.state}${patSel === patternKey(p) ? " pattern-picked" : ""}`}>
                <button type="button" className={`chip pattern-chip${patSel === patternKey(p) ? " chip-on" : ""}`} aria-pressed={patSel === patternKey(p)}
                  title="차트에 강조하고 돌파 예상 구간 · 목표를 그려요" onClick={() => setPatSel((cur) => (cur === patternKey(p) ? null : patternKey(p)))}>
                  {p.label}
                </button>
                <strong className="num">{price(p.upper.to.price)} / {price(p.lower.to.price)}</strong>
                <span className="muted small">
                  {tfLabel(p.timeframe)} · {PATTERN_STATE[p.state]}{p.state === "converging" ? ` · 정점 ${Math.round(p.apex.bars_ahead)}봉 뒤` : ""} · 폭 {p.width_pct}%
                </span>
                <span className="small">{patternRecord(p)}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted small">
            {srSource.patterns_error ? "삼각수렴을 계산하지 못했습니다."
              : srSource.patterns === undefined ? "이 분석에는 삼각수렴 기록이 없습니다 — '지금' 기준으로 보세요."
                : "지금 좁혀지는 삼각수렴 · 쐐기가 없습니다."}
          </p>
        )
      )}
      {show.pattern && picked && (
        <PatternCard p={picked} last={drawn ? drawn.rows[drawn.rows.length - 1].bar.close : null}
          sameTf={!!drawn && picked.timeframe === drawn.interval} onClose={() => setPatSel(null)} />
      )}
      {fib && (
        <p className="muted small fib-note">
          피보나치 되돌림 — {fib.direction === "up" ? "상승" : "하락"} {price(fib.from.price)}({kstDay(fib.from.at)}) → {price(fib.to.price)}({kstDay(fib.to.at)}):{" "}
          {fib.levels.filter((lv) => lv.ratio > 0 && lv.ratio < 1).map((lv) => `${lv.ratio} ${price(lv.price)}${lv.confluence ? "(지지 · 저항과 겹침)" : ""}`).join(" · ")}
        </p>
      )}
      {(show.trend || show.fib) && (trendLines.length > 0 || fib) && (
        <p className="muted small sr-note">추세선은 로그 가격에서 직선, 번호는 선에 닿은 저점 · 고점 순서. 가격 기록의 계산이지 예측이 아닙니다.</p>
      )}
        </details>
      )}
    </section>
  );
}
