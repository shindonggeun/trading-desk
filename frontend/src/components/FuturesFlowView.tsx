import { useRef, useState } from "react";
import { api } from "../api";
import { krwShort, price } from "../format";
import type { FuturesFlow, FuturesInvestor, FuturesOptions } from "../types";
import { optionDeltaAmount, optionSampleIsCurrent, optionSampleStamp, optionsAsOf, putCallLine, PUT_CALL_TIP } from "../optionFlow";
import FuturesHistoryView from "./FuturesHistoryView";
import { useLivePoll } from "../livePoll";
import LiveBadge from "./LiveBadge";

// 시장 수급의 "선물" 보기(#161): 코스피200 근월물의 투자자별 순매수(계약 · 금액), 미결제약정, 베이시스,
// 외국인 현물 · 선물 엇갈림. 막대 색은 현물 보기와 같은 극성(순매수 빨강 · 순매도 파랑).

const CLASSES: { key: "foreign" | "individual" | "institution"; label: string }[] = [
  { key: "foreign", label: "외국인" }, { key: "institution", label: "기관" }, { key: "individual", label: "개인" },
];
// 서버 캐시가 장중 30초 · 장 밖 10분이라 그보다 자주 부르지 않는다
const REFRESH_LIVE_MS = 30_000;
const REFRESH_IDLE_MS = 300_000;

const signed = (v: number | null | undefined, digits = 2) =>
  v == null ? "—" : `${v > 0 ? "+" : ""}${v.toLocaleString("ko-KR", { maximumFractionDigits: digits })}`;
const contracts = (v: number | null | undefined) => (v == null ? "—" : `${signed(v, 0)}계약`);
const valueMn = (v: number | null | undefined) => (v == null ? "—" : krwShort(v * 1_000_000));

const STRUCTURE: Record<string, string> = {
  contango: "콘탱고(선물 > 현물)", backwardation: "백워데이션(선물 < 현물)", flat: "선물 = 현물",
};
const SPLIT: Record<string, string> = {
  spot_buy_futures_sell: "현물은 사고 선물은 판다 — 하락 대비(헤지)일 수 있음",
  spot_sell_futures_buy: "현물은 팔고 선물은 산다 — 반등 베팅일 수 있음",
};

function Bar({ label, side, max }: { label: string; side: FuturesInvestor | undefined; max: number }) {
  if (!side) return null;
  const net = side.net_contracts ?? side.net_value_mn ?? 0;   // 계약 수가 없으면 금액으로 방향만
  const share = max > 0 && side.net_contracts != null ? Math.min(Math.abs(side.net_contracts) / max, 1) * 50 : 0;
  const buying = net > 0;
  const word = net === 0 ? "보합" : buying ? "순매수" : "순매도";
  return (
    <li className="flow-row">
      <span className="flow-name">{label}</span>
      <span className="flow-track" aria-hidden>
        <span className="flow-zero" />
        {share > 0 && (
          <span className={`flow-bar ${buying ? "flow-buy" : "flow-sell"}`}
            style={buying ? { left: "50%", width: `${share}%` } : { right: "50%", width: `${share}%` }} />
        )}
      </span>
      <span className="flow-net">
        <strong>{contracts(side.net_contracts)}</strong> <span className="muted small">{word}</span>
      </span>
      <span className="flow-sides muted small">금액 {valueMn(side.net_value_mn)}</span>
    </li>
  );
}

function OptionComparison({ comparison }: { comparison: NonNullable<FuturesOptions["comparison"]> }) {
  const { trade_date, intraday, previous_session } = comparison;
  return (
    <table className="opt-table opt-comparison small">
      <caption className="muted">풋 − 콜 변화 · 거래일 <time dateTime={trade_date}>{trade_date}</time></caption>
      <thead>
        <tr>
          <th scope="col">구분</th>
          <th scope="col">
            장중 변화 <span className="muted opt-reference">첫 표본 대비</span>
            {intraday && <time className="muted opt-reference" dateTime={intraday.baseline_as_of}>{optionSampleStamp(intraday.baseline_as_of)}</time>}
          </th>
          <th scope="col">
            전 거래일 대비 <span className="muted opt-reference">마감 표본 기준</span>
            {previous_session && <time className="muted opt-reference" dateTime={previous_session.baseline_as_of}>{optionSampleStamp(previous_session.baseline_as_of)}</time>}
          </th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <th scope="row">외국인</th>
          <td>{optionDeltaAmount(intraday?.foreign_delta_mn)}</td>
          <td>{optionDeltaAmount(previous_session?.foreign_delta_mn)}</td>
        </tr>
        <tr>
          <th scope="row">기관</th>
          <td>{optionDeltaAmount(intraday?.institution_delta_mn)}</td>
          <td>{optionDeltaAmount(previous_session?.institution_delta_mn)}</td>
        </tr>
      </tbody>
    </table>
  );
}

