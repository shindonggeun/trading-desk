import "../styles/screens/components_BottomZoneBrief.css"; // #1236 이 화면만 쓰는 전역 규칙 — 다른 import 보다 먼저(원래 순서 유지)
import { useEffect, useState } from "react";
import { api, batchGet } from "../api";
import { price } from "../format";
import { guestParts, isGuestView } from "../guestView";
import type { BottomZone } from "../types";
import { BottomStageBadge } from "./BottomZoneCard";

/** 늘 보이는 주요 지수 */
const INDICES: { ticker: string; name: string }[] = [
  { ticker: "^KS11", name: "코스피" },
  { ticker: "^NDX", name: "나스닥100" },
  { ticker: "^SOX", name: "필라델피아 반도체" },
];
const RANK: Record<string, number> = { none: 0, watch: 1, approach: 2, bottom: 3 };

type Row = { ticker: string; name: string; z: BottomZone | null };

/** 대시보드 "인생 타점" 구역(#241): 주요 지수는 늘, 즐겨찾기는 "접근" 이상인 것만 한 줄씩. */
export default function BottomZoneBrief() {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [done, setDone] = useState(false);
  useEffect(() => {
    let alive = true;
    (async () => {
      const favs = await api.favorites().catch(() => []);
      const wanted = [...INDICES, ...favs.filter((f) => !INDICES.some((i) => i.ticker === f.ticker))
        .map((f) => ({ ticker: f.ticker, name: f.name ?? f.ticker }))];
      // #705 지수 · 즐겨찾기 전부 한 번에(예전: 종목마다 1건, 즐겨찾기 14개면 17건)
      // #1403 guest 는 서버가 이 묶음을 두 종목씩만 읽어 27종목이 냉간에 2.7초다 — 지수를 먼저 그리고 즐겨찾기는 이어서 채운다
      const out: Row[] = [];
      for (const part of isGuestView() ? guestParts(wanted, INDICES.length) : [wanted]) {
        const zs = await batchGet<BottomZone>("bottom-zone", part.map((w) => w.ticker), {}, (t) => api.bottomZone(t));
        if (!alive) return;
        out.push(...part.map((w) => ({ ...w, z: zs[w.ticker] ?? null })));
        setRows([...out]);
      }
      setDone(true);
    })();
    return () => { alive = false; };
  }, []);
  if (rows === null) return <p className="muted small">불러오는 중…</p>;
  const index = new Set(INDICES.map((i) => i.ticker));
  const shown = rows.filter((r) => r.z?.supported && (index.has(r.ticker) || RANK[r.z.stage ?? "none"] >= RANK.approach));
  const favCount = rows.filter((r) => !index.has(r.ticker)).length;
  const favShown = shown.filter((r) => !index.has(r.ticker)).length;
  return (
    <div className="bz-brief">
      <ul className="bz-rows">
        {shown.map((r) => (
          <li key={r.ticker}>
            <a href={`#/chart/${encodeURIComponent(r.ticker)}?interval=1w`} className="bz-row">
              <span className="bz-name">{r.name}</span>
              <BottomStageBadge z={r.z as BottomZone} />
              <span className="num small">{r.z?.score}점</span>
              <span className="num small muted">−{r.z?.drawdown_pct}%</span>
              {r.z?.ladder && r.z.ladder.length > 0 && RANK[r.z.stage ?? "none"] >= RANK.approach && (
                <span className="small muted bz-row-ladder">
                  줍줍 {r.z.ladder.filter((s) => s.status !== "passed").map((s) => price(s.price)).join(" → ")}
                </span>
              )}
            </a>
          </li>
        ))}
      </ul>
      {!done && <p className="muted small">즐겨찾기 종목을 살펴보는 중…</p>}
      {done && favCount > 0 && favShown === 0 && <p className="muted small">즐겨찾기 중 "접근" 이상인 종목은 지금 없습니다.</p>}
      <p className="muted small">주봉 · 월봉 기준 장기 바닥권 판단(규칙) — 예측이 아닙니다. 종목을 누르면 차트에서 분할 매수 선을 봅니다.</p>
    </div>
  );
}
