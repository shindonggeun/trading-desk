/**
 * #1403 이 화면이 소유자가 아닌 계정(guest)의 것인가 — 무거운 묶음을 나눠 묻는 데만 쓴다(권한은 언제나 서버가 정한다).
 *
 * 묻는 요청을 따로 만들지 않고, 화면이 이미 받는 두 응답에서 안다:
 * - status: GET /api/status 의 진단 필드(role)는 보호 모드에서 소유자에게만 온다 — 없으면 guest. 있으면 소유자이거나 예전(legacy) 모드다
 * - account: 계좌(/api/portfolio)의 403 은 두 모드 모두 guest, 응답이 오면 소유자
 * 아직 모르면 소유자로 친다 — 소유자 화면은 늦추지도 나누지도 않는다. 알게 된 것은 이 브라우저에 두어 다음 첫 화면부터 쓰고,
 * 로그아웃 · 세션 만료에 지운다(다음 로그인은 다른 계정일 수 있다). 계정 이름은 적지 않는다.
 */
type Source = "status" | "account";
const KEY = "desk.guestView";

function read(): Source | null {
  try {
    const raw = window.localStorage.getItem(KEY);
    return raw === "status" || raw === "account" ? raw : null;
  } catch {
    return null;   // 막힌 저장소 — 이번 화면에서 새로 안다
  }
}

let known: Source | null = read();

function keep(next: Source | null): void {
  if (next === known) return;
  known = next;
  try {
    if (next) window.localStorage.setItem(KEY, next);
    else window.localStorage.removeItem(KEY);
  } catch {
    /* 기억만 못 한다 */
  }
}

export const isGuestView = (): boolean => known !== null;

let session = 0;
/** 요청을 보낼 때 잡아 두었다가 noteStatus 에 넘긴다 — 로그아웃 뒤 늦게 온 앞 계정의 응답을 새 계정의 것으로 읽지 않게 */
export const guestSession = (): number => session;

/** 로그아웃 · 세션 만료. 다른 탭이 써 둔 값일 수 있어, 이 탭이 몰랐어도 저장소를 지운다 */
export function clearGuestView(): void {
  session++;
  known = null;
  try {
    window.localStorage.removeItem(KEY);
  } catch {
    /* 막힌 저장소 — 남은 값도 없다 */
  }
}

/** GET /api/status 응답(sentIn: 보낼 때의 guestSession). role 이 있어도 계좌 403 으로 안 guest 는 그대로다(legacy 모드는 모두에게 role 을 준다) */
export function noteStatus(body: object, sentIn: number): void {
  if (sentIn !== session) return;
  if (!("role" in body)) keep(known ?? "status");
  else if (known === "status") keep(null);
}

/** 계좌 응답: 값이 왔으면 소유자, 403 이면 guest */
export function noteAccount(allowed: boolean): void {
  keep(allowed ? null : known ?? "account");
}

/** guest 의 묶음 하나를 나눈 차례: 늘 보이는 앞 first 개, 그다음 size 개씩 — 하나가 끝나면 다음 것을 묻는다 */
export const GUEST_PART = 8;
export function guestParts<T>(items: T[], first: number, size = GUEST_PART): T[][] {
  const parts = [items.slice(0, first)];
  for (let i = first; i < items.length; i += size) parts.push(items.slice(i, i + size));
  return parts.filter((p) => p.length > 0);
}
