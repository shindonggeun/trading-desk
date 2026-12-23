export const DIAGNOSIS_INDEXES = { kospi: "코스피", nasdaq100: "나스닥100", sp500: "S&P 500" } as const;
export const DIAGNOSIS_RANGES = { "1y": "1년", "3y": "3년", max: "최대" } as const;

export type DiagnosisIndex = keyof typeof DIAGNOSIS_INDEXES;
export type DiagnosisRange = keyof typeof DIAGNOSIS_RANGES;

export type DiagnosisPoint = {
  week: string;
  as_of: string | null;
  value: number | null;
  partial: boolean;
  coverage: { observed_days: number; expected_days: number };
};

export type BreadthPoint = DiagnosisPoint & {
  high_pct: number | null;
  low_pct: number | null;
  sample_size: number;
  eligible_members: number;
};

export type DiagnosisMetric<T extends DiagnosisPoint> = {
  status: "ok" | "stale" | "missing" | "unsupported";
  reason: string | null;
  unit: "pp" | "x";
  source: string | null;
  method: string;
  latest: T | null;
  series: T[];
  interpretation: string | null;
  /** #1290 원천이 아직 연결되지 않음(#1034) — 파일 손상 · 읽기 실패는 아니다 */
  pending?: boolean;
};

export type PbrBaseline = {
  start: string | null;
  end: string | null;
  count: number;
  mean: number | null;
  sd: number | null;
  minus_1sd: number | null;
  plus_1sd: number | null;
  minus_2sd: number | null;
  plus_2sd: number | null;
  reason: "insufficient_weeks" | null;
};

/** #1034 비공식 구성 이력 기준(미국 지수, 소유자에게만) — members = judged + missing + short_history */
export type BreadthConstituents = {
  basis: "unofficial";
  label: string;
  source: string;
  revision: string;
  as_of: string;
  valid_before: string;
  members: number;
  judged: number;
  missing: number;
  short_history: number;
  coverage_pct: number;
  min_coverage_pct: number;
  day: string | null;
};

export type MarketDiagnosisResponse = {
  index: DiagnosisIndex;
  range: DiagnosisRange;
  as_of: string | null;
  breadth: DiagnosisMetric<BreadthPoint> & { constituents?: BreadthConstituents | null };
  pbr: DiagnosisMetric<DiagnosisPoint> & { baseline: PbrBaseline };
};
