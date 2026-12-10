import type { FearBand, FearItem, FearRelativePoint } from "../types";

// #475 공포지수 반원 게이지: 왼쪽 = 공포(빨강) → 오른쪽 = 탐욕(초록), 5구간 띠 · 바늘 · 가운데 값.
// VIX 는 값이 클수록 공포라, 서버와 같은 경계(30 · 22 · 17 · 12)로 0~100 지수의 구간 위치에 맞춰 놓는다.

export const BANDS: FearBand[] = ["extreme_fear", "fear", "neutral", "greed", "extreme_greed"];
export const BAND_KO: Record<FearBand, string> = {
  extreme_fear: "극단적 공포", fear: "공포", neutral: "중립", greed: "탐욕", extreme_greed: "극단적 탐욕",
};
// 0~100 지수의 구간 경계(desk/fear.py INDEX_EDGES) — 게이지 위의 구간 폭도 이 비율
const STOPS = [0, 25, 45, 56, 76, 100];
// VIX 경계(desk/fear.py VIX_EDGES)를 같은 자리에 둔다: 50 이상은 맨 왼쪽, 8 이하는 맨 오른쪽
const VIX_STOPS = [50, 30, 22, 17, 12, 8];

function isVol(key: string): boolean {
  return key === "vix";
}

/** 서버 band 와 같은 규칙 — 어제 · 지난주 값의 그때 구간 */
export function bandOf(key: string, v: number | null): FearBand | null {
  if (v == null || key === "vkospi") return null;
  if (isVol(key)) {
    if (v > 30) return "extreme_fear";
    if (v > 22) return "fear";
    if (v > 17) return "neutral";
    if (v > 12) return "greed";
    return "extreme_greed";
  }
  if (v < 25) return "extreme_fear";
  if (v < 45) return "fear";
  if (v < 56) return "neutral";
  if (v < 76) return "greed";
  return "extreme_greed";
}

/** 게이지 위 0(왼쪽)~1(오른쪽) 위치 */
export function position(key: string, v: number): number {
  const stops = isVol(key) ? VIX_STOPS : STOPS;
  for (let i = 0; i < stops.length - 1; i++) {
    const a = stops[i], b = stops[i + 1];
    const lo = Math.min(a, b), hi = Math.max(a, b);
    if (v >= lo && v <= hi) return (STOPS[i] + ((v - a) / (b - a)) * (STOPS[i + 1] - STOPS[i])) / 100;
  }
  // 범위 밖: 공포 쪽 끝 또는 탐욕 쪽 끝
  const fearSide = isVol(key) ? v > VIX_STOPS[0] : v < 0;
  return fearSide ? 0 : 1;
}

