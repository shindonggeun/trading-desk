import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, clearApiCache, SESSION_CHANGE_KEY, setUnauthorizedHandler, Unauthorized } from "./api";
import type { DeskConfig } from "./types";
import LoginForm from "./components/LoginForm";
import { createLineWatchScope, LineWatchScopeContext } from "./lineSignals";
import { ChartMemoAccount } from "./chartMemoAccount";
import { clearDayCallSnapshot } from "./dayCallSnapshot";
import { clearGuestView } from "./guestView";
import { prefetchChart } from "./chartPrefetch";
import Dashboard from "./pages/Dashboard";
import SectionBoundary from "./components/SectionBoundary";
import ChunkFailed from "./components/ChunkFailed";
import { activeNav, KR_FLOW_BOARD_ROUTE, MARKET_WATCHBOARD_ROUTE, NAV, navigation, US_FLOW_BOARD_ROUTE } from "./nav";
import { openMini } from "./miniWindow";
// #537 대시보드 밖 화면은 갈 때 받는다(메뉴에 올리면 미리)
import {
  Backtest, CalendarView, Charts, ChartView, Chat, DayCallRecord, FuturesView, Funds, Halving, History, KrFlowBoard, Live, MarketWatchboard, MiniWindow, MorningBriefPage, Paper, prefetchRoute,
  Reports, Review, RunView, Sectors, Settings, Tips, UsFlowBoard, WeeklyMap,
} from "./lazyPages";
import ChatWidget from "./components/ChatWidget";
import AppNotices from "./components/AppNotices";
import ScreenHelp from "./components/ScreenHelp";
import FlowAlertToast, { FLOW_ROUTE } from "./components/FlowAlertToast";
import FundsAlert from "./components/FundsAlert";
import StatusDot from "./components/StatusDot";
import { resetFavorites } from "./favorites";
import TourPrompt from "./components/TourPrompt";
import { goAndStart, startTour, tourForRoute } from "./tourState";

function safeDecode(v: string): string {
  try {
    return decodeURIComponent(v);
  } catch {
    return v;
  }
}

