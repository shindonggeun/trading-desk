import type { LineWatch, LineWatchRule, LineWatchSupport, LineWatchChannels, NotifyChannelId } from "../api";

export interface AutoWatchView {
  on: boolean; available: boolean; always: string[]; held: string[]; note: string | null;
  timeframes: string[]; events: string[];
}

/** #1284 자동으로 보는 종목(NQ=F · 보유 종목)을 보여 줄 모양. 예전 서버(auto 없음)면 null. */
export function autoWatch(watch: Pick<LineWatch, "enabled" | "holdings" | "auto">): AutoWatchView | null {
  const auto = watch.auto;
  if (!auto) return null;
  const on = watch.holdings !== false;
  const held = on && auto.holdings_available ? auto.held : [];
  const note = !auto.holdings_available ? "보호 모드에서는 보유 종목을 읽지 않아요."
    : !on ? null
    : !watch.enabled ? "선 알림을 켜면 보유 종목을 읽어 와요."
    : held.length === 0 ? "아직 읽어 온 보유 종목이 없어요. 몇 분 안에 다시 읽어요." : null;
  const events = Object.entries(auto.events ?? {}).filter(([, value]) => value).map(([event]) => event);
  return { on, available: auto.holdings_available, always: auto.always, held, note,
    timeframes: auto.timeframes ?? [], events };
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
