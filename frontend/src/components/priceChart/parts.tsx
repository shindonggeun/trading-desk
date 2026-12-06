import { price } from "../../format";
import { PANE_TEXT, type PaneId, shortVolume } from "../chartIndicators";
import { type LinePick } from "../ChannelLineCard";
import { channelTitle, TF_KO, TREND_STATE_KO, CHANNEL_STATE_KO, trendTitle } from "../../channelLines";
import type { LinesReport } from "../../types";
import type { OutlookPeriodId, RunOutlook } from "../../types";
import { directionLabel, OUTLOOK_PERIODS } from "../chartOutlook";
import { Row } from "./model";

/** #438 전망 한 줄 요약 · 보기 토글 · 1주/1개월 — "1개월 상승 · 강세 44% · 68% 범위 168~198 · 171 아래면 무효" */
export function OutlookSummary({ outlook, period, on, onPick, daily, outside, far }: {
  outlook: RunOutlook; period: OutlookPeriodId; on: boolean; onPick: (p: { on?: boolean; period?: OutlookPeriodId }) => void; daily: boolean;
  /** 분석일이 받아 온 일봉보다 앞 — 원뿔을 그리지 않았다 */
  outside: boolean;
  /** #560 전망 기준가가 차트 가격과 많이 다르다 — 원뿔을 그리지 않았다 */
  far: boolean;
}) {
  const p = outlook.periods[period];
  const d = outlook.decision;
  const path = d.scenario ? outlook.paths.find((x) => x.name === d.scenario) : undefined;
  const likeliest = outlook.paths.find((x) => x.name === d.likeliest);
  return (
    <div className="outlook-note">
      <div className="outlook-tools" role="group" aria-label="방향 전망">
        <button type="button" className={`chip ${on ? "chip-on" : ""}`} aria-pressed={on} onClick={() => onPick({ on: !on })}>전망 보기</button>
        {OUTLOOK_PERIODS.filter((x) => outlook.periods[x.id]).map((x) => (
          <button key={x.id} type="button" className={`chip ${period === x.id ? "chip-on" : ""}`} aria-pressed={period === x.id}
            disabled={!on} onClick={() => onPick({ period: x.id })}>{x.label}</button>
        ))}
      </div>
      {on && (
        <p className="muted small">
          <strong>{p?.label ?? period} {directionLabel(outlook)}</strong>
          {path && <> · {path.label} {Math.round(path.prob * 100)}%</>}
          {!path && <> · 이 방향의 경로 없음</>}
          {d.agrees !== true && likeliest && <> (예상도에서 가장 큰 경로는 {likeliest.label} {Math.round(likeliest.prob * 100)}%)</>}
          {p && <> · 68% 범위 {price(p.band68[0])}~{price(p.band68[1])}({p.due.slice(5).replace("-", ".")}까지)</>}
          {outlook.invalidation != null && <> · {price(outlook.invalidation)} {d.bias === "short" ? "위" : "아래"}면 무효</>}
          {d.reason && <> — {d.reason}</>}
          {!daily && <> · 원뿔은 일봉 차트에서 그립니다</>}
          {daily && outside && <> · 분석일이 차트 범위보다 앞이라 원뿔은 그리지 않았습니다</>}
          {daily && far && <> · 전망 기준가({price(outlook.price)})가 차트 가격과 많이 달라(분할 · 다른 기준 가격) 원뿔은 그리지 않았습니다</>}
          {" · "}<strong>{outlook.disclaimer}</strong>
        </p>
      )}
    </div>
  );
}

