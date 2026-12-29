# KRX OPEN API 일별 이력 (#601)

한국거래소 [KRX OPEN API](https://openapi.krx.co.kr)는 **전 영업일 장 마감 값(EOD)** 만 준다. 실시간 대체가 아니라 이력 · 검증 · 백필용이다.
투자자별 매매 · 프로그램매매 · 공매도는 이 무료 API 목록에 없어 지금처럼 한투(KIS) · 토스를 쓴다.
약관상 비상업 · 재배포 금지 — 1인용 내부 표시에만 쓴다.

코드: `backend/desk/krx.py`(수집 · 저장), `desk/cli.py krx`(백필 · 현황), Alembic 0020 `krx_daily` · `krx_days`.

## 확인한 것과 출처

포털의 'API 소개'는 로그인한 JS 페이지라 이 저장소 작업 중에는 직접 읽지 못했다. 아래는 공개 클라이언트 두 곳의
명세(둘이 서로 맞는다)에서 확인했다 — [seokhoonj/krx-openapi](https://github.com/seokhoonj/krx-openapi)
(`src/krx_openapi/_endpoint.py` · `catalog.py` · `errors.py`), [seungdols/krxon](https://github.com/seungdols/krxon) (`spec/endpoints.yaml`).
**키를 넣은 첫 배포 뒤 서버 로그 · `krx status` 로 실제 응답을 확인**하고, 다르면 이 문서와 `APIS` 를 고친다.

| 항목 | 값 |
|------|----|
| 요청 | `GET https://data-dbg.krx.co.kr/svc/apis/{분류}/{API ID}.json?basDd=YYYYMMDD` (https — http 는 리다이렉트되며 헤더가 빠진다) |
| 인증 | 헤더 `AUTH_KEY: <인증키>` (URL 에 넣지 않는다) |
| 응답 | HTTP 200 `{"OutBlock_1": [ {...}, ... ]}` — 모든 값이 문자열, 숫자에 콤마가 들 수 있다 |
| 휴장일 | `OutBlock_1` 이 빈 배열 |
| 거절 | **HTTP 상태도 401** 이고 본문의 `respMsg` 가 사유를 가른다(2026-12-23 실호출 확인) — 키가 틀리면 `Unauthorized Key`, 키는 맞지만 **그 서비스 이용이 승인되지 않았으면** `Unauthorized API Call`. 공개 클라이언트 명세대로 HTTP 200 에 `{"respCode": "401", "respMsg": ...}` 로 와도 똑같이 읽는다. 잘못된 URL · http 는 HTTP 403 |
| 하루 한도 | 인증키당 **10,000건**, 자정 초기화. 넘으면 HTTP 429 |
| 반영 시각 | D 일 자료가 **익영업일 08:00 KST** 쯤 올라온다 → 이 앱은 08:30 부터 읽는다 |
| 이용 신청 | 서비스(API)마다 따로 신청 · 승인. 승인은 **1년**이고 서비스마다 갱신한다([아래](#이용-승인-기간과-갱신-1450)) |
| 제공 범위 | 아래 서비스 모두 2010-01-04 부터(`krx_dd_trd` 의 시작일은 확인하지 못했다) |

## 쓰는 서비스

`code` 는 하루 안에서 행을 가르는 필드다(`krx_daily.code`, 여럿이면 `|` 로 잇는다). 선물 · 국채는 `MKT_NM`(정규 · 야간 같은 시장 구분)이
같은 종목 코드를 되풀이할 수 있어 함께 넣었다. code 가 비거나 겹치는 행은 버리고 WARNING 로그와 `dropped` 수로 남긴다 — 실응답에서 보이면 `APIS` 의 code 를 늘린다.

| API ID | 분류 | 이름 | code | 필드 |
|--------|------|------|------|------|
| `kospi_dd_trd` | idx | KOSPI 시리즈 일별시세정보 | `IDX_NM` | BAS_DD, IDX_CLSS, IDX_NM, CLSPRC_IDX, CMPPREVDD_IDX, FLUC_RT, OPNPRC_IDX, HGPRC_IDX, LWPRC_IDX, ACC_TRDVOL, ACC_TRDVAL, MKTCAP |
| `kosdaq_dd_trd` | idx | KOSDAQ 시리즈 일별시세정보 | `IDX_NM` | (KOSPI 시리즈와 같다) |
| `krx_dd_trd` | idx | KRX 시리즈 일별시세정보 (업종 지수, #1451) | `IDX_NM` | (KOSPI 시리즈와 같다 — 2026-12-23 실응답: 하루 40행, `IDX_NM` 중복 · 빈 값 0건) |
| `drvprod_dd_trd` | idx | 파생상품지수 시세정보 (VKOSPI 등) | `IDX_NM` | BAS_DD, IDX_CLSS, IDX_NM, CLSPRC_IDX, CMPPREVDD_IDX, FLUC_RT, OPNPRC_IDX, HGPRC_IDX, LWPRC_IDX |
| `fut_bydd_trd` | drv | 선물 일별매매정보(주식선물 외) | `ISU_CD`+`MKT_NM` | BAS_DD, PROD_NM, MKT_NM, ISU_CD, ISU_NM, TDD_CLSPRC, CMPPREVDD_PRC, TDD_OPNPRC, TDD_HGPRC, TDD_LWPRC, SPOT_PRC, SETL_PRC, ACC_TRDVOL, ACC_TRDVAL, ACC_OPNINT_QTY(미결제약정) |
| `opt_bydd_trd` | drv | 옵션 일별매매정보(주식옵션 외) | `ISU_CD`+`ISU_NM` 끝의 세션(아래) | BAS_DD, PROD_NM, RGHT_TP_NM(CALL/PUT), ISU_CD, ISU_NM, TDD_CLSPRC, CMPPREVDD_PRC, TDD_OPNPRC, TDD_HGPRC, TDD_LWPRC, IMP_VOLT(내재변동성), NXTDD_BAS_PRC, ACC_TRDVOL, ACC_TRDVAL, ACC_OPNINT_QTY |
| `eqsfu_stk_bydd_trd` | drv | 주식선물(유가) 일별매매정보 (#1452) | `ISU_CD`+`MKT_NM` | (`fut_bydd_trd` 와 같은 필드로 읽는다 — 2026-12-23 실응답: 하루 2,274행 · 상품 210개(ETF 선물 포함), 모두 정규장, `ISU_CD` 중복 · `SPOT_PRC` 빈 값 0건. 종목코드 필드는 없다) |
| `etf_bydd_trd` | etp | ETF 일별매매정보 | `ISU_CD` | BAS_DD, ISU_CD, ISU_NM, TDD_CLSPRC, CMPPREVDD_PRC, FLUC_RT, NAV, TDD_OPNPRC, TDD_HGPRC, TDD_LWPRC, ACC_TRDVOL, ACC_TRDVAL, MKTCAP, INVSTASST_NETASST_TOTAMT(순자산총액), LIST_SHRS, IDX_IND_NM, OBJ_STKPRC_IDX, CMPPREVDD_IDX, FLUC_RT_IDX |
| `kts_bydd_trd` | bon | 국채전문유통시장 일별매매정보 | `ISU_CD`+`MKT_NM` | BAS_DD, MKT_NM, ISU_CD, ISU_NM, BND_EXP_TP_NM, GOVBND_ISU_TP_NM, CLSPRC, CMPPREVDD_PRC, CLSPRC_YD, OPNPRC, OPNPRC_YD, HGPRC, HGPRC_YD, LWPRC, LWPRC_YD, ACC_TRDVOL, ACC_TRDVAL |

**옵션의 정규 · 야간 행**(#1449, 2026-12-23 실응답 1일치로 확인): 옵션 응답은 같은 `ISU_CD` 를 정규장과 야간장 두 행으로 보내지만 `MKT_NM` 이 없다.
세션은 `ISU_NM` 끝의 `(정규)` · `(야간)` 으로만 구분된다. 하루 12,572행 중 표기 없는 이름이 74종목(두 행씩)이다.

- 두 세션을 모두 저장한다. code 는 `ISU_CD|정규`, `ISU_CD|야간` 이다. 표기 없는 이름은 `ISU_CD`, 두 번째 행은 `ISU_CD|2` 다. 버리는 행이 없으니 읽는 규칙을 바꿔도 KRX 에 다시 묻지 않고 `krx derive` 만 돌리면 된다. 대신 야간장이 있는 날의 옵션 행 수는 두 배가 된다.
- 읽는 쪽(`futures_oi.options`)은 정규장 행만 쓴다.
- **표기 없는 이름의 두 행**은 어느 쪽이 정규장인지 응답만으로 알 수 없다. 표기 있는 종목은 야간 행이 먼저 왔지만, 순서는 KRX 가 약속한 것이 아니라서 근거로 쓰지 않는다.
  미결제약정과 내재변동성을 각각 비교해 두 행이 같으면 그 값을 쓰고, 다르면 그 값을 비우고 종목 수를 WARNING 로그로 남긴다. 한 행만 온 이름은 그대로 쓴다(야간장이 없던 날의 자료).
- 야간 표기 종목의 절반 넘게 정규 행이 없는 날은 정규장 행이 빠진 날로 본다(#1449 전에 저장된 날이 그렇다). 풋/콜 · ATM 내재변동성을 비우고 WARNING 을 남긴다. 고치는 방법은 아래 "야간 행만 저장된 옵션 날짜 바로잡기".

**VKOSPI**: `drvprod_dd_trd` 의 `IDX_NM == "코스피 200 변동성지수"` 행, 종가는 `CLSPRC_IDX`(#602 가 읽는다).
이 이름은 공개 저장소 두 곳의 실응답 기반 파서([gomtang-dori/Korea-Gomtang-Index](https://github.com/gomtang-dori/Korea-Gomtang-Index) `src/lib/krx_dvrprod_index.py`,
[SJS9401/market-dashboard](https://github.com/SJS9401/market-dashboard) `kr_vkospi_backfill_local.py`)가 같게 쓴다. 둘 다 공백을 뺀 `코스피200변동성지수` 로도 맞추니
읽는 쪽은 공백을 지우고 비교한다. `IDX_CLSS` 값은 확인하지 못했다(픽스처의 값은 자리표시).

숫자는 `krx.num()` 으로 읽는다(`"1,234.5"` → 1234.5, `""` · `"-"` → None). 저장은 KRX 가 보낸 문자열 그대로(`payload`).

## 수집

- **스케줄**: 키가 있고 `DESK_MACRO_INTERVAL_SEC > 0`(뉴스 흐름과 같은 스위치, 기본 3600)이고 대본 실행(`DESK_FAKE_RUNS`)이 아니면 백엔드가 15분마다 서비스별로 최근 2주 중 빠진 영업일(KRX 휴장일 · 주말은 묻지 않는다)을 받는다.
  D 일은 익영업일 08:30 KST 전에는 묻지 않는다. 그러니 평일 08:30 ~ 08:45 사이에 전 영업일치가 쌓인다.
- **빈 응답**: 최근 7일 안의 영업일이 비면 아직 안 올라온 것으로 보고 3시간 뒤 다시 묻는다. 7일이 지난 날이 비면 휴장으로 적는다(`krx_days.rows = 0`).
- **거절(401 · 403)**: 그 서비스만 6시간 건너뛴다. 사유는 WARNING 로그와 `GET /api/status` 의 `cooldowns`(설정 화면의 "데이터 원천 상태")에 나온다(#1450). 재기동하면 6시간을 기다리지 않고 바로 다시 묻는다.

  | 표시 | KRX 응답 | 조치 |
  |------|----------|------|
  | 키 오류 | `Unauthorized Key` | `DESK_KRX_API_KEY` 를 포털에서 받은 인증키로 바로잡고 재배포 |
  | 서비스 미승인 | `Unauthorized API Call` | 포털에서 그 서비스의 이용 신청 · 갱신. 키는 그대로 두고, 승인되면 늦어도 6시간 안에 다시 묻는다 |
  | 사유 알 수 없음 | 그 밖의 문구, 읽을 수 없는 본문 | 키와 이용 신청을 둘 다 확인 |

  두 문구와 정확히 같을 때만 사유를 가르고, KRX 가 보낸 문구 자체는 로그 · 응답에 남기지 않는다(키를 되풀이할 수 있다).
- **한도(429)**: 그 패스의 나머지를 멈추고 자정(KST)까지 묻지 않는다.
  한 프로세스는 하루 9,000건까지만 쓴다 — 서버 스케줄과 CLI 백필은 **각자 센다**. 키 한도 10,000건은 둘이 나눠 쓰므로 백필은 `--max-calls` 로 넉넉히 남긴다.
  한도를 넘었을 때 정말 HTTP 429 로 오는지는 실호출로 확인하지 못했다(첫 배포 뒤 확인).
- **오류(5xx · JSON 아님 · 그 밖의 respCode)**: 그날만 건너뛰고 다음 날로 간다(3시간 뒤 다시). 3번 잇달아 실패하면 그 서비스의 패스를 멈춘다. 응답 문구(`respMsg`)는 로그에 남기지 않는다.
- **멱등**: `krx_days` 에 (서비스, 날) 이 있으면 다시 묻지 않는다. 같은 날을 다시 받으면 그날 행을 지우고 새로 쓴다(겹치지 않는다).
- **백필**: `python -m desk.cli krx backfill --api <ID|all> --from 2015-01-01 [--to YYYY-MM-DD] [--max-calls 3000] [--refetch-empty]` — 서버 컨테이너 안에서([deploy.md §11](deploy.md#11-krx-open-api-일별-이력-601)).
  하루 한도 안에서 나눠 돌리면 남은 날부터 이어 받는다. 거절 · 오류 · 한도로 멈추면 exit 1.
  `krx status` 는 서비스별 날 수 · 기간 · 행 수와 "달력상 개장일인데 행이 0" 인 날 수를 보인다 — 그런 날은 `--refetch-empty` 로 다시 받는다. 옵션(`opt_bydd_trd`)은 하루 수천 행이라 오래 받을수록 DB 가 커진다.
- **야간 행만 저장된 옵션 날짜 바로잡기**(#1449): `krx_days` 에 날짜가 있어 보통 백필과 `--refetch-empty` 로는 다시 받지 않는다. 수정본을 배포한 뒤 서버 컨테이너 안에서 차례로 돌린다.

  ```sh
  # 1. 대상 날 수만 본다(KRX 를 부르지 않는다)
  python -m desk.cli krx backfill --api opt_bydd_trd --from 2026-12-01 --refetch-night --max-calls 0
  # 2. 그날들을 다시 받는다(하루 1건, 빠진 날도 함께 받는다)
  python -m desk.cli krx backfill --api opt_bydd_trd --from 2026-12-01 --refetch-night
  # 3. 파생 이력(futures_oi_daily)을 다시 계산한다(KRX 를 부르지 않는다)
  python -m desk.cli krx derive --from 2026-12-01
  ```

  `--from` 은 옵션 이력이 저장된 첫날로 맞춘다(`krx status --api opt_bydd_trd`). 바로잡힌 날은 대상에서 빠지므로 중간에 멈추면 2번을 다시 돌린다. 다시 1번을 돌려 대상이 없으면 끝이다.
  3번은 2번을 나눠 돌렸더라도 처음 정한 `--from` 전체로 돌린다. 2번 출력의 `empty` 가 0 이 아니면(오래된 날의 응답이 비었다) 그날 행은 비워졌으니 `--refetch-empty` 로 다시 받는다.

  아래 명령이 찍는 정규장 미결제약정 합과 거래량을 이슈 #1449 의 2026-12-22 값과 대조한다. 마지막 숫자는 계산에 실제로 들어간 미결제약정 합이다. 0 이면 이름 형식을 읽지 못한 것이고, 첫 숫자와 다르면 표기 없는 종목만큼의 차이다.

  ```sh
  python - <<'PY'
  from datetime import date
  from desk import futures_oi as f, krx
  from desk.db import make_engine
  from desk.settings import Settings
  rows = krx.KrxDaily(make_engine(Settings().database_url), krx.Client("")).rows(f.OPT_API, date(2026, 12, 22))
  mine = [r for r in rows if f._bare(r["PROD_NM"]) == f.OPT_PRODUCT and krx.name_session(r["ISU_NM"]) == krx.REGULAR]
  print(*(sum(krx.num(r[k]) or 0 for r in mine) for k in ("ACC_OPNINT_QTY", "ACC_TRDVOL")), sum(o["oi"] or 0 for o in f.options(rows)))
  PY
  ```
- 키가 없으면(로컬 · 테스트) 아무것도 묻지 않는다. 테스트는 KRX 형식대로 손으로 만든 응답(`backend/tests/fixtures/krx/`, 키 · 헤더 없음)만 쓴다.

### 이용 승인 기간과 갱신 (#1450)

서비스 이용 승인은 1년짜리라 갱신하지 않으면 수집이 멈춘다. 만료일을 `DESK_KRX_APPROVAL_UNTIL=YYYY-MM-DD` 에 적어 두면 미리 알린다
(비밀이 아니다. 비면 알림이 없고 나머지는 그대로다). 서비스마다 만료일이 다르면 가장 이른 날을 적는다.

- **언제**: 만료 30일 전부터, 갱신해 날짜를 바꿀 때까지. 한국 날짜로 세고 만료일 당일까지 유효한 것으로 본다.
- **어디에**: 수집 패스가 하루 한 번 WARNING 로그(`KRX service approval ends in N day(s)`, 재기동하면 그날 한 번 더)를 남기고, `GET /api/status` 에
  `"krx_approval": {"expires": "YYYY-MM-DD", "left_days": N}` 이 붙는다(당일 0, 지나면 음수). 30일보다 많이 남았으면 이 키 자체가 없다. 화면에는 아직 그리지 않는다.
- **갱신**: 포털(openapi.krx.co.kr)에서 쓰는 서비스마다 갱신한 뒤, `DESK_KRX_APPROVAL_UNTIL` 을 새 만료일로 바꾸고 재배포한다([deploy.md §11](deploy.md#11-krx-open-api-일별-이력-601)).
- 이 날짜는 알림에만 쓴다. 지났다고 수집을 멈추지 않으며, KRX 가 실제로 거절하면 위의 거절 표를 따른다. 만료된 승인도 `Unauthorized API Call` 로 답하는지는 아직 확인하지 못했다.
- 형식이 틀리면 알림만 꺼지고 기동은 된다. WARNING 로그에는 적힌 값을 남기지 않는다(키를 잘못 붙여 넣었을 수 있다).
- 백엔드를 나눈 서버([deploy.md §12](deploy.md#12-백엔드-나누기--api--collector--analyst-688))에서는 collector 만 KRX 에 묻는다. 하루 한 번의 만료 알림은 collector 로그에 남고, `krx_approval` 은 날짜만으로 세므로 api 에서도 나온다.
  거절 사유는 collector 가 패스(15분)마다 공유 캐시(`krx_refused`, 서비스 ID · 시각 · 사유 코드만)에 넣고 api 가 `cooldowns` 에 보인다. 공유 캐시(Redis)를 설정하지 않았거나 멈췄을 때, 그리고 api 와 collector 의 빌드가 다른 동안(공유 키에 빌드 지문이 들어간다)에는 collector 로그에서만 본다.

### 첫 영업일 수집 리허설 (#601)

`backend`에서 기존 합성 응답과 임시 테스트 DB를 써 실제 collector 기동과 첫 KRX 작업을 재현한다.

```sh
python -m pytest -q tests/test_krx_collection_drill.py tests/test_krx.py tests/test_day_call_krx.py
```

리허설은 목요일 이전 이력이 채워진 DB로 시작한다. 한글날과 다음 영업일인 월요일 08:29에는 목요일 값을 요청하지
않고, 자격 설정이 비어 있으면 월요일 08:30에도 KRX 작업은 `off`다. 가짜 응답으로 08:30에
기동하면 코스피 전일치가 저장된다. 코스닥만 서비스 승인이 거절된 경우 KRX 작업은 `error`지만
앱 상태 확인은 계속 성공한다.

가짜 승인을 복구한 뒤 같은 DB로 재기동하면 목요일 코스닥만 다시 요청한다. 다음 영업일에는 월요일
값만 수집하며 기존 날짜와 종목 행의 수가 늘어나지 않는다. 저장한 코스피 전일치는 #604가 읽는
`krx_kospi.json` 형식으로 내보내고 다시 읽어 확인한다.

이 검증은 키 미설정 기동과 가짜 공급자의 적재 경로를 확인한다. 운영 키 설정 및 실제 승인 서비스의
다음 영업일 적재는 별도로 확인해야 한다.

## 후속

VKOSPI 이력(`drvprod_dd_trd`) · 선물 미결제(`fut_bydd_trd`) · 방향 판정 이력 · ETF 순자산(`etf_bydd_trd`) 은 #602 ~ #605 에서, 업종 지수(`krx_dd_trd`)는 #1451 에서, 종목별 주식선물(`eqsfu_stk_bydd_trd`)은 #1452 에서 이 표를 읽는다.

### VKOSPI (#602)

- 공포지수(`desk/fear.py`, `GET /api/market/fear`)는 `krx_daily` 의 `drvprod_dd_trd` 에서 `code` 가 공백을 모두 지우고 `코스피200변동성지수` 가 되는 행의 `CLSPRC_IDX` 를 최근 400일 읽는다(1시간 캐시).
- 값의 출처는 아래 순서로 정한다.
  1. 오늘 값은 한투(KIS)를 쓴다.
  2. 한투에 없는 전일·전주 값은 직전 1·5 KRX 거래일과 일치하는 종가로 채운다.
  3. 한투 키가 없거나 한투가 실패하면 공표 시각이 지난 KRX 마지막 종가를 해당 날짜와 함께 표시한다.
  4. 마지막 KRX 종가가 10일보다 오래되었거나 KRX 행이 없을 때만 KODEX 200 실현 변동성 추정을 쓴다.
- VKOSPI의 `band`와 `band_ko`는 `null`이다. `relative.points`의 `value`, `prev_day`, `prev_week`가 각 시점의 상대 위치를 담는다. `percentile_1y`는 최근 값이 확정 종가로 판정(`available`)될 때의 백분위와 같고, 그 밖에는 `null`이다.
- 각 관측 거래일을 포함한 252개 KRX 거래일에서 해당 값 이하인 비율(0–100)을 계산한다. 직전 거래일 종가가 있어야 하며, 앞선 거래일의 유효 공식 종가는 최소 200개 필요하다. 확정 기준은 이력 출처(`relative.history_origin`)에 따른다(#1323). KRX 이력은 기존 수집 기준인 다음 거래일 08:30 KST에 공표된 날까지, 한투 · 혼합 이력(KRX 키가 없거나 KRX 이력이 짧을 때)은 그 거래일의 파생상품 마감(보통 15:45, 수능일 16:45)에서 15분이 지난 날까지 확정으로 본다. 그래서 한투 이력이면 금요일 마감 뒤 · 주말 · 월요일 개장 전에도 금요일 종가의 백분위가 나온다. `samples`, `baseline_from`, `baseline_to`에는 실제 사용 가능한 과거 표본 수와 범위가 들어간다.
- KIS 값은 같은 날짜의 KRX 종가와 응답 정밀도에서 일치해야 비교한다. 날짜가 확인되지 않거나 종가가 아직 공표되지 않았거나 수치가 다르면 `unconfirmed_source`다. 장이 열려 있는 오늘 값은 `provisional`로, 확정 종가 이력 대비 잠정 백분위(`percentile`)를 함께 준다(`percentile_1y`는 `null`). 카드는 "잠정 백분위 · 장중"으로 표시한다. 값 누락, 추정값, 최근 날짜 지연, KRX 종가 누락·지연, 표본 부족도 각각 백분위 없이 반환한다. 카드에서 관측 날짜, 기준 및 판정 불가 사유를 표시한다. 실제 KIS·KRX 값과 단위의 공식 표본 대조는 별도 검증으로 남아 있다.
- 1년 백분위에는 최근 14개월이면 충분하다. 배포 뒤 서버에서 `krx backfill --api drvprod_dd_trd --from <14개월 전>` 을 한 번 돌린다(약 290건).
  2015년부터의 긴 이력(약 2,700건, 하루 예산 안)은 다른 후속(#603 ~ #605)과 검증에 쓸 때 받는다.

### 선물 미결제 · 베이시스 · 풋/콜 (#603)

`desk/futures_oi.py` 가 `fut_bydd_trd` · `opt_bydd_trd` 행에서 하루 한 줄(`futures_oi_daily`, Alembic 0021)을 만든다. KRX 는 다시 묻지 않는다.

- **고르는 행**
  - 선물: `PROD_NM` 이 공백을 빼고 `코스피200선물` 이고, `MKT_NM` 에 `야간` 이 없는 분기물.
  - 옵션: `PROD_NM` 이 `코스피200옵션` 인 월물(위클리 · 미니는 뺀다)의 정규장 행. 세션과 표기 없는 이름의 규칙은 위 "옵션의 정규 · 야간 행".
  - 만기월은 `ISU_NM` 의 YYYYMM 에서 읽는다. 첫 실응답에서 이름 형식을 확인한다.
- **최근월물**: 만기일(둘째 목요일, 휴장이면 앞 영업일)이 그날 이후인 가장 가까운 분기물이다. 만기일 당일도 그 월물이고, 한투 화면과 같다.
- **미결제 증감**
  - `oi_change` 는 같은 월물의 직전 영업일 값과 비교한다. `oi_total` 은 전 분기물 합이다. 그 증감은 이틀 모두 있는 월물로만 센다. 그래서 만기 다음 날 만기 월물 잔량이 목록에서 빠지는 것을 감소로 읽지 않는다.
  - 같은 월물 행이 둘이면(중복) 경고하고 미결제가 큰 쪽을 쓴다. 월이 둘 적힌 스프레드 행은 읽지 않는다.
  - `rolling` 은 만기 전 5영업일과 만기일이다. 직전 영업일 행이 없으면 증감은 비운다.
- **옵션 지표**
  - `pc_oi_ratio` 는 월물 옵션 전 만기의 풋 미결제 ÷ 콜 미결제다.
  - `atm_iv` 는 5영업일 이상 남은 가장 가까운 월물에서, 코스피200 에 가장 가까운 행사가의 콜 · 풋 IV 평균이다.
- **갱신**
  - 스케줄의 KRX 패스가 선물 · 옵션 행을 새로 쌓으면 최근 2주를 다시 만든다.
  - 같은 날의 한투 마감 스냅숏과 대조해, 미결제 차이가 max(1%, 300계약)를 넘거나 베이시스 차이가 0.5pt 를 넘으면 WARNING 로그를 남긴다.
  - 백필 뒤에는 `python -m desk.cli krx derive --from 2015-01-01` 을 돌린다(키가 필요 없다).
- **API**: `GET /api/market/futures/oi-history?days=250`(세션 필요, 1~1000일, 최신이 앞). 비면 `reason` 이 `no_key` 또는 `no_history` 다.
- **방향 판정 특징**: `FuturesOi.features_before(day, at)` 는 `day` 이전 행 가운데 판정 시각 `at` 까지 KRX 에 올라온 것(`krx.ready_at`, D+1 08:30 KST)과 20일 z-score 만 준다.
  - 그래서 07:30 1차 판정은 D-2 행을 본다. 학습과 운영이 같은 값을 본다.
  - 이름 형식이 달라 그날 행을 하나도 읽지 못하면 WARNING 로그를 남긴다.
### 레버리지 · 인버스 ETF · 국채 금리 (#605, `desk/krx_etp.py`)

- **ETF** (`etf_bydd_trd`): `krx_etp.ETFS` — KODEX 레버리지(122630) · KODEX 200선물인버스2X(252670) 는 아침 시황과 팁, KODEX 인버스 · 코스닥150 레버리지 · 인버스는 팁에만.
  `ISU_CD` 가 단축코드인지 ISIN(`KR7` + 코드 + `00` + 검증 숫자)인지 확인하지 못해 둘 다 맞춘다.
  - 순자산 `INVSTASST_NETASST_TOTAMT` 와 전 거래일 대비 %, NAV 괴리 `TDD_CLSPRC / NAV - 1`.
  - 상장좌수 `LIST_SHRS` 의 증감 — 좌수는 돈이 들어오거나(설정) 나갈(환매) 때만 바뀌므로 개인 포지션 대리지표로 쓴다(순자산은 가격 따라도 움직인다).
    며칠 연속 늘었는지(`streak`)와 전 거래일 대비 좌수 증감 × NAV(`flow`, 억 원) — 문장은 "전일 대비" 로 쓴다(07:00 시황에선 '어제' 가 아니다).
- **국고 3 · 10년** (`kts_bydd_trd`): `BND_EXP_TP_NM` 이 3 · 10 인 행 중 `GOVBND_ISU_TP_NM` 에 "지표" 가 든 행(없으면 거래대금 최대)의 `CLSPRC_YD`, 전 거래일 대비 bp.
  bp 변화는 **같은 종목(`ISU_CD`)의 전 거래일 금리**와 비교한다 — 지표물이 새 종목으로 바뀐 날이나 전일에 그 종목 거래가 없으면 변화를 말하지 않는다.
  두 필드의 실제 값("3" 인지 "3년" 인지, "지표" 표기)은 **첫 백필 뒤 실응답으로 확인** — 맞는 행이 없으면 금리를 말하지 않을 뿐 틀린 값을 내지 않는다.
- 하루 = `krx_days.rows > 0` 인 날(휴장일 · 행 0 으로 저장된 날 건너뜀). 바로 앞 거래일이 아직 저장되지 않았으면(수집 실패) 증감 · 연속은 거기서 끊는다 — 이틀 치를 하루로 말하지 않는다. 가장 최근 날이 6일보다 오래면 아무것도 말하지 않는다.
- 아침 시황의 모델 문장은 `kr_flow` 만 700자까지 읽는다(다른 칸 300자). 어느 칸이든 제한에서 잘린 마지막 문장 조각은 버린다.
- **아침 시황**(07:00): KRX 는 D 일을 익영업일 08:00 쯤 올리므로 07:00 시황은 그 전날 값을 쓴다 — 문장에 "(11/17 기준)" 처럼 날짜를 적고, 숫자는 #571 숫자 대조(그 종목 · 만기 이름 옆 숫자는 그 값만)를 거친다.
  "전날 국장 수급"(kr_flow) 끝에 붙는다.
- **팁**: `GET /api/tips` 의 `etf_flow`(종목별 문장 — 좌수 2일 이상 연속이면 "상승 · 하락 베팅 자금이 n일째 들어오고 · 빠지고 있어요")와 `ktb`.
- **첫 백필 뒤 확인할 것**(#622 검토):
  - `ISU_CD` 가 단축코드인지 ISIN 인지, `BND_EXP_TP_NM` · `GOVBND_ISU_TP_NM` 표기.
  - `INVSTASST_NETASST_TOTAMT` · `MKTCAP` 단위가 원인지(지금은 원으로 보고 억 원으로 나눈다 — 백만 원이면 문장 숫자가 100만 배 작게 나온다). KODEX 레버리지 순자산을 운용사 공시와 한 번 대조한다.
  - 설 · 추석처럼 거래일이 4일 넘게 비는 연휴 뒤 첫 아침에는 최근 날이 `STALE_DAYS`(6일)보다 오래되어 한 줄이 빠질 수 있다 — 실제로 빠지면 값을 거래일 기준으로 바꾼다.

### 업종 지수 (#1451, `desk/kr_sectors.py`)

`krx_dd_trd` 의 업종 지수 17개로 국장 업종별 등락과 거래대금 흐름을 준다. 저장된 행만 읽으며, 요청이 와도 KRX 에 묻지 않는다. 값은 늘 `as_of` 날짜의 마감 값이다(실시간 아님).

- **업종**: 자동차 · 반도체 · 헬스케어 · 은행 · 에너지화학 · 철강 · 방송통신 · 건설 · 증권 · 기계장비 · 보험 · 운송 · 경기소비재 · 필수소비재 · K콘텐츠 · 정보기술 · 유틸리티. 비교 기준은 `KRX 300`.
  업종 지수는 **구성 종목이 서로 겹친다**(한 종목이 두 업종에 들 수 있다). 업종 거래대금을 더해도 시장 전체가 아니고, 비중으로 읽어서도 안 된다.
- **고르는 이름**: `IDX_NM` 에서 공백을 모두 빼고 맨 앞 `KRX` 를 한 번 뺀 이름이 업종 이름과 **정확히** 같은 행만 쓴다.
  - KRX 가 `KRX 반도체` 로 적는지 `반도체` 로 적는지 기록이 없어 둘 다 읽는다. `KRX 300 정보기술` 은 `300정보기술` 이 되어 정보기술로 읽지 않는다. TMI · K-샤프 · 단일 종목 지수도 같은 이유로 걸리지 않는다.
  - 같은 날 두 행이 한 업종으로 읽히면 어느 쪽인지 알 수 없으므로 그날 그 업종은 값이 없는 것으로 본다.
  - KRX 가 지수 이름을 바꾸면 그 업종은 `missing_row` 가 된다. 실응답에서 본 이름을 `kr_sectors.SECTORS` 의 그 업종에 더하면 앞뒤 이력이 이어진다. 확인하지 않은 옛 이름은 넣지 않는다.
- **날짜**: 기준일은 저장된 가장 최근 날(행이 있는 날)이다. 거기서 거슬러 거래일이 빠짐없이 이어지는 데까지만 쓴다(최대 21일, `krx.consecutive_days`).
  달력상 휴장일과 0행으로 저장된 날은 건너뛴다. 저장되지 않은 거래일을 만나면 거기서 끊는다 — 이틀치 차이를 하루 값으로 내지 않는다.
  이웃한 두 저장일은 KRX 가 적은 전일 대비(`CMPPREVDD_IDX`)로 다시 확인한다. 두 종가의 차이(크기)가 뒷날의 전일 대비와 절반 이상의 지수에서 어긋나면 사이에 저장되지 않은 거래일이 있는 것으로 보고 끊는다
  (거래일인데 KRX 가 7일 넘게 빈 응답을 줘 0행으로 저장된 날, 달력은 휴장으로 알지만 장이 열린 날). 사이에 0행 날이 있는데 확인할 값이 없어도 끊는다.
  절반이 안 되는 지수만 어긋나면 그 지수의 정정 · 기준 변경으로 보고, 그 지수만 그보다 앞 종가를 쓰지 않는다(`missing_row`, `KRX 300` 이면 초과만 `no_benchmark`).
  0행으로 저장된 거래일은 `python -m desk.cli krx backfill --api krx_dd_trd --from <그 날짜> --refetch-empty` 로 다시 받는다(`--api` · `--from` 을 빼면 모든 서비스를 2015년부터 받는다).
  달력에 없는 임시 휴장일은 0행으로 적힐 때까지(7일) 빠진 거래일로 보여, 그 앞을 봐야 하는 칸은 `missing_day` 다. 바로 다음 거래일 아침에는 그 휴장일이 `expected` 라 `stale` · `not_collected` 로 보이고, 다음 거래일 자료가 저장되면 풀린다.
- **계산**
  - n일 등락률(1 · 5 · 20거래일) = 기준일 종가 ÷ n번째 전 거래일 종가 − 1, %. 종가는 `CLSPRC_IDX` 이고 `FLUC_RT` 는 쓰지 않는다. 양 끝 날의 행만 있으면 된다.
  - 초과 등락률 = 업종 등락률 − `KRX 300` 등락률, %p. 반올림하기 전 값으로 뺀다.
  - 거래대금 = 기준일 `ACC_TRDVAL`. 20일 평균은 기준일을 **뺀** 직전 20거래일이 모두 있을 때만 내고, 배수 = 기준일 ÷ 평균이다.
  - 빈 값 · `-` · 0 · 음수 · NaN · 터무니없이 큰 수(10^18 이상)는 값이 없는 것으로 본다.
- **API**: `GET /api/market/kr-sectors`(세션 필요, 파라미터 없음, 읽기 전용)

  ```text
  {"as_of": "2026-12-22", "expected": "2026-12-22", "stale": false, "reason": null, "source": "krx",
   "benchmark": {"name": "KRX 300", "returns": {"1d": {"pct", "reason"}, "5d": ..., "20d": ...}},
   "items": [{"name": "반도체", "index": 기준일의 KRX 원래 이름 또는 null,
              "returns": {"1d": {"pct", "excess_pct", "reason"}, "5d": ..., "20d": ...},
              "value": {"krw", "avg20_krw", "ratio", "reason"}}, ...]}
  ```

  `items` 는 위 순서로 늘 17개다. 저장된 날이 하나도 없으면 `as_of` · `benchmark` 가 null 이고 `items` 가 빈다.
  `expected` 는 지금 공개돼 있어야 할 가장 최근 거래일(익영업일 08:30 KST 기준)이고, `as_of` 가 없거나 그보다 이르면 `stale` 이 true 다. 그때도 저장된 값은 그대로 준다.

  값이 빈 칸의 `reason`(칸마다, 다 있으면 null):

  | 코드 | 뜻 |
  |------|----|
  | `missing_row` | 필요한 날에 이 지수의 행이나 값이 없다(이름이 바뀐 경우 포함). 기준일 값이 없으면 다른 사유보다 먼저 이것이다 |
  | `missing_day` | 이어지던 날이 저장되지 않은(또는 전일 대비로 드러난) 날에서 끊겼다(더 앞에 저장된 날은 있다) |
  | `short_history` | 이력이 모자란다(더 앞에 저장된 날이 없다) |
  | `no_benchmark` | 등락률은 있지만 `KRX 300` 값이 없어 초과 등락률만 비었다 |

  맨 위 `reason`(`stale` 일 때만, 위에서부터 먼저 맞는 것):

  | 코드 | 뜻 |
  |------|----|
  | `no_key` · `fake_runs` · `feeds_off` | 수집이 꺼져 있다 — `DESK_KRX_API_KEY` 없음 · 대본 실행 · `DESK_MACRO_INTERVAL_SEC=0` |
  | `key_error` | 키가 헤더에 넣을 수 없는 형식이거나 KRX 가 `Unauthorized Key` 로 거절했다 |
  | `not_approved` | KRX 가 `Unauthorized API Call` 로 거절했다(이 서비스 이용 신청 · 갱신) |
  | `refused` | 사유를 알 수 없는 거절 |
  | `not_collected` | 그 밖 — 아직 받지 않았다(다음 패스를 기다림 · 한도 · 오류) |

  거절은 최근 6시간 것만 본다. 백엔드를 나눈 서버의 api 는 collector 의 거절 사유를 공유 캐시(`krx_refused`)로 읽으므로, 공유 캐시가 없으면 거절도 `not_collected` 로 보인다.
- **첫 배포 뒤 백필 한 번**: 스케줄은 최근 2주만 채우므로 20일 등락률과 거래대금 평균은 `short_history` 로 빈다. 21거래일이 들어가게 5주 전쯤부터 받는다(약 25건, [deploy.md §11](deploy.md#11-krx-open-api-일별-이력-601)).

  ```sh
  ssh -t homelab-backend-server docker exec -it trading-desk-backend-prod python -m desk.cli krx backfill --api krx_dd_trd --from <날짜>
  ```
- **첫 수집 뒤 확인할 것**: `items` 17개의 `index` 가 모두 채워졌는지(비면 그 업종의 실제 표기를 `SECTORS` 에 더한다), `ACC_TRDVAL` 단위가 원인지(배수는 단위와 상관없다), `CMPPREVDD_IDX` 가 종가 차이와 맞는지(어긋나면 칸이 `missing_day` · `missing_row` 로 빈다. 부호는 쓰지 않는다).
- "오늘 강할 섹터" 판정(#620, `desk/day_sectors.py`)은 이 값을 읽지 않는다.

### 종목별 주식선물 (#1452, `desk/stock_futures.py`)

`eqsfu_stk_bydd_trd` 로 국장(코스피) 종목 하나의 선물 미결제약정 · 증감 · 거래량 · 최근월물 베이시스 이력을 준다. 저장된 행을 요청 때 읽어 계산한다. KRX 에 묻지 않고, 따로 만들어 두는 표도 없다.
투자자별(외국인 · 기관) 구분은 이 자료에 없다. 방향 판정(#572)의 입력으로 쓰지 않는다.

- **종목 잇기**: 응답에 종목코드가 없고 `PROD_NM`("삼성전자 선물")만 있다. 추측해서 잇지 않는다.
  1. 저장된 가장 최근 날의 상품 이름에서 맨 끝 `선물` 하나를 떼고 공백 · 대소문자를 무시한 이름이, 종목 목록(`instruments`)의 `.KS` 종목 이름과 **정확히** 같아야 한다. 그 이름의 `.KS` 종목이 하나뿐일 때만 잇는다. ETF 선물도 같은 규칙이다.
  2. 그 상품의 `SPOT_PRC` 가 앱 일봉 종가와 같은지 본다(0.5원 이내). 둘 다 있는 최근 5거래일 중 하루라도 같으면 `verified: true` 다. 토스 종가가 모두 다르면 같은 종목의 Yahoo 일봉 종가로 한 번 더 대조한다(#1465). 조회 시간은 두 원천을 합쳐 최대 6초다. Yahoo에서 일치하는 거래일을 찾은 경우에만 토스의 불일치 판정을 해제한다. 첫 종가 조회에 실패했거나 겹치는 거래일이 없으면 값은 주되 `verified: false` 다.
  3. 이름이 맞는 상품이 없으면, 어느 `.KS` 종목과도 이름이 안 맞는 상품들의 `SPOT_PRC` 를 이 종목 종가와 비교한다. 최근 겹치는 2일(하루뿐이면 1일)이 모두 같은 상품이 있으면 선물이 없는 것이 아니라 이름이 다른 것으로 답한다. 그 상품의 값은 내지 않는다.
- **계산**: 만기(둘째 목요일, 휴장이면 앞 영업일) · 최근월물 · `rolling` 은 위 코스피200 선물(#603)과 같은 코드를 쓴다. 주식선물은 분기물이 아닌 달도 센다. 야간 행과 스프레드 행(`삼성전자   SP 2701-2702`, 월이 YYMM — #1463)은 읽지 않는다.
  - `oi` · `volume` = 그날 상장된 모든 월물의 합. 하나라도 읽을 수 없으면 null 이다 — 나머지만 더한 값은 급감으로 보인다. 월을 읽을 수 없는 행이 있으면 어느 월물인지 모르므로 그날 값을 모두 비운다.
  - `oi_change` = 직전 거래일에도 있던 계약(`ISU_CD`)만 합쳐 뺀 값. 만기로 빠진 월물과 새로 상장된 월물은 들어가지 않는다.
    `oi` 자체는 만기 다음 날 만기 월물 잔량만큼 줄 수 있으니, 쌓이는지 줄어드는지는 `oi_change` 로 읽는다.
  - `basis` = 최근월물 정산가(`SETL_PRC`) − `SPOT_PRC`, `basis_pct` 는 `SPOT_PRC` 대비 %. 거래가 없는 월물도 정산가가 있으면 계산한다. 정산가나 현물가가 없으면 null 이고, 다음 월물 값으로 대신하지 않는다.
  - 빈 값 · `-` · 음수 · NaN · 10^18 이상은 값이 없는 것으로 본다. 미결제약정과 거래량의 0 은 정상 값이다.
- **주식 분할 등으로 계약이 조정된 날**: 계약 단위가 달라져 전날과 뺄 수 없다. `adjusted: true` 이고 `oi_change` 는 비운다. 아래 둘 중 하나면 조정으로 본다.
  - `SPOT_PRC` 가 직전 거래일보다 30.5% 넘게 움직였다(가격제한폭 30% + 반올림 여유).
  - 두 날 모두 있는 월에서 `ISU_CD` 나 `ISU_NM`(끝의 승수 포함, 공백 무시)의 구성이 달라졌다.
  - 직전 거래일이 저장되지 않았으면(`missing_day`) 판정하지 않는다. `adjusted: false` 가 조정이 없었다는 뜻은 아니다.
  - 한 월에 조정 계약과 새 표준 계약이 함께 있으면 합계에는 둘 다 넣고, 베이시스는 미결제약정이 큰 쪽으로 낸다. 한쪽 미결제약정을 읽을 수 없으면 `settle` · `basis` 를 비운다.
- **API**: `GET /api/stock/futures?ticker=005930.KS&days=60`(세션 필요, 읽기 전용, `days` 1~120)

  ```text
  {"ticker": "005930.KS", "name": "삼성전자", "status": "ok", "reason": null, "source": "krx",
   "product": "삼성전자 선물", "verified": true,
   "as_of": "2026-12-22", "expected": "2026-12-22", "stale": false, "stale_reason": null,
   "items": [{"date", "spot", "oi", "oi_change", "change_reason", "adjusted", "volume", "contracts",
              "expiry", "settle", "basis", "basis_pct", "rolling"}, ...]}    # 최신이 앞
  ```

  `items` 는 최근 저장일부터 이 상품이 끊기지 않고 있는 날이다(최대 `days` 일). 같은 이름을 다른 회사가 쓰던 옛 이력이 섞이지 않게, 상품이 없는 저장일을 만나면 거기서 멈춘다. 저장이 빈 기간의 앞뒤에 같은 계약(`ISU_CD`)이 하나도 없을 때도 멈춘다. `expiry` · `settle` 은 최근월물, `contracts` 는 상장된 계약 수다. `ok` 가 아니면 `items` 는 비고 `product` 는 null 이다.
  `as_of` · `expected` · `stale` 은 업종 지수와 같은 뜻이다. `stale` 이면 `stale_reason` 에 위 업종 지수 표의 맨 위 `reason` 코드가 온다. `.KQ` 는 늘 `as_of` · `expected` 가 null, `stale` 이 false 다.

  | `status` | `reason` | 뜻 |
  |----------|----------|----|
  | `ok` | null | 값이 있다(`verified` 를 함께 본다) |
  | `no_futures` | null | 이 종목의 선물이 없다 |
  | `unmapped` | `kosdaq` | 코스닥 종목(`.KQ`). 코스닥 주식선물은 KRX 의 다른 서비스라 받지 않는다 — 선물이 없다는 뜻이 아니다 |
  | `unmapped` | `no_name` | 종목 목록에 이 종목이 없다 |
  | `unmapped` | `ambiguous_name` | 같은 이름의 `.KS` 종목이 둘 이상이다 |
  | `unmapped` | `price_mismatch` | 이름은 맞지만 겹치는 최근 종가가 모두 다르고 추가 대조에서도 일치를 확인하지 못했다 |
  | `unmapped` | `name_mismatch` | 이름이 맞는 상품은 없지만 종가가 같은 다른 이름의 상품이 있다 |
  | `unmapped` | `unchecked` | 이름이 맞는 상품이 없고, 못 이은 상품과 종가를 비교하지 못했다 |
  | `collecting` | `stale_reason` 과 같다 | 저장된 날이 하나도 없다 |
  | `no_key` | null | 저장된 날이 없고 `DESK_KRX_API_KEY` 도 없다 |

  `oi_change` 가 null 인 이유(`change_reason`):

  | 코드 | 뜻 |
  |------|----|
  | `missing_day` | 직전 거래일이 저장되지 않았거나 0행으로 저장됐다. 임시 휴장인지 누락인지 알 수 없어 이틀치 차이를 내지 않는다 |
  | `new_listing` | 직전 거래일에 이 상품이 없었거나 두 날 모두 있는 계약이 없다 |
  | `adjusted` | 계약이 조정됐다(위) |
  | `missing_value` | 비교할 계약 중 미결제약정이나 만기월을 읽을 수 없는 것이 있다 |

- **빌 수 있는 경우**: 분할이 적용된 날에는 일봉이 이미 조정됐는데 저장된 행은 전부 분할 전이라 하루 종일 `price_mismatch` 로 빈다. 다음 거래일 08:30 뒤 그날 행이 들어오면 풀린다(금요일 적용이면 월요일).
  회사 이름이 바뀌면 이력은 새 상품 이름으로 적힌 날부터 나온다. 종목 목록과 KRX 의 이름이 바뀌는 날이 다르면 그 사이에는 `name_mismatch` 다.
  저장일이 하루도 비지 않고 같은 이름이 다른 회사로 넘어가면 이력을 가르지 못한다. 계약 코드가 바뀐 날이 `adjusted` 로만 보인다.
- **못 이은 상품 로그**: 수집 패스가 이 서비스의 행을 새로 쌓으면 이름이 맞는 `.KS` 종목이 하나가 아닌 상품과 만기월 · 미결제약정 · 거래량을 읽지 못한 상품의 이름을(한 줄에 50개까지) WARNING 로그로 한 번 남긴다(`krx eqsfu_stk_bydd_trd <날짜>: ...`). 종목 목록이 비어 있으면 남기지 않는다. 요청 때는 남기지 않는다.
- **첫 배포 뒤 백필 한 번**: 스케줄은 최근 2주만 채운다. 60일을 보려면 3달 전쯤, 120일이면 6달 전쯤부터 받는다(하루 1건, [deploy.md §11](deploy.md#11-krx-open-api-일별-이력-601)).

  ```sh
  ssh -t homelab-backend-server docker exec -it trading-desk-backend-prod python -m desk.cli krx backfill --api eqsfu_stk_bydd_trd --from <날짜>
  ```

  하루 약 2,300행이라 1년이면 약 56만 행이 `krx_daily` 에 쌓인다. 0행으로 저장된 거래일은 같은 명령에 `--refetch-empty` 를 붙여 다시 받는다.
- **첫 수집 뒤 확인할 것**
  - `SETL_PRC` · `ACC_OPNINT_QTY` · `ACC_TRDVOL` 이 채워져 오는지(필드 이름이 다르거나 거래 없는 월물을 0 대신 `-` 로 보내면 그 칸이 null 이고 위 로그가 남는다). `SPOT_PRC` 가 빈 못 이은 상품이 있으면 선물 없는 종목이 `no_futures` 대신 `unchecked` 로 나온다.
  - `ISU_NM` 에 만기월이 YYYYMM 으로 있는지(아니면 위 로그가 상품 이름을 남기고 값이 빈다), 끝의 괄호 숫자가 승수인지. 날마다 바뀌는 값이면 여러 종목이 매일 `adjusted` 로 나온다. 스프레드 행의 만기월은 YYMM 이다(2026-12-24 행으로 확인, #1463).
  - 못 이은 상품 로그의 이름들. 실제로 이름이 다른 종목이 있으면 확인한 이름만 잇는 규칙을 후속으로 정한다.
  - 삼성전자 · SK하이닉스가 `verified: true` 인지. 여러 종목이 `price_mismatch` 면 각 원천에서 같은 거래일의 종가를 KRX 기초자산 가격과 먼저 대조한다.
