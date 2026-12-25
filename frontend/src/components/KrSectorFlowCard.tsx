import { useId, useState } from "react";
import { api, type KrSector, type KrSectorPeriod, type KrSectors } from "../api";
import { staleText, usePoll } from "../poll";
import { signedPct } from "./SectorMoversCard";
import "./KrSectorFlowCard.css";

/** #1453 국장 업종 흐름(#1451 GET /api/market/kr-sectors) — KRX 업종 지수를 KRX 300 대비 초과 등락률 순으로.
 *  하루 한 번 바뀌는 마감 자료라 장중 값이 아니다. 빈 칸은 0 이 아니라 "—" 와 이유로 보인다. */
const PERIODS: { id: KrSectorPeriod; label: string }[] = [
  { id: "1d", label: "1일" },
  { id: "5d", label: "5일" },
  { id: "20d", label: "20일" },
];
const POLL_MS = 30 * 60_000;

/** 칸이 빈 이유(docs/krx.md) */
const CELL_REASON: Record<string, string> = {
  missing_row: "값 없음",
  missing_day: "빠진 거래일",
  short_history: "이력 부족",
  no_benchmark: "KRX 300 없음",
};
const cellReason = (reason: string | null) => CELL_REASON[reason ?? ""] ?? "값 없음";

/** 최신 자료가 없는 이유(docs/krx.md) */
const STALE_REASON: Record<string, string> = {
  no_key: "KRX 인증키가 없어 업종 지수를 받지 않습니다.",
  fake_runs: "대본 실행 모드라 KRX 업종 지수를 받지 않습니다.",
  feeds_off: "서버의 자료 수집이 꺼져 있습니다.",
  key_error: "KRX 가 인증키를 받아 주지 않았습니다. 서버의 키를 확인해 주세요.",
  not_approved: "KRX 지수 서비스의 이용 승인이 필요합니다(신청 또는 갱신).",
  refused: "KRX 가 요청을 거절했습니다.",
  not_collected: "아직 수집 전입니다(수집 대기 · 하루 한도 · 오류). 서버가 다시 시도합니다.",
};
const staleReason = (reason: string | null) => STALE_REASON[reason ?? ""] ?? STALE_REASON.not_collected;

const toneOf = (x: number) => (x > 0 ? "up" : x < 0 ? "down" : "");
const moveWord = (x: number) => (x > 0 ? "오름" : x < 0 ? "내림" : "보합");
const excessWord = (x: number) => (x > 0 ? "강함" : x < 0 ? "약함" : "같음");

/** 초과 등락률이 큰 순. 초과가 없는 업종은 그 뒤에 등락률 순, 둘 다 없으면 맨 뒤(받은 순서 그대로) */
function ranked(items: KrSector[], period: KrSectorPeriod): KrSector[] {
  const desc = (a: number | null, b: number | null) =>
    a === null || b === null ? Number(a === null) - Number(b === null) : b - a;
  return [...items].sort((a, b) => {
    const x = a.returns[period], y = b.returns[period];
    return desc(x.excess_pct, y.excess_pct) || desc(x.pct, y.pct);
  });
}

/** 모든 업종에서 비었으면 가장 많은 이유, 하나라도 있으면 null */
function emptyFor(cells: { empty: boolean; reason: string | null }[]): string | null {
  if (cells.some((c) => !c.empty)) return null;
  const count = new Map<string, number>();
  for (const { reason } of cells) count.set(reason ?? "", (count.get(reason ?? "") ?? 0) + 1);
  return [...count].sort((a, b) => b[1] - a[1])[0]?.[0] ?? null;
}
const WHY_EMPTY: Record<string, string> = {
  short_history: "쌓인 거래일 이력이 부족합니다",
  missing_day: "중간에 수집되지 않은 거래일이 있습니다",
};
const whyEmpty = (reason: string) => WHY_EMPTY[reason] ?? "필요한 날의 KRX 값이 없습니다";

function Cell({ text, word, tone = "" }: { text: string; word?: string; tone?: string }) {
  return (
    <td>
      <span className={`num ${tone}`}>{text}</span>
      {word && " "}
      {word && <span className={`ksf-word small ${tone || "muted"}`}>{word}</span>}
    </td>
  );
}

function Row({ item, period }: { item: KrSector; period: KrSectorPeriod }) {
  const { pct, excess_pct: excess, reason } = item.returns[period];
  const { ratio, reason: valueReason } = item.value;
  return (
    <tr>
      <th scope="row">{item.name}</th>
      {pct === null ? <Cell text="—" word={cellReason(reason)} /> : <Cell text={signedPct(pct, 2)} word={moveWord(pct)} tone={toneOf(pct)} />}
      {excess === null ? <Cell text="—" word={cellReason(reason)} />
        : <Cell text={`${signedPct(excess, 2)}p`} word={excessWord(excess)} tone={toneOf(excess)} />}
      {ratio === null ? <Cell text="—" word={cellReason(valueReason)} /> : <Cell text={`${ratio.toFixed(2)}배`} />}
    </tr>
  );
}

