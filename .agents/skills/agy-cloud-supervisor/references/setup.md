# 시작과 인수

## 환경과 슬롯 확인

1. `origin`의 fetch/push URL이 `shindonggeun/trading-desk`인지 확인하고 최신 `origin/develop`, 인증된 GitHub 계정과 rebase merge 허용을 확인한다. GitHub 접속이나 쓰기 권한 문제는 결과를 기록한다. 원격 작업자의 GitHub 플러그인·저장소 푸시 권한도 별도로 확인한다.
2. Antigravity Remote Agents에서 `shindonggeun/trading-desk` GitHub 저장소가 연결된 원격 프로젝트를 확인한다.
   - CLI: `agy --remote-agent` 세션에서 `/projects`로 프로젝트와 연결 리소스를 확인한다.
   - 웹·앱: [antigravity.google.com](https://antigravity.google.com) 또는 Antigravity App의 **Remote** 프로젝트에서 저장소 연결과 `.agents/environment.json` (또는 `/env-setup` 설정 스크립트) 상태를 확인한다.
3. 기존 원격 대화를 재사용하면 배정·브랜치·열린 PR부터 대조한다. `/resume` 목록에서 idle 상태로 보여도 기존 업무 종료를 별도로 확인한다. 새 세션이 필요하면 확인된 원격 프로젝트에서 한 개를 먼저 열어 원격 저장소와 Git 기준을 확인한 뒤 나머지를 연다. 슬롯은 S1부터 사용자 요청 수까지 번호를 붙인다.
4. 슬롯·원격 대화 ID(또는 `/swarm` 워커명)·모델·배정 이슈·소유 경로를 대응표로 보여 준다. 서로 다른 슬롯에 같은 원격 대화 ID를 등록할 수 없다. 실제 세션이나 미완료 배정이 불명확한 슬롯은 보류하고 확인된 슬롯부터 운영한다.

## 원격 실행과 모델 배정

- 대화형 CLI에서 원격 세션 시작은 `agy --remote-agent --project "<프로젝트명>"`, 기존 원격 대화 재개는 `agy --remote-agent --conversation=<대화-ID>` 또는 세션 내 `/resume`이다.
- `--remote-agent` 세션은 현재 `--print`(헤드리스 단발 실행)를 지원하지 않으므로, 다수 병렬 작업이 필요할 때는 아래 두 경로 중 확인된 경로를 쓴다.
  1. **클라우드 `/swarm` 방식 (권장)**: 하나의 원격 프로젝트 세션 안에서 `/swarm`을 열고 작업 성격에 따라 `model`을 정확히 지정해 워커(`workspace: "share"` 또는 `"branch"`)를 배치한다.
  2. **독립 원격 대화 슬롯 방식**: 사용자가 지정한 원격 대화(웹·앱·CLI)마다 이슈를 하나씩 배정하고, 작업 결과를 PR·브랜치·원격 대화 상태로 대조한다.
- 역할별 Antigravity 모델 정본은 `.antigravity/agent-models.json`이다.
  - 아키텍처 설계(`architect`): `gemini-4-carbon-high` (High)
  - 일반 기능 개발·테스트(`implementer`): `gemini-4-hydrogen-high` (가벼운 변경·DTO는 `gemini-4-hydrogen-medium`)
  - 복잡한 리팩토링·어려운 개발·중요 비즈니스 로직(`senior-implementer`): `gemini-4-neon-xhigh` (일반 T2는 `gemini-4-neon-high`)
  - 코드 리뷰(`reviewer`): `gemini-4-neon-xhigh`
  - 보안 검토(`security-reviewer`): `gemini-4-neon-xhigh` (교차 보안 설계 시 `gemini-4-carbon-high`)
  - 탐색(`explorer`): `gemini-4-hydrogen-medium`, 단순 문서·git/gh(`git-ops`): `gemini-4-hydrogen-low`
- 첫 요청은 저장소·원격 프로젝트·기준 SHA·모델을 가벼운 확인 턴으로 대조한다. 원격에서 요청을 실제로 받았다는 응답이나 세션 기록을 확인한 뒤 같은 경로로 배정한다.
- 원격 환경에 필요한 API 키·토큰은 코드나 `.agents/environment.json`에 넣지 않고 `/credentials` 또는 `Settings > Environment`의 **Network secrets / Environment variables**로만 주입한다.

## 장부와 타이머

- 트래킹한 저장소 밖의 공유 상태 경로를 한 곳으로 정한다. 로컬 감독 세션이면 `$env:LOCALAPPDATA/TradingDesk/agy-cloud-supervisor/state.json`을, 원격 감독 세션이면 저장소 밖 홈 디렉터리(`~/.trading-desk-agy-supervisor/state.json`)를 사용한다. 원자적 파일 교체로 기록을 갱신하며, 한 프로필의 쓰기·발송·머지는 한 감독 경로에만 맡긴다.
- 저장소, 원격 프로젝트, 감독 세션 ID와 실행 방식, 슬롯별 원격 대화 ID(또는 `/swarm` 워커명)·모델·현재 작업, 우선순위·제외 조건, 배정 키·이슈·소유 경로·브랜치·기준 SHA·PR·완료 기준, 발송 근거, 머지·이슈 정리 근거를 기록한다. 비밀값은 보관하지 않는다.
- 활성 감독 세션에서 Antigravity `schedule` 도구(또는 `/schedule`)로 1분(`*/1 * * * *`)과 5분(`*/5 * * * *`) 점검을 운영한다. 장기 무인 운영이 필요하면 `/automation` 원격 스케줄을 확인해 연결한다. 시간이 지난 주기는 한 번 실행해 현재 상태를 따라잡고, 타임아웃마다 밀린 요청을 중복 발송하지 않는다.
- 중지할 때 이 프로필이 소유한 반복 스케줄(`manage_task` `kill`)만 멈추고 진행 중인 요청의 상태를 기록한다. 재개할 때는 해당 요청을 GitHub 및 원격 대화/보드 상태로 재조회하고, 같은 이슈나 PR에 즉시 재시도하지 않는다.
