import { api, primeGets } from "./api";
import type { LineTf } from "./types";
import { prefetchRoute } from "./lazyPages";
import { isKrxTicker } from "./ticker";
import { loadReadPrefs } from "./chartReadPrefs";
import { askedInterval, barsWanted, candleIndicators, levelsWanted, linesWanted, loadPrefs, startReadPrefs } from "./components/priceChart/prefs";

/**
 * #1342 큰 차트 주소(#/chart/<종목>)에 들어오는 순간, 화면 코드(ChartView)와 나란히 차트 청크와 첫 그리기 데이터를 받기 시작한다.
 * 예전에는 ChartView → PriceChart → ChartReadSection 청크를 차례로 받은 뒤에야 훅이 데이터를 불러, 휴대폰(RTT 165ms)에서
 * 경로를 안 뒤 1초 넘게 놀았다. 요청은 차트 훅과 같은 함수(priceChart/prefs.ts)로 만들고, 훅의 첫 호출이 api.ts 의
 * primeGets 로 받은 응답을 한 번 이어받는다. 분석 기록(run=)을 붙인 주소는 선 기준이 분석을 따라 바뀌어 미리 받지 않는다.
 */
let last: string | null = null;

/** App 이 화면을 정할 때마다 부른다 — 같은 주소에 머무는 동안은 한 번만, 다른 화면으로 가면 잊는다 */
export function prefetchChart(route: string, ticker: string | null, rawQuery: string | undefined) {
  if (!ticker) {
    last = null;
    return;
  }
  if (route === last) return;
  last = route;
  // 순서: 화면 코드(ChartView) → 첫 데이터 → 차트 청크. 연결 수가 모자라면(HTTP/1.1) 먼저 낸 것이 먼저 간다 —
  // 화면 코드가 차트 청크 · 데이터 뒤로 밀리면 오히려 늦어진다
  prefetchRoute(route);
  const query = new URLSearchParams(rawQuery ?? "");
  const readOn = startReadPrefs(loadReadPrefs(), query.get("read") === "1").on;
  // 가려진 탭(가운데 클릭으로 연 차트)은 데이터를 미리 받지 않는다 — 훅의 주기 요청은 탭이 보일 때까지 쉬어 미리 받은 응답이 묵는다
  if (!query.get("run") && document.visibilityState !== "hidden") primeFirstGets(ticker, query, readOn);
  // 차트 카드 · 차트 읽기 칸 청크 — ChartView 청크를 받은 뒤 차례로 받던 것(분석 화면 차트 탭의 지연 로드는 그대로).
  // 읽기 칸을 끈 사람은 그 청크를 그리지 않으니 받지 않는다
  void import("./components/PriceChart").catch(() => {});
  if (readOn) void import("./components/priceChart/ChartReadSection").catch(() => {});
}

function primeFirstGets(ticker: string, query: URLSearchParams, readOn: boolean) {
  // ChartView · useReadingState 와 같은 규칙: 주소의 주기(알림 봉 주기는 빼고) → 기억한 주기, 기억한 표시(첫 그리기는 초보 모드 전)
  const prefs = loadPrefs();
  const interval = askedInterval(query.get("interval")) ?? prefs.interval;
  const show = prefs.show;
  primeGets([
    () => api.candles(ticker, interval, barsWanted(interval, 1), candleIndicators(show), false),
    readOn && (() => api.chartRead(ticker)),
    levelsWanted(show, "now") && (() => api.levels(ticker)),
    show.gaps && (() => api.gaps(ticker)),
    linesWanted(show, interval, false) && (() => api.lines(ticker, interval as LineTf)),
    // 국장 종목 화면 머리줄(KrStockHead)의 현재가 — 차트 청크와 같은 때 받으면 대역폭을 나눠 늦게 오던 것(같은 호출)
    isKrxTicker(ticker) && (() => api.board([ticker])),
  ]);
}
