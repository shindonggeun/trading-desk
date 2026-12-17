# 시작과 인수

## 1. 사전 점검

1. `origin`의 fetch/push URL이 `shindonggeun/trading-desk`인지, `origin/develop` 최신 SHA, `gh auth status`, `agy models`를 확인한다.
2. 다른 감독과 충돌하지 않는지 확인한다.
   - `$env:LOCALAPPDATA/TradingDesk/cloud-supervisor/state.json`(Codex Cloud 감독)과 열린 PR·원격 브랜치(`git ls-remote --heads origin`)를 대조해 이미 진행 중인 이슈·소유 경로를 제외한다.
   - `manage_task(Action="list")`로 이미 돌고 있는 `agy-cloud-supervisor` 예약이 있는지 확인한다.
3. 원격 환경에 필요한 API 키·토큰은 코드나 `.agents/environment.json`에 쓰지 않고 `/credentials` 또는 `Settings > Environment`의 **Network secrets / Environment variables**로만 주입한다.

## 2. 원격 클라우드 VM 기동 및 배정 (`dispatch_remote_slot.py`)

배정 메시지는 반드시 장부 폴더 아래 UTF-8(no BOM) 파일(`messages/<배정 키>.txt`)로 저장한 뒤 런처를 호출한다.

### 신규 원격 세션 배정 (S1 카나리 우선)

```powershell
python -X utf8 .agents/skills/agy-cloud-supervisor/scripts/dispatch_remote_slot.py `
  --project "shindonggeun/trading-desk" `
  --model gemini-4-neon-xhigh `
  --message-file "$env:LOCALAPPDATA/TradingDesk/agy-cloud-supervisor/messages/AGY-1422-s1-01.txt" `
  --log-file "$env:LOCALAPPDATA/TradingDesk/agy-cloud-supervisor/logs/AGY-1422-s1-01.log" `
  --timeout 90
```

- **카나리 규칙**: S1을 먼저 기동해 반환 JSON의 `projectId`, `conversationId`, `vmId`를 확보한다. 이후 S2~Sn은 확보한 `projectId`(UUID)를 `--project`에 그대로 넘겨 기동한다.
- **계정 동시 uVM 상한(`env_limit`)**: Google Antigravity Remote Agents는 계정당 동시 실행 환경이 **최대 5개**다. 런처가 `"errorCode": "env_limit"`(`Reached the limit of 5 running environments`)를 반환하면 즉시 재전송하지 말고 해당 슬롯을 `WAITING_SLOT`으로 기록한 뒤, 다른 원격 대화가 멈추거나 완료되면 배정한다.
- **착수 확인**: S1 기동 후 `git ls-remote --heads origin`에 이슈 번호가 든 전용 브랜치가 올라오면 원격 환경·GitHub 푸시 권한·스킬 로드가 정상이다.

### 기존 원격 대화에 후속 지시 (CI 실패 · 충돌 · 재배정)

```powershell
python -X utf8 .agents/skills/agy-cloud-supervisor/scripts/dispatch_remote_slot.py `
  --project "<projectId>" `
  --resume "<conversationId>" `
  --model gemini-4-neon-xhigh `
  --message-file "$env:LOCALAPPDATA/TradingDesk/agy-cloud-supervisor/messages/<후속키>.txt" `
  --log-file "$env:LOCALAPPDATA/TradingDesk/agy-cloud-supervisor/logs/<후속키>.log" `
  --timeout 90
```

- 타임아웃·오류가 나면 같은 메시지를 즉시 재전송하지 않고 로그 파일과 GitHub(브랜치·PR·이슈 댓글)를 먼저 확인한다.

### 역할별 모델 선택 (`.antigravity/agent-models.json`)

| 작업 성격 | 권장 모델 ID |
|---|---|
| 아키텍처 설계 (`ARCHITECTURE`, `T3`) | `gemini-4-carbon-high` |
| 복잡한 리팩토링 · 어려운 버그 · 중요 비즈니스 로직 · 리뷰 · 보안 | `gemini-4-neon-xhigh` (일반 T2는 `gemini-4-neon-high` 허용) |
| 일반 기능 개발 · DTO · 테스트 코드 작성 (`T0`~`T1`) | `gemini-4-hydrogen-high` (가벼운 변경 `gemini-4-hydrogen-medium`) |
| 단순 문서 · git/gh 기계 작업 | `gemini-4-hydrogen-low` |

## 3. 예약 등록 (`schedule` 도구)

`manage_task(Action="list")`로 중복 예약이 없는지 확인한 뒤 두 크론을 등록한다.

| 예약 | `CronExpression` | `Prompt` |
|---|---|---|
| 1분 PR · CI 점검 | `* * * * *` | `/agy-cloud-supervisor tick pr` |
| 5분 유휴 슬롯 배정 | `*/5 * * * *` | `/agy-cloud-supervisor tick assign` |

- 등록된 `TaskId`를 장부의 `crons.pr`, `crons.assign`에 기록한다.
- `pause` · `stop`은 `manage_task(Action="kill", TaskId="<id>")`로 중지한다.

## 4. 장부 형식

- 경로: 로컬 감독 세션은 `$env:LOCALAPPDATA/TradingDesk/agy-cloud-supervisor/` (`state.json`, `log.md`, `messages/`, `logs/`), 원격 감독 세션은 `~/.trading-desk-agy-supervisor/`.
- 원자적 파일 교체(`state.json.tmp` → `state.json`)로 기록한다. 비밀값·토큰은 보관하지 않는다.
- 슬롯 상태: `IDLE` · `RESERVED` · `WAITING`(전송 완료, 브랜치 미확인) · `WAITING_SLOT`(uVM 5개 상한 대기) · `RUNNING`(원격 브랜치 확인) · `PR_OPEN` · `BLOCKED`(사유 필수) · `DONE`(머지 확인).

```json
{
  "repository": "shindonggeun/trading-desk",
  "base_branch": "develop",
  "base_sha": "<origin/develop SHA>",
  "remote_project": "shindonggeun/trading-desk",
  "remote_project_id": "<project UUID>",
  "auto_merge": true,
  "crons": { "pr": "<task-id>", "assign": "<task-id>" },
  "slots": {
    "S1": {
      "status": "RUNNING",
      "conversation_id": "<uuid>",
      "vm_id": "dbx...",
      "model": "gemini-4-neon-xhigh",
      "assignment": "AGY-1422-s1-01",
      "issue": 1422,
      "branch": "fix/be/1422-13f-collector-api-sync",
      "pr": null,
      "head": null,
      "notified": [],
      "resume_command": "agy --remote-agent --project <project UUID> -r <uuid>"
    }
  }
}
```
