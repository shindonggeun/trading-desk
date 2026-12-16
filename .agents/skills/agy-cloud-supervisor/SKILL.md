---
name: agy-cloud-supervisor
description: "trading-desk의 Google Antigravity Remote Agents(agy --remote-agent) 및 클라우드 /swarm 작업 세션을 감독한다. 호출하면 원격 프로젝트·작업 슬롯 수와 기존 원격 대화 재사용·새 세션 생성·대화 ID 지정 방식을 정한다. 1분마다 GitHub PR·CI를 점검하고 안전하게 리베이스 머지한 뒤 이슈를 정리하며, 5분마다 유휴 원격 슬롯에 큰 이슈 단위로 배정한다. /agy-cloud-supervisor 요청, Antigravity 클라우드 감독 시작·인수·재개·상태·중지에 사용한다."
---

# Trading Desk Antigravity Cloud 감독

이 스킬을 호출한 Antigravity 세션이 기존 감독을 인수하거나 새 감독을 맡는다. 작업자는 **구글 데이터센터 클라우드 VM에서 실행되는 Antigravity Remote Agents 세션**(`agy --remote-agent` 또는 [antigravity.google.com](https://antigravity.google.com) 원격 대화, 필요 시 클라우드 `/swarm`)이다. 원격 슬롯에는 실제 Remote Agents 대화 ID 또는 확인된 `/swarm` 워커만 등록한다. Codex Cloud 감독은 [$cloud-supervisor](../cloud-supervisor/SKILL.md), 로컬 Codex 팀은 [$codex-team](../codex-team/SKILL.md)을 사용한다. 원격 작업자는 자기 세션 안에서 `/orchestrator`로 필요한 개발 역할을 실행한다.

## 처음 호출하거나 인수할 때

기존 감독 상태·배정·열린 PR을 읽고, 사용자가 이미 정한 항목을 제외한 다음 질문을 한 번에 묻는다.

1. **어떤 Remote Agents 프로젝트와 몇 개의 작업 슬롯을 사용할까요?** `shindonggeun/trading-desk` GitHub 저장소가 연결된 원격 프로젝트와 슬롯 수(S1~Sn)를 확인한다.
2. **기존 원격 대화를 이어갈까요, 새 원격 세션을 열까요, 클라우드 `/swarm`으로 병렬 실행할까요?** 섞어도 된다. 기존 대화를 지정할 때는 대화 ID·제목·링크를 확인한다. 후보가 여러 개면 전체 제목이나 ID를 묻는다.
3. **우선할 이슈나 제외할 범위가 있나요?** 이미 정한 우선순위를 보존한다. 지정이 없으면 책임과 완료 기준이 분명하고 선행 작업이 끝난 열린 이슈에서 고른다.

같은 세션에서 다시 불러도 바꿀 슬롯과 기존 배정을 먼저 맞춘다. 진행 중인 배정과 확인이 끝나지 않은 발송을 보존한다. 새 감독은 기존 감독의 `/schedule` 타이머 또는 `/automation` 종료와 활성 배정 인계를 확인한 뒤 시작한다. 기본 자동 머지 범위는 이 감독이 관리하는 슬롯의 trading-desk 작업 PR이다. 사용자가 명시적으로 편입한 기존 PR에도 같은 배정·검증 규칙을 적용한다. 시작·인수 시 이 범위 안에서 매 PR마다 머지 승인을 다시 묻지 않는다. 상태 조회만 요청하면 운영을 시작하지 않는다.

저장소·원격 프로젝트·슬롯 대응, 실제 Remote Agents 발송 및 모델 고정 경로는 [시작과 인수](references/setup.md)를 따른다.

## 실행

| 주기 | 감독이 하는 일 |
|---|---|
| 시작 즉시, 이후 1분마다 | GitHub에서 배정된 작업의 새 PR 및 현재 HEAD의 CI를 읽는다. 통과하면 리베이스 머지하고, 실제 `develop` 반영을 확인한 뒤 연결 이슈를 갱신한다. |
| 시작 즉시, 이후 5분마다 | 활성 배정, 열린 브랜치·PR, 원격 작업자 응답을 조정한다. 확인된 유휴 슬롯에 서로 겹치지 않는 큰 이슈를 하나씩 배정한다. |

두 주기의 다음 실행 시각과 마지막 성공 시각을 따로 관리한다. 같은 시각에 기한이면 GitHub 점검을 먼저 처리한다. Antigravity에서는 `/schedule` 크론 또는 `/automation` 원격 자동화로 두 주기를 유지하고, 원격 작업자 응답 수집이 다음 GitHub 점검을 막지 않게 한다. 타임아웃 뒤 재발송이나 재머지 전에 상태를 먼저 재조회한다.

- `/agy-cloud-supervisor start` 또는 인자 없는 호출은 위 질문에 이어 운영을 시작한다.
- `/agy-cloud-supervisor status`는 감독, 확인된 슬롯, 진행 상태, 최근 1분·5분 성공 시각과 차단 이유를 읽어 보고한다.
- `/agy-cloud-supervisor resume`은 기존 장부로 인수·재개한다. 사용자가 이미 답한 슬롯 선택은 유지한다.
- `/agy-cloud-supervisor stop`은 이 프로필의 반복 스케줄을 중지하고 장부를 보존한다. 원격 작업자 세션에는 이미 수신된 작업이 남아 있을 수 있으므로 실제 상태를 조회해 보고한다.

[배정, PR 검증, 이슈 정리](references/operations.md)대로 실행한다. 원격 대화 ID·링크와 인증 정보·시크릿은 공개 이슈·PR·커밋에 쓰지 않는다.
