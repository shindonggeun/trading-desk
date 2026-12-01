# 로컬 Chrome 수급·아침 시황 푸시 인수 검증 (#362, #571)

## 실행

`frontend`에서 빌드한 뒤 설치된 Chrome과 Playwright로 검증한다. Playwright의 `index.mjs` 절대 경로를 전달한다. 필요하면 마지막 인수에 기본값 `15462` 대신 다른 루프백 포트를 지정한다.

```powershell
npm ci
npm run build
node tests/push-acceptance-playwright.mjs 'C:/path/to/playwright/index.mjs'
```

테스트는 앱의 프록시 설정을 읽지 않는 전용 Vite 미리보기를 열고, 루프백 안에서 합성 API 응답을 제공한다. 새 Chrome 컨텍스트에서 알림 권한을 부여하고 `PushManager`의 구독이 비어 있는지 확인한다. 테스트 페이로드는 CDP를 통해 제품 서비스 워커에 전달한다. 종료 시 브라우저와 미리보기를 함께 닫는다. [CDP ServiceWorker.deliverPushMessage](https://chromedevtools.github.io/devtools-protocol/tot/ServiceWorker/#method-deliverPushMessage)

## 판정 범위

| 단계 | 확인 방법 |
| --- | --- |
| 푸시 수신과 알림 생성 | CDP가 보낸 테스트 이벤트를 제품 `sw.js`가 처리한다. Chrome `getNotifications()`에서 제목·본문·태그·아이콘·이동 주소를 확인한다. 시험용 Chrome 프로세스에 `--disable-features=NativeNotifications`를 적용해 브라우저 쪽 알림 저장소를 사용한다. |
| 클릭 처리와 화면 이동 | 방금 생성한 알림으로 서비스 워커에 합성 `notificationclick`을 보낸다. 테스트는 `waitUntil()`에 등록된 작업을 기다리고, 합성 이벤트에 없는 활성화 권한 때문에 `focus()` 성공을 대신한다. 제품 코드가 기존 탭을 찾아 알림 링크로 이동하고 알림을 닫는지 확인한다. |
| 아침 시황 | 백엔드 발송 종류 `morning_brief`에 대응하는 태그와 날짜 링크를 사용한다. 최신 브리핑과 날짜가 다른 알림을 누르면 해당 날짜의 API 응답을 읽어 전용 화면에 본문을 펼친다. 이 단계에는 장중 수급 API 호출이 없어야 한다. |
| 장중 수급 | 일반 수급 알림을 누르면 같은 탭에서 장중 수급 API 응답을 읽고 차트를 그린다. |
| 기기 검증 | Windows 알림 센터의 표시와 실제 클릭, Android Chrome과 iOS 홈 화면 앱의 수신·클릭, 실제 구독·발송 경로는 기기에서 별도로 관측한다. |

이 검사는 수급 해시를 직접 여는 #457의 화면 전환 검사에 앞단의 푸시 처리와 알림 생성 검증을 더한다.

아침 시황은 세션이 만료된 탭에서도 합성 클릭 후 로그인하면 알림에 적힌 날짜를 다시 읽는다. 닫힌 앱 경로에서는 제품 워커가 `openWindow`에 전달한 주소를 기록하고, 테스트가 그 주소를 새 탭에 열어 로그인과 날짜 보존을 확인한다. 두 경우 모두 아침 시황 제목으로 초점이 이동하고 본문이 펼쳐진다.

`node tests/morning-brief-missing-playwright.mjs <Playwright index.mjs>`는 잘못된 날짜, 날짜별 404, 일시 장애와 재시도를 확인한다. 잘못된 날짜는 오류 및 최근 브리핑 링크를 표시한다. 404와 일시 장애는 요청 날짜를 유지하므로 같은 날짜를 다시 확인하거나 목록에서 다른 날짜를 고를 수 있다.
