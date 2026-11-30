# 시세판 추정 스트림 브라우저 검증 (#1000)

`frontend`에서 빌드한 뒤 로컬 Chrome과 Playwright로 실행한다. Playwright의 `index.mjs` 절대 경로를 전달한다. 기본 포트 `15463`이 사용 중이면 마지막 인수에 다른 포트를 넣는다.

```powershell
npm ci
npm run build
node tests/estimate-stream-playwright.mjs 'C:/path/to/playwright/index.mjs'
```

테스트는 #362의 Vite 미리보기와 합성 API fixture를 재사용한다. 앱의 실제 `EventSource`가 전용 루프백의 SSE를 읽는다. CDP로 각 프레임의 수신을 확인하고, 브라우저 가상 시계를 전진시켜 같은 화면에서 제품 타이머가 도는지 검사한다. [Playwright 가상 시계](https://playwright.dev/docs/clock)

| 390px·1440px 공통 케이스 | 통과 조건 |
| --- | --- |
| 장외 SOXL | 같은 종목 SSE로 추정가가 두 번 바뀐다. 두 메시지 사이의 브라우저 시계 10초 동안 REST 요청 수가 늘지 않는다. |
| 연결 종료 | SSE 응답을 닫고 재연결에 503을 보낸다. 같은 종목의 REST 응답이 추정 칸을 새 값으로 바꾼다. |
| 추정 갱신 누락 | 같은 SSE 연결에 하트비트를 보내며 추정 메시지만 멈춘다. 마지막 추정이 30초 미만일 때 REST를 쉬고, 오래되면 REST로 같은 칸을 갱신한다. |
| 삼성전자 NXT | 동일 종목 추정 프레임이 Chrome에 도착해도 NXT 가격·배지·정규/NXT 등락 줄이 유지된다. |

#1021의 합성·단위 시험과 #999의 역할 분리 서버 측정을 보완한다. 운영 장외에서의 실제 갱신 간격과 REST 요청 감소는 #1018에서 별도로 확인한다.
