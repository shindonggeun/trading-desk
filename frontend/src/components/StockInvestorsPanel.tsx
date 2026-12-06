import { api } from "../api";
import { krwShort, time } from "../format";
import { barScale, investorUnit, provisionalText, sharesShort, sumOf, WHO } from "../krStock";
import { usePoll } from "../poll";
import type { InvestorNet } from "../types";

const DAYS = 20;

function Cell({ net, by, top }: { net: InvestorNet | undefined; by: "amount" | "qty"; top: number }) {
  const v = net?.[by] ?? null;
  const w = v == null || !top ? 0 : Math.min(50, (Math.abs(v) / top) * 50);
  const tone = v == null || v === 0 ? "" : v > 0 ? "up" : "down";
  return (
    <td className="num">
      <span className={tone}>{by === "amount" ? krwShort(v) : sharesShort(v)}</span>
      {by === "amount" && net?.qty != null && <span className="krs-sub muted">{sharesShort(net.qty)}</span>}
      <span className="krs-bar" aria-hidden="true">
        {w > 0 && <i className={tone} style={v! > 0 ? { left: "50%", width: `${w}%` } : { right: "50%", width: `${w}%` }} />}
      </span>
    </td>
  );
}

/** #1272 투자자 동향: 최근 20거래일 개인 · 외국인 · 기관 순매수(#1270). KRX 확정 전 날은 "잠정". */
export default function StockInvestorsPanel({ ticker }: { ticker: string }) {
  const poll = usePoll(`stock-investors:${ticker}`, () => api.stockInvestors(ticker, DAYS), 5 * 60_000);
  const r = poll.data;
  const days = r?.days ?? [];
  const by = investorUnit(days);
  const top = barScale(days, by);
  const reason = r?.error ?? (!r && poll.error != null ? "요청이 실패했습니다" : null);

  return (
    <div className="krs-panel">
      <p className="krs-panel-head small muted">
        최근 {days.length || DAYS}거래일 순매수 · {by === "amount" ? "금액(원) · 아래 수량" : "수량(주)"}
        {r?.as_of && <> · {time(r.as_of)} 기준</>}
      </p>
      {days.length > 0 && (
        <ul className="krs-sums" aria-label={`최근 ${days.length}거래일 합계`}>
          {WHO.map(({ key, label }) => {
            const s = sumOf(days, key, by);
            return (
              <li key={key} className={`krs-sum krs-who-${key}`}>
                <span className="small muted">{label}</span>
                <b className={`num ${s == null || s === 0 ? "" : s > 0 ? "up" : "down"}`}>{by === "amount" ? krwShort(s) : sharesShort(s)}</b>
              </li>
            );
          })}
        </ul>
      )}
      {days.length > 0 ? (
        <div className="krs-table-wrap">
          <table className="krs-table" aria-label="일별 투자자 순매수">
            <thead>
              <tr><th scope="col">날짜</th>{WHO.map(({ key, label }) => <th key={key} scope="col" className={`krs-who-${key}`}>{label}</th>)}</tr>
            </thead>
            <tbody>
              {days.map((d) => {
                const tag = provisionalText(d);
                return (
                  <tr key={d.date}>
                    <th scope="row" className="num">
                      {d.date.slice(5)}
                      {tag && <span className="krs-tag" title="KRX 확정(장 마감 4시간 40분 뒤) 전 값 — 바뀔 수 있습니다">{tag}</span>}
                    </th>
                    {WHO.map(({ key }) => <Cell key={key} net={d[key]} by={by} top={top[key]} />)}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="krs-empty muted" role="status">
          {reason ? `투자자 동향을 읽지 못했습니다 — ${reason}` : r ? "이 종목의 투자자 동향이 없습니다." : "불러오는 중…"}
        </p>
      )}
      {r?.error && days.length > 0 && <p className="krs-warn small">갱신 실패 — {r.error}</p>}
      <p className="krs-foot small muted">원천 KIS 종목별 투자자매매동향(일별). 기타법인은 빠져 있습니다.</p>
    </div>
  );
}