function useHashRoute(): string {
  const [hash, setHash] = useState(() => window.location.hash || "#/");
  useEffect(() => {
    const onChange = (e: HashChangeEvent) => {
      navigation.moved = true;
      navigation.prev = new URL(e.oldURL).hash || "#/";
      setHash(window.location.hash || "#/");
    };
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return hash;
}

function announceSessionChange() {
  try {
    localStorage.setItem(SESSION_CHANGE_KEY, `${Date.now()}-${Math.random()}`);
  } catch {
    // The current tab still updates when browser storage is unavailable.
  }
}

/**
 * 스크립트로만 포커스를 준다. tabindex=-1 은 포커스를 가진 동안만 붙인다 — 계속 두면 본문 아무 곳이나
 * 마우스로 눌러도 main 이 포커스를 받아, 다음 Tab 이 누른 자리가 아니라 본문 맨 앞에서 시작한다.
 */
function focusByScript(el: HTMLElement, preventScroll: boolean) {
  if (!el.hasAttribute("tabindex")) {
    el.tabIndex = -1;
    el.addEventListener("blur", () => el.removeAttribute("tabindex"), { once: true });
  }
  el.focus({ preventScroll });
}

// 화면 코드 · 데이터를 받는 동안(불러오는 중 화면 → 본 화면) 제목이 늦게 그려지거나 새 요소로 바뀌면 포커스가 따라간다.
// 사람이 그 사이 포커스를 다른 곳으로 옮기면 바로 그만둔다.
const TITLE_WAIT_MS = 5000;
let stopTitleWait: (() => void) | null = null;

/**
 * 화면이 바뀌면 키보드 · 스크린리더 포커스를 새 화면 제목(h1)으로 옮긴다(#1215).
 * 제목이 아직 없으면 main 에 둔다. 건너뛰기 링크는 main 으로만.
 */
function focusScreen(main: HTMLElement | null, preferTitle: boolean) {
  stopTitleWait?.();
  if (!main) return;
  if (!preferTitle) return focusByScript(main, false);
  let target: HTMLElement = main.querySelector<HTMLElement>("h1") ?? main;
  // 스크롤은 건드리지 않는다 — 딥링크(#/settings?notify 등)가 스스로 옮긴 자리를 지킨다
  const place = () => focusByScript(target, true);
  place();
  const observer = new MutationObserver(() => {
    const now = document.activeElement;
    const lost = !target.isConnected && (now === null || now === document.body);
    if (now !== target && !lost) return stop();
    const title = main.querySelector<HTMLElement>("h1");
    if (title && title !== target) target = title;
    else if (lost) target = main;
    else return;
    place();
  });
  const timer = window.setTimeout(() => stop(), TITLE_WAIT_MS);
  const stop = () => {
    observer.disconnect();
    window.clearTimeout(timer);
    if (stopTitleWait === stop) stopTitleWait = null;
  };
  stopTitleWait = stop;
  observer.observe(main, { childList: true, subtree: true });
}

/** 같은 화면 안의 이동(쿼리 · 분석 탭)은 포커스를 옮기지 않도록 화면 단위로만 비교한다. */
function screenKey(route: string): string {
  const path = route.split("?")[0] || "#/";
  return path.match(/^#\/runs\/[\w-]+/)?.[0] ?? path;
}

export default function App() {
  const route = useHashRoute();
  // undefined = still asking the server; null = signed out.
  const [user, setUser] = useState<string | null | undefined>(undefined);
  const lineWatchScope = useMemo(() => user ? createLineWatchScope() : null, [user]);
  const [config, setConfig] = useState<DeskConfig | null>(null);
  const [offline, setOffline] = useState(false);
  const retrySession = useRef<(() => void) | null>(null);
  const mainRef = useRef<HTMLElement>(null);

  useEffect(() => {
    let stale = false;
    let sessionCheck: "checking" | "unavailable" | "settled" = "checking";
    let retryOnFailure = false;

    const checkSession = async () => {
      sessionCheck = "checking";
      try {
        const me = await api.sessionMe();
        if (stale || sessionCheck !== "checking") return;
        sessionCheck = "settled";
        setOffline(false);
        setUser(me.username);
      } catch (err) {
        if (stale || sessionCheck !== "checking" || err instanceof Unauthorized) return;
        sessionCheck = "unavailable";
        setOffline(true);
        if (retryOnFailure) {
          retryOnFailure = false;
          void checkSession();
        }
      }
    };
    const retry = () => {
      if (!stale && sessionCheck === "unavailable") void checkSession();
    };
    const onOnline = () => {
      // 네트워크 복귀 이벤트가 기존 요청의 실패보다 먼저 올 수 있다.
      if (sessionCheck === "checking") retryOnFailure = true;
      else retry();
    };

    const onSessionChange = (event: StorageEvent) => {
      if (event.key !== SESSION_CHANGE_KEY || !event.newValue) return;
      stale = true;
      clearApiCache();
      clearGuestView();   // #1403 새로 읽기 직전에 온 앞 계정의 응답이 표시를 다시 쓰지 않게
      resetFavorites();
      setUser(undefined);
      window.location.reload();
    };
    retrySession.current = retry;
    window.addEventListener("storage", onSessionChange);
    window.addEventListener("online", onOnline);
    setUnauthorizedHandler(() => {
      if (stale) return;
      clearDayCallSnapshot();  // #1254 세션이 끝나면 오늘 방향 직전 값도 지운다
      sessionCheck = "settled";
      setOffline(false);
      setUser(null);
    });
    void checkSession();
    return () => {
      stale = true;
      retrySession.current = null;
      window.removeEventListener("storage", onSessionChange);
      window.removeEventListener("online", onOnline);
    };
  }, []);

  // 로그아웃 · 세션 만료면 즐겨찾기를 비운다 — 다음 로그인(다른 계정이어도)이 처음부터 읽는다(#135).
  // 로그인 쪽에서 비우면 이미 읽기 시작한 화면(자식 효과가 먼저 돈다)의 읽기를 버리게 된다.
  useEffect(() => {
    if (user === null) {
      resetFavorites();
      // #1254 로그아웃 요청 중에 도착한 오늘 방향 응답이 다시 써 둔 값까지 — 카드가 내려간(정리 끝난) 뒤 한 번 더 지운다
      clearDayCallSnapshot();
      clearGuestView();   // #1403 다음 로그인은 다른 계정일 수 있다
    }
  }, [user]);

  useEffect(() => {
    if (user) api.config().then(setConfig).catch(() => setConfig(null));
    else setConfig(null);
  }, [user]);

  const logout = useCallback(async () => {
    clearDayCallSnapshot();  // #1254 오늘 방향 직전 값(계정 값)은 로그아웃 요청 결과와 상관없이 지운다
    await api.logout().then(announceSessionChange).catch(() => {});
    setUser(null);
    window.location.hash = "#/";
  }, []);

  // #1217 티커 없는 큰 차트 주소(#/chart, #/chart/)는 차트 화면(#/charts)으로 — 내비만 켜지고 본문이 대시보드가 되지 않게
  useEffect(() => {
    const bare = route.match(/^#\/chart\/?(?:\?(.*))?$/);
    if (bare) window.location.replace(bare[1] ? `#/charts?${bare[1]}` : "#/charts");
  }, [route]);

  // #362 알림 · 토스트의 "#/market" → 대시보드 시장 수급 카드의 "오늘 장중" 탭
  useEffect(() => {
    if (route === FLOW_ROUTE) window.location.replace("#/?flow=intraday");
  }, [route]);

  const runMatch = route.match(/^#\/runs\/([\w-]+)/);
  const onSettings = route.startsWith("#/settings");
  const onReview = route.startsWith("#/review");
  const onLive = route.startsWith("#/live");
  const onWatchboard = MARKET_WATCHBOARD_ROUTE.test(route);
  const onKrFlowBoard = KR_FLOW_BOARD_ROUTE.test(route);
  const onUsFlowBoard = US_FLOW_BOARD_ROUTE.test(route);
  const onHistory = route.startsWith("#/history");
  const onSectors = route.startsWith("#/sectors");
  const onBacktest = route.startsWith("#/backtest");
  const weeklyMatch = route.match(/^#\/weekly(?:\?(.*))?$/);
  const chartsMatch = route.match(/^#\/charts(?:\?(.*))?$/);
  const calendarMatch = route.match(/^#\/calendar(?:\?(.*))?$/);
  const chatMatch = route.match(/^#\/chat(?:\?(.*))?$/);
  const tipsMatch = route.match(/^#\/tips(?:\?(.*))?$/);
  const fundsMatch = route.match(/^#\/funds(?:\?(.*))?$/);   // #484 기관 포트폴리오(13F)
  const reportsMatch = route.match(/^#\/reports(?:\/([\w-]+))?(?:\?.*)?$/);   // #496 초보자 리포트(알림 url /#/reports/{id})
  const halvingMatch = route.match(/^#\/halving(?:\?.*)?$/);   // #515 비트코인 반감기 사이클
  const onPaper = route === "#/paper" || route.startsWith("#/paper?");   // #528 모의 투자
  const onDayCall = route === "#/day-call" || route.startsWith("#/day-call?");   // #573 오늘 방향 적중 기록
  const morningMatch = route.match(/^#\/briefs\/morning(?:\?(.*))?$/);   // #573 아침 시황(알림 url, #571)
  const futuresMatch = route.match(/^#\/futures(?:\?(.*))?$/);   // #444 코스피200 선물 시세
  // 큰 차트(#97): #/chart/<티커>?run=…&interval=…
  const chartMatch = route.match(/^#\/chart\/([^?]+)(?:\?(.*))?$/);
  // #1342 차트 주소면 화면 코드와 나란히 차트 청크 · 첫 데이터를 받기 시작한다(같은 주소에 한 번 — 렌더마다 불러도 된다)
  prefetchChart(route, user && chartMatch ? safeDecode(chartMatch[1]) : null, chartMatch?.[2]);

  // #1215 화면 전환(메뉴 · 분석 제출 → #/runs/<id>) · 로그인 · 로그아웃 뒤 포커스를 새 화면으로. 첫 진입은 그대로 둔다
  const focusKey = user ? screenKey(route) : user === null ? "login" : "pending";
  const lastFocusKey = useRef<string | null>(null);
  useEffect(() => {
    const prev = lastFocusKey.current;
    lastFocusKey.current = focusKey;
    if (prev === null || prev === "pending" || prev === focusKey) return;
    // 새 화면이 마운트하며 스스로 포커스를 정했으면(로그인 이메일 칸 autoFocus 등) 그대로 둔다
    const main = mainRef.current, now = document.activeElement;
    if (main && now && now !== main && main.contains(now)) return;
    focusScreen(main, true);
  }, [focusKey]);

  const here = activeNav(route);
  // #561 휴대폰 하위 메뉴: 고른 항목을 보이는 곳으로 옮기고, 줄 밖에 더 있으면 그 끝을 흐린다
  const subNav = useRef<HTMLElement>(null);
  const [subMore, setSubMore] = useState({ left: false, right: false });
  const measureSub = useCallback(() => {
    const el = subNav.current;
    if (!el) return;
    const left = el.scrollLeft > 1, right = el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
    setSubMore((m) => (m.left === left && m.right === right ? m : { left, right }));
  }, []);
  useEffect(() => {
    const el = subNav.current;
    const active = el?.querySelector<HTMLElement>("a.active");
    if (el && active && el.scrollWidth > el.clientWidth) {
      const target = active.offsetLeft - (el.clientWidth - active.offsetWidth) / 2;
      el.scrollLeft = Math.max(0, Math.min(target, el.scrollWidth - el.clientWidth));
    }
    measureSub();
  }, [route, measureSub]);
  useEffect(() => {
    window.addEventListener("resize", measureSub);
    return () => window.removeEventListener("resize", measureSub);
  }, [measureSub]);

  // #582 작은 창(팝업으로 연 #/mini) — 머리글 · 메뉴 없이 그 화면만. 세션이 끝나면 화면 안에서 안내한다
  // #1309 본 화면처럼 오류 경계로 감싼다 — 배포 직후 옛 청크가 404 여도 창 전체가 하얗게 되지 않고 새로 고침을 안내한다
  if (route.startsWith("#/mini")) return (
    <SectionBoundary fallback={<div className="mini"><ChunkFailed compact /></div>}>
      <Suspense fallback={null}><MiniWindow /></Suspense>
    </SectionBoundary>
  );

  return (
    <div className="shell">
      {/* #1215 첫 Tab — 메뉴 약 20개를 건너뛴다. 해시 라우터라 기본 이동(#main)은 막고 포커스만 옮긴다 */}
      <a className="skip-link" href="#main" onClick={(e) => { e.preventDefault(); focusScreen(mainRef.current, false); }}>본문으로 건너뛰기</a>
      <header className="topbar">
        <a className="brand tap-target" href="#/">
          <span className="brand-mark">TD</span> Trading Desk
        </a>
        {user && (
          <nav aria-label="메뉴" className="nav-main">
            {NAV.map((g) => (
              <a key={g.id} href={g.items[0].href} className={here?.group.id === g.id ? "active" : ""}
                onPointerEnter={() => prefetchRoute(g.items[0].href)} onFocus={() => prefetchRoute(g.items[0].href)}
                aria-current={here?.group.id === g.id ? "page" : undefined}>{g.label}</a>
            ))}
          </nav>
        )}
        {user && here && here.group.items.length > 1 && (
          <nav aria-label={`${here.group.label} 하위 메뉴`} className={`nav-sub${subMore.left ? " more-left" : ""}${subMore.right ? " more-right" : ""}`}
            ref={subNav} onScroll={measureSub}>
            {here.group.items.map((i) => (
              <a key={i.href} href={i.href} className={here.item === i ? "active" : ""}
                onPointerEnter={() => prefetchRoute(i.href)} onFocus={() => prefetchRoute(i.href)}
                aria-current={here.item === i ? "page" : undefined}>{i.label}</a>
            ))}
          </nav>
        )}
        <div className="topbar-right">
          {config?.fake_runs && <span className="pill pill-warn">FAKE 모드</span>}
          {offline && <span className="pill pill-bad">API 연결 안 됨</span>}
          {user && (
            <>
              <span className="pill pill-user" title={user}>{user}</span>
              {/* #491 지금 화면의 안내 투어 */}
              <button type="button" className="topbar-help" aria-label="이 화면 안내" title="이 화면 안내"
                onClick={() => { void startTour(tourForRoute(route)).then((r) => { if (r === "empty") void goAndStart("dashboard"); }); }}>?</button>
              {/* #624 늦거나 멈춘 데이터 원천이 있을 때만 — 누르면 설정의 상태 칸 */}
              <StatusDot />
              {/* #582 회사에서 조용히 띄워 두는 작은 창 */}
              <button type="button" className="topbar-mini" aria-label="작은 창 띄우기" title="작은 창 띄우기(늘 위)"
                onClick={() => { void openMini(); }}>▭</button>
              <a href="#/settings" className={`topbar-settings${onSettings ? " active" : ""}`} aria-label="설정"
                onPointerEnter={() => prefetchRoute("#/settings")} onFocus={() => prefetchRoute("#/settings")}
                aria-current={onSettings ? "page" : undefined} title="설정">⚙<span className="topbar-settings-label"> 설정</span></a>
              <button type="button" className="logout" onClick={logout}>로그아웃</button>
            </>
          )}
        </div>
      </header>
      {/* #491 처음 로그인한 브라우저에 대시보드 둘러보기 제안 */}
      {user && (route === "" || route === "#/" || route.startsWith("#/?")) && <TourPrompt />}
      {/* #451 연결 없음 · 앱으로 설치 안내 */}
      <AppNotices />
      {user && here && !chartMatch && <ScreenHelp id={onUsFlowBoard ? "usFlowBoard" : here.item.id} />}

      {/* #537 화면 코드를 받는 동안은 짧은 안내 — 머리줄 · 메뉴는 그대로 */}
      {/* 배포 뒤 오래 열어 둔 탭은 옛 화면 조각이 없어 받기에 실패한다 — 앱 전체가 내려가지 않게 이 자리만 안내(화면을 바꾸면 다시 시도) */}
      <LineWatchScopeContext.Provider value={lineWatchScope}>
      <ChartMemoAccount.Provider value={user ?? null}>
      {/* #1215 본문 영역은 여기 main 하나 — 화면 컴포넌트는 main 을 만들지 않는다 */}
      <main id="main" ref={mainRef} className="app-main">
      <SectionBoundary key={JSON.stringify([user, route.split("?")[0]])} fallback={<div className="page-loading"><ChunkFailed /></div>}>
      <Suspense fallback={<div className="page-loading"><p className="empty-state">화면 불러오는 중…</p></div>}>
      {user === undefined ? offline && (
        <div className="card login-card">
          <h1 className="screen-title">연결을 확인해 주세요</h1>
          <p className="muted small">서버에 연결하면 로그인 상태를 다시 확인할 수 있습니다.</p>
          <button type="button" onClick={() => retrySession.current?.()}>다시 시도</button>
        </div>
      ) : user === null ? (
        <LoginForm onLoggedIn={(name) => {
          setOffline(false);
          setUser(name);
          announceSessionChange();
        }} />
      ) : chartMatch ? (
        <ChartView key={route} ticker={safeDecode(chartMatch[1])} query={new URLSearchParams(chartMatch[2] ?? "")} />
      ) : onHistory ? (
        <History />
      ) : onLive ? (
        <Live />
      ) : onWatchboard ? (
        <MarketWatchboard />
      ) : onKrFlowBoard ? (
        <KrFlowBoard />
      ) : onUsFlowBoard ? (
        <UsFlowBoard />
      ) : onSectors ? (
        <Sectors />
      ) : onReview ? (
        <Review />
      ) : chartsMatch ? (
        <Charts query={new URLSearchParams(chartsMatch[1] ?? "")} />
      ) : chatMatch ? (
        <Chat key={route.split("thread=")[1] ?? ""} query={new URLSearchParams(chatMatch[1] ?? "")} />
      ) : calendarMatch ? (
        <CalendarView query={new URLSearchParams(calendarMatch[1] ?? "")} />
      ) : tipsMatch ? (
        <Tips key={route} query={new URLSearchParams(tipsMatch[1] ?? "")} />
      ) : fundsMatch ? (
        <Funds query={new URLSearchParams(fundsMatch[1] ?? "")} />
      ) : reportsMatch ? (
        <Reports id={reportsMatch[1] ?? null} />
      ) : halvingMatch ? (
        <Halving />
      ) : onPaper ? (
        <Paper />
      ) : onDayCall ? (
        <DayCallRecord />
      ) : morningMatch ? (
        <MorningBriefPage query={new URLSearchParams(morningMatch[1] ?? "")} />
      ) : futuresMatch ? (
        <FuturesView query={new URLSearchParams(futuresMatch[1] ?? "")} />
      ) : weeklyMatch ? (
        <WeeklyMap query={new URLSearchParams(weeklyMatch[1] ?? "")} />
      ) : onBacktest ? (
        <Backtest />
      ) : onSettings ? (
        <Settings />
      ) : runMatch ? (
        <RunView key={runMatch[1]} runId={runMatch[1]} />
      ) : (
        <Dashboard />
      )}
      </Suspense>
      </SectionBoundary>
      </main>
      </ChartMemoAccount.Provider>
      </LineWatchScopeContext.Provider>
      {/* #340 어디서든 오른쪽 아래에서 여는 AI 채팅(채팅 크게 보기 화면에선 숨김) */}
      {user && <ChatWidget />}
      {/* #362 장중 수급 전향을 앱 안 토스트로 */}
      {user && <FlowAlertToast />}
      {/* #484 새 13F 공시 */}
      {user && <FundsAlert />}
    </div>
  );
}
