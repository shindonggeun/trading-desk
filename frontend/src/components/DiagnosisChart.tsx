import { useMemo, useState, type PointerEvent, type ReactNode } from "react";
import type { DiagnosisPoint } from "../marketDiagnosis";

export type DiagnosisLine = { label: string; value: number; kind: "center" | "inner" | "outer" };

const WIDTH = 1000;
const HEIGHT = 200;
const GUTTER = 10;
const WEEK = 7 * 86_400_000;

function plotGeometry(points: DiagnosisPoint[], lines: DiagnosisLine[]) {
  const times = points.map(({ week }) => Date.parse(week));
  const first = times[0];
  const span = times[times.length - 1] - first;
  const x = (time: number) => span ? GUTTER + (time - first) / span * (WIDTH - 2 * GUTTER) : WIDTH / 2;
  const values = points.flatMap(({ value }) => value === null ? [] : [value]).concat(lines.map(({ value }) => value));
  const min = Math.min(...values), max = Math.max(...values);
  const padding = (max - min) * 0.1 || Math.max(Math.abs(min) * 0.1, 0.1);
  const top = max + padding, bottom = min - padding;
  const y = (value: number) => (top - value) / (top - bottom) * HEIGHT;
  const ticks = [top, (top + bottom) / 2, bottom];

  let path = "";
  const dots: { cx: number; cy: number; week: string }[] = [];
  points.forEach(({ value, week }, index) => {
    if (value === null) return;
    const joinsPrevious = index > 0 && points[index - 1].value !== null && times[index] - times[index - 1] === WEEK;
    const joinsNext = index < points.length - 1 && points[index + 1].value !== null && times[index + 1] - times[index] === WEEK;
    const cx = x(times[index]), cy = y(value);
    path += `${joinsPrevious ? "L" : "M"}${cx},${cy}`;
    if (!joinsPrevious && !joinsNext) dots.push({ cx, cy, week });
  });

  return { x, y, times, ticks, path, dots };
}

export default function DiagnosisChart<T extends DiagnosisPoint>({ points, lines, label, format, details }: {
  points: T[];
  lines: DiagnosisLine[];
  label: string;
  format: (value: number) => string;
  details: (point: T) => ReactNode;
}) {
  const [picked, setPicked] = useState<number | null>(null);
  const plot = useMemo(() => points.some(({ value }) => value !== null) ? plotGeometry(points, lines) : null, [points, lines]);
  if (!plot) return <p className="muted small">표시 기간의 주간 값이 없습니다.</p>;

  const index = Math.min(picked ?? points.length - 1, points.length - 1);
  const point = points[index];
  const valueText = point.value === null ? "결측" : format(point.value);
  const cursorX = plot.x(plot.times[index]);

  const pick = (event: PointerEvent<SVGSVGElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    const position = (event.clientX - bounds.left) / bounds.width * WIDTH;
    let nearest = 0;
    for (let i = 1; i < plot.times.length; i++) {
      if (Math.abs(plot.x(plot.times[i]) - position) < Math.abs(plot.x(plot.times[nearest]) - position)) nearest = i;
    }
    setPicked(nearest);
  };

  return (
    <div className="diagnosis-chart">
      <div className="diagnosis-plot">
        <div className="diagnosis-y" aria-hidden="true">{plot.ticks.map((tick) => <span key={tick}>{format(tick)}</span>)}</div>
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" aria-hidden="true"
          onPointerMove={(event) => { if (event.pointerType === "mouse") pick(event); }}
          onPointerDown={pick}>
          {plot.ticks.map((tick) => <line key={tick} className="diagnosis-gridline" x1="0" x2={WIDTH}
            y1={plot.y(tick)} y2={plot.y(tick)} vectorEffect="non-scaling-stroke" />)}
          {lines.map(({ kind, label: lineLabel, value }) => <line key={lineLabel} data-line={lineLabel} data-value={value}
            className={`diagnosis-ref ${kind}`} x1="0" x2={WIDTH} y1={plot.y(value)} y2={plot.y(value)}
            vectorEffect="non-scaling-stroke" />)}
          <path className="diagnosis-series" d={plot.path} vectorEffect="non-scaling-stroke" />
          {plot.dots.map(({ week, cx, cy }) => <line key={week} className="diagnosis-dot" x1={cx} x2={cx} y1={cy}
            y2={cy + 0.01} vectorEffect="non-scaling-stroke" />)}
          <line className="diagnosis-cursor" x1={cursorX} x2={cursorX} y1="0" y2={HEIGHT} vectorEffect="non-scaling-stroke" />
          {point.value !== null && <line className="diagnosis-dot" x1={cursorX} x2={cursorX} y1={plot.y(point.value)}
            y2={plot.y(point.value) + 0.01} vectorEffect="non-scaling-stroke" />}
        </svg>
        <div className="diagnosis-x" aria-hidden="true"><span>{points[0].week}</span><span>{points[points.length - 1].week}</span></div>
      </div>
      <label className="diagnosis-week">
        <span>조회할 주</span>
        <input type="range" min="0" max={Math.max(points.length - 1, 1)} value={index} disabled={points.length === 1}
          onChange={(event) => setPicked(event.currentTarget.valueAsNumber)} aria-label={`${label} 조회할 주`}
          aria-valuetext={`${point.week} 주, ${valueText}`} />
      </label>
      <div className="diagnosis-point" data-week={point.week}>
        <div className="diagnosis-point-value">
          <time dateTime={point.week}>{point.week}</time> 주 <strong>{valueText}</strong>
          {point.partial && <span className="diagnosis-warning">진행 중인 주</span>}
        </div>
        {point.as_of && <p className="small muted">집계 기준일 <time dateTime={point.as_of}>{point.as_of}</time></p>}
        {details(point)}
      </div>
    </div>
  );
}
