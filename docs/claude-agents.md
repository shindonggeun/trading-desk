# Claude 스킬 · 에이전트

`.claude/skills/*` 는 `/스킬명` 으로 부르고, `.claude/agents/*` 는 스킬과 메인 세션이 하위 에이전트로 띄운다.
commerce-foundry 의 구성을 이 저장소 규모(1인, Python 백엔드 하나 + React 프론트 하나)에 맞게 줄였다.
외부 기여자용 영문 개요는 [docs/claude-code.md](claude-code.md) 다.

## 스킬

| 스킬 | 하는 일 | 실행 |
|------|---------|------|
| `/orchestrator` | 작업을 유형 · 복잡도(T0~T3)로 분류하고 필요한 역할만 골라 탐색 → 계획 → 구현 → 검증 → 검토 → 반영 | 메인 세션 |
| `/issue` | 한국어 템플릿으로 이슈를 쓰고 `gh issue create` 로 등록 | 메인 세션 |
| `/issue-start <번호>` | 이슈를 읽어 브랜치(또는 워크트리)를 `origin/develop` 에서 `--no-track` 으로 따고 작업 계획을 낸다 | `git-ops` 포크 |
| `/pr 검증: ...` | 템플릿을 채워 develop 대상 PR 을 만든다. 검증 결과가 인자에 없으면 만들지 않는다 | `git-ops` 포크 |
| `/cloud-supervisor` | Claude Code 클라우드 세션(S1~S10)에 이슈를 맡긴다 — 1분 PR 점검 · rebase 머지, 5분 배정. 사용자가 부를 때만 돈다. Claude Code 전용(생성본 없음) | 메인 세션(감독) |

## 에이전트

일의 무게에 맞춰 모델 · effort 를 고정한다. `model` 은 전체 모델 ID 로 적는다 — 별칭(`opus` 등)은 메인 세션이 같은 계열의
다른 버전이면 그 버전을 따라가기 때문이다.

| 에이전트 | 역할 | 모델 · effort | 쓰기 |
|----------|------|---------------|------|
| `explorer` | 파일 위치 · 호출 흐름 · 영향 범위 찾기 | `claude-haiku-5-5` · medium | 아니오 |
| `git-ops` | 브랜치 · 워크트리 · 커밋 · 푸시 · 이슈 · PR · diff 확인 · 머지 후 정리 | `claude-haiku-5-5` · low | 저장소 밖 임시 파일만 |
| `architect` | 경계 · 보안 구조 · 저장소 · 배포 설계안 | `claude-fable-5-2` · max | 아니오 |
| `implementer` | 단순 구현(T0~T1) — 위치 · 계약 · 검증이 정해진 한 모듈 안 | `claude-sonnet-5-6` · high (필요하면 xhigh) | 예 |
| `senior-implementer` | 어려운 구현(T2~T3) · 치명적 버그 · 인증/브로커/스키마/동시성 | `claude-opus-5-6` · xhigh | 예 |
| `security-reviewer` | 인증 · 세션 · 쿠키 · CSRF · 비밀정보 · 브로커 키 경계 검토 | `claude-opus-5-6` · xhigh | 아니오 |
| `reviewer` | 최종 diff 의 정확성 · 회귀 · 테스트 검토 | `claude-opus-5-6` · xhigh | 아니오 |

`/issue-start` · `/pr` 는 `git-ops` 로 포크되며 스킬 frontmatter 에 `claude-haiku-5-5` · low 를 적어 둔다.

- `T0` 은 메인 세션이 직접, `T1` 은 메인 세션 또는 `implementer`, `T2` 이상과 치명적 버그는 `senior-implementer` 에 맡긴다.
  구현 역할도 검사를 돌리지만 완료 판단은 메인 세션이 같은 명령을 다시 돌려 한다.
  파일이 겹치지 않는 조각은 구현 역할을 병렬로 띄울 수 있고, 같은 파일(특히 공유 파일)을 두 쓰기 역할이 동시에 고치지 않는다.
- 비용 · 쿼터: `max` 는 설계(`architect`)에만 쓴다 — 토큰이 많이 들고 과하게 생각하기 쉽다. `xhigh` 는 검토 · 어려운 구현에만.
  Fable 은 플랜에 따라 사용 크레딧으로 청구될 수 있다(`/model` 피커에 "Requires usage credits").
- `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1` 이 켜져 있으면 frontmatter 의 `model` 은 무시된다. `CLAUDE_CODE_EFFORT_LEVEL` 은 `effort` 를 덮는다.
  실제 모델 · effort 는 하위 에이전트가 도는 동안 `/tasks` 에서 확인한다.

## 원칙

