import { useMemo, useState, type KeyboardEvent, type PointerEvent } from "react";
import { api } from "../api";
import { percent, tone } from "../format";
import { staleText, usePoll } from "../poll";
import { bars, changeReason, count, emptyText, linePath, reading, rollDays, signed, staleReason, xAt } from "../stockFutures";
import type { StockFuturesDay } from "../types";
import "./StockFuturesPanel.css";

const DAYS = 60;
const SHOWN = 20;
const POLL_MS = 30 * 60_000;   // 하루 한 번 바뀌는 마감 자료
const W = 320;
const H = 44;

type Series = {
  label: string;
  unit: string;
  kind: "line" | "bar" | "signed";
  of: (d: StockFuturesDay) => number | null;
  text: (v: number | null) => string;
};
/** 단위가 달라 한 축에 겹치지 않고, 같은 가로축으로 쌓는다 */
const SERIES: Series[] = [
  { label: "주가 종가", unit: "원", kind: "line", of: (d) => d.spot, text: count },
  { label: "미결제약정", unit: "계약", kind: "line", of: (d) => d.oi, text: count },
  { label: "미결제약정 증감", unit: "계약", kind: "signed", of: (d) => d.oi_change, text: signed },
  { label: "거래량", unit: "계약", kind: "bar", of: (d) => d.volume, text: count },
  { label: "베이시스", unit: "원", kind: "signed", of: (d) => d.basis, text: signed },
];
const withUnit = (s: Series, d: StockFuturesDay) => {
  const v = s.of(d);
  return v === null ? "값 없음" : `${s.text(v)}${s.unit}`;
};

function Plot({ series, days, at, rolls }: { series: Series; days: StockFuturesDay[]; at: number | null; rolls: number[] }) {
  const values = days.map(series.of);
  const shape = series.kind === "line" ? null : bars(values, W, H);
  return (
    <svg className="sfp-plot" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden="true">
      {rolls.map((i) => <line key={i} className="sfp-roll" x1={xAt(i, days.length, W)} x2={xAt(i, days.length, W)} y1="0" y2={H} />)}
      {at !== null && <line className="sfp-cross" x1={xAt(at, days.length, W)} x2={xAt(at, days.length, W)} y1="0" y2={H} />}
      {shape ? (
        <>
          <line className="sfp-zero" x1="0" x2={W} y1={shape.zero} y2={shape.zero} />
          {shape.bars.map((b) => (
            <rect key={b.i} x={b.x} y={b.y} width={b.width} height={b.height}
              className={series.kind === "signed" ? `sfp-${tone(b.value)}` : "sfp-bar"} />
          ))}
        </>
      ) : <path className="sfp-line" d={linePath(values, W, H)} />}
    </svg>
  );
}

/** 작은 차트 다섯 개. 가리키거나(마우스 · 터치) ← → 로 고른 날의 값을 제목 줄에 적는다. 고르지 않으면 가장 최근 날 */
function Charts({ items }: { items: StockFuturesDay[] }) {
  const days = useMemo(() => [...items].reverse(), [items]);
  const rolls = useMemo(() => rollDays(days), [days]);
  const [picked, setPicked] = useState<string | null>(null);
  const found = picked === null ? -1 : days.findIndex((d) => d.date === picked);
  const last = days.length - 1;
  const i = found < 0 ? last : found;
  const day = days[i];
  const point = (e: PointerEvent<HTMLDivElement>) => {
    const { left, width } = e.currentTarget.getBoundingClientRect();
    setPicked(days[Math.max(0, Math.min(last, Math.floor(((e.clientX - left) / width) * days.length)))].date);
  };
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const to = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: last }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    setPicked(days[Math.max(0, Math.min(last, to))].date);
  };
  return (
    <>
      <div className="sfp-charts" role="slider" tabIndex={0} aria-label="선물 추이에서 날짜 고르기"
        aria-valuemin={0} aria-valuemax={last} aria-valuenow={i}
        aria-valuetext={`${day.date} ${SERIES.map((s) => `${s.label} ${withUnit(s, day)}`).join(", ")}`}
        onPointerMove={point} onPointerDown={point} onPointerLeave={(e) => { if (e.pointerType === "mouse") setPicked(null); }}
        onPointerCancel={() => setPicked(null)} onKeyDown={onKey} onBlur={() => setPicked(null)}>
        <p className="sfp-day small muted">{day.date}{found < 0 && " (가장 최근)"}</p>
        {SERIES.map((s) => (
          <div key={s.label} className="sfp-row">
            <p className="sfp-cap small"><span className="muted">{s.label}</span>{" "}
              <b className={`num ${s.kind === "signed" ? tone(s.of(day)) : ""}`}>{withUnit(s, day)}</b></p>
            {days.some((d) => s.of(d) !== null) && <Plot series={s} days={days} at={found < 0 ? null : i} rolls={rolls} />}
          </div>
        ))}
        <p className="krs-axis small muted"><span>{days[0].date.slice(5)}</span><span>{days[last].date.slice(5)}</span></p>
      </div>
      {rolls.length > 0 && (
        <p className="krs-foot small muted">세로 점선은 최근월물이 바뀐 날입니다. 만기로 빠진 계약만큼 미결제약정 합계가 줄 수 있으니 쌓임과 줄어듦은 증감으로 보세요.</p>
      )}
    </>
  );
}

