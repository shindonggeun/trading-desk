# Git 워크플로

> 저장소 전체 기준이다. 엔트리는 루트 `CLAUDE.md`. 이슈 · 브랜치 · 커밋 · PR · 머지 규칙의 정본이다.
> commerce-foundry 의 규칙을 1인 · 비공개 저장소에 맞게 줄인 것이다.

## 1. 전체 흐름

```text
이슈(/issue) → 브랜치(/issue-start) → 작업 · 커밋 → PR(/pr) → CI 통과 → Rebase and merge → 브랜치 정리 → 이슈 갱신
                                                                          ├→ develop 머지 뒤 Jenkins 가 자동 배포(§8)
                                                                          └→ 필요할 때 승인된 develop SHA 를 main 에 반영(§7-3)
```

**이슈 없이 브랜치를 만들지 않는다.** 이슈가 작업 단위이자 추적 지점이다.

| 브랜치 | 용도 |
|--------|------|
| `develop` | 통합 브랜치이자 **배포본**. 모든 작업 PR 의 base, 머지된 커밋을 그대로 서버에 올린다(§8) |
| `main` | GitHub 기본 브랜치이자 저장소 첫 화면(README)용. 승인된 develop 커밋만 fast-forward 로 반영한다(§7-3). 직접 커밋 · PR 머지 · 배포 대상에서 제외한다 |
| `<type>/<영역>/<번호>-<요약>` | 이슈 하나의 작업 브랜치 |

## 2. 이슈

- **화면 / 기능 단위**로 쪼갠다. 하나의 이슈 = 하나의 PR = **30파일 이내**.
- 명세 · 구현 · 테스트를 한 이슈에 묶는다. 같은 기능의 백엔드 · 프론트는 `[BE]` · `[FE]` 이슈로 나누고 서로 참조한다.
- 제목: `[영역] type: 요약`. 담당자는 언제나 `shindonggeun`.
- 템플릿: `.github/ISSUE_TEMPLATE/` (기능 / 버그)

| 영역 | 범위 | 영역 라벨 |
|------|------|-----------|
| `[BE]` | `backend/` | `backend` |
| `[FE]` | `frontend/` | `frontend` |
| `[INFRA]` | `docker-compose*.yml` · `deploy/` · `scripts/` · `.github/` · `.claude/` | `infra` |
| `[DOCS]` | 문서만 | (없음) |

| 타입 | 타입 라벨 |
|------|-----------|
| `feat` | `enhancement` |
| `fix` | `bug` |
| `docs` | `documentation` |

인증 · 세션 · 브로커 키를 건드리는 이슈에는 `security` 라벨을 더한다.

## 3. 브랜치

```text
<type>/<영역>/<이슈번호>-<요약>
```

| 자리 | 값 |
|------|-----|
| `type` | `feature` \| `fix` \| `chore` \| `refactor` \| `docs` \| `test` \| `style` |
| `영역` | `be` \| `fe` \| `infra` \| `common` (`[DOCS]` 나 양쪽에 걸치면 `common`) |
| `요약` | 영문 kebab-case 2~4단어 |

```bash
git fetch origin
git switch --no-track -c feature/be/2-session-login origin/develop
# 워크트리로 시작할 때 — 저장소 밖 ../trading-desk-wt/<번호>-<요약>
git worktree add --no-track -b feature/be/2-session-login ../trading-desk-wt/2-session-login origin/develop
git push -u origin HEAD     # 첫 푸시가 같은 이름의 원격 브랜치를 upstream 으로 잡는다
```

`--no-track` 을 붙인다 — 붙이지 않으면 upstream 이 `origin/develop` 이 되어 맨 `git push` 가 develop 을 향할 수 있다.
`/issue-start <번호>` 가 이 과정을 대신한다.

## 4. 커밋

- 형식: `[영역] type: 요약 (#이슈번호)` — 예: `[BE] feat: 세션 쿠키 로그인 · 로그아웃 API 를 둔다 (#2)`
- **의미 단위로 나눈다.** `Rebase and merge` 라 커밋이 그대로 develop 에 남는다. "wip" · "fix typo" 커밋을 남기지 않는다.
- **본문에 실제 변경을 한국어 목록으로 쓴다.** 인증 · 스키마 · API 계약 · 호환성 판단은 해당 항목에 구체적으로 적는다.
- AI 가 기여한 커밋은 마지막에 실제 도구에 맞는 `Co-Authored-By` trailer 를 빈 줄로 구분해 넣는다.
- 멀티라인 메시지는 UTF-8 임시 파일에 써서 `git commit -F <파일>` 로 넘기고, 직후 `git log -1 --format=%B` 로 확인한다.

### 4-1. 작업 트리를 혼자 쓰지 않을 수 있다

여러 Claude 세션이 같은 작업 트리를 쓸 수 있다.