/** #1008 콜 · 풋 순매수와 풋 − 콜 요약 및 비교. */
function OptionFlow({ data, refreshFailed }: { data: FuturesFlow; refreshFailed: boolean }) {
  const o = data.options;
  if (!o) return <p className="muted small">{data.options_error ? `옵션: ${data.options_error}` : "옵션 순매수 자료 없음"}</p>;
  const line = putCallLine(o.foreign_put_minus_call_mn);
  const inst = putCallLine(o.institution_put_minus_call_mn);
  const comparison = o.comparison;
  const foreignIntraday = comparison?.intraday?.foreign_delta_mn;
  const current = optionSampleIsCurrent(data, refreshFailed);
  const asOf = optionsAsOf(data, refreshFailed);
  const tone = (v: number | null | undefined) => (v == null || v === 0 ? "" : v > 0 ? "up" : "down");
  const cell = (side: FuturesInvestor | undefined) => (
    <td>
      <strong className={tone(side?.net_value_mn)}>{valueMn(side?.net_value_mn)}</strong>
      <span className="muted opt-qty">{contracts(side?.net_contracts)}</span>
    </td>
  );
  return (
    <section className="opt" aria-label="코스피200 옵션 투자자별 순매수">
      {(line || inst) && (
        <p className="opt-lean small" title={PUT_CALL_TIP}>
          {line && <>
            외국인 풋 − 콜 <strong>{line.value}</strong>
            {comparison && foreignIntraday != null && (
              <>
                {" · "}{!current && <><time dateTime={comparison.trade_date}>{comparison.trade_date}</time>{" "}</>}
                장중 <strong>{optionDeltaAmount(foreignIntraday)}</strong>
              </>
            )}
            <span className="muted"> · {line.lean}</span>
          </>}
          {inst && <>{line ? " · 기관 " : "기관 풋 − 콜 "}<strong>{inst.value}</strong></>}
          {asOf && <span className="muted"> · <time className="opt-direction-stamp" dateTime={o.as_of}>{asOf}</time></span>}
        </p>
      )}
      <table className="opt-table small">
        <caption className="muted">옵션 순매수(장중 누적) · 금액 / 계약{asOf && <> · <time dateTime={o.as_of}>{asOf}</time> (한국시간)</>}</caption>
        <thead><tr><th scope="col">구분</th><th scope="col">콜옵션</th><th scope="col">풋옵션</th></tr></thead>
        <tbody>
          {CLASSES.map((c) => (
            <tr key={c.key}>
              <th scope="row">{c.label}</th>
              {cell(o.call[c.key])}
              {cell(o.put[c.key])}
            </tr>
          ))}
        </tbody>
      </table>
      {data.options_error && <p className="muted small">{data.options_error}</p>}
      {comparison && <OptionComparison comparison={comparison} />}
      {(line || inst || o.comparison) && (
        <details className="opt-help small muted">
          <summary>풋 − 콜 값 읽는 법</summary>
          <p>{PUT_CALL_TIP}</p>
        </details>
      )}
    </section>
  );
}