function Table({ items }: { items: StockFuturesDay[] }) {
  const [all, setAll] = useState(false);
  return (
    <>
      <div className="krs-table-wrap">
        <table className="krs-table" aria-label="일별 주식선물">
          <thead>
            <tr>
              <th scope="col">날짜</th><th scope="col">주가</th><th scope="col">증감<span className="sfp-sub">미결제약정</span></th>
              <th scope="col">거래량</th><th scope="col">베이시스</th>
            </tr>
          </thead>
          <tbody>
            {(all ? items : items.slice(0, SHOWN)).map((d) => (
              <tr key={d.date}>
                <th scope="row" className="num">{d.date.slice(5)}
                  {d.adjusted && <span className="krs-tag" title="분할 등으로 계약이 조정돼 전날과 비교하지 않습니다">조정</span>}</th>
                <td className="num">{count(d.spot)}</td>
                <td className="num">
                  {d.oi_change === null ? <span className="muted">— {changeReason(d.change_reason)}</span>
                    : <span className={tone(d.oi_change)}>{signed(d.oi_change)}</span>}
                  <span className="krs-sub muted">{count(d.oi)}</span>
                </td>
                <td className="num">{count(d.volume)}</td>
                <td className="num">
                  <span className={tone(d.basis)}>{signed(d.basis)}</span>
                  {d.basis_pct !== null && <span className="krs-sub muted">{percent(d.basis_pct)}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {items.length > SHOWN && (
        <button type="button" className="secondary sfp-more" aria-expanded={all} onClick={() => setAll((v) => !v)}>
          {all ? `최근 ${SHOWN}일만 보기` : `${items.length}일 모두 보기`}
        </button>
      )}
    </>
  );
}

/** #1454 선물: 이 종목의 주식선물 미결제약정 · 증감 · 거래량 · 최근월물 베이시스(#1452). 탭을 열 때만 그려지고, 그때 묻는다 */
export default function StockFuturesPanel({ ticker }: { ticker: string }) {
  const poll = usePoll(`stock-futures:${ticker}`, () => api.stockFutures(ticker, DAYS), POLL_MS);
  const r = poll.data;
  if (!r) {
    return (
      <div className="krs-panel">
        <p className="krs-empty muted" role="status">
          {poll.failing ? "주식선물을 읽지 못했습니다 — 요청이 실패했습니다. 잠시 뒤 다시 시도합니다." : "불러오는 중…"}
        </p>
      </div>
    );
  }
  const empty = emptyText(r);
  const again = staleText(poll);
  const latest = r.items[0];
  return (
    <div className="krs-panel sfp">
      {r.as_of && (
        <p className="krs-panel-head small muted">
          {r.stale ? "지난 마감" : "전 영업일 마감"} · {r.as_of} · KRX{r.product && <> · {r.product}</>}
        </p>
      )}
      {r.as_of && r.stale && <p className="sfp-notice small" role="status">{r.expected} 마감 자료가 없어 그 전 값을 보입니다. {staleReason(r.stale_reason)}</p>}
      {empty !== null ? <p className="krs-empty muted" role="status">{empty}</p> : (
        <>
          {!r.verified && <p className="sfp-notice small" role="status">주가 종가와 대조하지 못했습니다. 상품 이름만으로 이은 값입니다.</p>}
          <div className="sfp-read">
            <p>{reading(r.items)}</p>
            <p className="small muted">매수 · 매도 주체는 이 자료로 알 수 없으며, 매매 신호가 아닙니다.
              {latest.rolling && ` 최근월물 만기(${latest.expiry})가 가까워 다음 월물로 옮기는 거래가 섞여 있습니다.`}</p>
          </div>
          {r.items.length > 1 ? <Charts items={r.items} />
            : <p className="small muted">하루치 자료만 있어 추이는 아직 그리지 않습니다.</p>}
          <Table items={r.items} />
          <p className="krs-foot small muted">
            장중 값이 아닙니다. KRX 는 그날 마감 자료를 다음 영업일 오전 8시 30분 이후 공개합니다.
            미결제약정 · 거래량은 모든 월물의 합, 증감은 직전 거래일에도 있던 계약끼리의 차이, 베이시스는 최근월물 정산가 − 주가 종가입니다.
          </p>
        </>
      )}
      {again && <p className="krs-foot small muted">{again}</p>}
    </div>
  );
}