| 하지 않는다 | 대신 |
|-------------|------|
| `git add -A` · `git add .` · `git commit -a` | 경로를 하나씩 `git add <경로>`, 커밋 전 `git diff --cached --name-only` |
| `git stash` · `git reset --hard` · `git clean` | 중간 상태 검증은 워크트리로 한다 |

### 4-2. 비공개 저장소지만 비밀은 넣지 않는다

`shindonggeun/trading-desk` 는 private 이다. 그래도 아래는 **커밋 · 이슈 · PR 어디에도** 쓰지 않는다.
저장소가 공개로 바뀌거나 이미지 · 로그로 새어 나가도 안전해야 한다.

- 토스증권 Open API client id/secret, 계좌 번호, 보유 수량 · 평가 금액 실값
- DB 비밀번호, 로그인 비밀번호 · 해시, 세션 토큰, ChatGPT 로그인 파일(`chatgpt-auth.json`)
- 서버 `.env` 원문

키 **이름**만 `.env.example` 에 둔다. 값은 서버의 `~/deploy/trading-desk/.env`(권한 600)에만 있다.

## 5. develop 동기화는 rebase

```bash
git fetch origin && git rebase origin/develop
```

## 6. PR

```bash
git push -u origin HEAD
gh pr create --base develop --title "<이슈 제목>" --body-file <본문> --assignee @me --label backend --label enhancement
```

- 본문은 `.github/PULL_REQUEST_TEMPLATE.md`. `/pr` 스킬을 쓴다. **`Issue Number: #N` 을 반드시 채운다.**
- 제목은 이슈 제목과 같게 둔다. 라벨 · assignee 는 생성 시점에 붙인다.
- 1인 저장소라 셀프 머지한다. 단 **PR 은 생략하지 않는다** — CI 와 검토 기록이 남는 곳이다.
- **30파일 / 1,000줄을 넘으면** 이유를 본문에 적는다.

## 7. 머지 · 이슈 갱신

- 작업 PR: CI 통과 후 `gh pr view <번호> --json baseRefName,headRefName` 로 base 가 `develop`, head 가 해당 이슈의 작업 브랜치인지 확인하고 **`gh pr merge <번호> --rebase`** 한다. `main` 또는 `develop` 이 head 면 머지 · 삭제를 중단한다. GitHub 의 자동 삭제는 작업 PR 의 head 에 적용된다.
- 이슈는 develop 머지로 자동으로 닫히지 않는다(기본 브랜치가 `main`). 체크박스를 갱신하고 `gh issue close <번호>`.
- 앱 배포는 develop 머지로 시작한다(§8). 저장소 소개를 갱신할 때는 §7-3 을 따른다.

### 7-1. 저장소 설정

| 설정 | 값 |
|------|-----|
| Allow rebase merging | 켬 — 작업 PR 의 유일한 머지 방식 |
| Allow merge commits | 켬 — 작업 PR 머지와 main 반영에는 사용하지 않는다 |
| Allow squash merging | 끔 |
| Automatically delete head branches | 켬 |
| 브랜치 보호 | `main` · `develop` 에 적용된 보호 규칙 없음. 머지 · 삭제 전에 대상 브랜치를 확인한다 |

### 7-2. 로컬 정리

머지된 작업 PR 의 head 브랜치와 해당 워크트리만 정리한다. `main` · `develop` 은 정리 대상에서 제외한다.

```bash
git fetch --prune origin
git switch develop && git merge --ff-only origin/develop
git worktree remove <워크트리 경로>     # 워크트리였다면
git cherry -v origin/develop <브랜치>   # 전부 '-' 인지 확인한 뒤
git branch -D <브랜치>                  # 리베이스 머지라 SHA 가 달라 -d 는 거부된다
```

### 7-3. 저장소 첫 화면 갱신 (develop → main)

README · 소개 문서를 develop 에 머지한 뒤 첫 화면 갱신이 필요할 때 진행한다. #1030 에서는 969개 커밋의 Rebase and merge 가 막혀 fast-forward 로 반영했고, 이후 PR 의 head 였던 `develop` ref 가 삭제됐다가 복구됐다. 두 장기 브랜치 사이에는 PR 을 만들어 머지하거나 head 를 삭제하지 않는다. [#1030](https://github.com/shindonggeun/trading-desk/pull/1030)

GitHub 의 Rebase and merge 는 새 SHA 를 만들어 main 과 develop 을 갈라놓는다. Merge commit 도 main 에만 있는 커밋을 만든다. 둘 다 다음 fast-forward 의 조상 조건을 깨므로 develop 의 기존 SHA 를 그대로 사용한다. [GitHub 머지 방식](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/about-merge-methods-on-github)

