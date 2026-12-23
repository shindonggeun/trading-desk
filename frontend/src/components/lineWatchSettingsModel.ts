import type { LineWatch, LineWatchRule, LineWatchSupport, LineWatchChannels, NotifyChannelId } from "../api";

export interface AutoWatchView {
  on: boolean; available: boolean; always: string[]; held: string[]; note: string | null;
  timeframes: string[]; events: string[];           // 보유 종목
  alwaysTimeframes: string[]; alwaysEvents: string[];   // 항상 보는 종목(NQ=F)
}

const chosen = (events: Partial<Record<string, boolean>> | undefined) =>
  Object.entries(events ?? {}).filter(([, value]) => value).map(([event]) => event);

/** #1284 자동으로 보는 종목(NQ=F · 보유 종목)을 보여 줄 모양. 예전 서버(auto 없음)면 null. */
export function autoWatch(watch: Pick<LineWatch, "enabled" | "holdings" | "auto">): AutoWatchView | null {
  const auto = watch.auto;
  if (!auto) return null;
  const on = watch.holdings !== false;
  const held = on && auto.holdings_available ? auto.held : [];
  // #1429 전 서버는 보유 종목도 NQ=F 와 같은 값을 썼다
  const timeframes = auto.held_timeframes ?? auto.timeframes ?? [];
  const events = chosen(auto.held_events ?? auto.events);
  const note = !auto.holdings_available ? "보호 모드에서는 보유 종목을 읽지 않아요."
    : !on ? null
    : !watch.enabled ? "선 알림을 켜면 보유 종목을 읽어 와요."
    : timeframes.length > 0 && events.length === 0 ? "보유 종목에 쓰는 알림 유형(닿음 · 돌파·이탈 · 되돌림)이 모두 꺼져 있어 알리지 않아요."
    : held.length > 0 ? null
    // #1446 역할을 나눈 서버: 감시하는 프로세스의 목록이 이 응답에 오지 않는다
    : auto.held_elsewhere === true ? "보유 종목 감시는 서버의 다른 프로그램이 맡고 있어 여기에 목록을 보여 줄 수 없어요. 목록이 비어 보여도 감시가 멈췄다는 뜻은 아니에요."
    : "아직 읽어 온 보유 종목이 없거나 규칙으로 모두 꺼 두었어요. 몇 분마다 다시 읽어요.";
  return { on, available: auto.holdings_available, always: auto.always, held, note, timeframes, events,
    alwaysTimeframes: auto.timeframes ?? [], alwaysEvents: chosen(auto.events) };
}

/** Seed an editable copy. Common settings remain on the server until a save explicitly switches modes. */
export function rulesFromCommon(watch: Pick<LineWatch, "tickers" | "timeframes" | "events">): LineWatchRule[] {
  return watch.tickers.map(ticker => ({
    ticker, enabled: watch.timeframes.length > 0, timeframes: [...watch.timeframes],
    events: { ...watch.events }, side: "both",
  }));
}

export function ruleProblem(rule: LineWatchRule, support: LineWatchSupport | undefined): string | null {
  if (rule.enabled && rule.timeframes.length === 0) return "켜려면 시간봉을 하나 이상 골라 주세요.";
  if (rule.timeframes.length === 0) return null;
  if (!support) return "시간봉 지원 여부를 확인하지 못했어요.";
  return rule.timeframes.some(tf => !support.supported.includes(tf))
    ? "지원하지 않는 시간봉을 빼 주세요." : null;
}

export function channelStatus(channels: LineWatchChannels | null, id: NotifyChannelId): string {
  const channel = channels?.channels.find(item => ("name" in item ? item.name : item.id) === id);
  if (!channel || !channels) return "상태 확인 불가";
  if ("name" in channel) {
    if (!channel.configured) return "승인된 수신처 없음";
    if (!channel.enabled) return "승인된 수신처 · 채널 꺼짐";
    if (channel.kinds.line_signal !== true) return "승인된 수신처 · 차트 선 알림 꺼짐";
    if (channel.kinds.tone_neutral !== true) return "승인된 수신처 · 참고 등급 꺼짐";
    return "승인된 수신처 · 차트 선 알림 켜짐";
  }
  if (!channels.can_edit) return "상태 확인 불가";
  if (!channel.configured) return "서버 설정 필요";
  if (channel.needs_reconnect) return "다시 연결 필요";
  if (!channel.connected) return "연결 안 됨";
  if (!channel.enabled) return "연결됨 · 채널 꺼짐";
  if (!channels.kinds.includes("line_signal")) return "차트 선 알림 지원 안 됨";
  if (channel.kinds.line_signal === false) return "연결됨 · 차트 선 알림 꺼짐";
  if (channel.kinds.tone_neutral === false) return "연결됨 · 참고 등급 꺼짐";
  return "연결됨 · 차트 선 알림 켜짐";
}