/** #550 보조 칸 왼쪽 위 이름표 — 이름 + 지금 값 + 한 줄 뜻(좁은 화면은 짧게), ⓘ 로 쉬운 설명 몇 줄 */
export function PaneTag({ id, top, rows, open, onHelp, bottomPane = false, elapsed = null }: {
  id: PaneId; top: number; rows: Row[]; open: boolean; onHelp: () => void;
  /** #560 맨 아래 칸 — 왼쪽 아래 TradingView 로고(라이선스 표기)를 비켜 오른쪽으로 민다 */
  bottomPane?: boolean;
  /** #559 일봉의 마지막 봉이 진행 중이면 그 장의 경과 비율(0~1, 서버 session_progress) */
  elapsed?: number | null;
}) {
  const t = PANE_TEXT[id];
  const last = rows[rows.length - 1]?.bar;
  let value = "";
  if (id === "vol" && last) {
    const recent = rows.slice(-21, -1).map((r) => r.bar.volume).filter((v) => v > 0);
    const avg = recent.length ? recent.reduce((a, b) => a + b, 0) / recent.length : 0;
    // #559 진행 중인 오늘 봉은 하루 평균과 그대로 견주지 않는다 — 장 전 · 초반은 판정 안 함, 이후엔 경과 비율로 환산
    // (기준은 서버 setup_filter.VOL_MIN_ELAPSED 와 같은 0.15)
    if (elapsed != null && elapsed < 0.15) value = `${shortVolume(last.volume)} (오늘 진행 중 · 집계 중)`;
    else if (elapsed != null) value = `${shortVolume(last.volume)}${avg > 0 ? ` (오늘 진행 중 · 하루치 환산 평소의 ${(last.volume / elapsed / avg).toFixed(1)}배)` : " (오늘 진행 중)"}`;
    else value = `${shortVolume(last.volume)}${avg > 0 ? ` (평소의 ${(last.volume / avg).toFixed(1)}배)` : ""}`;
  } else if (id === "rsi" && last?.rsi != null) {
    value = last.rsi.toFixed(1);
  } else if (id === "stoch" && last?.stoch_k != null) {
    value = `${last.stoch_k.toFixed(0)}${last.stoch_d != null ? ` / ${last.stoch_d.toFixed(0)}` : ""}`;
  }
  return (
    <div className={`pane-tag pane-tag-${id}${bottomPane ? " pane-tag-last" : ""}`} style={{ top: top + 3 }}>
      <span className="pane-tag-line">
        {/* #560 글은 한 줄로 — 넘치면 말줄임(ⓘ 는 늘 보이게 밖에) */}
        <span className="pane-tag-txt">
          <b>{t.name}</b>{value && <span className="pane-tag-v"> {value}</span>}
          <span className="pane-tag-long"> — {t.long}</span>
          <span className="pane-tag-short"> · {t.short}</span>
        </span>
        <button type="button" className="pane-tag-i" aria-expanded={open} aria-label={`${t.name} 설명`} onClick={onHelp}>ⓘ</button>
      </span>
      {open && (
        <div className="pane-help small" role="note">
          {t.help.map((line) => <p key={line}>{line}</p>)}
        </div>
      )}
    </div>
  );
}

/** #612 차트 아래 채널 · 짧은 추세선 목록 — 얇은 선을 누르기 어려운 좁은 화면에서도 이름을 눌러 설명을 연다 */
export function LineList({ lines, chan, ltrend, onPick }: { lines: LinesReport; chan: boolean; ltrend: boolean; onPick: (p: LinePick) => void }) {
  const chans = chan ? lines.channels.slice(0, 2) : [];
  const trends = ltrend ? lines.trendlines : [];
  return (
    <div className="line-list">
      {chans.length + trends.length === 0 ? (
        <p className="muted small">이 {TF_KO[lines.timeframe] ?? "주기"}에서 찾은 채널 · 추세선이 없어요.</p>
      ) : (
        <ul className="sr-list" aria-label="평행 채널 · 짧은 추세선">
          {chans.map((c) => (
            <li key={c.id}>
              <button type="button" className="link" onClick={() => onPick({ kind: "channel", id: c.id })}>{channelTitle(c)}</button>{" "}
              <span className="muted small">{CHANNEL_STATE_KO[c.state]} · 하단 {price(c.lower.end.price)} · 상단 {price(c.upper.end.price)}</span>
            </li>
          ))}
          {trends.map((t) => (
            <li key={t.id}>
              <button type="button" className="link" onClick={() => onPick({ kind: "trend", id: t.id })}>{trendTitle(t)}</button>{" "}
              <span className="muted small">{TREND_STATE_KO[t.state]} · {price(t.end.price)}</span>
            </li>
          ))}
        </ul>
      )}
      <p className="muted small">
        굵은 선 = 채널 하단 · 얇은 선 = 상단 · 점선 = 폭 한 칸 바깥 · 주황 = 짧은 추세선(▼▲ 이탈). 선이나 이름을 누르면 설명이 떠요. {lines.note}
        {lines.fake ? " (API 전이라 화면 확인용 가짜)" : ""}
      </p>
    </div>
  );
}

