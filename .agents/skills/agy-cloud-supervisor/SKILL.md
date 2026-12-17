---
name: agy-cloud-supervisor
description: "trading-desk의 Google Antigravity Remote Agents(agy --remote-agent) 및 클라우드 VM 작업 세션을 감독한다. 호출하면 원격 프로젝트·작업 슬롯 수와 기존 대화 재사용/새 세션 생성/우선 이슈/자동 머지 여부를 정하고, 내장 원격 런처(dispatch_remote_slot.py)로 터미널 창 없이 구글 클라우드 VM(ACE uVM)에 직접 배정한다. schedule 크론으로 1분마다 GitHub PR·CI를 점검하고 pr_gate.py로 안전하게 리베이스 머지한 뒤 이슈를 정리하며, 5분마다 유휴 슬롯에 큰 이슈를 배정한다. /agy-cloud-supervisor 요청, Antigravity 클라우드 감독 시작·인수·재개·상태·중지에 사용한다."
---

# Trading Desk Antigravity Cloud 감독

이 스킬을 호출한 Antigravity 세션이 감독을 맡는다. 작업자는 **구글 데이터센터 클라우드 VM(ACE uVM)에서 실행되는 Antigravity Remote Agents 세션**(`agy --remote-agent`)이다.
Codex Cloud 감독은 `$cloud-supervisor`, 로컬 Codex 팀은 `$codex-team`을 사용한다.

## 한눈에 보기

| 항목 | 내용 |
|---|---|
| **작업자** | `shindonggeun/trading-desk` 원격 프로젝트의 **Antigravity Remote Agents** 세션(`AGY S1`~`S5`, 계정 동시 실행 uVM 상한 5개). 슬롯 하나가 이슈 하나를 맡는다. |
| **작업자 모델** | `.antigravity/agent-models.json` 정본 — 설계 `gemini-4-carbon-high`, 일반 기능·테스트 `gemini-4-hydrogen-high`(가벼운 작업 `medium`), 복잡·중요·버그·리뷰·보안 `gemini-4-neon-xhigh`, 단순·git `gemini-4-hydrogen-low`. |
| **작업자 순서** | `/issue-start`(즉시 `git push -u origin HEAD`) → `/orchestrator`(`.agents/agents/` 하위 에이전트 사용) → 검증 → `/pr`로 `develop` 대상 PR 생성 |
| **예약 도구** | Antigravity 내장 `schedule` (`* * * * *` PR 점검, `*/5 * * * *` 유휴 슬롯 배정) · 중지는 `manage_task(Action="kill")` |
| **PR 머지 게이트** | 공용 `.agents/skills/cloud-supervisor/scripts/pr_gate.py` (`--merge`로 검증 HEAD 고정 리베이스 머지) |

| 하려는 일 | 명령 / 도구 |
|---|---|
| 사용 가능 모델 확인 | `agy models` |
| **새 원격 클라우드 VM 세션 배정** | `python -X utf8 .agents/skills/agy-cloud-supervisor/scripts/dispatch_remote_slot.py --project "shindonggeun/trading-desk" --model <모델ID> --message-file <메시지파일> --log-file <로그파일>` |
| **기존 원격 대화에 후속 지시** | 위 명령에 `--resume <대화ID>` 추가 |
| PR 게이트 조회 / 머지 | `python -B -X utf8 .agents/skills/cloud-supervisor/scripts/pr_gate.py <PR> --issue <이슈> --branch <브랜치> --head <HEAD> [--merge]` |
| 예약 등록 / 확인·중지 | `schedule(CronExpression=..., Prompt=...)` / `manage_task(Action="list"\|"kill", ...)` |

> `agy --remote-agent`는 `--print`를 지원하지 않으므로 반드시 내장 `dispatch_remote_slot.py`(`-i` + `CREATE_NO_WINDOW` + 로그 기반 ACE uVM 기동 확인)를 사용한다. **사용자 화면에 터미널 창을 띄우지 않는다.**

## 처음 호출하거나 인수할 때

열린 PR · 열린 이슈 · 기존 장부(`$env:LOCALAPPDATA/TradingDesk/agy-cloud-supervisor/state.json`)와 다른 감독(`cloud-supervisor/state.json`)을 먼저 조회한 뒤, 사용자가 아직 답하지 않은 항목만 **`ask_question` 한 번으로 묶어** 묻는다.

1. **작업 슬롯을 몇 개 쓸까요?** (계정 전체 동시 실행 uVM 상한이 **5개**이므로 다른 프로젝트에서 돌고 있는 원격 VM 수를 감안한다)
2. **원격 프로젝트명과 세션 방식은?** (기본: `shindonggeun/trading-desk`에 새 원격 세션 생성 / 기존 대화 ID 이어쓰기 / 명시 선택 시 클라우드 `/swarm`)
3. **우선할 이슈나 제외할 범위가 있나요?** (없으면 `bug` 라벨 최신순 → 미완료 핵심 개발 이슈 순으로 소유 경로가 겹치지 않게 선정)
4. **CI 통과 PR을 자동 리베이스 머지할까요, 보고만 할까요?**

이미 답한 항목은 다시 묻지 않고, 상태 조회(`status`)만 요청하면 세션 생성·배정·머지를 실행하지 않는다. 자세한 절차는 [시작과 인수](references/setup.md)를 따른다.

## 실행 모드

| 호출 | 동작 |
|---|---|
| `/agy-cloud-supervisor` · `start` | 빠진 항목 확인 → [시작과 인수](references/setup.md)(S1 카나리 기동 후 나머지 배정) → `schedule` 1분/5분 등록 |
| `/agy-cloud-supervisor status` | 조회 전용. 슬롯별 상태, 원격 브랜치·열린 PR, 활성 `schedule`, 차단 사유 보고 |
| `/agy-cloud-supervisor pause [assign\|merge]` | 해당 `schedule`만(생략 시 둘 다) `manage_task(Action="kill")`로 중지. 배정과 PR은 유지 |
| `/agy-cloud-supervisor resume` | 장부와 GitHub를 다시 맞추고 예약을 재등록 |
| `/agy-cloud-supervisor stop` | 반복 예약을 중지하고 장부를 보존. 원격 VM은 강제 종료하지 않고 실제 상태를 보고 |
| `tick pr` · `tick assign` | 예약이 호출하는 한 회차: [1분 PR 점검 · 5분 배정](references/operations.md) |

## 지킬 것 (필수)

- **로컬 대체 금지**: 원격 에이전트 모드에서 로컬 `invoke_subagent`나 로컬 `/swarm`으로 원격 슬롯을 몰래 대체하지 않는다. 원격 VM 상한(`env_limit`)이나 인증 실패가 나면 실제 오류를 보고하고 대안을 묻는다.
- **감독은 코드를 직접 고치지 않는다**: 조회·배정·PR 게이트·머지·이슈 정리·장부 기록만 맡는다.
- **비밀값 보호**: 원격 대화 ID·링크와 인증 정보·시크릿·로컬 경로(`C:/...`, `D:/...`)는 공개 이슈·PR·커밋에 쓰지 않는다.
- **중복 감독 방지**: 같은 이슈를 Codex Cloud(`cloud-supervisor/state.json`)나 열린 PR이 이미 진행 중이면 겹쳐 배정하지 않는다.
