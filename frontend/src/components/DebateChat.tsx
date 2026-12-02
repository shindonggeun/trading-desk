import "../styles/screens/components_DebateChat.css"; // #1236 이 화면만 쓰는 전역 규칙 — 다른 import 보다 먼저(원래 순서 유지)
import { ChatMessage, SystemLine, ToolRow } from "./ChatMessage";
import type { DeskEvent } from "../types";

type Item = { kind: "event"; event: DeskEvent } | { kind: "tools"; events: DeskEvent[] };

/** Fold runs of consecutive tool calls into one row so the chat stays readable. */
function toItems(events: DeskEvent[]): Item[] {
  const items: Item[] = [];
  for (const e of events) {
    if (e.type === "plan" || e.type === "done") continue;
    const prev = items[items.length - 1];
    if (e.type === "tool") {
      if (prev?.kind === "tools") prev.events.push(e);
      else items.push({ kind: "tools", events: [e] });
    } else {
      items.push({ kind: "event", event: e });
    }
  }
  return items;
}

/**
 * #1236 토론 탭의 대화 줄 — 발언은 마크다운(react-markdown · remark, gzip 약 49KB)으로 그린다.
 * 분석 화면은 이 모듈을 lazy 로 받아, 요약 · 차트 · 근거 탭만 보는 동안에는 마크다운 청크를 받지 않는다.
 */
export default function DebateChat({ events }: { events: DeskEvent[] }) {
  return <>
    {toItems(events).map((item) =>
      item.kind === "tools" ? (
        <ToolRow key={`t${item.events[0].seq}`} events={item.events} />
      ) : item.event.type === "message" ? (
        <ChatMessage key={item.event.seq} event={item.event} />
      ) : (
        <SystemLine key={item.event.seq} event={item.event} />
      ),
    )}
  </>;
}