- 하위 에이전트는 대화 기록을 보지 못한다. 경로 · 브랜치 · 이슈 번호 · 검증 결과를 프롬프트에 담는다.
- 하위 에이전트의 "통과했다" 를 완료 근거로 쓰지 않는다. 검증 명령은 메인 세션이 직접 돌린다.
- 읽기 전용 검토 역할은 한 메시지에서 병렬로 부른다. 독립된 탐색(`explorer`)도 질문마다 하나씩 한 메시지에서 병렬로 띄운다.
- 무거운 검사(전체 pytest · `npm run build` · Playwright · 백테스트)는 한 번에 하나 — 병렬 구현 역할은 대상 테스트만 돌린다.

## Codex

Codex 도 같은 스킬 · 역할을 쓴다. **정본은 Claude 쪽**(`CLAUDE.md` · `.claude/skills` · `.claude/agents`)이고,
Codex 파일은 `scripts/sync-agent-skills.py` 가 만드는 생성본이다 — 직접 고치지 않는다.

```text
AGENTS.md                         CLAUDE.md 본문을 Codex 표기로 바꾼 것 (생성본)
.agents/skills/<이름>/SKILL.md     스킬 4개 (생성본)
.agents/roles/<역할>.md            역할 지침 7개 (생성본)
.codex/agents/<역할>.toml          Codex 하위 에이전트 7개 (생성본, 이름은 밑줄)
.codex/agent-models.json          Codex 역할별 모델 등급 · 추론 강도 (직접 고친다)
.agents/skills/codex-team/SKILL.md Codex 전용 스킬 — 독립 Codex 세션 팀(직접 고친다, docs/codex-team.md)
.agents/skills/cloud-supervisor/ Codex 전용 스킬 — Codex Cloud 작업 배정과 GitHub PR 감독 (직접 고친다)
scripts/sync-agent-skills.py      생성 · 검사. CI codex-check 가 PR 마다 검사한다
```

`.claude/` 나 `CLAUDE.md` 를 고치면 같은 커밋에서 다시 만든다:

```bash
python -X utf8 scripts/sync-agent-skills.py --write   # 생성
python -X utf8 scripts/sync-agent-skills.py           # 검사 (CI 와 같다)
python -B -X utf8 -m unittest discover -s scripts -p "test_*.py"
```

| Claude Code | Codex | 비고 |
|-------------|-------|------|
| `/issue` · `/issue-start <번호>` · `/pr 검증: ...` · `/orchestrator` | `$issue` · `$issue-start <번호>` · `$pr 검증: ...` · `$orchestrator` | Codex 는 `/issue-start` · `/pr` 를 포크하지 않는다 — 메인 세션이 실행하거나 `git_ops` 에 맡긴다 |
| `explorer` (Haiku 5.5 · medium) | `explorer` | fast · medium |
| `git-ops` (Haiku 5.5 · low) | `git_ops` | fast · low |
| `architect` (Fable 5.2 · max) | `architect` | design · xhigh (설계에 필요하면 max) |
| `implementer` (Sonnet 5.6 · high) | `implementer` | work · high |
| `senior-implementer` (Opus 5.6 · xhigh) | `senior_implementer` | work · xhigh |
| `security-reviewer` · `reviewer` (Opus 5.6 · xhigh) | `security_reviewer` · `reviewer` | work · xhigh |

Codex 등급은 `.codex/agent-models.json` 의 `models` 에서 실제 ID 로 바뀐다(fast `gpt-6.1-terra` · design `gpt-6.3-astra` · work `gpt-6.2-sol`).
역할마다 `roles.<역할>` 에 등급과 effort 를 적고, 역할 목록은 `.claude/agents` 와 같아야 한다(스크립트가 검사한다).

- 하위 에이전트는 `spawn_agent(agent_type="security_reviewer", ...)` 로 띄우고 `wait_agent` 로 모은다. 위임이 허용되지 않았거나
  쓸 수 없으면 메인 세션이 `.agents/roles/<역할>.md` 를 읽고 차례로 한다.
- Codex 는 프로젝트를 신뢰(trusted)했을 때만 `.codex/` 를 읽는다. 역할 파일은 sandbox · 승인 정책을 바꾸지 못하므로 읽기 전용은 역할 본문으로만 지킨다.
- 모델을 바꿀 때는 `.codex/agent-models.json` 을 고치고, 로컬 Codex 모델 캐시가 있으면 대조한 뒤 생성한다:
  `python -X utf8 scripts/sync-agent-skills.py --model-catalog "$env:USERPROFILE/.codex/models_cache.json" --write`

### Codex 역할 이름이 겹칠 때