1. `origin` 이 `shindonggeun/trading-desk` 를 가리키는지 fetch · push URL 을 확인한다(`git remote get-url --all origin`, `git remote get-url --all --push origin`). Git Bash 에서 아래를 실행해 양쪽 브랜치와 조상 관계를 확인한다. 실패하면 중단한다.

   ```bash
   (
     set -e
     git fetch --prune origin
     git merge-base --is-ancestor refs/remotes/origin/main refs/remotes/origin/develop
     git rev-parse --verify refs/remotes/origin/main
     git rev-parse --verify refs/remotes/origin/develop
   )
   ```

2. 앞에서 출력한 현재 main SHA 와 대상 develop SHA 가 같으면 갱신을 마친다. 다르면 `gh run list --workflow ci.yml --branch develop --commit <대상-SHA> --event push` 로 대상 develop 커밋의 CI 성공을 확인하고, 두 SHA 로 저장소 소유자의 반영 승인을 받는다.

3. 원격 ref 조회와 푸시는 별개이므로 반영 중에는 다른 머지와 브랜치 정리를 잠시 멈춘다. `gh pr list --repo shindonggeun/trading-desk --state open --base main --head develop --json number,url` 조회가 성공하고 결과가 `[]` 일 때 진행한다. 직접 푸시로 head 커밋이 기본 브랜치에 포함되면 열린 PR 도 머지된 것으로 처리될 수 있다. develop 이 head 인 열린 PR 이 있으면 소유자에게 알리고 멈춘다. [GitHub 간접 머지](https://docs.github.com/en/pull-requests/reference/pull-request-merges#indirect-merges)

   아래의 값을 승인받은 전체 SHA 로 바꿔 실행한다. 브랜치가 없거나 승인 뒤 어느 한쪽이라도 바뀌었으면 중단하고 다시 확인한다.

   ```bash
   (
     set -e
     main_sha='<승인 시 확인한 main SHA>'
     target_sha='<승인된 develop SHA>'

     refs_match() {
       refs=$(git ls-remote --exit-code --refs origin refs/heads/main refs/heads/develop) || return 1
       test "$(awk '$2 == "refs/heads/main" { print $1 }' <<< "$refs")" = "$1" &&
       test "$(awk '$2 == "refs/heads/develop" { print $1 }' <<< "$refs")" = "$2"
     }

     git merge-base --is-ancestor "$main_sha" "$target_sha"
     refs_match "$main_sha" "$target_sha" || { echo '원격 브랜치 누락 또는 SHA 변경'; exit 1; }
     git push --no-follow-tags origin "$target_sha:refs/heads/main"
     refs_match "$target_sha" "$target_sha" || { echo '반영 후 원격 브랜치 또는 SHA 불일치'; exit 1; }
     printf '%s\n' "$refs"
   )
   ```

4. 강제 푸시는 사용하지 않는다. 두 장기 브랜치는 GitHub 의 Delete branch, `gh pr merge --delete-branch`, `git push --delete` 의 대상에서 제외한다. 성공 기준은 원격 `main` 과 `develop` 이 모두 존재하고 승인된 SHA 를 가리키는 것이다. 푸시가 거절되거나 결과가 다르면 추가 푸시나 정리를 중단하고 실제 원격 상태를 기록한다. `develop` 이 없으면 마지막으로 확인한 SHA 와 삭제 기록을 소유자에게 전달하고 복구 판단을 맡긴다.

## 8. 배포

CI 는 GitHub Actions(`.github/workflows/ci.yml` — 백엔드 ruff · pytest, 프론트 빌드, 이미지, 배포 스크립트)다(#748).

- **바뀐 영역만 돈다**: frontend 만 바꾼 PR 은 backend 테스트를, backend 만 바꾼 PR 은 프론트 빌드를 건너뛴다. 이미지 잡은 Dockerfile · 의존성 · nginx 템플릿 · compose 가 바뀔 때만. `ci.yml` 을 바꾸면 모두 돈다. 건너뛴 잡은 실패가 아니고, 묶음 판정은 `ci-ok` 잡이 한다.
- **backend pytest 는 병렬**(`-n auto`, pytest-xdist). PostgreSQL 은 워커마다 `desk_test_gw<N>` 데이터베이스를 따로 쓴다(`tests/conftest.py` `pg_url`). 로컬은 지금처럼 `pytest -q`(SQLite, 직렬)로 돌린다 — 다른 무거운 실행과 겹치지 않게.
- **취소**: PR 은 새 커밋이 오면 앞 실행을 취소한다. develop push 는 취소하지 않는다 — PR 을 몰아서 머지해도 커밋마다 CI 가 끝까지 돈다.

| 브랜치 | 배포 |
|--------|------|
| `develop` | 머지하면 Jenkins 가 그 커밋의 CI 성공을 기다려 `backend-server`(`192.168.0.9`)에 올린다. 손 배포 `scripts/deploy.sh <커밋>` 은 대체 경로 — 정본 [docs/deploy.md](deploy.md) |
| 그 외 | 없음 (`main` 포함) |

되돌릴 때는 서버의 직전 배포본(`src.old`)이나 이전 develop 커밋을 다시 올린다.
