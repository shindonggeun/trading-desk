import { useEffect, useRef } from "react";
import MorningBriefCard from "../components/MorningBriefCard";

function isBriefDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-")) return false;
  const utc = new Date(value + "T00:00:00Z");
  return Number.isFinite(utc.getTime()) && utc.toISOString().slice(0, 10) === value;
}

/** #573 알림(#571 push url /#/briefs/morning?date=…)으로 연 아침 시황 — 그날 브리핑을 펼친 채로 */
export default function MorningBriefPage({ query }: { query: URLSearchParams }) {
  const requested = query.get("date");
  const invalid = requested !== null && !isBriefDate(requested);
  const date = requested ?? undefined;
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, []);
  const selectDate = (selected: string) => {
    const next = new URLSearchParams(query);
    next.set("date", selected);
    window.location.hash = `#/briefs/morning?${next}`;
  };
  return (
    <div className="paper-page">
      <section className="card">
        <h1 ref={heading} tabIndex={-1} className="screen-title">아침 시황</h1>
        {invalid ? (
          <>
            <p className="error small" role="alert">브리핑 날짜가 올바르지 않습니다.</p>
            <a href="#/briefs/morning">최근 브리핑 보기</a>
          </>
        ) : <MorningBriefCard key={date ?? "latest"} date={date} onDateChange={selectDate} open />}
      </section>
    </div>
  );
}
