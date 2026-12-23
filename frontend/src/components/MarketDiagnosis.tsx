import { useEffect, useId, useState, type ReactNode } from "react";
import {
  DIAGNOSIS_INDEXES, DIAGNOSIS_RANGES, type BreadthConstituents, type BreadthPoint, type DiagnosisIndex,
  type DiagnosisMetric, type DiagnosisPoint, type DiagnosisRange, type MarketDiagnosisResponse, type PbrBaseline,
} from "../marketDiagnosis";
import DiagnosisChart, { type DiagnosisLine } from "./DiagnosisChart";
import "./MarketDiagnosis.css";

type LoadDiagnosis = (index: DiagnosisIndex, range: DiagnosisRange, signal: AbortSignal) => Promise<MarketDiagnosisResponse>;

const number = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2 });
const signed = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2, signDisplay: "exceptZero" });
const percent = (value: number) => `${number.format(value)}%`;
const points = (value: number) => `${signed.format(value)}%p`;
const pbrMultiple = (value: number) => `${number.format(value)}배`;
const valueOrMissing = (value: number | null, format: (value: number) => string) => value === null ? "결측" : format(value);
const zero: DiagnosisLine = { label: "0 기준선", value: 0, kind: "center" };

const metricStatus = {
  ok: null,
  stale: "갱신 지연",
  missing: "자료 없음",
  unsupported: "미제공",
};

function ChoiceGroup<T extends string>({ label, choices, value, select }: {
  label: string;
  choices: Record<T, string>;
  value: T;
  select: (next: T) => void;
}) {
  return <div className="chips" role="group" aria-label={label}>
    {(Object.keys(choices) as T[]).map((choice) => <button type="button" key={choice}
      className={`chip ${choice === value ? "chip-on" : ""}`} aria-pressed={choice === value}
      onClick={() => select(choice)}>{choices[choice]}</button>)}
  </div>;
}