function Flow({ data, period, titleId }: { data: KrSectors; period: KrSectorPeriod; titleId: string }) {
  const label = PERIODS.find((p) => p.id === period)!.label;
  const noReturn = emptyFor(data.items.map((i) => ({ empty: i.returns[period].pct === null, reason: i.returns[period].reason })));
  const noRatio = emptyFor(data.items.map((i) => ({ empty: i.value.ratio === null, reason: i.value.reason })));
  const noExcess = noReturn === null && data.items.every((i) => i.returns[period].excess_pct === null);
  const bench = data.benchmark?.returns[period].pct ?? null;
  return (
    <>
      {noReturn !== null && <p className="ksf-notice small" role="status">{label} 등락률을 계산할 수 없습니다 — {whyEmpty(noReturn)}.</p>}
      {noExcess && <p className="ksf-notice small" role="status">KRX 300 값이 없어 초과 등락률 대신 등락률 순으로 보입니다.</p>}
      {noRatio !== null && <p className="muted small">거래대금 배수를 계산할 수 없습니다 — {whyEmpty(noRatio)}.</p>}
      {data.benchmark && bench !== null && (
        <p className="small ksf-bench">
          {data.benchmark.name} {label} <strong className={`num ${toneOf(bench)}`}>{signedPct(bench, 2)}</strong> {moveWord(bench)}
        </p>
      )}
      {(noReturn === null || noRatio === null) && (
        <table className="ksf-table" aria-labelledby={titleId}>
          <thead>
            <tr>
              <th scope="col">업종</th>
              <th scope="col">{label} 등락률</th>
              <th scope="col">KRX 300 대비</th>
              <th scope="col">거래대금 배수</th>
            </tr>
          </thead>
          <tbody>{ranked(data.items, period).map((item) => <Row key={item.name} item={item} period={period} />)}</tbody>
        </table>
      )}
    </>
  );
}

export default function KrSectorFlowCard() {
  const titleId = useId();
  const [period, setPeriod] = useState<KrSectorPeriod>("1d");
  const poll = usePoll("kr-sectors", api.krSectors, POLL_MS);
  const { data, failing } = poll;
  const filled = data && data.as_of !== null && data.items.length > 0;
  return (
    <section className={`card kr-sector-flow${!data && !failing ? " ksf-loading" : ""}`} aria-labelledby={titleId} aria-busy={!data && !failing}>
      <div className="ksf-head">
        <h3 id={titleId}>국장 업종 흐름</h3>
        {filled && (
          <div className="chips" role="group" aria-label="등락률 기간">
            {PERIODS.map((p) => (
              <button key={p.id} type="button" className={`chip${period === p.id ? " chip-on" : ""}`} aria-pressed={period === p.id}
                onClick={() => setPeriod(p.id)}>{p.label}</button>
            ))}
          </div>
        )}
      </div>
      {!data && !failing && <p className="muted small" role="status">불러오는 중…</p>}
      {!data && failing && <p className="error small" role="alert">국장 업종 흐름을 불러오지 못했습니다. 잠시 뒤 다시 시도합니다.</p>}
      {data && !filled && (
        <p className="ksf-notice small" role="status">보여 줄 업종 자료가 없습니다. {staleReason(data.reason)}{staleText(poll) ? ` ${staleText(poll)}` : ""}</p>
      )}
      {filled && (
        <>
          <p className="muted small ksf-asof">{data.stale ? "지난 마감" : "전 영업일 마감"} · {data.as_of} · KRX</p>
          {data.stale && (
            <p className="ksf-notice small" role="status">{data.expected} 마감 자료가 없어 그 전 값을 보입니다. {staleReason(data.reason)}</p>
          )}
          <Flow data={data} period={period} titleId={titleId} />
          <p className="muted small ksf-note">
            KRX 300 대비 초과 등락률이 큰 순입니다. 장중 값이 아니며, KRX 는 그날 마감 자료를 다음 영업일 오전 8시 30분 이후 공개합니다. KRX 300 대비(%p) = 업종 등락률 − KRX 300 등락률. 거래대금 배수 = 기준일 거래대금 ÷ 그 전 20거래일 평균(기간과 무관).
            {staleText(poll) ? ` ${staleText(poll)}` : ""}
          </p>
        </>
      )}
    </section>
  );
}