const CX = 60, CY = 54, R = 46, W = 10;
function pt(t: number, r = R): [number, number] {
  const a = Math.PI * (1 - t);
  return [CX + r * Math.cos(a), CY - r * Math.sin(a)];
}
function arc(t0: number, t1: number): string {
  const [x0, y0] = pt(t0), [x1, y1] = pt(t1);
  return `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${R} ${R} 0 0 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
}

function fmt(v: number): string {
  return v.toLocaleString("ko-KR", { maximumFractionDigits: Math.abs(v) < 100 ? 1 : 0 });
}

function Past({ label, keyName, v }: { label: string; keyName: string; v: number | null }) {
  const b = bandOf(keyName, v);
  return (
    <div className="fg-past">
      <span className="muted">{label}</span>
      {v == null ? <span className="muted">—</span> : (
        <span><strong>{fmt(v)}</strong> <span className={`fg-band fg-${b}`}>{b ? BAND_KO[b] : ""}</span></span>
      )}
    </div>
  );
}

type HistoryOrigin = NonNullable<NonNullable<FearItem["relative"]>["history_origin"]>;

const RELATIVE_REASON: Record<Exclude<FearRelativePoint["status"], "available" | "provisional">, string> = {
  missing_value: "값 없음",
  estimate: "추정값",
  unconfirmed_source: "KRX 종가 미확인",
  stale: "최신 거래일 지연",
  history_delayed: "KRX 종가 누락·지연",
  insufficient_history: "종가 표본 부족",
  no_krx_key: "KRX 키 없음 · 수집 꺼짐 (한투 이력도 부족)",
  // #1319 한투 이력 페이징이 중간에 끊김 — 읽은 부분만 쓰고 다음 VKOSPI 갱신(수 분~15분) 때 다시 받는다
  kis_history_partial: "한투 이력 일부만 받음 · 곧 다시 받음",
};

// #1267 백분위 기준 이력의 출처 — KRX 키가 없으면 한국투자증권 일별 종가로 채운다
const HISTORY_KO = { krx: "KRX", kis: "한국투자증권", mixed: "KRX · 한국투자증권" } as const;
// #1323 미확인 사유는 실제로 쓴 이력의 출처로 말한다(한투 이력인데 "KRX 종가 미확인" 이라 하지 않는다)
const UNCONFIRMED_KO: Record<HistoryOrigin, string> = {
  krx: "KRX 종가 미확인", kis: "한투 종가 미확인", mixed: "종가 미확인",
};

function reasonOf(status: FearRelativePoint["status"], origin: HistoryOrigin | null | undefined): string | null {
  if (status === "available" || status === "provisional") return null;
  if (status === "unconfirmed_source" && origin) return UNCONFIRMED_KO[origin];
  return RELATIVE_REASON[status];
}

function verdict(point: FearRelativePoint | undefined, reason: string | null): string {
  if (point?.percentile != null && point.status === "available") return `백분위 ${point.percentile} · ${point.samples}표본`;
  // #1323 장중 값: 확정 종가 이력 대비 위치 — 마감 뒤 종가가 확정되면 바뀐다
  if (point?.percentile != null && point.status === "provisional") {
    return `잠정 백분위 ${point.percentile} · 장중 · ${point.samples}표본`;
  }
  return `판정 불가${reason ? ` · ${reason}` : ""}`;
}

function VkospiGauge({ item }: { item: FearItem }) {
  const basis = item.relative;
  const periods = [["최근", "value"], ["전일", "prev_day"], ["전주", "prev_week"]] as const;
  return (
    <div className="fear-cell fear-gauge" title={item.error ?? item.source}>
      <span className="fear-name">{item.name}</span>
      <span className="muted small">
        {basis ? `${basis.history_origin ? HISTORY_KO[basis.history_origin] : "KRX"} 종가 ${basis.window_sessions}거래일 기준 · 최소 ${basis.min_history}표본` : "KRX 종가 백분위"}
      </span>
      <dl className="fg-relative small">
        {periods.map(([label, key]) => {
          const point = basis?.points[key];
          const value = item[key];
          const reason = point ? reasonOf(point.status, basis?.history_origin) : null;
          const provisional = point?.status === "provisional" && point.percentile != null;
          const range = point?.baseline_from && point.baseline_to
            ? `${point.baseline_from} ~ ${point.baseline_to} · ${point.samples}표본` : undefined;
          return (
            <div className="fg-relative-row" key={key}>
              <dt className="muted">{label}</dt>
              <dd>
                <strong>{value == null ? "—" : fmt(value)}</strong>
                {point?.as_of && <span className="muted"> · {point.as_of}</span>}
                <span className={`fg-relative-status${provisional ? " muted" : ""}`}
                  title={provisional ? `확정 종가 이력 대비 장중 값의 위치 — 마감 뒤 종가로 다시 판정${range ? ` · ${range}` : ""}` : range}>
                  {verdict(point, reason)}
                </span>
              </dd>
            </div>
          );
        })}
      </dl>
    </div>
  );
}

export default function FearGauge({ item }: { item: FearItem }) {
  if (item.key === "vkospi") return <VkospiGauge item={item} />;
  const empty = item.value == null;
  const band = item.band ?? bandOf(item.key, item.value);
  const t = empty ? null : position(item.key, item.value!);
  const edges = isVol(item.key) ? VIX_STOPS : STOPS;
  const why = "불러오지 못함";
  const label = empty ? `${item.name}: ${why}` : `${item.name} ${fmt(item.value!)} ${band ? BAND_KO[band] : ""}`;
  return (
    <div className={`fear-cell fear-gauge${empty ? " fear-empty" : ""}`}
      title={empty ? item.error ?? why : item.as_of ? `${item.source} · ${item.as_of}` : item.source}>
      <span className="fear-name">{item.name}</span>
      <div className="fg-body">
        <svg className="fg-svg" viewBox="0 0 120 92" role="img" aria-label={label}>
          {BANDS.map((b, i) => (
            <path key={b} d={arc(STOPS[i] / 100 + (i ? 0.006 : 0), STOPS[i + 1] / 100 - (i < 4 ? 0.006 : 0))}
              className={empty ? "fg-seg fg-off" : `fg-seg fg-${b}`} strokeWidth={W} fill="none" />
          ))}
          {/* 눈금은 양 끝 경계 두 개만(가운데 둘은 좁아 겹친다) */}
          {!empty && [1, 4].map((i) => {
            const [x, y] = pt(STOPS[i] / 100, R + W / 2 + 5);
            return <text key={i} x={x} y={y} className="fg-tick" textAnchor="middle">{edges[i]}</text>;
          })}
          {t != null && (() => {
            const [x, y] = pt(t, R - W / 2 - 2);
            return (
              <g className="fg-needle">
                <line x1={CX} y1={CY} x2={x} y2={y} />
                <circle cx={CX} cy={CY} r={3} />
              </g>
            );
          })()}
          <text x={CX} y={CY + 22} textAnchor="middle" className="fg-value">{empty ? "—" : fmt(item.value!)}</text>
          <text x={CX} y={CY + 35} textAnchor="middle" className={`fg-name fg-${empty ? "off" : band ?? "off"}`}>
            {empty ? why : band ? BAND_KO[band] : ""}
          </text>
        </svg>
        {!empty && (
          <div className="fg-side small">
            <Past label="어제" keyName={item.key} v={item.prev_day} />
            <Past label="지난주" keyName={item.key} v={item.prev_week} />
          </div>
        )}
      </div>
      {empty && item.error && <span className="sr-only">{item.error}</span>}
    </div>
  );
}
