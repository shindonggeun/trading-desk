# Antigravity Cloud 작업 배정과 PR 처리

## 5분마다 큰 이슈 배정

1. 사용자가 지정한 순서, 이슈의 선행 작업, 열린 PR·브랜치, 감독 장부, 확인 가능한 다른 세션(Codex Cloud·로컬 세션 포함)의 작업을 대조한다. 큰 이슈는 사용자에게 독립적으로 가치가 있고, 소유 경로와 완료 기준을 검증할 수 있는 기능 단위로 배정한다. 같은 계약을 바꾸는 작업은 선행 PR 이후로 미룬다. 이슈 분할·등록이 승인된 경우 `/issue`를 적용한다.
2. 완료·진행·전송 결과 미확인 상태를 걸러 낸 뒤 유휴로 확인된 원격 슬롯에만 하나씩 할당한다. 승인 범위와 소유 경로, 최신 `origin/develop` SHA, 이슈 번호 및 전용 브랜치를 고정한다. 전송 전에 배정 키와 상태 `reserved`를 장부에 기록한다. 같은 이슈나 소유 경로에 미완료 배정이 두 개 생기지 않게 한다.
3. 아래 내용을 UTF-8로 전달한다. 같은 원격 세션 또는 `/swarm` 워커가 배정 키를 수신한 근거가 있으면 `running`으로 갱신한다. 시간 초과만 보고 다시 전송하지 않는다. 작업자 응답, 이슈·PR, 전용 브랜치에서 기존 배정의 수신과 진행을 확인한다. 이미 열려 있는 배정은 인수·중지 사이에도 보존한다.

```text
배정 키 / 슬롯 / 이슈 #번호
shindonggeun/trading-desk, develop 기준 SHA, 이슈 전용 브랜치
권장 모델: .antigravity/agent-models.json 기준 (설계 Carbon High / 일반·테스트 Hydrogen High / 복잡·중요·리뷰 Neon XHigh / 단순·git Hydrogen Low)
목표와 완료 기준, 선행 작업, 소유·제외 경로, 변경 및 게시 범위
같은 배정 키로 수신을 회신하고 불명확한 부분을 식별하세요.
저장소의 /orchestrator로 개발·검증·검토하고 /pr로 develop PR을 게시하세요.
PR 본문에 Issue Number: #번호로 이슈를 연결하세요. 체크박스와 이슈 종료는 머지 후 감독이 처리합니다.
완료 시 변경 경로, 실제 명령·결과, PR URL·현재 HEAD, 남은 완료 기준을 한국어로 알려 주세요.
```

작업자가 차단되었거나 PR이 실패하면 같은 슬롯·배정 키로 현재 HEAD와 근거를 전달하고 같은 PR에서 이어가게 한다. 손을 떼게 할 때는 미완료 범위와 분기·PR의 소유권을 기록한다. 유휴 상태나 다음 배정은 작업의 실제 반환 또는 종료를 확인한 뒤 표시한다.

## 1분마다 새 PR과 CI 점검

1. `gh pr list --repo shindonggeun/trading-desk --base develop --state open`과 장부를 대조한다. 새 PR·HEAD를 기록하고 이슈·저장소·브랜치·작업자 귀속을 확인한다. 같은 이슈를 다른 세션이 이미 작업 중이거나 PR 소유권이 불명확하면 대기한다.
2. 공용 [PR 게이트](../../cloud-supervisor/scripts/pr_gate.py)에 현재 장부의 PR·이슈·브랜치와 검증할 HEAD를 넘긴다. `ci / ci-ok`가 성공하고, 관련 경로(`CLAUDE.md` · `AGENTS.md` · `GEMINI.md` · `.claude/` · `.agents/` · `.codex/` · `.antigravity/` · `scripts/*.py`)를 바꿨으면 `codex-check / sync`도 성공해야 한다. CI 정의·공용 액션을 바꾼 PR에는 감독이 그 HEAD의 CI 정의와 실제 검증 범위를 직접 검토한 뒤에만 `--reviewed-ci-change`를 추가할 수 있다.
3. 리뷰 상태와 GitHub 보호 조건을 지키고, 최신 `develop`이 PR HEAD에 포함되어 있는지 확인한다. 대기·실패·충돌·뒤처짐은 `PR 번호 + HEAD + 사유`로 기록한다. 처리할 장애는 5분 경로의 원격 배정으로 넘긴다.
4. 머지 시 게이트를 `--merge`로 실행한다. 검증·머지는 한 번에 PR 하나씩 수행해 최신 `develop`을 다시 확인한다. `main`과 `develop`은 작업 head가 될 수 없다.

```bash
python -B -X utf8 .agents/skills/cloud-supervisor/scripts/pr_gate.py <PR> \
  --issue <이슈> --branch <이슈-전용-브랜치> --head <검증할-HEAD> [--merge]
```

게이트의 기본은 조회 모드다. `--merge`는 GitHub 상태와 기준 브랜치를 다시 확인한 뒤 검증한 PR HEAD를 고정해 요청을 보낸다. GitHub가 실제 머지를 확인하면 장부를 갱신한다.

## 머지 결과와 이슈 정리

1. 해당 이슈의 PR이 `MERGED`이고 실제 머지 SHA가 현재 `origin/develop`에 들어 있는지 확인한다. GitHub의 PR 본문에 적힌 이슈와 장부의 이슈 번호를 다시 대조한다.
2. PR diff·CI·실행 증거를 이슈의 원래 체크박스와 하나씩 맞춘다. 확인된 작업과 완료 기준만 체크한다. 남은 후속 작업이나 배포 기준이 있으면 근거를 한국어로 남기고 이슈는 열린 상태로 둔다. 모든 완료 기준을 충족한 경우에만 이슈를 닫고 닫힌 상태를 재조회한다.
3. 상태가 `MERGED`여도 이슈 갱신에 실패하면 머지 SHA와 정리 상태를 별도로 기록해 다음 점검에서 재시도한다. 이슈 본문은 바로 전에 다시 읽고 이미 체크된 항목과 다른 변경을 보존한다. 자동 삭제 결과만 조회하고, 로컬 정리가 필요하면 [저장소 규칙](../../../../docs/git-workflow.md#7-2-로컬-정리)에 따라 해당 작업의 깨끗한 워크트리나 브랜치만 대상으로 한다.