Codex CLI 0.171.0에서 신뢰된 프로젝트의 유효한 `.codex/agents/architect.toml`과 사용자 `config.toml`의 `[agents.architect]`가 같은 이름을 등록하면 프로젝트 역할 파일이 우선한다. 같은 설정 계층 안에서는 유효한 `[agents.<역할>]` 등록이 별도 역할 파일보다 먼저 적용되며, 같은 이름의 파일은 중복 경고와 함께 건너뛴다. [Codex 설정 우선순위](https://learn.chatgpt.com/docs/config-file/config-basic#configuration-precedence) · [0.171.0 역할 로더](https://github.com/openai/codex/blob/rust-v0.171.0/codex-rs/agent-roles/src/loader.rs#L22-L110)

- 설정 파일은 `python -X utf8 scripts/sync-agent-skills.py`로 대조한다. CLI에 번들된 모델과 추론 강도는 `codex debug models --bundled`로, 실행 중인 App Server의 카탈로그는 `model/list`로 확인한다.
- 실행 중인 App Server에서 저장소 경로를 `cwd`로 지정해 `config/read`를 읽으면 사용자 등록의 출처를 확인할 수 있다. 응답의 `agents`는 설정 테이블이다. 프로젝트 역할 파일을 검색해 얻은 최종 역할 목록은 별도이므로, 여기에 사용자 `architect`가 표시돼도 어느 역할 파일이 선택됐는지는 이 조회만으로 알 수 없다.
- 이미 생성된 하위 스레드가 있으면 `thread/read`에서 `includeTurns: false`로 역할, 모델, 추론 강도와 부모 스레드를 대조한다. 부모 스레드에 Git SHA가 기록돼 있으면 현재 리비전과 대조한다. 턴 완료 여부는 `thread/turns/list`에서 `itemsView: notLoaded`로 확인할 수 있다. 역할 이름과 모델 카탈로그만 확인했거나 일치하는 실행 기록이 없으면 #717의 실행 검증을 미확인으로 남긴다. [App Server 조회 API](https://github.com/openai/codex/blob/rust-v0.171.0/codex-rs/app-server/README.md) · [#717](https://github.com/shindonggeun/trading-desk/issues/717)

## Antigravity

Google Antigravity(`agy` · App · Remote Agents)도 같은 Claude 원본(`.claude/`)에서 생성한 에이전트 · 스킬 구성을 쓴다.

```text
GEMINI.md                                      Antigravity 모델 · 에이전트 · 스킬 지침 (생성본)
.antigravity/agent-models.json                 Antigravity 역할별 모델 ID · 추론 강도 · subagent 티어 (직접 고친다)
.agents/agents/<역할>.md                       Antigravity 커스텀 에이전트 7개 (생성본, YAML frontmatter)
.agents/skills/<이름>/SKILL.md                 공용 스킬 4개(생성본) — /orchestrator · /issue · /issue-start · /pr
.agents/skills/agy-cloud-supervisor/           Antigravity 전용 스킬 — Remote Agents · /swarm 작업 배정과 PR 감독 (직접 고친다)
```

| 작업 | 역할 | 모델 ID · 추론 | subagent 티어 | 쓰기 |
|------|------|----------------|---------------|------|
| 아키텍처 설계 | `architect` | `gemini-4-carbon-high` · high | `pro` | 아니오 |
| 일반 기능 개발 · DTO · 테스트 코드 작성 | `implementer` | `gemini-4-hydrogen-high` (가벼운 변경 `gemini-4-hydrogen-medium`) · high | `flash` | 예 |
| 복잡한 리팩토링 · 어려운 개발 · 중요 비즈니스 로직 | `senior-implementer` | `gemini-4-neon-xhigh` · xhigh | `pro` | 예 |
| 코드 리뷰 | `reviewer` | `gemini-4-neon-xhigh` · xhigh | `pro` | 아니오 |
| 보안 검토 | `security-reviewer` | `gemini-4-neon-xhigh` (교차 보안 설계 `gemini-4-carbon-high`) · xhigh | `pro` | 아니오 |
| 위치 · 호출 흐름 탐색 | `explorer` | `gemini-4-hydrogen-medium` · medium | `flash` | 아니오 |
| 단순 문서 · git/gh 기계 작업 | `git-ops` | `gemini-4-hydrogen-low` · low | `flash` | 저장소 밖 임시 파일만 |

- Antigravity 커스텀 에이전트(`.agents/agents/*.md`)의 frontmatter `model` 은 공식 규격(`inherit` · `flash` · `pro`)을 따르고, 정확한 모델 ID(`gemini-4-carbon-high` 등)는 `/swarm` 의 `model` 인자 또는 `agy --agent <역할> --model <모델ID>` 로 고정한다.
- 모델을 바꿀 때는 `.antigravity/agent-models.json` 을 고치고 `agy models` 로 실제 ID를 확인한 뒤 `python -X utf8 scripts/sync-agent-skills.py --write` 를 실행한다.
- 작업 트리에서 `agy -p /agents`(또는 세션 안 `/agents`)와 `agy -p /skills` 로 커스텀 에이전트 7종과 스킬이 정상 로드되는지 확인할 수 있다. Remote Agents(`agy --remote-agent`)에서도 저장소에 커밋된 `AGENTS.md` · `GEMINI.md` · `.agents/skills/` · `.agents/agents/` 가 자동으로 로드된다.
