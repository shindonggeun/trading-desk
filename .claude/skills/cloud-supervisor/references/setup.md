# 시작 순서

## 1. 묻기

[SKILL.md](../SKILL.md#호출하면-먼저-묻는다-필수) 의 질문으로 세션 수·새로/기존·이슈·자동 머지를 정한다.

## 2. 점검

1. `claude --version` · `gh auth status` · `git rev-parse origin/develop`(먼저 `git fetch origin develop`)을 확인한다. GitHub 쓰기 권한이 없으면 자동 머지를 끈다.
2. Codex 감독이나 Antigravity 감독이 이 저장소를 맡고 있으면 어느 쪽을 쓸지 묻는다. Codex 감독의 장부는 보통 `%LOCALAPPDATA%/TradingDesk/cloud-supervisor/` 에 있다. 다른 PC 의 감독은 여기서 보이지 않으므로, 장부에 없는 머지가 최근에 있으면 함께 묻는다.
3. 클라우드 환경은 사용자가 설정해 둔 기본 환경을 그대로 쓴다. 환경이 없다는 오류가 날 때만 `/remote-env` 로 고르도록 안내한다. 비밀값은 사용자가 환경에 직접 넣고 감독은 키 **이름**만 다룬다.

## 3. 세션 열기

`claude --cloud "<설명>"` 은 대화형 터미널이 있어야 새 세션을 만든다. 감독 도구에서 바로 실행하면 실패하고, 창을 띄우면 사용자의 작업을 방해한다. 그래서 [`open-slot.ps1`](../scripts/open-slot.ps1) 이 **숨긴 콘솔**에서 실행하고 화면에서 세션 ID 를 읽어 온다. PowerShell 도구, 저장소 루트에서 실행한다. `-ResultFile` 은 [장부](#장부) 폴더 안의 경로로 주고, 폴더는 먼저 만들어 둔다:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .claude\skills\cloud-supervisor\scripts\open-slot.ps1 -Name 'TD S1' -Message '너는 trading-desk 작업자 TD S1 이다. 곧 감독의 배정 메시지가 온다. 배정 메시지를 받기 전에는 작업하지 마라.' -ResultFile '..\trading-desk-wt\.tmp\cloud-supervisor\open-S1.json'
```

- `-DryRun` 을 붙이면 세션을 만들지 않고 숨긴 콘솔이 동작하는지만 본다(`claude --version` 실행). 성공하면 `STATUS=DRY_RUN_OK`, 종료 코드 0 이다.
- 메시지에 따옴표와 줄바꿈을 넣지 않는다.
- 결과는 표준 출력의 `STATUS=…` · `SESSION_ID=session_…` 줄과 결과 파일(`name` · `status` · `sessionId` · `exitCode`)에 똑같이 나온다. 출력을 못 봤으면 다시 실행하지 말고 결과 파일을 읽는다. `READER_ERROR=` 는 화면을, `RESULT_FILE_ERROR=` 는 결과 파일을 다루지 못했다는 뜻이며 판단은 `STATUS` 로 한다.

  | `STATUS` | 종료 코드 | 할 일 |
  |----------|-----------|-------|
  | `CREATED` | 0 | 세션 ID 를 장부에 적는다. 사용자에게 링크를 묻지 않는다 |
  | `NOT_CREATED` | 1 | claude 가 세션 링크 없이 실패했다. 출력에 남은 오류를 해결한 뒤 다시 연다. 네트워크·시간 초과·서버 오류 문구면 세션이 만들어졌을 수 있으니 `UNKNOWN` 처럼 다룬다 |
  | `CREATED_NO_ID` | 2 | 세션은 만들어졌지만 ID 를 못 읽었다. **바로 다시 열지 않고** 사용자에게 claude.ai/code 의 세션 링크를 요청한다. 목록에 없다고 하면 다시 연다 |
  | `UNKNOWN` · 파일에 남은 `STARTED` | 2 · 없음 | 만들어졌는지 모른다. **바로 다시 열지 않고** 사용자에게 claude.ai/code 목록 확인을 요청한다. 있으면 링크를 받고, 없으면 다시 연다 |

- 사용자에게 링크를 묻는 것은 `CREATED_NO_ID` · `UNKNOWN` · `STARTED` 처럼 자동 수집이 실패했을 때뿐이다.
- **S1 을 먼저 열고 §4 로 배정한 뒤, 이슈 번호가 든 원격 브랜치가 올라오는지 본다.** `git ls-remote --heads origin` 을 백그라운드 대기로 최대 15분 확인한다. 브랜치가 올라오면 환경·스킬·GitHub 권한이 정상이므로 나머지를 열어 배정한다.
- 15분 안에 브랜치도 이슈 댓글도 없으면 나머지를 열지 말고, 사용자에게 S1 화면의 오류 문구를 요청한다. `Setup script failed` 면 클라우드 환경의 설정 스크립트 문제다. 사용자가 claude.ai/code 환경 설정에서 고친 뒤 **새 세션**을 열어야 하며, 실패한 세션은 다시 쓰지 않는다.
- **권한**: `--permission-mode acceptEdits` 로 연다. 파일 편집과 대부분의 명령을 묻지 않고 실행하는 모드다. 클라우드 세션은 권한 확인을 전부 끄는 `bypassPermissions` 를 지원하지 않고, `--dangerously-skip-permissions` 를 함께 주면 CLI 가 거절한다(`a cloud session cannot bypass permissions`). 그래도 세션이 허용을 물으면 사용자가 claude.ai/code 화면의 모드 목록에서 `Accept edits` 로 바꾼다.
- `--ref` 는 `claude --help` 에 나오지 않지만 새 클라우드 세션의 기준 브랜치를 정하는 옵션이다(2.1.355 확인). 기존 세션 ID 와는 함께 쓸 수 없다.
- 모델·effort·권한 모드는 명령에 고정했지만 실제 적용 값은 감독이 확인할 수 없다. 필요하면 사용자가 세션 화면에서 본다.
- 사용량 한도 오류면 한도가 풀릴 때까지 새 세션을 열지 않는다.
- Windows 가 아니거나 스크립트가 실패하면 [SKILL.md](../SKILL.md#한눈에-보기) 표의 `claude --cloud` 명령 전문을 사용자에게 건넨다.
- **기존 세션 쓰기**: 받은 ID·링크를 장부에 적고 §4 로 바로 배정한다. 기존 세션은 만들 때의 모델과 권한 모드를 유지할 수 있다. 지시를 보내는 명령으로는 권한 모드를 바꿀 수 없다고 보고, 필요하면 사용자에게 화면에서 바꿔 달라고 요청한다.

## 4. 지시 보내기

[배정 메시지](operations.md#배정-메시지)를 장부 폴더의 파일(`messages/<배정 키>.txt`, UTF-8)로 쓰고 감독의 Bash 도구에서 보낸다.

```bash
claude -p --cloud <세션 ID> < <메시지 파일>
```

- 종료 코드와 출력을 확인한다. 성공은 **전달**을 뜻할 뿐 착수·완료가 아니다. 착수는 원격 브랜치나 PR 로 확인한다.
- 실패하면 같은 메시지를 바로 다시 보내지 않는다. 이미 전달됐을 수 있으니 사용자에게 세션 화면 확인을 요청한다.
- `a program can't drive a cloud session if another Claude Code session started it or opened its terminal` 오류나 권한 검사 거부가 나오면 환경 변수를 지우는 식으로 우회하지 않는다. 슬롯을 `BLOCKED` 로 두고, 실행할 명령과 메시지 전문을 사용자에게 건넨다. 세션 열기(§3)에서도 같다.

## 5. 예약 걸기

`CronList` 로 같은 예약이 없는지 보고 `CronCreate` 로 건다.

| 예약 | cron | prompt |
|------|------|--------|
| PR 점검 | `* * * * *` | `/cloud-supervisor tick pr` |
| 배정 | `*/5 * * * *` | `/cloud-supervisor tick assign` |

- 예약은 감독 세션이 켜져 있고 **유휴일 때만** 돈다. 세션이 끝나면 사라지고, 만료 기한은 `CronCreate` 결과를 따른다. 감독은 회차 안에서 빌드·테스트를 돌리거나 오래 기다리지 않는다.
- 실제 다음 실행 시각은 도구 결과를 그대로 보고한다. `pause`·`stop` 은 `CronDelete` 로 지운다.

## 장부

경로: 메인 체크아웃 기준 `../trading-desk-wt/.tmp/cloud-supervisor/`. `ledger.json` 은 현재 상태이며 쓰기 전에 다시 읽는다.

```json
{
  "repo": "shindonggeun/trading-desk",
  "base": "develop",
  "autoMerge": { "enabled": false, "approvedAt": null, "scope": "develop 대상 · CI 통과 · 장부에 등록된 PR" },
  "assign": { "enabled": true, "priority": ["#12", "#34"] },
  "crons": { "pr": "<job id>", "assign": "<job id>" },
  "slots": {
    "S1": {
      "session": "<session_… 또는 링크>", "name": "TD S1", "status": "RUNNING",
      "issue": 12, "key": "S1-12-1", "branch": "fix/be/12-...", "baseSha": "<develop SHA>",
      "pr": 345, "head": "<SHA>", "notified": ["345:<SHA>:CI_FAILED"], "updatedAt": "2026-12-22T10:05"
    }
  },
  "waitingUser": ["#34 결정"]
}
```

슬롯 상태: `IDLE` · `WAITING`(보냄, 착수 미확인) · `RUNNING`(브랜치 확인) · `PR_OPEN` · `BLOCKED`(사유 필수) · `DONE`(머지 확인).

`log.md` 에는 변화가 있던 회차만 한 줄씩 적는다: `2026-12-22 10:05 · S1 · #345 머지 a1b2c3d · #12 닫음`.
