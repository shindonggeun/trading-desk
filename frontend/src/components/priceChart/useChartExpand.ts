import { useEffect, useRef, useState } from "react";
import { type ChartCtxProps } from "./model";
import type { useChartLayers } from "./useChartLayers";

type Ctx = Pick<ChartCtxProps, "startExpanded" | "onClose"> &
  Pick<ReturnType<typeof useChartLayers>, "pickedRef" | "pickTrend">;

export function useChartExpand(c: Ctx) {
  const { startExpanded, onClose, pickedRef, pickTrend } = c;
  // 크게 보기(#97): 브라우저 전체 화면을 쓰고, 안 되면(iOS Safari 등) 화면을 꽉 채운 고정 레이어로.
  const section = useRef<HTMLElement>(null);
  const [expanded, setExpanded] = useState(startExpanded);
  const native = useRef(false);
  const closing = useRef(false); // Esc 와 fullscreenchange 가 같이 와도 한 번만(onClose 가 뒤로 가기라 두 번이면 두 화면을 건넌다)
  const close = () => {
    if (closing.current) return;
    closing.current = true;
    if (native.current && document.fullscreenElement) document.exitFullscreen().catch(() => {});
    native.current = false;
    if (onClose) onClose();
    else setExpanded(false);
  };
  const open = () => {
    closing.current = false;
    setExpanded(true);
    const el = section.current;
    if (el?.requestFullscreen && document.fullscreenEnabled) {
      el.requestFullscreen({ navigationUI: "hide" }).then(() => (native.current = true), () => {});
    }
  };
  useEffect(() => {
    if (!expanded) return;
    // 브라우저 전체 화면을 Esc 로 나가면 크게 보기도 끝낸다
    const onFs = () => {
      if (native.current && !document.fullscreenElement) close();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;   // #539 위 층(상세 분석 확인 칸)이 먼저 닫았다
      if (menu.current?.open) {
        menu.current.open = false; // 열린 표시 메뉴만 닫는다
        return;
      }
      if (pickedRef.current) { pickTrend(null); return; }   // #531 고른 추세선이 있으면 그것만 푼다
      close();
    };
    document.addEventListener("fullscreenchange", onFs);
    document.addEventListener("keydown", onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden"; // 뒤 화면이 같이 스크롤되지 않게
    return () => {
      document.removeEventListener("fullscreenchange", onFs);
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [expanded]);

  // 표시 메뉴는 바깥을 누르면 닫는다(카드 · 크게 보기 모두)
  const menu = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      const m = menu.current;
      if (m?.open && !m.contains(e.target as Node)) m.open = false;
    };
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, []);

  return { expanded, section, menu, close, open };
}
