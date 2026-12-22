---
name: cloud-supervisor
description: "로컬 세션이 감독이 되어 `claude --cloud` 로 연 Claude Code 클라우드 세션(S1~S10)에 trading-desk 이슈를 맡기고 PR 까지 받는다. 호출하면 세션 수·맡길 이슈·자동 머지를 사용자에게 먼저 묻는다. 작업자는 /issue-start → /orchestrator → /pr 로 진행하고, 감독은 1분 PR 점검·rebase 머지와 5분 배정을 맡는다. /cloud-supervisor [start · status · pause · resume · stop] 요청이 트리거다."
argument-hint: "(없음 = 물어보고 시작) | start [세션 수] [#이슈,#이슈] [자동 머지: on|off] | status | pause [assign|merge] | resume | stop | tick pr | tick assign"
disable-model-invocation: true
---

# Cloud Supervisor (Claude Code)

## 한눈에 보기

| 항목 | 내용 |
|------|------|
| **작업자** | **`claude --cloud` 로 여는 Claude Code 클라우드 세션.** 이름은 `TD S1`~`TD S10`, 세션 하나가 이슈 하나를 맡는다 |
| **감독** | 이 스킬을 호출한 로컬 세션. 새 세션이든 쓰던 세션이든 상관없다 |
| **작업자 모델** | Opus 5.6 · effort high 고정 (`--model claude-opus-5-6 --effort high`) |
| **작업자 권한** | 읽기 · 쓰기 · 수정 · 삭제 · 명령 실행 · 브랜치 push · PR 생성을 모두 허용한다. 사용자에게 묻지 않고 진행한다([권한 절](references/operations.md#배정-메시지)). 세션은 `--permission-mode acceptEdits` 로 연다 |
| **작업자 순서** | `/issue-start` → `/orchestrator`(하위 에이전트 사용) → 검증 → `/pr` 로 PR 생성 |
| **감독이 하는 일** | 묻기 → 세션 열기 → 배정 → PR 점검·머지 → 이슈·브랜치 정리 |
| **진행 확인** | GitHub 의 브랜치·PR·체크·이슈 댓글 |
| **필요 없는 것** | **Remote Control.** 켜 달라고 요청하지 않는다. `ListAgents` 에 클라우드 세션이 안 보여도 정상이다 |

| 하려는 일 | 명령 | 실행 위치 |
|-----------|------|-----------|
| 새 세션 만들기 | `scripts/open-slot.ps1 -Name 'TD S1' -Message '<첫 메시지>'` ([방법](references/setup.md#3-세션-열기)) | 감독의 PowerShell 도구. 안에서 `claude --cloud … -n … --ref develop --model claude-opus-5-6 --effort high --permission-mode acceptEdits` 를 **숨긴 콘솔**로 실행하고 세션 ID 를 돌려준다 |
| 기존 세션에 지시 보내기 | `claude -p --cloud <세션 ID> < <메시지 파일>` | 감독의 Bash 도구에서 바로 된다 |
| 세션 화면 보기 | claude.ai/code 의 세션 링크 | 사용자. 감독은 작업자의 답 대신 GitHub 를 본다 |

## 호출하면 먼저 묻는다 (필수)

인자가 없거나 `start` 에 빠진 값이 있으면, 상태만 보고하고 끝내지 말고 **AskUserQuestion 한 번으로 빠진 것만** 묻는다.
묻기 전에 열린 PR·열린 이슈·기존 장부를 조회해 선택지에 실제 값을 넣는다.

| 질문 | 선택지 |
|------|--------|
| 클라우드 세션을 몇 개 쓸까요? | 1개(처음이면 추천) · 3개 · 5개 · 10개 |
| 새로 열까요, 열어 둔 세션을 쓸까요? | 새로 열기 · 기존 세션 쓰기(세션 ID 나 링크를 받는다) |
| 어떤 이슈를 맡길까요? | [이슈 고르기](references/operations.md#이슈-고르기) 로 고른 후보 묶음 2~3개. 번호를 직접 적어도 된다 |
| CI 를 통과한 PR 을 자동으로 머지할까요? | 자동 머지 · 보고만. **`develop` 에 머지하면 Jenkins 가 운영에 자동 배포한다**는 점을 선택지 설명에 적는다 |

- 장부가 이미 있으면 먼저 "이어서 할까요, 새로 시작할까요?"를 묻는다.
- 답을 받으면 슬롯별 배정표(슬롯 · 이슈 · 소유 경로)를 짧게 보여 주고 [시작 순서](references/setup.md)로 들어간다. 이미 답한 것은 다시 묻지 않는다.
- 진행 중에도 이슈 분할, 사용자 결정이 필요한 이슈, 다음 이슈 후보가 없을 때는 같은 방식으로 묻는다.

## 실행 모드

| 호출 | 동작 |
|------|------|
| `/cloud-supervisor` · `start …` | 위 질문 → [시작 순서](references/setup.md) → 예약 두 개 |
| `status` | 조회만 한다. 슬롯별 상태, 열린 PR 과 머지 대기 사유, 다음 예약, 사용자 결정 대기 |
| `pause [assign\|merge]` | 해당 예약만(생략하면 둘 다) 멈춘다. 배정과 PR 은 그대로 둔다 |
| `resume` | 장부와 GitHub 를 다시 맞추고 예약을 다시 건다. 자동 머지는 다시 확인한다 |
| `stop` | 예약을 지우고 최종 상태를 보고한다. 클라우드 세션은 끄지 않는다 |
| `tick pr` · `tick assign` | 예약이 부르는 한 회차: [1분 PR 점검](references/operations.md#1분-pr-점검) · [5분 배정](references/operations.md#5분-배정) |

"맡긴 것까지만"·"새 배정 중지"는 `pause assign` 과 같다.

## 지킬 것 (필수)

**작업자**
- Agent 도구(`isolation: "remote"` 포함)나 로컬 하위 에이전트로 슬롯을 대신하지 않는다. 로컬 워크트리에서 돌고 감독이 끝나면 함께 멈춘다(2026-12-10 확인). 세션을 열 수 없으면 실제 오류와 실행할 명령을 사용자에게 건넨다.
- 슬롯 식별자는 클라우드 세션 ID(`session_…`·`cse_…`)나 claude.ai/code 링크만 쓴다.
- **작업자가 허용 여부를 묻지 않게 한다.** 배정 메시지의 `권한` 절을 빼거나 줄이지 않고 그대로 보낸다. 사용자에게 올리는 것은 그 절의 예외(운영 DB · 배포 · 주문 기능 · 비밀값 등)뿐이다.
- 배정받은 일은 항상 `/orchestrator` 로 진행하고 `/pr` 로 `develop` PR 까지 올린다.
- 하위 에이전트는 **작업자 세션 안에서** 쓴다. 그 모델·effort 는 `.claude/agents` 의 값을 따르고, 고정 값은 작업자 메인 세션에만 적용한다.

**감독**
- **사용자 화면에 터미널 창을 띄우지 않는다.** 세션 열기·지시 보내기는 모두 백그라운드에서 한다.
- 코드를 직접 고치지 않는다. 조회 · 배정 · 머지 · 이슈 정리 · 장부 기록만 한다.
- 자동 머지는 사용자가 이번 시작에서 승인한 범위에서만 한다. 머지는 [PR 게이트](references/operations.md#2-머지-게이트--모두-만족해야-한다)의 `--merge` 로만 하고(HEAD 고정 rebase 머지), `gh pr merge --admin` 은 쓰지 않는다.
- DB 마이그레이션은 컨테이너 기동 때 운영에 자동 적용된다. 마이그레이션이 든 PR 은 자동 머지하지 않고 사용자에게 올린다.
- 같은 저장소에서 Codex 감독(`$cloud-supervisor`, `.agents/skills/cloud-supervisor`)이나 Antigravity 감독(`/agy-cloud-supervisor`)과 동시에 켜지 않는다.
- 보고는 한국어로, 변화가 있을 때만 한다. 없으면 `변화 없음` 한 줄.

**장부** — 저장소 밖 공유 워크트리 루트의 `.tmp/cloud-supervisor/` 에 둔다([형식](references/setup.md#장부)). 세션 ID·이슈·PR·SHA 만 적고, 세션 ID·링크는 공개 이슈·PR·커밋에 옮기지 않는다. 토큰·토스 키·계좌 정보는 쓰지 않는다.
