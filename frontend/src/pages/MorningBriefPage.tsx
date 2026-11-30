import MorningBriefCard from "../components/MorningBriefCard";

/** #573 알림(#571 push url /#/briefs/morning?date=…)으로 연 아침 시황 — 그날 브리핑을 펼친 채로 */
export default function MorningBriefPage({ query }: { query: URLSearchParams }) {
  const requested = query.get("date");
  const date = requested && /^\d{4}-\d{2}-\d{2}$/.test(requested) ? requested : undefined;
  const selectDate = (selected: string) => {
    const next = new URLSearchParams(query);
    next.set("date", selected);
    window.location.hash = `#/briefs/morning?${next}`;
  };
  return (
    <div className="paper-page">
      <section className="card">
        <h2>아침 시황</h2>
        <MorningBriefCard key={date ?? "latest"} date={date} onDateChange={selectDate} open />
      </section>
    </div>
  );
}