export default function FuturesFlowView() {
  const [data, setData] = useState<FuturesFlow | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const liveRef = useRef(true);

  // #626 장중 30초 · 장외 5분(가려진 탭은 쉰다). 겹친 요청 · 늦은 응답은 훅이 막는다
  const [refreshMs, setRefreshMs] = useState(REFRESH_LIVE_MS);
  const futuresPoll = useLivePoll("market-futures", () => api.marketFutures(), refreshMs, {
    onData: (d) => {
      // 시세를 못 받은 응답은 마지막 값을 두고 알림만(처음이면 그 응답을 그대로 보여 준다)
      setData((old) => (d.price == null && old?.price ? old : d));
      setFailed(d.price == null ? d.error || "선물 시세를 불러오지 못했습니다." : null);
      if (d.market_open !== liveRef.current) {
        liveRef.current = d.market_open;
        setRefreshMs(d.market_open ? REFRESH_LIVE_MS : REFRESH_IDLE_MS);
      }
    },
    onError: (e) => setFailed(e instanceof Error ? e.message : "불러오지 못했습니다."),
  }, {
    channel: "futures",
    keys: ["view"],
    apply: (_prev, m) => {
      const next = m.payload as FuturesFlow | null;
      return next && typeof next.market_open === "boolean" ? next : undefined;
    },
    pauseWhen: (d) => !!d?.supported && !!d.market_open && d.price != null,
    reconcileMs: 5 * 60_000,
    // #690 지연 실측 — 값의 동일성은 데스크가 읽은 시각
    stamps: (d) => [{ key: "view", id: d.freshness?.fetched_at ?? d.fetched_at, at: d.freshness?.fetched_at ?? d.fetched_at }],
  });

  const p = data?.price;
  const inv = data?.investors;
  const delayLabel = inv && !failed ? data?.freshness?.label : null;
  const max = inv ? Math.max(...CLASSES.map((c) => Math.abs(inv[c.key]?.net_contracts ?? 0)), 1) : 1;
  const split = data?.split;
  const tone = (v: number | null | undefined) => (v == null || v === 0 ? "" : v > 0 ? "up" : "down");

  return (
    <div className="fut">
      <LiveBadge channel="futures" keys={["view"]} on={futuresPoll.live} />
      {failed && <p className="error small" role="alert">{p ? "갱신하지 못했습니다 — 마지막 값을 보여 줍니다." : failed}</p>}
      {data && !data.supported && !failed && <p className="muted small">{data.error}</p>}
      {!data && !failed && <p className="muted small">불러오는 중…</p>}

      {p && data && (
        <>
          <div className="fut-head">
            <div>
              <strong className="fut-price">{price(p.price)}</strong>{" "}
              <span className={`small ${tone(p.change)}`}>{signed(p.change)}{p.change_pct != null && ` (${signed(p.change_pct)}%)`}</span>
            </div>
            <span className="muted small">
              코스피200 선물 {p.code} · 만기 {p.expiry.slice(5).replace("-", "/")} (D-{p.days_left})
              {data.market_open ? "" : " · 장 마감"}
            </span>
          </div>
          <dl className="fut-grid small">
            <div>
              <dt>미결제약정</dt>
              <dd>
                <span className="fut-oi-amount">
                  {p.open_interest == null ? "—" : `${p.open_interest.toLocaleString("ko-KR")}계약`}{" "}
                  <span className={`fut-oi-change muted ${tone(p.open_interest_change)}`}>({contracts(p.open_interest_change)})</span>
                </span>
                <div className="muted small">
                  {p.open_interest_change == null ? "증감 자료 없음" : "원천 제공 증감 · 비교일 미제공"}
                </div>
                <div className="muted small">
                  <time dateTime={data.fetched_at}>{optionSampleStamp(data.fetched_at)}</time>
                  {failed ? " 마지막 정상값" : " 선물 확인"}
                  {!failed && !data.market_open && " · 장외"}
                </div>
              </dd>
            </div>
            <div>
              <dt>시장 베이시스</dt>
              <dd>{signed(p.market_basis)} <span className="muted">{p.structure ? STRUCTURE[p.structure] : ""}</span></dd>
            </div>
            <div>
              <dt>이론 베이시스</dt>
              <dd>{signed(p.theory_basis)}{p.theory_price != null && <span className="muted"> · 이론가 {price(p.theory_price)}</span>}</dd>
            </div>
          </dl>

          {split?.split && split.kind && (
            <p className="fut-split small" role="status">
              <span className="pill pill-warn">엇갈림</span>{" "}
              외국인 현물 <strong>{krwShort(split.spot_net)}</strong> · 선물 <strong>{contracts(split.futures_net_contracts)}</strong>
              <span className="muted"> — {SPLIT[split.kind]}</span>
            </p>
          )}
          {split && !split.split && split.reason === "spot_not_today" && (
            <p className="muted small">현물 수급에 아직 오늘 기록이 없어 외국인 현물 · 선물을 비교하지 않습니다.</p>
          )}

          {inv ? (
            <>
              {delayLabel && <p className="flow-period small"><span className="pill flow-pill">{delayLabel}</span></p>}
              <ul className="flow-bars" aria-label="코스피200 선물 투자자별 순매수">
                {CLASSES.map((c) => <Bar key={c.key} label={c.label} side={inv[c.key]} max={max} />)}
              </ul>
            </>
          ) : (
            <p className="muted small">{data.investors_error ?? "투자자별 동향이 없습니다."}</p>
          )}
          <OptionFlow data={data} refreshFailed={failed != null} />
          {inv && <p className="muted small flow-note">
            장중 누적 순매수(계약, 금액은 {data.investors_unit.value}). 선물은 현물보다 먼저 방향을 거는 곳이라
            외국인 선물 순매수 · 미결제약정 증감을 함께 봅니다. 출처 한국투자증권 · {data.fetched_at.slice(11, 16)} 확인
          </p>}
        </>
      )}
      {/* #255 일자별(간결) · 장중(자세히) 기록 — 지금 시세를 못 받아도 기록은 보인다 */}
      <FuturesHistoryView />
    </div>
  );
}
