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

- 세션 쿠키가 필요하다(기본 닫힘, 없으면 401). 열린 동안 15초마다 세션을 다시 확인하고(활동으로 세지 않는다), 로그아웃 · 폐기 · 만료면 스트림을 끝낸다.
- 한 세션에 동시에 3개까지(넘으면 429). **탭 하나에 연결 하나**를 쓰고 채널 · 종목은 쿼리로 묶는다(종목이 바뀌면 다시 연다).
- `DESK_MARKET_STREAM=off` 면 503 — FE 는 폴링만 쓴다.
- 응답 헤더 `Cache-Control: no-cache`, `X-Accel-Buffering: no`. 첫 줄 `retry: 3000`.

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
| `event_id` | 이벤트 하나의 ID. 같은 ID 는 한 번만 반영한다(재접속 스냅숏과 겹칠 수 있다) |
| `source` | 원천: `kis` · `toss` · `yahoo` · `binance-estimate`(장외 추정, #999) · `kis_futures` · `toss_investors` · `kis_spot_investors` · `desk`(알림 기본값). `nq_alert`는 판정 입력에 따라 `yahoo` · `qqq` · `binance`를 쓴다. |
| `source_at` | 확인 가능한 원천 시각(ISO, 없으면 `null`). 수급의 `source_updated_at`, 장외 추정의 바이낸스 mark 시각(`premiumIndex` 의 `time`), Yahoo NQ 알림의 완료된 5분봉 종료 시각. 한투 틱 · 토스 · 야후 시세의 `quote`에서는 `null`이다. |
| `observed_at` | 데스크가 받은(확인한) 시각(ISO UTC, 밀리초). 화면 지연 계측의 기준 |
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
- **장외 추정(#999):** collector 가 화면이 읽는 장외 종목의 바이낸스 추정가를 약 10초마다 계산해 `quote` 채널로 보낸다(`premiumIndex` 는 주기당 1번).
  - 추정은 실시간 시세와 **다른 칸**이다. 초당 1번 묶기와 재접속 스냅숏의 마지막 값을 따로 두므로, 한 종목의 실시간 마지막 값과 추정 마지막 값이 둘 다 온다. 추정이 들어오는 종목은 시세 낡음에도 걸리지 않는다.
  - 스냅숏은 27초 안에 계산된 추정만 다시 보낸다. 더 오래 남기면 어느 계정이든 "다른 화면이 그 종목을 장외에 언제 읽었는지" 알 수 있다. 같은 종목의 실시간 시세가 추정보다 새것이면(장이 열림) 그 추정은 다시 보내지 않는다.
  - 화면은 이벤트 `source` 가 `binance-estimate` 인 메시지를 실시간 시세로 다루지 않는다(정규장 칸에 얹지 않는다). payload 의 `source` 는 문자열이 아니라 `{kind, contract, basis, multiple}` 객체다.
  - 국내 종목의 추정에는 `/api/estimates`와 같은 선택 필드 `change_split`이 실린다. `regular`(정규장), `extended`(장외), `total`(합산)에 등락률과 기준 가격·날짜가 들어간다.
    휴장일이거나 기준 종가가 없으면 `change_split`을 생략한다. `change_pct`는 지금처럼 마지막 정규장 종가 대비이다.
  - 수요 표시는 이미 읽어 둔 계약 목록만 본다(스트림 루프에서 바이낸스를 부르지 않는다). 목록을 아직 읽지 않았으면 미국 종목은 시세판 REST 읽기가 표시한다.
  - 추정기가 정규장(`open`)이나 NXT 거래 중(`nxt`)으로 보는 동안은 보내지 않는다. 그때는 실시간 시세나 NXT 체결이 가격이다.
  - 미국 프리 · 애프터 · 오버나이트에는 한투 · 토스 장외 체결로 시세판 줄이 `live` 여도 추정이 온다(collector 는 그 체결을 모른다). 화면은 추정을 `state` 가 `estimate`(또는 `unavailable`)인 줄에만 얹고, `live` 줄을 추정으로 바꾸지 않는다. 장 마감 직후의 실시간 → 추정 전환은 REST 대조로 한다.
  - 수요: `quote` 채널의 `tickers` 중 시계상 장외이고 계약(자기 · 프록시 · 레버리지 기초)이 있는 종목은 연결 시작과 heartbeat 마다 추정 수요로 표시된다(`desk/demand.py`, 30초 유지). 그래서 REST 폴링을 쉬어도 수집이 이어진다. `/api/estimates` 의 추정 읽기도 같은 수요를 표시한다.
  - 역할 분리 + Redis 에서만 온다. 한 프로세스(`all`) · Redis 없음에서는 collector 수집이 없으므로 화면은 REST 폴링으로 추정을 읽는다.
- `flow` · `futures` 는 collector 의 1분 스냅숏(`DESK_FUTURES_SNAPSHOT_MIN`)이 성공한 직후에 온다. 실패한 읽기는 오지 않는다.
  스냅숏은 `1d` 만 읽는다 — 다른 간격(`1w` …)은 누가 그 간격을 새로 읽었을 때만 오므로 화면은 그 키를 폴링으로 둔다.
- `alert` 는 DB 에 기록된 뒤에 온다. 보유 종목 알림(`holding_alert`)은 소유자 세션에만 간다. 놓친 알림은 `GET /api/alerts/today` 로 다시 읽는다(스트림은 재생하지 않는다).
- 알림 타임라인이 숨기는 종류(`holding_alert` · `sector_mover`)도 스트림에는 온다 — 거를지는 화면이 정한다.

### 제어 이벤트

| event | data | 언제 | FE 가 할 일 |
|-------|------|------|-------------|
| `ready` | `{"v":1, "channels":[...], "bus":"local"\|"redis", "degraded":[...]}` | 연결 직후 스냅숏(그 프로세스가 가진 채널별 마지막 값, 데이터 이벤트 모양)을 다 보낸 뒤 한 번 | `degraded` 에 없는 채널만 폴링을 멈춘다. 스냅숏에 없던 키는 REST 로 한 번 읽는다 |
| `degraded` | `{"v":1, "degraded":[...], "reason": "bus_down"\|"stale"\|...}` | 낡은 채널 집합이 바뀔 때마다(빈 목록 = 다 회복) | 목록에 든 채널은 폴링을 다시 켜고, 빠진 채널(회복)은 REST 한 번 뒤 다시 멈춘다 |
| `heartbeat` | `{"v":1, "t": ISO, "degraded":[...]}` | 15초마다 | 45초 넘게 아무 이벤트도 없으면 연결이 죽은 것으로 보고 닫은 뒤 폴링 + 지터 재연결 |
| `reset` | `{"v":1, "reason": "overflow"\|"shutdown"}` | 이 연결의 대기열이 넘쳤거나 서버가 내려갈 때. 바로 뒤에 스트림이 끝난다 | REST 로 다시 맞추고 재연결 |

- **낡음(`stale`)**: 장중(수급 · 선물 세션)인데 그 채널의 마지막 이벤트가 3분보다 오래됐으면 `degraded` 에 든다. 구독 소켓이 살아 있어도 원천(collector)이 멈췄을 수 있어서다.
- **시세 낡음(`stale`)**: 이 연결이 요청한 종목에 첫 시세가 없거나 마지막 발행이 30초보다 오래됐으면 `quote`를 `degraded`에 넣는다. 시세가 다시 들어오면 빠진다. 한투 실시간 관심 종목은 연결 시작과 heartbeat에서 갱신한다.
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
