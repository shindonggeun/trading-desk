# GEMINI.md

<!-- scripts/sync-agent-skills.py 가 Claude 원본에서 생성한다. 직접 고치지 않는다. -->

Google Antigravity(`agy` · App · Remote Agents)가 이 저장소에서 읽는 지침이다.
저장소 공통 아키텍처 · 명령 · Git 규칙은 함께 로드되는 `AGENTS.md`(정본 `CLAUDE.md`)와 [docs/git-workflow.md](docs/git-workflow.md)를 따른다.
규칙을 바꾸려면 `CLAUDE.md` · `.claude/` · `.antigravity/agent-models.json` 을 고친 뒤 `python -X utf8 scripts/sync-agent-skills.py --write` — CI(`codex-check`)가 어긋남을 잡는다.

## Antigravity 모델 · 에이전트 라우팅

역할별 모델 정본은 `.antigravity/agent-models.json`, 커스텀 에이전트는 `.agents/agents/<역할>.md` 다.

| 작업 | 역할 | 권장 모델 ID · 추론 | subagent 티어 |
|------|------|---------------------|---------------|
| 아키텍처 설계 (`ARCHITECTURE`, `T3`) | `architect` | `gemini-4-carbon-high` · `high` | `pro` |
| 일반 기능 개발 · DTO · 테스트 코드 작성 (`T0`~`T1`) | `implementer` | `gemini-4-hydrogen-high` (가벼운 변경 `gemini-4-hydrogen-medium`) · `high` | `flash` |
| 복잡한 리팩토링 · 어려운 개발 · 중요 비즈니스 로직 (`T2`~`T3`) | `senior-implementer` | `gemini-4-neon-xhigh` · `xhigh` | `pro` |
| 코드 리뷰 | `reviewer` | `gemini-4-neon-xhigh` · `xhigh` | `pro` |
| 보안 검토 | `security-reviewer` | `gemini-4-neon-xhigh` (교차 보안 설계 `gemini-4-carbon-high`) · `xhigh` | `pro` |
| 탐색 · 영향 범위 조사 | `explorer` | `gemini-4-hydrogen-medium` · `medium` | `flash` |
| 단순 문서 · git/gh 기계 작업 | `git-ops` | `gemini-4-hydrogen-low` · `low` | `flash` |

- **서브에이전트 호출**: `invoke_subagent(TypeName="<역할>", ...)` 로 `.agents/agents/<역할>.md` 를 호출한다. 커스텀 에이전트 frontmatter 의 `model` 은 Antigravity 규격에 따라 `pro` · `flash` · `inherit` 티어를 쓴다.
- **정확한 모델 ID 고정**: `/swarm` 에서 `model` 인자로 위 모델 ID(`gemini-4-carbon-high`, `gemini-4-neon-xhigh`, `gemini-4-hydrogen-high` 등)를 직접 지정하거나, 단독 실행 시 `agy --agent <역할> --model <모델ID>` 를 쓴다.
- **쓰기 역할 격리**: 쓰기 역할(`implementer`, `senior-implementer`)이 같은 파일을 동시에 고치지 않게 워크트리 또는 `workspace: "branch"` / `"share"` 로 격리한다.

## Antigravity 스킬

- 공용 워크플로 스킬(`.agents/skills/`): `/orchestrator` · `/issue` · `/issue-start <번호>` · `/pr 검증: ...`
  공용 스킬 본문에 Codex 표기(`$스킬명`)가 있어도 Antigravity 에서는 같은 워크플로(`/스킬명`)를 뜻한다.
- Antigravity 원격 감독 스킬: `/agy-cloud-supervisor`([운영 스킬](.agents/skills/agy-cloud-supervisor/SKILL.md)) — Remote Agents(`agy --remote-agent`) · `/swarm` 작업 배정과 1분/5분 GitHub PR · CI 감독.

## Remote Agents (`agy --remote-agent`)

- 원격 대화에서도 이 저장소의 `AGENTS.md` · `GEMINI.md` · `.agents/skills/` · `.agents/agents/` 가 자동으로 로드된다.
- 클라우드 VM 의존성 자동 설치는 원격 세션에서 `/env-setup` 을 실행해 `.agents/environment.json` 또는 프로젝트 셋업 스크립트를 구성한다.
- API 키 · 토큰 등 비밀값은 저장소나 `.agents/environment.json` 에 쓰지 않고 `/credentials` 또는 `Settings > Environment` 의 Network secrets / Environment variables 로만 주입한다.
