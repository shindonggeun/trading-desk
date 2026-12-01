# PWA 화면·오프라인 복귀 검증 (#451)

`frontend`에서 설치된 Chrome과 로컬 Playwright로 실행한다. 기본 루프백 포트는 `15466`이고, 다른 포트가 필요하면 마지막 인수로 전달한다.

```powershell
npm ci
npm run build
node tests/pwa-product-playwright.mjs 'C:/path/to/playwright/index.mjs'
```

| 390px·1440px 검증 | 판정 |
| --- | --- |
| 설치 안내 | 설치 이벤트가 없으면 설정에 수동 안내를 표시한다. 합성 이벤트를 열면 설정과 모바일 배너의 버튼이 함께 내려가고, 응답 대기를 표시한다. 취소·수락·`appinstalled`를 각각 확인한다. |
| 독립 실행과 합성 세션 | 같은 격리 컨텍스트의 새 페이지에 독립 실행 조건을 주입한다. 설치 제안은 숨고, 최초 한 번 발급한 쿠키로 새 문서의 서버 세션 조회가 성공한다. |
| 오프라인 및 복귀 | 실제 제품 서비스 워커가 오프라인 탐색에 `연결 없음` 페이지를 반환한다. Cache Storage에는 안내 HTML만 있으며 API 조회는 오프라인에서 실패한다. 연결을 복구하면 자동으로 돌아와 기존 합성 세션을 사용한다. |

Windows 네이티브 설치 창, 설치 앱 창, 아이콘 재실행, Android·iOS 실기와 운영 세션은 미확인이다. 실기에서는 실제 설치 뒤 앱 창을 닫고 아이콘으로 다시 열어 창 형태와 로그인 상태를 각각 확인한다.

## Windows Chrome 아이콘 재실행 수동 검증

Node.js 22 이상에서 `frontend`를 빌드한 뒤 루프백 검증 서버를 실행한다. 서버는 임시 Chrome 프로필에서 사용할 합성 세션을 한 번 발급하고, 빌드의 매니페스트와 서비스 워커를 제공한다. 대시보드 분석 목록에는 빈 페이지를 반환하고, 별도 데이터 API에는 503을 반환한다.

```powershell
npm ci
npm run build
node tests/pwa-install-fixture.mjs 15451
```

별도 터미널에서 새 임시 Chrome 프로필로 설치 시작 주소를 연다.

```powershell
$pwaProfile = Join-Path ([IO.Path]::GetTempPath()) ('td-pwa451-' + [guid]::NewGuid())
& 'C:/Program Files/Google/Chrome/Application/chrome.exe' "--user-data-dir=$pwaProfile" --no-first-run --no-default-browser-check --disable-sync --new-window 'http://127.0.0.1:15451/__pwa_fixture/start'
```

1. 설정에서 **앱으로 설치**를 선택하고 Chrome 설치 창을 승인한다. 주소·탭 표시줄이 없는 앱 창에서 대시보드와 `standalone=true · session=200`을 확인한다.
2. 앱 창을 닫고 같은 임시 프로필의 `chrome://apps`에서 설치 아이콘을 눌러 다시 연다. 주소·탭 표시줄 없이 로그인 화면을 거치지 않고 대시보드와 `standalone=true · session=200`이 표시되는지 확인한다. 시작 주소는 다시 열지 않는다. 서버의 합성 세션 발급 로그는 한 건이어야 한다.
3. 임시 프로필에서 테스트 앱을 제거하고 Chrome과 검증 서버를 종료한다. Chrome 버전, 설치 창, 아이콘 재실행, 세션 결과를 각각 기록한다.

서버의 응답 계약은 빌드나 브라우저 없이 `node --test tests/pwa-install-fixture.test.mjs`로 확인할 수 있다.
