import { useId, useState, type KeyboardEvent, type ReactNode } from "react";
import { api } from "../api";
import { instrumentName } from "../krStock";
import { usePoll } from "../poll";
import KrStockHead from "./KrStockHead";
import SectionBoundary from "./SectionBoundary";
import StockFuturesPanel from "./StockFuturesPanel";
import StockIntradayFlow from "./StockIntradayFlow";
import StockInvestorsPanel from "./StockInvestorsPanel";

const TABS = [
  { key: "investors", label: "투자자 동향" },
  { key: "intraday", label: "시간대별" },
  { key: "futures", label: "선물" },
] as const;
type Tab = (typeof TABS)[number]["key"];

/**
 * #1272 국장 종목 한 화면: 머리줄(현재가 · 거래 구간) → 차트 → 투자자 동향 · 시간대별 · 선물(#1454) 탭.
 * 넓은 화면은 차트 옆 칸에 탭, 좁은 화면(390)은 머리줄 → 차트 → 탭 순서로 쌓는다.
 * 투자자 · 추정 원천이 실패해도 차트는 그대로 — 탭 구역마다 따로 막는다(SectionBoundary).
 */
export default function KrStockScreen({ ticker, name, chart, onClose }: { ticker: string; name: string; chart: ReactNode; onClose: () => void }) {
  const [tab, setTab] = useState<Tab>("investors");
  // 이름 없이 들어온 경로(섹터 · 알림 · 채팅 칩 …): 종목 목록에서 이름을 찾는다. 못 찾으면 티커 그대로
  const code = ticker.replace(/\.(KS|KQ)$/i, "");
  const named = name !== ticker && name !== code;
  const found = usePoll(named ? null : `instruments:${code}`, () => api.instruments(code), 3_600_000);
  const title = named ? name : instrumentName(found.data, ticker) ?? name;
  const id = useId();
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    e.preventDefault();
    const i = TABS.findIndex((t) => t.key === tab);
    const next = TABS[(i + (e.key === "ArrowRight" ? 1 : TABS.length - 1)) % TABS.length].key;
    setTab(next);
    document.getElementById(`${id}-${next}`)?.focus();
  };
  return (
    <div className="krs">
      <KrStockHead ticker={ticker} name={title} onClose={onClose} />
      <div className="krs-body">
        <div className="krs-chart">{chart}</div>
        <section className="card krs-side" aria-label={`${title} 수급`}>
          <div className="krs-tabs" role="tablist" aria-label="수급 보기" onKeyDown={onKey}>
            {TABS.map((t) => (
              <button key={t.key} id={`${id}-${t.key}`} type="button" role="tab" aria-selected={tab === t.key}
                aria-controls={tab === t.key ? `${id}-${t.key}-panel` : undefined} tabIndex={tab === t.key ? 0 : -1} onClick={() => setTab(t.key)}>
                {t.label}
              </button>
            ))}
          </div>
          <div id={`${id}-${tab}-panel`} role="tabpanel" aria-labelledby={`${id}-${tab}`}>
            <SectionBoundary key={tab} fallback={<p className="krs-empty muted" role="status">이 구역을 그리지 못했습니다 — 새로고침해 주세요. 차트는 그대로입니다.</p>}>
              {tab === "investors" ? <StockInvestorsPanel ticker={ticker} />
                : tab === "intraday" ? <StockIntradayFlow ticker={ticker} /> : <StockFuturesPanel ticker={ticker} />}
            </SectionBoundary>
          </div>
        </section>
      </div>
    </div>
  );
}
