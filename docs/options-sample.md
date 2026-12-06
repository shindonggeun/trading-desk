# 미국 옵션 체인 승인 표본 검증 (#887)

앱 표시와 내부 검증에 사용할 수 있도록 승인된 옵션 체인을 확보한 뒤 실행한다. 한 종목의 같은 캡처에서 만기 목록과 각 만기 전체 체인을 내보낸다. 공식 원천 화면 또는 승인된 별도 내보내기에서 독립적으로 읽은 계약 표본을 만기별로 하나 이상 기록한다. 원천에서 조회 범위, 거래량 집계 기준, 미결제약정 확정일, 공시 지연 및 표준 인도 조건을 확인해야 한다. 캐시의 응답을 그대로 복사해 두 입력을 채우면 원천 대조가 성립하지 않는다.

```sh
# backend 디렉터리에서
python -m desk.options_sample --input /path/to/approved-sample.json
```

이 명령은 파일을 검증한 뒤 #895의 선택 공급자 인터페이스에 메모리 표본을 주입하고, #893의 집계로 기본 만기와 명시 만기를 실행한다. 운영 기본 공급자(Cboe 지연 견적, `docs/options-detail.md`)와는 별개로 로컬 파일만 읽는다. 명령은 로컬 승인 파일을 읽어 결과를 표준 출력에 기록한다.

## 입력 형식

UTF-8 JSON 하나에 `version: 1`, 미국 종목 `ticker`, 원천 이름 `source`, 캡처 시각 `captured_at`, `expirations`, `chains`, `references`를 넣는다. 캡처와 관측 시각은 UTC 오프셋이 있는 ISO 8601, 거래일·만기는 `YYYY-MM-DD`다. 현재 유효 만기 판정에는 캡처 시각의 뉴욕 날짜를 사용한다.

아래는 형식 설명을 위한 합성 예시다.

```json
{
  "version": 1,
  "ticker": "NVDA",
  "source": "synthetic fixture",
  "captured_at": "2026-11-07T01:00:00Z",
  "expirations": ["2026-11-13"],
  "chains": [{
    "expiration": "2026-11-13",
    "contracts": [
      {"symbol": "FIXTURE-C", "side": "call", "strike": 100, "volume": 0, "oi": 5, "standard": true},
      {"symbol": "FIXTURE-P", "side": "put", "strike": 95, "volume": 14, "oi": null, "standard": true}
    ],
    "volume_time": {"trade_date": "2026-11-06", "as_of": "2026-11-07T00:45:00Z", "delay_sec": 900},
    "oi_time": {"trade_date": "2026-11-05"}
  }],
  "references": [{
    "expiration": "2026-11-13",
    "symbol": "FIXTURE-C",
    "side": "call",
    "strike": 100,
    "volume": 0,
    "oi": 5,
    "standard": true,
    "volume_time": {"trade_date": "2026-11-06", "as_of": "2026-11-06T19:45:00-05:00", "delay_sec": 900},
    "oi_time": {"trade_date": "2026-11-05"}
  }]
}
```

- 계약에는 원천의 동일 계약을 식별하는 기호, 콜·풋, 양수 행사가, 거래량과 OI를 넣는다. 횟수는 계약 단위 정수이고, 원천에서 제공하지 않으면 `null`을 쓴다. 정상 `0`과 결측은 서로 다르다. `standard`는 공급자가 인도 조건을 확인한 경우에만 `true`이며, 비표준이면 `false`, 확인할 수 없으면 `null`이다.
- `volume_time`과 `oi_time`은 서로 다른 기준일을 허용한다. 제공된 항목만 `trade_date`, `as_of`, `delay_sec`(원천 공시 초)에 적는다. 시각이 캡처보다 미래거나 시각의 뉴욕 날짜보다 뒤인 거래일은 거절한다. 선택 `spot`은 `price`, `as_of`, `delay_sec`를 받는다.
- 중복 만기, 목록과 다른 체인, 중복 계약 기호와 중복 참조를 거절한다. 각 참조의 만기·행사가·거래량·OI·계약 종류 및 두 지표의 날짜·시각·지연을 정확히 대조한다. 같은 순간의 서로 다른 UTC 오프셋 표기는 일치한다.

## 결과

성공 시 검증한 참조 수, 기본 만기, 만기별 상태와 날짜·지연을 출력한다. `observed_age_sec`는 캡처 시각에서 원천 관측 시각을 뺀 값이다. 공시 `delay_sec`와 각각 표시하며 관측 시각을 알 수 없으면 나이도 `null`이다. 불일치나 잘못된 입력이면 종료 코드 1로 끝나고 참조 순서와 다른 필드 이름을 표시한다. 출력에는 원천 계약 기호, 행사가, 거래량·OI 원시 숫자 또는 비율이 들어가지 않는다.

실제 계약 표본과 원천 화면은 승인된 저장 위치에만 둔다. 파일 형식·합성 데이터 검증 결과와 실자료 비교·이용 승인 결과는 따로 기록한다.
