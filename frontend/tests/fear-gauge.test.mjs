import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

test("VKOSPI shows relative results and unknown states while VIX keeps its absolute bands", async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false } });
  try {
    const { default: FearGauge } = await server.ssrLoadModule("/src/components/FearGauge.tsx");
    const item = {
      key: "vkospi", name: "VKOSPI", value: 50, prev_day: 52, prev_week: 58,
      band: "extreme_fear", band_ko: "극단적 공포", source: "synthetic", as_of: "2026-11-17",
    };
    const render = (props) => renderToStaticMarkup(createElement(FearGauge, { item: props }));
    const dated = {
      as_of: "2026-11-16", status: "available", percentile: 0, samples: 200,
      baseline_from: "2025-11-17", baseline_to: "2026-11-13",
    };
    const html = render({ ...item, relative: { window_sessions: 252, min_history: 200, points: {
      value: { ...dated, as_of: null, status: "unconfirmed_source", percentile: null },
      prev_day: dated,
      prev_week: { ...dated, as_of: "2026-11-10", status: "history_delayed", percentile: null },
    } } });
    assert.match(html, /KRX 종가 252거래일 기준 · 최소 200표본/);
    assert.match(html, /판정 불가 · KRX 종가 미확인/);
    assert.match(html, /백분위 0 · 200표본/);
    assert.match(html, /판정 불가 · KRX 종가 누락·지연/);
    assert.doesNotMatch(html, /극단적 공포|fg-needle|<svg/);
    // #1323 장중 값은 잠정 백분위, 미확인 사유는 실제 이력 출처로 말한다
    const kis = render({ ...item, relative: { window_sessions: 252, min_history: 200, history_origin: "kis", points: {
      value: { ...dated, as_of: "2026-11-17", status: "provisional", percentile: 37 },
      prev_day: { ...dated, status: "unconfirmed_source", percentile: null },
      prev_week: dated,
    } } });
    assert.match(kis, /한국투자증권 종가 252거래일 기준/);
    assert.match(kis, /잠정 백분위 37 · 장중 · 200표본/);
    assert.match(kis, /판정 불가 · 한투 종가 미확인/);
    assert.doesNotMatch(kis, /KRX 종가 미확인/);
    assert.match(render(item), /판정 불가/);
    assert.doesNotMatch(render(item), /극단적 공포/);
    assert.match(render({ ...item, key: "vix", name: "VIX" }), /극단적 공포/);
    assert.match(render({ ...item, key: "vix", name: "VIX" }), /fg-needle/);
  } finally {
    await server.close();
  }
});
