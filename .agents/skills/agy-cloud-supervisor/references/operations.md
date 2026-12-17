# Antigravity Cloud 작업 배정과 PR 처리

모든 회차는 `state.json`을 먼저 읽고, 변화가 있을 때만 원자적으로 갱신하고 `log.md`에 한 줄 남긴다. 변화가 없으면 `변화 없음` 한 줄로 보고한다.

## 1분마다 새 PR과 CI 점검 (`tick pr`)

1. `gh pr list --repo shindonggeun/trading-desk --base develop --state open --json number,title,headRefName,headRefOid,baseRefName,isDraft,mergeable,mergeStateStatus,url`과 장부를 대조한다.
   - 장부의 `branch`와 일치하는 PR을 해당 슬롯(`PR_OPEN`)에 연결한다.
   - 장부에 없는 PR(사람이나 다른 도구가 올린 것)은 게이트 결과만 보고하고 자동 머지하지 않는다.
2. 공용 [PR 게이트](../../cloud-supervisor/scripts/pr_gate.py)로 현재 HEAD를 검증한다.
   - `ci / ci-ok`가 성공해야 하고, 관련 경로(`CLAUDE.md` · `AGENTS.md` · `GEMINI.md` · `.claude/` · `.agents/` · `.codex/` · `.antigravity/` · `scripts/*.py`)를 바꿨으면 `codex-check / sync`도 성공해야 한다.
   - CI 정의(`.github/workflows/**`)·공용 액션을 바꾼 PR에는 감독이 그 HEAD의 변경을 직접 검토한 뒤에만 `--reviewed-ci-change`를 붙인다.
3. 실패·충돌·뒤처짐이 확인되면 `<PR>:<HEAD>:<사유>` 키로 중복 알림을 막고, 담당 슬롯의 `conversation_id`에 `dispatch_remote_slot.py --resume`으로 같은 PR 수정을 지시한다.
   - 실패 원인은 `gh run view <run-id> --log-failed`에서 직접 확인한 첫 1~3줄만 적는다.
4. `auto_merge`가 켜져 있고 게이트가 `ready`면, **번호가 가장 낮은 PR 하나**만 `--merge`로 리베이스 머지한다. `main`과 `develop`은 작업 head가 될 수 없다.

```bash
python -B -X utf8 .agents/skills/cloud-supervisor/scripts/pr_gate.py <PR> \
  --issue <이슈> --branch <이슈-전용-브랜치> --head <검증할-HEAD> [--merge]
```

## 머지 결과와 이슈 정리

1. 해당 이슈의 PR이 `MERGED`이고 실제 머지 SHA가 `origin/develop`에 들어갔는지 확인한다(`git fetch --prune origin`).
2. PR diff·CI·실행 증거를 이슈의 원래 체크박스와 하나씩 맞춰 확인된 항목만 `[x]`로 갱신한다(`gh issue view` → 임시 파일 수정 → `python -X utf8 scripts/check_github_template.py` → `gh issue edit --body-file`).
3. 모든 완료 기준을 충족하면 `gh issue close <번호>`로 닫고 닫힌 상태를 재조회한다. 남은 운영 확인·후속 작업이 있으면 근거를 한국어 댓글로 남기고 이슈는 열어 둔다.
4. 슬롯을 `DONE` → `IDLE`로 전환하고 `log.md`에 기록한다.

## 5분마다 큰 이슈 배정 (`tick assign`)

1. **빈 슬롯 판정**: `IDLE` 또는 직전 `WAITING_SLOT`(uVM 상한 대기) 상태만 배정 대상이다. `WAITING`이 15분 넘도록 원격 브랜치(`git ls-remote --heads origin`)·PR·이슈 댓글이 없으면 재전송하지 말고 사용자에게 확인을 올린다.
2. **이슈 고르기**: 사용자 지정 우선 이슈 → `bug` 라벨 최신순 → 선행이 끝난 미완료 개발 이슈 순으로 고른다.
   - 제외: 열린 PR·작업 브랜치가 이미 있는 이슈, Codex Cloud 등 다른 감독이 진행 중인 이슈, 운영 확인 전용 백로그(`#1417` 등).
   - 파일 소유 경로가 다른 활성 슬롯과 겹치지 않게 분리한다.
3. **배정 기록 및 전송**:
   - 전송 전에 장부에 배정 키(`AGY-<이슈>-s<n>-<회차>`)·슬롯·이슈·브랜치·`base_sha`·`owner_paths`·`status: RESERVED`를 기록한다.
   - 아래 정본 메시지를 `messages/<배정 키>.txt`에 UTF-8(no BOM)로 써서 `dispatch_remote_slot.py`로 전송한다.
   - 성공(`ok: true`)이면 `WAITING`(브랜치 확인 시 `RUNNING`), `errorCode == "env_limit"`이면 `WAITING_SLOT`으로 갱신한다.

### 배정 메시지 정본 템플릿

자격증명·토큰·로컬 PC 경로(`C:/...`, `D:/...`)는 넣지 않는다.

```text
[감독 배정] AGY S<n> · 이슈 #<번호> · 배정 키 <키>
저장소 shindonggeun/trading-desk · 기준 origin/develop <SHA 8자리>

목표: <이슈 제목 한 줄>
범위·완료 기준: GitHub 이슈 #<번호> 본문의 작업 상세·완료 기준을 읽고 따른다. <핵심 요약>
소유 경로: <이 슬롯이 수정할 파일/모듈>
건드리지 말 것: <다른 활성 슬롯의 소유 경로>
선행: <선행 이슈·PR 또는 없음>

순서 (스킬 필수 준수)
1. `/issue-start` 스킬 절차대로 `origin/develop`에서 브랜치 `<브랜치명>`을 `--no-track`으로 분기하고 바로 push 해 착수를 알린다(`git push -u origin HEAD`).
2. **`/orchestrator` 스킬**을 반드시 읽어 작업을 분류(CLASSIFY · COMPLEXITY)하고, `.agents/agents/` 커스텀 에이전트와 `.antigravity/agent-models.json` 등급 표대로 탐색 → 설계(필요 시) → 구현 → 검증 → 검토를 수행한다.
3. 검증 명령(`<ruff/pytest/npm run build 등 대상 명령>`)을 실제로 돌려 통과를 확인한다. 경로를 하나씩 스테이징해 커밋(`Co-Authored-By: Google Antigravity <noreply@google.com>`)한 뒤 **`/pr` 스킬**("검증: <명령과 결과>")로 `develop` 대상 PR을 생성한다. PR이 만들어져야 배정이 끝난다.
   - 라벨: `<영역 라벨>`, `<타입 라벨>`
   - PR 본문은 `python -X utf8 scripts/check_github_template.py pr <파일> --issue <번호>` 검사를 통과해야 하며, `Closes` 대신 `Issue Number: #<번호>`로 연결한다. 체크박스와 이슈 종료는 머지 후 감독이 처리한다.

지킬 것
- 공개 저장소: 시크릿·계좌·비밀번호·토큰·서버 `.env` 실값을 코드·커밋·PR에 쓰지 않는다.
- `git add -A` / `git add .` / `git stash` 금지. 경로를 하나씩 스테이징한다.
- 머지하지 않는다(감독이 `pr_gate.py` 검증 후 리베이스 머지한다).
- PR이 `CONFLICTING`이 되면 `origin/develop`으로 rebase 후 재검증하고 `--force-with-lease`로 push 한다.
- 완료 시 변경 경로, 실제 실행한 검증 명령과 결과, PR URL·현재 HEAD SHA를 한국어로 보고한다.
```
