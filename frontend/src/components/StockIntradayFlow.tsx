import { api } from "../api";
import { time } from "../format";
import { flowPath, intradayCaption, sharesShort, SLOT_TIMES } from "../krStock";
import { useNow, usePoll } from "../poll";

const W = 320;
const H = 150;
const LINES = [
  { key: "foreign", label: "외국인" },
  { key: "institution", label: "기관" },
] as const;

/**
 * #1272 시간대별 동향: 오늘 장중 외국인 · 기관 누적 순매수 추정(#1270, KIS 추정가집계 5구간). 장 전 · 휴장일은 직전 거래일 값과 날짜.
 * 개인은 KIS 가 장중 추정을 내지 않아 없다 — 그렇다고 말한다.
 */
export default function StockIntradayFlow({ ticker }: { ticker: string }) {
  const poll = usePoll(`stock-investors-intraday:${ticker}`, () => api.stockInvestorsIntraday(ticker), 60_000);
  const now = useNow(60_000);
  const r = poll.data;
  const failed = !r && poll.error != null;
  const cap = r ? intradayCaption(r, now) : null;
  const slots = r?.slots ?? [];
  const last = slots[slots.length - 1];

  return (
    <div className="krs-panel">
      <p className="krs-panel-head small muted">
        {cap ? cap.head : "오늘"} · 누적 순매수(주) <span className="krs-tag">잠정</span>
        {r?.as_of && <> · {time(r.as_of)} 기준</>}
      </p>
      {slots.length > 0 ? (
        <>
          <ul className="krs-sums" aria-label="마지막 구간 누적">
            {LINES.map(({ key, label }) => {
              const v = last?.[key] ?? null;
              return (
                <li key={key} className={`krs-sum krs-who-${key}`}>
                  <span className="small muted"><i className="krs-dot" aria-hidden="true" />{label}</span>
                  <b className={`num ${v == null || v === 0 ? "" : v > 0 ? "up" : "down"}`}>{sharesShort(v)}</b>
                </li>
              );
            })}
          </ul>
          <svg className="krs-flow" viewBox={`0 0 ${W} ${H}`} role="img"
            aria-label={`시간대별 누적 순매수: ${slots.map((s) => `${s.time} 외국인 ${sharesShort(s.foreign)} 기관 ${sharesShort(s.institution)}`).join(", ")}`}>
            <line x1="0" x2={W} y1={H / 2} y2={H / 2} className="krs-zero" />
            {LINES.map(({ key }) => <path key={key} d={flowPath(slots, key, W, H)} className={`krs-line krs-who-${key}`} />)}
          </svg>
          <div className="krs-axis small muted" aria-hidden="true"><span>09:00</span>{SLOT_TIMES.map((t) => <span key={t}>{t}</span>)}</div>
          <table className="krs-table krs-slots" aria-label="시간대별 누적 순매수">
            <thead><tr><th scope="col">시각</th>{LINES.map(({ key, label }) => <th key={key} scope="col" className={`krs-who-${key}`}>{label}</th>)}</tr></thead>
            <tbody>
              {slots.map((s) => (
                <tr key={s.time}>
                  <th scope="row" className="num">{s.time}</th>
                  {LINES.map(({ key }) => {
                    const v = s[key];
                    return <td key={key} className={`num ${v == null || v === 0 ? "" : v > 0 ? "up" : "down"}`}>{sharesShort(v)}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          {cap?.past && <p className="krs-foot small muted">장 전 · 휴장이라 직전 거래일({r!.session}) 값입니다.</p>}
        </>
      ) : (
        <p className="krs-empty muted" role="status">
          {failed ? "시간대별 동향을 읽지 못했습니다 — 요청이 실패했습니다" : cap?.empty ?? "불러오는 중…"}
        </p>
      )}
      <p className="krs-foot small muted">원천 KIS 외국인 · 기관 추정가집계(회원사 보고 합산 · 잠정). 개인은 장중 추정이 없습니다.</p>
    </div>
  );
}