function MetricCard({ label, metric, format, children }: {
  label: string;
  metric: DiagnosisMetric<DiagnosisPoint>;
  format: (value: number) => string;
  children: ReactNode;
}) {
  const heading = useId();
  const latest = metric.latest;
  const status = metricStatus[metric.status];
  // #1290 원천이 아직 연결되지 않았으면(서버 pending) "결측" 대신 이유를 — 원천 연결은 #1034. 파일 손상은 결측 + 사유 그대로
  const noSource = !latest && metric.pending === true;
  // #1034 미제공(미국 PBR · 소유자가 아닌 계정의 미국 시장 폭)은 연결할 계획이 없는 경우라 "준비 중"이 아니다 — 사유만
  const unsupported = metric.status === "unsupported";
  return (
    <article className="diagnosis-metric" aria-labelledby={heading}>
      <div className="diagnosis-metric-head">
        <h3 id={heading}>{label}</h3>
        {status && <span className="diagnosis-warning small">{status}</span>}
      </div>
      <div className="diagnosis-point-value">
        {noSource
          ? <strong className="diagnosis-value diagnosis-value-pending">{unsupported ? "값 없음" : "원천 준비 중"}</strong>
          : <strong className="diagnosis-value">{valueOrMissing(latest?.value ?? null, format)}</strong>}
        {latest?.partial && <span className="diagnosis-warning small">진행 중인 주</span>}
      </div>
      {metric.interpretation && <p>{metric.interpretation}</p>}
      {noSource && !unsupported && <p className="small">이 지표의 데이터 원천을 연결하는 중이에요(#1034). 연결되면 값과 추이 그래프가 여기에 채워져요.</p>}
      {metric.reason && <p className="muted small">{metric.reason}</p>}
      <dl className="diagnosis-meta small">
        <div><dt>출처</dt><dd>{metric.source || "미제공"}</dd></div>
        <div><dt>마지막 기준일</dt><dd>{latest?.as_of ? <time dateTime={latest.as_of}>{latest.as_of}</time> : "—"}</dd></div>
      </dl>
      {children}
      {metric.method && <details className="small muted"><summary>집계 방식</summary><p>{metric.method}</p></details>}
    </article>
  );
}

function BreadthFigures({ point }: { point: BreadthPoint }) {
  return <dl className="diagnosis-figures small">
    <div><dt>신고가</dt><dd>{valueOrMissing(point.high_pct, percent)}</dd></div>
    <div><dt>신저가</dt><dd>{valueOrMissing(point.low_pct, percent)}</dd></div>
    <div><dt>표본(종목×일)</dt><dd>{number.format(point.sample_size)} / {number.format(point.eligible_members)}</dd></div>
    <div><dt>집계 거래일</dt><dd>{point.coverage.observed_days} / {point.coverage.expected_days}일</dd></div>
  </dl>;
}

function ConstituentsNote({ info }: { info: BreadthConstituents }) {
  return <p className="muted small">
    <span className="diagnosis-warning small">{info.label}</span>{" "}
    {info.day && <><time dateTime={info.day}>{info.day}</time>에 </>}
    구성 {number.format(info.members)} 중 {number.format(info.judged)}종목 판정(일봉 없음 {number.format(info.missing)}
    {" · "}연속 일봉 252거래일 미만 {number.format(info.short_history)}) · 구성 기준일 <time dateTime={info.as_of}>{info.as_of}</time>
    <br />구성 출처 {info.source}
  </p>;
}

function baselineLines(baseline: PbrBaseline): DiagnosisLine[] {
  const lines = [
    ["−2σ", baseline.minus_2sd, "outer"], ["−1σ", baseline.minus_1sd, "inner"], ["평균", baseline.mean, "center"],
    ["+1σ", baseline.plus_1sd, "inner"], ["+2σ", baseline.plus_2sd, "outer"],
  ] as const;
  return lines.flatMap(([label, value, kind]) => value === null ? [] : [{ label, value, kind }]);
}

function DiagnosisMetrics({ data }: { data: MarketDiagnosisResponse }) {
  const { breadth, pbr } = data;
  const baseline = pbr.baseline;
  const lines = baselineLines(baseline);
  return (
    <div className="diagnosis-metrics">
      <MetricCard label="52주 신고가·신저가 차이" metric={breadth} format={points}>
        {breadth.constituents && <ConstituentsNote info={breadth.constituents} />}
        {breadth.latest && <BreadthFigures point={breadth.latest} />}
        {breadth.latest && <p className="diagnosis-line-key small"><span className="diagnosis-swatch" aria-hidden="true" />0%p 기준선</p>}
        <DiagnosisChart points={breadth.series} lines={[zero]} label="신고가·신저가" format={points}
          details={(point) => <BreadthFigures point={point} />} />
      </MetricCard>
      <MetricCard label="주가순자산비율 (PBR)" metric={pbr} format={pbrMultiple}>
        {baseline.start && <p className="muted small diagnosis-baseline">
          {baseline.end ? "기준 기간 " : "기준 시작 "}<time dateTime={baseline.start}>{baseline.start}</time>
          {baseline.end && <> ~ <time dateTime={baseline.end}>{baseline.end}</time></>}
          {` · 완료 ${number.format(baseline.count)}주`}
          {baseline.sd !== null && ` · 표준편차 ${pbrMultiple(baseline.sd)}`}
        </p>}
        {pbr.latest && baseline.reason === "insufficient_weeks" && <p className="muted small">기준선 산출에 필요한 완료 주가 부족합니다.</p>}
        {lines.length > 0 && <ul className="diagnosis-legend small" aria-label="PBR 기준선">
          {lines.map(({ label, value, kind }) => <li key={label}>
            <span className={`diagnosis-swatch ${kind}`} aria-hidden="true" />{label} <strong>{pbrMultiple(value)}</strong>
          </li>)}
        </ul>}
        <DiagnosisChart points={pbr.series} lines={lines} label="PBR" format={pbrMultiple}
          details={(point) => <p className="small muted">집계 거래일 {point.coverage.observed_days} / {point.coverage.expected_days}일</p>} />
      </MetricCard>
    </div>
  );
}

export default function MarketDiagnosis({ load }: { load: LoadDiagnosis }) {
  const heading = useId();
  const [index, setIndex] = useState<DiagnosisIndex>("kospi");
  const [range, setRange] = useState<DiagnosisRange>("3y");
  const [result, setResult] = useState<{ data: MarketDiagnosisResponse } | { error: string } | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    load(index, range, controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setResult(data?.index === index && data?.range === range
          ? { data } : { error: "요청한 지수·기간과 응답이 다릅니다." });
      },
      () => {
        if (!controller.signal.aborted) setResult({ error: "시장 위치 진단을 불러오지 못했습니다." });
      },
    );
    return () => controller.abort();
  }, [index, range, attempt, load]);

  const data = result && "data" in result ? result.data : null;
  return (
    <section className="card market-diagnosis" aria-labelledby={heading}>
      <div className="diagnosis-header">
        <h2 id={heading}>시장 위치 진단</h2>
        {data?.as_of && <span className="small muted">진단 기준일 <time dateTime={data.as_of}>{data.as_of}</time></span>}
      </div>
      <div className="diagnosis-controls">
        <ChoiceGroup label="진단 지수" choices={DIAGNOSIS_INDEXES} value={index} select={(next) => {
          if (next !== index) { setResult(null); setIndex(next); }
        }} />
        <ChoiceGroup label="진단 기간" choices={DIAGNOSIS_RANGES} value={range} select={(next) => {
          if (next !== range) { setResult(null); setRange(next); }
        }} />
      </div>
      {result === null ? <p className="muted small" role="status">{DIAGNOSIS_INDEXES[index]} 진단을 불러오는 중입니다.</p>
        : "error" in result ? <div className="diagnosis-header">
          <p className="error small" role="alert">{result.error}</p>
          <button type="button" className="secondary diagnosis-retry" onClick={() => { setResult(null); setAttempt((n) => n + 1); }}>
            진단 다시 시도
          </button>
        </div> : <DiagnosisMetrics data={result.data} />}
    </section>
  );
}
