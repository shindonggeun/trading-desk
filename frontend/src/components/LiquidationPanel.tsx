import "../styles/screens/components_LiquidationPanel.css";
import { useState } from "react";
import { api, ApiError } from "../api";
import { time } from "../format";
import {
  DEFAULT_WINDOW, failureText, gapWarning, isLiqWindow, LIQ_WINDOWS, type LiqView, type LiqWindow, noCoverageSource,
  noCoverageText, pctText, ratioSentence, readLiquidations, sourceLine, usdShort, WINDOW_KO,
} from "../liquidations";
import { usePoll } from "../poll";

// #1269 비트코인 강제 청산 카드 4개(총 청산 · 롱 청산 · 숏 청산 · 롱/숏 비중) — 공포지수 띠 아래, 화면에 보일 때 받는다(부모가 WhenVisible).
// 롱 청산 = 초록, 숏 청산 = 빨강(토스증권 화면과 같은 뜻). 이 앱의 시세 등락색(빨강 오름 · 파랑 내림)과 다르므로 범례를 둔다.
// #1322 모든 거래소가 창 전체 수집 끊김이면 $0 카드 대신 "집계할 수 없음" 사유를, 일부만 끊겼으면 어느 거래소인지 밝힌다.

const REFRESH_MS = 60_000;
const WINDOW_KEY = "desk.liquidations.window";

function loadWindow(): LiqWindow {
  try {
    const v = window.localStorage.getItem(WINDOW_KEY);
    return isLiqWindow(v) ? v : DEFAULT_WINDOW;
  } catch {
    return DEFAULT_WINDOW;
  }
}

function saveWindow(w: LiqWindow) {
  try {
    window.localStorage.setItem(WINDOW_KEY, w);
  } catch {
    /* 기억하지 못해도 화면은 돈다 */
  }
}

export default function LiquidationPanel() {
  const [win, setWin] = useState<LiqWindow>(loadWindow);
  const { data, error, failing } = usePoll(`crypto-liquidations:${win}`, () => api.cryptoLiquidations(win), REFRESH_MS);
  const view = data === undefined ? undefined : readLiquidations(data, win);
  const status = error instanceof ApiError ? error.status : null;
  const fail = error ? failureText(status, error instanceof Error ? error.message : null) : null;

  const pick = (w: LiqWindow) => { setWin(w); saveWindow(w); };

  return (
    <section className="liq" aria-labelledby="liq-title" data-window={win}>
      <div className="liq-head">
        <h3 id="liq-title" className="liq-title">비트코인 청산</h3>
        <div className="chips liq-windows" role="group" aria-label="청산 집계 구간">
          {LIQ_WINDOWS.map((w) => (
            <button key={w} type="button" className={`chip${w === win ? " chip-on" : ""}`} aria-pressed={w === win}
              onClick={() => pick(w)}>
              {w}
            </button>
          ))}
        </div>
      </div>
      {view?.noCoverage ? <LiqNoCoverage v={view} win={win} /> : view ? <LiqCards v={view} win={win} /> : (
        <p className={`liq-empty muted small${fail?.pending ? " liq-pending" : ""}`} role="status">
          {fail ? fail.text : view === null ? "청산 응답의 모양을 읽지 못했습니다 — 서버 계약을 확인해 주세요." : "청산 집계를 불러오는 중…"}
        </p>
      )}
      {view && failing && fail && (
        <p className="liq-note muted small" role="status">최근 갱신 실패 — 앞서 받은 값입니다({fail.text})</p>
      )}
    </section>
  );
}

function asOfText(v: LiqView): string {
  return v.asOf ? ` · ${time(v.asOf)} 기준` : "";
}

/** 수집 기록이 창 전체에 없음 — 금액 · 비중을 그리지 않는다(0 으로 읽히지 않게) */
function LiqNoCoverage({ v, win }: { v: LiqView; win: LiqWindow }) {
  const t = noCoverageText(WINDOW_KO[win]);
  return (
    <>
      <div className="liq-nocov" role="status" data-liq="no-coverage">
        <span className="liq-nocov-tag">집계 불가</span>
        <p className="liq-nocov-title">{t.title}</p>
        <p className="liq-nocov-detail muted small">{t.detail}</p>
      </div>
      <p className="liq-source muted small">
        <span data-liq="source">{noCoverageSource(v.missing)}{asOfText(v)}</span>
      </p>
    </>
  );
}

function LiqCards({ v, win }: { v: LiqView; win: LiqWindow }) {
  const warn = gapWarning(v.gaps, v.windowMinutes);
  const longW = v.longPct ?? 0;
  const shortW = v.shortPct ?? 0;
  const empty = v.longPct == null;
  return (
    <>
      <div className="liq-grid">
        <div className="liq-card liq-total">
          <span className="liq-label">총 청산 <span className="muted">· 최근 {WINDOW_KO[win]}</span></span>
          <strong className="liq-value" data-liq="total">{usdShort(v.total)}</strong>
        </div>
        <div className="liq-card liq-long">
          <span className="liq-label"><i className="liq-dot" aria-hidden="true" />롱 청산</span>
          <strong className="liq-value" data-liq="long">{usdShort(v.long)}</strong>
          <span className="liq-hint muted">가격이 내릴 때 늘어남</span>
        </div>
        <div className="liq-card liq-short">
          <span className="liq-label"><i className="liq-dot" aria-hidden="true" />숏 청산</span>
          <strong className="liq-value" data-liq="short">{usdShort(v.short)}</strong>
          <span className="liq-hint muted">가격이 오를 때 늘어남</span>
        </div>
        <div className="liq-card liq-ratio">
          <span className="liq-label">롱/숏 청산 비중</span>
          <div className={`liq-bar${empty ? " liq-bar-empty" : ""}`} role="img"
            aria-label={empty ? "비중 없음" : `롱 ${pctText(v.longPct)}, 숏 ${pctText(v.shortPct)}`}>
            <span className="liq-bar-long" style={{ flexGrow: longW }} />
            <span className="liq-bar-short" style={{ flexGrow: shortW }} />
          </div>
          <span className="liq-ratio-nums">
            <span className="liq-long-text">롱 {pctText(v.longPct)}</span>
            <span className="liq-short-text">숏 {pctText(v.shortPct)}</span>
          </span>
          <span className="liq-sentence" data-liq="sentence">{ratioSentence(v)}</span>
        </div>
      </div>
      {warn && <p className="liq-warn small" role="status" data-liq="gap">{warn}</p>}
      <p className="liq-source muted small">
        <span className="liq-legend"><i className="liq-dot liq-dot-long" aria-hidden="true" />롱 청산
          <i className="liq-dot liq-dot-short" aria-hidden="true" />숏 청산 <span>(시세 등락색과 다름)</span></span>
        <span data-liq="source">{sourceLine(v.sources, v.missing)}{asOfText(v)}</span>
      </p>
    </>
  );
}
