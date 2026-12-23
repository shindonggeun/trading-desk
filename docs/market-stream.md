# 시장 데이터 스트림 — `GET /api/stream/market` (#690)

시세 · 수급 · 알림을 폴링 대신 **밀어 주는** SSE 경로다. 폴링은 끊겼을 때의 대체로만 남는다(FE #764).
분석 run 의 이벤트(`/api/runs/{id}/stream`, DB 재생)와 실시간 차트(`/api/live/stream`)는 별개이고 그대로다.

## 1. 경로

```
GET /api/stream/market?channels=quote,flow,futures,alert&tickers=AAPL,005930.KS
```

| 매개변수 | 뜻 |
|----------|----|
| `channels` | 받을 채널(쉼표). 비우면 `flow,futures,alert`. 알 수 없는 이름은 422 |
| `tickers` | `quote` 채널에서 받을 종목(쉼표, 최대 50). 비우면 시세를 보내지 않는다. 서버가 `/api/quote` 와 같이 정규화한다(대문자 · `005930.KS` · 이름 → 코드) — 이벤트의 `key` 는 그 정규형이다 |

- 세션 쿠키가 필요하다(기본 닫힘, 없으면 401). 열린 동안 15초마다 세션을 다시 확인하고(활동으로 세지 않는다), 로그아웃 · 폐기 · 만료면 스트림을 끝낸다. 소유자 스트림은 시세가 실리므로 이벤트를 보내기 직전마다 세션과 소유자 판정을 함께 확인한다(#1012).
- 한 세션에 동시에 3개까지(넘으면 429). **탭 하나에 연결 하나**를 쓰고 채널 · 종목은 쿼리로 묶는다(종목이 바뀌면 다시 연다).
- `DESK_MARKET_STREAM=off` 면 503 — FE 는 폴링만 쓴다.
- 응답 헤더 `Cache-Control` 은 보호 모드에서 `private, no-store`, 레거시에서 `no-cache` 다(#1012). `X-Accel-Buffering: no`. 첫 줄 `retry: 3000`.

## 2. 이벤트

SSE 형식 그대로다: `event:` 가 종류, `data:` 가 JSON 한 줄, 데이터 이벤트에는 `id:`(= `event_id`).

### 데이터 이벤트 — `quote` · `flow` · `futures` · `alert` (메시지 v1)

```json
{"v": 1, "kind": "quote", "key": "AAPL", "event_id": "q-AAPL-1795147788123",
 "source": "kis", "source_at": null, "observed_at": "2026-11-20T14:31:05.412+00:00",
 "payload": { ... }}
```

| 필드 | 뜻 |
|------|----|
| `v` | 계약 버전. 지금 1. 모르는 버전은 무시하고 폴링을 유지한다 |
| `kind` | `quote` · `flow` · `futures` · `alert` (= `event:`) |
| `key` | 채널 안의 대상. 아래 표 |
| `event_id` | 이벤트 하나의 ID. 시세는 연결 안에서 같은 ID를 한 번만 처리한다. 재접속 스냅숏의 시세는 시각을 대조해 다시 반영할 수 있다. 다른 채널은 재접속 뒤에도 이미 처리한 ID를 건너뛴다. |
| `source` | 원천: `kis` · `toss` · `yahoo` · `binance-estimate`(장외 추정, #999) · `kis_futures` · `toss_investors` · `kis_spot_investors` · `desk`(알림 기본값). `nq_alert`는 판정 입력에 따라 `yahoo` · `qqq` · `binance`를 쓴다. |
| `source_at` | 확인 가능한 원천 시각(ISO, 없으면 `null`). 수급의 `source_updated_at`, 장외 추정의 바이낸스 mark 시각(`premiumIndex` 의 `time`), Yahoo NQ 알림의 완료된 5분봉 종료 시각. 한투 틱 · 토스 · 야후 시세의 `quote`에서는 `null`이다. |
| `observed_at` | 데스크가 받은(확인한) 시각(ISO UTC, 밀리초). 화면 지연 계측의 기준 |
| `feed` | `quote` 에만, 있으면 `true`(#1221): 스트림의 구독 자체가 만드는 이벤트(한투 체결 · 장외 추정). 화면이 종목을 읽어서 생긴 시세(토스 · 야후 폴링)에는 없다. #1230 뒤로는 소유자 스트림만 받는다 |
| `payload` | 아래 표 — 같은 값의 REST 응답 모양 그대로 |

| kind | key | payload | 같은 REST |
|------|-----|---------|-----------|
| `quote` | 종목(`AAPL`, `005930.KS`) | `{ticker, price, currency, source, fetched_at}` | `GET /api/quote?ticker=` |
| `quote`(`source: binance-estimate`) | 종목 | 장외 추정 — `/api/estimates` 의 추정 한 줄 `{ticker, state: "estimate", price, change_pct, close, close_date, session, source: {kind, contract, basis, multiple}, quote_source, fetched_at}` 에 기준 종가 시각 `close_at`(ISO UTC) | `GET /api/estimates?tickers=` |
| `flow` | `KOSPI:1d` 처럼 `시장:간격` | 그 시장 · 간격의 응답, `records` 최근 20개. **`premarket` · `program` 은 없다** — 장 전 · 프로그램매매 칸은 REST 그대로 | `GET /api/market/flow?market=&interval=&count=20` |
| `futures` | `view` | 선물 화면 응답 | `GET /api/market/futures` |
| `alert` | 알림 `kind`(`flow_turn` · `flow_shift` · `flow_warn` · `nq_alert` · `holding_alert` · `sector_mover`) | 알림 한 건(`/api/alerts/today` 의 `items[]` 한 줄 모양, `tone` 포함) | `GET /api/alerts/today` |

- **NQ 알림(#689):** `observed_at`은 collector가 저장된 알림을 발행한 시각이다. QQQ에는 서버 수신·조회 시각만 있고 Binance 분봉 입력에는 개별 mark 갱신 시각이 없어 두 경우 모두 `source_at`을 `null`로 둔다. 알림의 `payload.t`는 기존 판정 시각이다. 재접속이나 Redis 장애 뒤 누락된 알림은 기존 REST 타임라인에서 조회한다.
- 같은 `quote` 키는 **초당 최대 1번**(그 사이 값은 마지막 것으로 합친다). 한투 실시간 틱과 토스 · 야후 폴링 시세가 같은 채널로 온다.
- **재접속 스냅숏의 시세(#1012):** 30초(`QUOTE_REPLAY_SEC`, 시세 낡음 기준 `QUOTE_STALE_SEC` 이하) 안에 관측된 실시간 시세만 다시 보낸다. 오래 보관한 값을 재생하면 그 종목을 요청한 어느 계정이든 "다른 화면이 그 종목을 언제 읽었는지" 알 수 있다. 30초 안의 읽기는 열린 스트림이 실시간 이벤트와 `degraded` 로 이미 알 수 있어 스냅숏이 더 알려 주지 않는다. 스냅숏에 없는 종목은 화면이 REST 로 읽는다(그 키를 받기 전까지 폴링을 멈추지 않는다).
- **계정 경로의 시세(#1262):** "내 투자" 5초 갱신 · 보유 감시가 읽은 보유 종목 시세는 그 프로세스의 **소유자 스트림에만 직접** 건넨다(`market_bus.deliver_private`).
  최신값으로 보관하지 않아 재접속 스냅숏에 없고, 초당 1번 제한 · 카운트(`/api/status` `market_stream.quote`) · Redis 중계에도 들어가지 않는다. split 에서 collector 의 보유 감시 시세는 api 스트림에 가지 않는다(1분 주기 — 화면은 REST 폴링으로 채운다).
- **소유자가 아닌 스트림의 시세(#1221 · #1230):** 화면이 종목을 읽어 생긴 시세(소유자의 "내 투자" 5초 갱신 · 보유 감시 · 다른 화면의 폴링)는
  그 종목을 읽는 사람이 있다는 뜻이라 **소유자 스트림에만** 간다(레거시: 첫 계정, 보호 모드: 승인된 소유자 — `/api/status` 진단과 같은 판정).
  다른 계정의 스트림은 **`quote` 이벤트를 하나도 받지 않는다**(#1230). `feed` 이벤트(한투 체결 · 장외 추정)도 마찬가지다 — 그 스트림의 요청은
  한투 구독(`kis_feed.want`)도 추정 수요도 내지 않으므로(`desk.view` 의 guest 요청), 그 종목의 체결 · 추정이 온다는 것 자체가 다른 화면의 구독이다.
  - 스냅숏에 시세가 없고, `ready` · heartbeat 의 `degraded` 는 늘 `["quote"]` 다. 화면은 시세를 REST 폴링으로 읽는다(그 키를 받기 전까지 폴링을 멈추지 않는 기존 규칙 그대로).
    REST 시세도 그 계정의 몫(guest 풀)으로 읽으므로 한투 체결 · 소유자가 읽은 캐시가 섞이지 않는다(docs/security.md §3).
  - #1221 의 feed 차선(`FEED_GRACE_SEC` 3초, 연결 뒤 관측분만, 따로 묶기, 자기 추정 수요)은 코드에 남아 있지만, 읽지 않는 구독의 `quote` 게이트(`Subscription.wants`)가 닫혀 있어 쓰이지 않는다. 정리는 후속이다.
  - 소유자 판정이 풀리면(바인딩 이동 · 승인 만료) 다음 이벤트를 보내기 전에, 이벤트가 없으면 heartbeat 에서 스트림을 끝낸다(#1012) — 재접속은 다른 계정과 같은 규칙을 받는다.
  - 그래서 다른 계정의 시세판은 REST 폴링으로 돈다. #690 이전 폴링 주기와 같고, 시세판 한 번은 브로커 시세 1회 묶음 호출(`prime`)이다.
- **장외 추정(#999):** collector 가 화면이 읽는 장외 종목의 바이낸스 추정가를 약 10초마다 계산해 `quote` 채널로 보낸다(`premiumIndex` 는 주기당 1번).
  - 추정은 실시간 시세와 **다른 칸**이다. 초당 1번 묶기와 재접속 스냅숏의 마지막 값을 따로 두므로, 한 종목의 실시간 마지막 값과 추정 마지막 값이 둘 다 온다(각각 30초 · 27초 안의 것만 — 장외 재접속이면 보통 추정만 온다). 추정이 들어오는 종목은 시세 낡음에도 걸리지 않는다.
  - 스냅숏은 27초 안에 계산된 추정만 다시 보낸다. 더 오래 남기면 어느 계정이든 "다른 화면이 그 종목을 장외에 언제 읽었는지" 알 수 있다. 같은 종목의 실시간 시세가 추정보다 새것이면(장이 열림) 그 추정은 다시 보내지 않는다.
  - 정규장 개장·마감 경계를 지난 추정은 SSE뿐 아니라 시세판·즐겨찾기의 로컬·Redis 캐시에서도 다시 쓰지 않는다. 다음 조회는 추정을 다시 계산한다. 야후 일봉이 일시적으로 비면 아직 유효한 확정 종가를 기준으로 계산하고, 새 종가가 확인되면 기준일을 갱신한다.
  - 화면은 이벤트 `source` 가 `binance-estimate` 인 메시지를 실시간 시세로 다루지 않는다(정규장 칸에 얹지 않는다). payload 의 `source` 는 문자열이 아니라 `{kind, contract, basis, multiple}` 객체다.
  - 국내 종목의 추정에는 `/api/estimates`와 같은 선택 필드 `change_split`이 실린다. `regular`(정규장), `extended`(장외), `total`(합산)에 등락률과 기준 가격·날짜가 들어간다.
    휴장일이거나 기준 종가가 없으면 `change_split`을 생략한다. `change_pct`는 지금처럼 마지막 정규장 종가 대비이다.
  - 수요 표시는 이미 읽어 둔 계약 목록만 본다(스트림 루프에서 바이낸스를 부르지 않는다). 목록을 아직 읽지 않았으면 미국 종목은 시세판 REST 읽기가 표시한다.
  - 추정기가 정규장(`open`)이나 NXT 거래 중(`nxt`)으로 보는 동안은 보내지 않는다. 그때는 실시간 시세나 NXT 체결이 가격이다.
  - 미국 프리 · 애프터 · 오버나이트에는 한투 · 토스 장외 체결로 시세판 줄이 `live` 여도 추정이 온다(collector 는 그 체결을 모른다). 화면은 추정을 `state` 가 `estimate`(또는 `unavailable`)인 줄에만 얹고, `live` 줄을 추정으로 바꾸지 않는다. 장 마감 직후의 실시간 → 추정 전환은 REST 대조로 한다.
  - 수요: `quote` 채널의 `tickers` 중 시계상 장외이고 계약(자기 · 프록시 · 레버리지 기초)이 있는 종목은 연결 시작과 heartbeat 마다 추정 수요로 표시된다(`desk/demand.py`, 30초 유지). 그래서 REST 폴링을 쉬어도 수집이 이어진다. `/api/estimates` 의 추정 읽기도 같은 수요를 표시한다.
  - 빈 수요를 Redis에 쓰지 못하면 기존 값은 마지막 갱신 후 20초에 만료된다. collector는 그 패스에서 읽은 남은 TTL이 끝나면 추정과 진행 중인 공통 원천 요청을 취소한다. 이 취소는 원천 실패로 집계하지 않는다.
  - 역할 분리 + Redis 에서만 온다. 한 프로세스(`all`) · Redis 없음에서는 collector 수집이 없으므로 화면은 REST 폴링으로 추정을 읽는다.
- `flow` · `futures` 는 collector 의 1분 스냅숏(`DESK_FUTURES_SNAPSHOT_MIN`)이 성공한 직후에 온다. 실패한 읽기는 오지 않는다.
  스냅숏은 `1d` 만 읽는다 — 다른 간격(`1w` …)은 누가 그 간격을 새로 읽었을 때만 오므로 화면은 그 키를 폴링으로 둔다.
  그 이벤트는 "다른 화면이 그 간격 탭을 열었다"는 뜻이라 **소유자 스트림에만** 가고, 재접속 스냅숏도 30초(`FLOW_REPLAY_SEC`) 안의 것만 다시 보낸다(#1221). 다른 계정은 `1d` 만 받는다.
- `alert` 는 DB 에 기록된 뒤에 온다. 보유 종목 알림(`holding_alert`)은 소유자 세션에만 간다. 놓친 알림은 `GET /api/alerts/today` 로 다시 읽는다(스트림은 재생하지 않는다).
- 알림 타임라인이 숨기는 종류(`holding_alert` · `sector_mover`)도 스트림에는 온다 — 거를지는 화면이 정한다.

### 장외 추정 로컬 검증

#999/#1011의 모의 측정은 fakeredis를 사용했다. 혼합 부하의 추정 간격 p95는 14.9초에서 10.4초로 줄었고, 추정만 수집할 때는 10.06초였다. #1000/#1021은 합성 SSE로 프런트엔드의 추정 반영과 REST 전환을 확인했다.

아래 선택형 검증은 별도 collector·API 프로세스와 일회용 Redis로 같은 경로를 재현한다. 백엔드 개발 의존성과 로컬에서 실행 가능한 `redis-server`가 필요하다. 명령 배열은 Redis 설정을 표준 입력으로 받을 수 있는 바이너리와 인자를 지정한다.

```bash
cd backend
DESK_ESTIMATE_REPLAY_REDIS='["redis-server"]' python -m pytest -q -s tests/test_split_estimate_replay.py
```

PowerShell에서는 `$env:DESK_ESTIMATE_REPLAY_REDIS = '["redis-server"]'`를 설정한 뒤 같은 pytest 명령을 실행한다. 테스트는 임시 SQLite DB와 고정된 장외 시각, NVDA·BRK-B의 기존 Binance 모의 응답을 사용한다. 약 2분 반 동안 실제 수요·수집 주기로 실행하며, 기본 테스트에서는 건너뛴다.

- `ready` 이후 종목별 7개 SSE 추정 이벤트의 수신 간격 12개를 모아 최근접 순위 p95를 계산한다. 기준은 12초 이하다.
- SSE 연결 종료부터 마지막 추정 처리 완료까지의 시간은 60초 이하이고, 이후 수집 패스에서도 요청이 없어야 한다.
- 수집 패스별 가짜 요청 수를 엔드포인트별로 출력한다. `premiumIndex`는 두 종목을 합쳐 패스당 최대 1회다. 최초 패스의 계약 목록과 기준 봉 조회 수는 별도로 집계한다.

Windows 로컬 API·collector와 WSL Redis 7.0.15에서 한 번 실행했다. 간격 p95는 10.180초였고, SSE 종료 후 마지막 수집은 30.057초 뒤였다. 활성 패스 10회 모두 `premiumIndex`를 1회 호출했고, 첫 패스에는 `exchangeInfo` 1회와 `markPriceKlines` 2회가 더 있었다. 종료 60초를 지난 뒤 관측한 패스 3회에는 수집과 원천 요청이 없었다.

운영 인수는 배포 뒤 별도로 진행한다. 실제 장외 시세판의 갱신 간격, 화면 닫은 뒤 수집 종료, 원천 요청 수와 REST 대체 동작을 운영에서 확인한다(#999, #1000, #1018).

### 제어 이벤트

| event | data | 언제 | FE 가 할 일 |
|-------|------|------|-------------|
| `ready` | `{"v":1, "channels":[...], "bus":"local"\|"redis", "degraded":[...]}` | 연결 직후 스냅숏(그 프로세스가 가진 채널별 마지막 값, 데이터 이벤트 모양)을 다 보낸 뒤 한 번 | `degraded` 에 없는 채널만 폴링을 멈춘다. 스냅숏에 없던 키는 REST 로 한 번 읽는다 |
| `degraded` | `{"v":1, "degraded":[...], "reason": "bus_down"\|"stale"\|...}` | 낡은 채널 집합이 바뀔 때마다(빈 목록 = 다 회복) | 목록에 든 채널은 폴링을 다시 켜고, 빠진 채널(회복)은 REST 한 번 뒤 다시 멈춘다 |
| `heartbeat` | `{"v":1, "t": ISO, "degraded":[...]}` | 15초마다 | 45초 넘게 아무 이벤트도 없으면 연결이 죽은 것으로 보고 닫은 뒤 폴링 + 지터 재연결 |
| `reset` | `{"v":1, "reason": "overflow"\|"shutdown"}` | 이 연결의 대기열이 넘쳤거나 서버가 내려갈 때. 바로 뒤에 스트림이 끝난다 | REST 로 다시 맞추고 재연결 |

- **낡음(`stale`)**: 장중(수급 · 선물 세션)인데 그 채널의 마지막 이벤트가 3분보다 오래됐으면 `degraded` 에 든다. 구독 소켓이 살아 있어도 원천(collector)이 멈췄을 수 있어서다.
- **시세 낡음(`stale`)**: 이 연결이 요청한 종목에 첫 시세가 없거나 마지막 발행이 30초보다 오래됐으면 `quote`를 `degraded`에 넣는다. 시세가 다시 들어오면 빠진다. 한투 실시간 관심 종목은 연결 시작과 heartbeat에서 갱신한다(소유자 스트림만, #1230 — 다른 계정의 스트림은 `quote`가 늘 `degraded`다).
- **버스 끊김(`bus_down`)**: 분리 모드의 api에서 Redis가 비활성이거나 구독이 끊기면 Redis로 오는 채널(`flow` · `futures` · `alert`)이 `degraded`다. 시세의 폴링 복귀는 이 연결이 요청한 종목의 시세 시각으로 판단한다.
- 연결이 끊기면(네트워크 · 401 · 재배포) FE 는 바로 REST 한 번 → 기존 폴링 → 지터를 둔 재연결. REST 가 401 이면 로그인 처리.

## 3. 서버 구성

```
collector ─(수급 스냅숏 · 알림 · 시세 읽기)─▶ Redis pub/sub(봉인) ─▶ api ─▶ SSE
api       ─(한투 실시간 틱 · prewarm 시세)──────────────────────────▶ api ─▶ SSE   (프로세스 안)
all       ─(전부 프로세스 안)───────────────────────────────────────▶ SSE
```

- `desk/market_bus.py`. `DESK_ROLE=all` 이거나 Redis(#689)가 없으면 프로세스 안 fan-out 만 쓴다. 기본 켜짐, `DESK_MARKET_STREAM=off` 로 끈다.
- 역할이 나뉘고 Redis 가 있으면 발행한 프로세스가 Redis 채널에도 내고, api 가 구독한다. 채널 이름은 `td:bus:<HMAC>`, 메시지는
  `DESK_REDIS_CACHE_KEY` 로 봉인한다(공유 Redis — 보유 종목 알림이 실린다, [security.md](security.md) 5.2). 다른 빌드 · 다른 키의 메시지와 자기 메시지는 버린다.
- 전송 선택(#690). 셋 다 목표(장중 1~2초)보다 두 자릿수 이상 빠르므로 고른 기준은 속도가 아니라 단순함이다.

  | 경로 | 언제 | 왕복(실측, backend-server 에서 2026-11-23) | 더하는 것 |
  |------|------|------------------------------------------|-----------|
  | 프로세스 안 fan-out | `DESK_ROLE=all` · Redis 없음 · api 가 직접 받는 한투 틱 | 네트워크 없음 | 없음 |
  | Redis pub/sub(봉인) | 역할 분리 + #689 공유 Redis | ping 평균 0.19 ms, TCP 연결 p50 0.14~0.17 ms(Redis 노드 3대) | 이미 쓰는 Redis 연결 하나 |
  | Kafka(ollama-01) | 쓰지 않음 | ping 평균 0.65 ms(최대 1.1 ms), TCP 연결 p50 0.12 ms | 클라이언트 라이브러리 · 토픽 · 컨슈머 그룹 · 오프셋 관리, 프로듀서 배치 대기 |

  - Kafka 의 강점(보존 · 오프셋 재생 · 컨슈머 그룹 분배)이 여기서는 쓸 데가 없다. 다루는 것이 최신값과 알림뿐이라 놓친 것은
    재접속 스냅숏 · REST 타임라인으로 회수하고, 받는 쪽은 api 프로세스 하나다.
  - 왕복은 둘 다 1 ms 미만이라 차이가 화면에 보이지 않는다. 화면 지연을 정하는 것은 원천을 읽는 주기(collector)와 폴링 주기다.
  - 재생이 필요해지면(예: 알림 누락 0 보장) 그때 Kafka 를 다시 본다. 그때는 종단(발행 → 구독) 지연을 운영 토픽으로 따로 잰다 —
    위 값은 네트워크 왕복뿐이다.
- 계측: `GET /api/status` 의 `market_stream`
  - 채널별 이벤트 수, 연결 수, 버스 상태 · `degraded`.
  - `lag_sec`: `observed_at` → 이 프로세스의 스트림에 넘긴 때까지, 최근 500건의 p50 · p95(초).
  - `source_lag_sec`: 원천 시각(`source_at`) → `observed_at`. `source_at`이 있는 수급과 Yahoo NQ 알림 등을 집계한다. 장외 추정은 별도 지연 계약을 따른다.
  - 브라우저 쪽(관측 → 화면, 폴링 · 스트림)은 `frontend/src/marketLatency.ts` 가 잰다 — 절차는 아래 지연 검증 문서.
- 합성 이벤트의 브라우저 지연을 비교하거나 장중 결과를 기록할 때는 [시장 스트림 지연 검증](market-stream-latency.md) 절차를 따른다.
