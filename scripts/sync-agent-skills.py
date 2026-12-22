#!/usr/bin/env python3
"""Claude 원본(CLAUDE.md · .claude/skills · .claude/agents)에서 Codex 용 AGENTS.md · 스킬 · 역할을 만든다.

정본은 Claude 쪽이다. 생성본(AGENTS.md, .agents/skills, .agents/roles, .codex/agents)은 직접 고치지 않는다.

    python -X utf8 scripts/sync-agent-skills.py --write   # 다시 만든다
    python -X utf8 scripts/sync-agent-skills.py           # 어긋남만 검사한다(CI)

표준 라이브러리만 쓴다.
"""

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODEX_MODEL_CONFIG = ROOT / ".codex/agent-models.json"
ANTIGRAVITY_MODEL_CONFIG = ROOT / ".antigravity/agent-models.json"
MODEL_TIERS = {"fast", "design", "work"}
REASONING_EFFORTS = {"minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
ANTIGRAVITY_MODEL_TIERS = {"design", "deep", "standard", "fast", "fast_low"}
ANTIGRAVITY_EFFORTS = {"low", "medium", "high", "xhigh"}
ANTIGRAVITY_SUBAGENT_MODELS = {"inherit", "flash", "pro"}
# 도구 전용으로 직접 관리하며 Claude 원본이 없는 스킬 이름.
STANDALONE_SKILLS = {"codex-team", "cloud-supervisor", "agy-cloud-supervisor"}
SKILL_NAMES = ("orchestrator", "issue-start", "issue", "pr")
# Claude Code 전용이라 생성본을 만들지 않는 스킬(클라우드 세션 · CronCreate 에 의존).
# 같은 이름의 .agents/skills/cloud-supervisor 는 Codex 전용 원본이다.
CLAUDE_ONLY_SKILLS = {"cloud-supervisor"}
SYNC_COMMAND = "python -X utf8 scripts/sync-agent-skills.py --write"
GENERATED_NOTE = "scripts/sync-agent-skills.py 가 Claude 원본에서 생성한다. 직접 고치지 않는다."

COMMON_REPLACEMENTS = {
    ".claude/agents": ".agents/roles",
    "Write 도구로 세션 scratchpad 의 임시 파일에": "파일 편집 도구로 저장소 밖 임시 파일(운영체제 임시 디렉터리)에",
    "Write 도구로 저장소 밖 임시 파일에": "파일 편집 도구로 저장소 밖 임시 파일에",
    "- `Grep`/`Glob` 으로 후보를 좁힌 뒤 필요한 부분만 `Read` 한다.":
        "- `rg`/`rg --files` 로 후보를 좁힌 뒤 필요한 부분만 읽는다.",
    "읽기 전용이라 **한 메시지에서 병렬로** 부른다.":
        "읽기 전용이라 위임이 허용되면 **병렬로** 부르고(`spawn_agent` 여러 번 → `wait_agent`), 아니면 메인 세션이 차례로 검토한다.",
    "`.github/**` · `.claude/**` → `infra`": "`.github/**` · `.claude/**` · `.agents/**` · `.codex/**` · `.antigravity/**` → `infra`",
    "배포 · CI · Claude 설정 → `[INFRA]`": "배포 · CI · Claude · Codex · Antigravity 설정 → `[INFRA]`",
}

ANTIGRAVITY_REPLACEMENTS = {
    ".claude/agents": ".agents/agents",
    "Write 도구로 세션 scratchpad 의 임시 파일에": "`write_file` 도구로 저장소 밖 임시 파일(운영체제 임시 디렉터리)에",
    "Write 도구로 저장소 밖 임시 파일에": "`write_file` 도구로 저장소 밖 임시 파일에",
    "- `Grep`/`Glob` 으로 후보를 좁힌 뒤 필요한 부분만 `Read` 한다.":
        "- `run_command`(`rg`/`rg --files`)로 후보를 좁힌 뒤 필요한 부분만 `read_file` 로 읽는다.",
    "- Bash 는 `git log`, `git diff`, `ls` 같은 조회에만 쓴다.":
        "- `run_command` 는 `git log`, `git diff`, `rg` 같은 조회에만 쓴다.",
    "`.github/**` · `.claude/**` → `infra`": "`.github/**` · `.claude/**` · `.agents/**` · `.codex/**` · `.antigravity/**` → `infra`",
    "배포 · CI · Claude 설정 → `[INFRA]`": "배포 · CI · Claude · Codex · Antigravity 설정 → `[INFRA]`",
}

# 스킬 호출 표기: Claude `/issue` → Codex `$issue`. 경로(`origin/pr`, `/api/...`)는 건드리지 않는다.
SKILL_CALL = re.compile(r"(?<![\w./$-])/(" + "|".join(SKILL_NAMES) + r")(?![\w-])")
# 하이픈이 든 역할 이름만(예: 스킬 `issue-start`의 이름은 Codex에서도 유지한다).
_HYPHEN_ROLES = sorted((p.stem for p in (ROOT / ".claude/agents").glob("*.md") if "-" in p.stem), key=len, reverse=True)
ROLE_NAME = re.compile(r"`(" + "|".join(map(re.escape, _HYPHEN_ROLES or ["(?!)"])) + r")`")

ROUTING = """## 모델 라우팅

모델 · 추론 강도의 정본은 `.codex/agent-models.json` 이다(아래는 Claude 쪽과 같은 무게 배치).

| 일 | 맡는 곳 | 모델 등급 · effort |
|----|---------|--------------------|
| 분류 · 계획 · 검증 실행 · 완료 판단 | 메인 세션 | 세션 모델 |
| 위치 · 호출 흐름을 모르는 탐색 | `explorer` | fast · medium |
| 이슈 시작, 푸시 · PR 생성, diff 확인, 머지 후 정리 | `$issue-start` · `$pr` · `git_ops` | fast · low |
| 설계 (`ARCHITECTURE`, `T3`) | `architect` | `{architect_model}` · `{architect_effort}` (필요하면 max) |
| 단순 구현 (`T0` ~ `T1`) | `implementer` 또는 메인 세션 | work · high |
| 어려운 구현 · 치명적 버그 · 중요한 기능 (`T2` ~ `T3`) | `senior_implementer` | work · xhigh |
| 검토 | `security_reviewer` · `reviewer` | work · xhigh |

- 위치를 아는 파일 몇 개 읽기, 커밋 한 번 같은 단일 작업은 메인 세션이 직접 한다. 하위 에이전트는 띄우는 비용이 더 크다.
- 기본 설계는 `spawn_agent(agent_type="architect", ...)`로 부른다. 이름이 지정된 역할은 로드된 모델·추론을 사용한다.
  오래 열린 세션에서 역할 목록이 이전 모델을 표시하면 새 세션에서 갱신된 역할을 확인한다.
- 여러 경계가 얽힌 설계나 어려운 대안 비교에 `max`가 필요하면, 호출별 설정을 지원하는 경우
  `agent_type="default"`, `model="{architect_model}"`, `reasoning_effort="max"`로 읽기 전용 `architect` 역할 지침을 전달한다.
  모델을 직접 지정할 수 없는 환경에서는 기본 역할의 실제 설정과 수행 방식을 보고한다.
- 하위 에이전트는 대화 기록을 보지 못한다. 경로 · 브랜치 · 이슈 번호 · 검증 결과 · 원하는 출력 형식을 프롬프트에 담는다.
- Codex 에서는 `spawn_agent(agent_type="explorer", ...)` 처럼 `.codex/agents/` 의 이름(하이픈 대신 밑줄)을 쓴다.
  위임이 허용되지 않았거나 하위 에이전트를 쓸 수 없으면 메인 세션이 `.agents/roles/<역할>.md` 를 읽고 같은 순서로 직접 한다.

### Antigravity 모델 라우팅

Antigravity 모델 · 추론 강도의 정본은 `.antigravity/agent-models.json` 이며, 커스텀 에이전트는 `.agents/agents/<역할>.md` 다.

| 일 | 맡는 곳 | Antigravity 모델 · 추론 | subagent 티어 |
|----|---------|-------------------------|---------------|
| 분류 · 계획 · 검증 실행 · 완료 판단 | 메인 세션 | 세션 모델 | — |
| 아키텍처 설계 (`ARCHITECTURE`, `T3`) | `architect` | `{agy_architect_model}` · `{agy_architect_effort}` | `{agy_architect_subagent}` |
| 일반 기능 개발 · DTO · 테스트 코드 작성 (`T0` ~ `T1`) | `implementer` 또는 메인 세션 | `{agy_implementer_model}` (가벼운 작업 `{agy_fast_model}`) · `{agy_implementer_effort}` | `{agy_implementer_subagent}` |
| 복잡한 리팩토링 · 어려운 개발 · 중요 비즈니스 로직 (`T2` ~ `T3`) | `senior-implementer` | `{agy_senior_model}` · `{agy_senior_effort}` | `{agy_senior_subagent}` |
| 코드 리뷰 | `reviewer` | `{agy_reviewer_model}` · `{agy_reviewer_effort}` | `{agy_reviewer_subagent}` |
| 보안 검토 | `security-reviewer` | `{agy_security_model}` (교차 보안 설계 `{agy_security_alt_model}`) · `{agy_security_effort}` | `{agy_security_subagent}` |
| 위치 · 호출 흐름 탐색 | `explorer` | `{agy_explorer_model}` · `{agy_explorer_effort}` | `{agy_explorer_subagent}` |
| 단순 문서 · git/gh 기계 작업 | `/issue-start` · `/pr` · `git-ops` | `{agy_git_model}` · `{agy_git_effort}` | `{agy_git_subagent}` |

- Antigravity 에서는 `invoke_subagent(TypeName="<역할>", ...)` 로 `.agents/agents/<역할>.md` 를 띄운다(`model` 은 `pro` · `flash` · `inherit` 티어 사용).
- 정확한 모델 ID·추론 강도(`gemini-4-carbon-high` · `gemini-4-neon-xhigh` · `gemini-4-hydrogen-high` 등)를 역할마다 고정할 때는 `/swarm` 의 `model` 인자 또는 `agy --agent <역할> --model <모델ID>` 를 쓴다.
"""

FORK_NOTE = (
    "> Claude Code 에서는 이 스킬이 `{agent}` 하위 에이전트로 포크된다. Codex 에서는 메인 세션이 그대로 실행하거나,\n"
    "> 위임이 허용되면 인자 · 저장소 경로를 담아 `{codex_agent}` 에 맡긴다. Antigravity 에서는 메인 세션이 실행하거나\n"
    "> `invoke_subagent(TypeName=\"{agent}\", ...)` 로 `.agents/agents/{agent}.md` 에 맡긴다.\n"
)

AGENTS_HEADER = f"""# AGENTS.md

<!-- {GENERATED_NOTE} -->

Codex 가 이 저장소에서 읽는 지침이다. 정본은 `CLAUDE.md`(Claude Code 용)이고, 이 파일은 그 본문을 Codex 표기로 바꾼 생성본이다.
규칙을 바꾸려면 `CLAUDE.md` · `.claude/` 를 고친 뒤 `{SYNC_COMMAND}` — CI(`codex-check`)가 어긋남을 잡는다.
"""

AGENTS_FOOTER = """
## Codex 에서

- 스킬은 `.agents/skills/<이름>/SKILL.md` — `$issue` · `$issue-start <번호>` · `$pr 검증: ...` · `$orchestrator` 로 부른다.
  독립 Codex 세션끼리 감독 · 작업 역할로 메시지를 주고받을 때는 `$codex-team`([docs/codex-team.md](docs/codex-team.md), Codex 전용).
  OpenAI Codex Cloud 작업 세션의 배정과 PR 감독에는 `$cloud-supervisor`([운영 스킬](.agents/skills/cloud-supervisor/SKILL.md))를 쓴다.
  스킬 본문의 `/스킬명` 이 남아 있으면 같은 워크플로를 뜻한다.
- 역할 지침은 `.agents/roles/*.md`, 하위 에이전트 정의는 `.codex/agents/*.toml`(이름은 `git_ops` · `security_reviewer` 처럼 밑줄).
  모델 · 추론 강도는 `.codex/agent-models.json` 에서 고친다. 대응표와 사용법은 [docs/claude-agents.md](docs/claude-agents.md) 의 Codex 절.
- 하위 에이전트는 위임이 허용된 경우에만 쓴다. 아니면 메인 세션이 같은 역할을 차례로 한다. 쓰기 역할은 한 번에 하나만.
- `AGENTS.md` · `.agents/roles/` · `.codex/agents/` · `GEMINI.md` · `.agents/agents/`와 공용 스킬은 생성본이다. `codex-team`과 `cloud-supervisor`는 Codex 전용 원본, `agy-cloud-supervisor`는 Antigravity 전용 원본이다.
"""

GEMINI_MD_TEMPLATE = """# GEMINI.md

<!-- {generated_note} -->

Google Antigravity(`agy` · App · Remote Agents)가 이 저장소에서 읽는 지침이다.
저장소 공통 아키텍처 · 명령 · Git 규칙은 함께 로드되는 `AGENTS.md`(정본 `CLAUDE.md`)와 [docs/git-workflow.md](docs/git-workflow.md)를 따른다.
규칙을 바꾸려면 `CLAUDE.md` · `.claude/` · `.antigravity/agent-models.json` 을 고친 뒤 `{sync_command}` — CI(`codex-check`)가 어긋남을 잡는다.

## Antigravity 모델 · 에이전트 라우팅

역할별 모델 정본은 `.antigravity/agent-models.json`, 커스텀 에이전트는 `.agents/agents/<역할>.md` 다.

| 작업 | 역할 | 권장 모델 ID · 추론 | subagent 티어 |
|------|------|---------------------|---------------|
| 아키텍처 설계 (`ARCHITECTURE`, `T3`) | `architect` | `{architect_model}` · `{architect_effort}` | `{architect_subagent}` |
| 일반 기능 개발 · DTO · 테스트 코드 작성 (`T0`~`T1`) | `implementer` | `{implementer_model}` (가벼운 변경 `{fast_model}`) · `{implementer_effort}` | `{implementer_subagent}` |
| 복잡한 리팩토링 · 어려운 개발 · 중요 비즈니스 로직 (`T2`~`T3`) | `senior-implementer` | `{senior_model}` · `{senior_effort}` | `{senior_subagent}` |
| 코드 리뷰 | `reviewer` | `{reviewer_model}` · `{reviewer_effort}` | `{reviewer_subagent}` |
| 보안 검토 | `security-reviewer` | `{security_model}` (교차 보안 설계 `{security_alt_model}`) · `{security_effort}` | `{security_subagent}` |
| 탐색 · 영향 범위 조사 | `explorer` | `{explorer_model}` · `{explorer_effort}` | `{explorer_subagent}` |
| 단순 문서 · git/gh 기계 작업 | `git-ops` | `{git_model}` · `{git_effort}` | `{git_subagent}` |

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
"""


def split_source(path):
    text = path.read_text(encoding="utf-8")
    match = re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)
    if not match:
        raise ValueError(f"frontmatter 가 없다: {path.relative_to(ROOT).as_posix()}")
    meta = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip().strip('"')
    return meta, text[match.end():].lstrip("\n")


def adapt(text):
    for before, after in COMMON_REPLACEMENTS.items():
        text = text.replace(before, after)
    # 역할 이름: Claude `git-ops` → Codex `git_ops` (백틱으로 감싼 이름만).
    text = ROLE_NAME.sub(lambda m: f"`{codex_name(m.group(1))}`", text)
    return SKILL_CALL.sub(r"$\1", text)


def adapt_antigravity(text):
    for before, after in ANTIGRAVITY_REPLACEMENTS.items():
        text = text.replace(before, after)
    return text


def antigravity_tools(claude_tools_raw):
    tools = {item.strip() for item in claude_tools_raw.split(",") if item.strip()}
    if "Edit" in tools and "Write" in tools:
        return ["read_file", "write_file", "edit_file", "run_command", "manage_task", "send_message"]
    if "Write" in tools:
        return ["read_file", "write_file", "run_command", "send_message"]
    return ["read_file", "run_command", "send_message"]


def codex_name(role):
    return role.replace("-", "_")


def _agy_routing_values(agy_profiles):
    sec = agy_profiles["security-reviewer"]
    return {
        "agy_architect_model": agy_profiles["architect"]["model"],
        "agy_architect_effort": agy_profiles["architect"]["effort"],
        "agy_architect_subagent": agy_profiles["architect"]["subagent_model"],
        "agy_implementer_model": agy_profiles["implementer"]["model"],
        "agy_implementer_effort": agy_profiles["implementer"]["effort"],
        "agy_implementer_subagent": agy_profiles["implementer"]["subagent_model"],
        "agy_fast_model": agy_profiles["explorer"]["model"],
        "agy_senior_model": agy_profiles["senior-implementer"]["model"],
        "agy_senior_effort": agy_profiles["senior-implementer"]["effort"],
        "agy_senior_subagent": agy_profiles["senior-implementer"]["subagent_model"],
        "agy_reviewer_model": agy_profiles["reviewer"]["model"],
        "agy_reviewer_effort": agy_profiles["reviewer"]["effort"],
        "agy_reviewer_subagent": agy_profiles["reviewer"]["subagent_model"],
        "agy_security_model": sec["model"],
        "agy_security_alt_model": sec["alt_model"] or agy_profiles["architect"]["model"],
        "agy_security_effort": sec["effort"],
        "agy_security_subagent": sec["subagent_model"],
        "agy_explorer_model": agy_profiles["explorer"]["model"],
        "agy_explorer_effort": agy_profiles["explorer"]["effort"],
        "agy_explorer_subagent": agy_profiles["explorer"]["subagent_model"],
        "agy_git_model": agy_profiles["git-ops"]["model"],
        "agy_git_effort": agy_profiles["git-ops"]["effort"],
        "agy_git_subagent": agy_profiles["git-ops"]["subagent_model"],
    }


def skill_content(path, profiles, agy_profiles):
    meta, body = split_source(path)
    name = path.parent.name
    body = adapt(body)
    if meta.get("context") == "fork" and meta.get("agent"):
        heading, rest = body.split("\n", 1)
        note = FORK_NOTE.format(agent=meta["agent"], codex_agent=codex_name(meta["agent"]))
        body = f"{heading}\n\n{note}{rest}"
    if name == "orchestrator":
        model, effort = profiles["architect"]
        routing = ROUTING.format(
            architect_model=model,
            architect_effort=effort,
            **_agy_routing_values(agy_profiles),
        )
        body, count = re.subn(r"## 모델 라우팅\n.*?(?=\n## )", lambda _: routing, body, count=1, flags=re.DOTALL)
        if count != 1:
            raise ValueError("orchestrator: '## 모델 라우팅' 절이 없다")
    description = json.dumps(adapt(meta["description"]), ensure_ascii=False)
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{body.rstrip()}\n"


def role_content(path):
    _, body = split_source(path)
    return (f"# {path.stem}\n\nCodex 역할 지침. 정본은 `.claude/agents/{path.name}`, "
            f"실행 방식은 `docs/claude-agents.md` 의 Codex 절을 따른다.\n\n{adapt(body).rstrip()}\n")


def load_codex_profiles(path):
    """역할마다 (모델 ID, 추론 강도). 역할 목록이 .claude/agents 와 같은지는 expected_files 가 본다."""
    config = json.loads(path.read_text(encoding="utf-8"))
    models, roles = config["models"], config["roles"]
    if set(models) != MODEL_TIERS:
        raise ValueError("models 는 fast · design · work 를 가져야 한다")
    if any(not isinstance(m, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", m) for m in models.values()):
        raise ValueError("Codex 모델 ID 형식이 틀렸다")
    profiles = {}
    for role, spec in roles.items():
        if spec.get("model") not in MODEL_TIERS:
            raise ValueError(f"{role}: model 은 fast · design · work 중 하나다")
        if spec.get("effort") not in REASONING_EFFORTS:
            raise ValueError(f"{role}: Codex 추론 강도가 틀렸다")
        profiles[role] = (models[spec["model"]], spec["effort"])
    return profiles


def load_antigravity_profiles(path):
    """역할마다 Antigravity 모델 ID · 추론 강도 · subagent 티어."""
    config = json.loads(path.read_text(encoding="utf-8"))
    models, roles = config["models"], config["roles"]
    if set(models) != ANTIGRAVITY_MODEL_TIERS:
        raise ValueError("Antigravity models 는 design · deep · standard · fast · fast_low 를 가져야 한다")
    if any(not isinstance(m, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", m) for m in models.values()):
        raise ValueError("Antigravity 모델 ID 형식이 틀렸다")
    profiles = {}
    for role, spec in roles.items():
        if spec.get("model") not in ANTIGRAVITY_MODEL_TIERS:
            raise ValueError(f"{role}: Antigravity model 등급이 틀렸다")
        if spec.get("effort") not in ANTIGRAVITY_EFFORTS:
            raise ValueError(f"{role}: Antigravity 추론 강도가 틀렸다")
        if spec.get("subagent_model") not in ANTIGRAVITY_SUBAGENT_MODELS:
            raise ValueError(f"{role}: subagent_model 은 inherit · flash · pro 중 하나다")
        alt_tier = spec.get("alt_model")
        if alt_tier is not None and alt_tier not in ANTIGRAVITY_MODEL_TIERS:
            raise ValueError(f"{role}: alt_model 등급이 틀렸다")
        profiles[role] = {
            "model": models[spec["model"]],
            "tier": spec["model"],
            "effort": spec["effort"],
            "subagent_model": spec["subagent_model"],
            "alt_model": models[alt_tier] if alt_tier is not None else None,
        }
    return profiles


def validate_catalog(path, profiles):
    catalog = json.loads(path.read_text(encoding="utf-8"))
    supported = {
        model["slug"]: {level["effort"] for level in model["supported_reasoning_levels"]}
        for model in catalog["models"] if model.get("visibility") == "list"
    }
    for role, (model, effort) in profiles.items():
        if model not in supported:
            raise ValueError(f"{role}: {model} 은 {path} 에서 고를 수 없다")
        if effort not in supported[model]:
            raise ValueError(f"{role}: {model} 은 {effort} 를 지원하지 않는다")


def codex_agent_content(path, profiles):
    meta, _ = split_source(path)
    body = role_content(path)
    if "'''" in body:
        raise ValueError(f"역할 본문에 ''' 가 있어 TOML 리터럴로 못 쓴다: {path.relative_to(ROOT).as_posix()}")
    model, effort = profiles[path.stem]
    description = json.dumps(adapt(meta["description"]), ensure_ascii=False)
    return (f"# {GENERATED_NOTE}\n"
            f'name = "{codex_name(path.stem)}"\n'
            f"description = {description}\n"
            f'model = "{model}"\n'
            f'model_reasoning_effort = "{effort}"\n'
            f"developer_instructions = '''\n{body}'''\n")


def antigravity_agent_content(path, agy_profiles):
    meta, body = split_source(path)
    profile = agy_profiles[path.stem]
    description = json.dumps(adapt_antigravity(meta["description"]), ensure_ascii=False)
    tool_lines = "\n".join(f"  - {tool}" for tool in antigravity_tools(meta.get("tools", "")))
    alt_note = f" (보조: `{profile['alt_model']}`)" if profile["alt_model"] else ""
    header = (
        f"<!-- {GENERATED_NOTE} -->\n\n"
        f"# {path.stem}\n\n"
        f"Antigravity 커스텀 에이전트. 정본은 `.claude/agents/{path.name}`, "
        f"모델 설정은 `.antigravity/agent-models.json` 과 `docs/claude-agents.md` 의 Antigravity 절을 따른다.\n"
        f"- 권장 Antigravity 모델: `{profile['model']}` (`{profile['effort']}`){alt_note} · "
        f"subagent 티어 `{profile['subagent_model']}`\n"
        f"- 정확한 모델 ID 고정: `/swarm` 의 `model: \"{profile['model']}\"` 또는 "
        f"`agy --agent {path.stem} --model {profile['model']}`\n"
    )
    return (
        f"---\n"
        f"name: {path.stem}\n"
        f"description: {description}\n"
        f"tools:\n"
        f"{tool_lines}\n"
        f"mainAgent: true\n"
        f"subagent: true\n"
        f"model: {profile['subagent_model']}\n"
        f"commandExecutionPolicy: sandbox\n"
        f"---\n\n"
        f"{header}\n"
        f"{adapt_antigravity(body).rstrip()}\n"
    )


def agents_md_content(path):
    text = path.read_text(encoding="utf-8")
    # 첫 제목과 Claude Code 안내 문장을 떼고 본문만 옮긴다.
    body = re.sub(r"\A# CLAUDE\.md\n+(?:This file provides guidance[^\n]*\n+)?", "", text)
    return f"{AGENTS_HEADER}\n{adapt(body).rstrip()}\n{AGENTS_FOOTER}"


def gemini_md_content(agy_profiles):
    sec = agy_profiles["security-reviewer"]
    return GEMINI_MD_TEMPLATE.format(
        generated_note=GENERATED_NOTE,
        sync_command=SYNC_COMMAND,
        architect_model=agy_profiles["architect"]["model"],
        architect_effort=agy_profiles["architect"]["effort"],
        architect_subagent=agy_profiles["architect"]["subagent_model"],
        implementer_model=agy_profiles["implementer"]["model"],
        implementer_effort=agy_profiles["implementer"]["effort"],
        implementer_subagent=agy_profiles["implementer"]["subagent_model"],
        fast_model=agy_profiles["explorer"]["model"],
        senior_model=agy_profiles["senior-implementer"]["model"],
        senior_effort=agy_profiles["senior-implementer"]["effort"],
        senior_subagent=agy_profiles["senior-implementer"]["subagent_model"],
        reviewer_model=agy_profiles["reviewer"]["model"],
        reviewer_effort=agy_profiles["reviewer"]["effort"],
        reviewer_subagent=agy_profiles["reviewer"]["subagent_model"],
        security_model=sec["model"],
        security_alt_model=sec["alt_model"] or agy_profiles["architect"]["model"],
        security_effort=sec["effort"],
        security_subagent=sec["subagent_model"],
        explorer_model=agy_profiles["explorer"]["model"],
        explorer_effort=agy_profiles["explorer"]["effort"],
        explorer_subagent=agy_profiles["explorer"]["subagent_model"],
        git_model=agy_profiles["git-ops"]["model"],
        git_effort=agy_profiles["git-ops"]["effort"],
        git_subagent=agy_profiles["git-ops"]["subagent_model"],
    )


def expected_files(profiles, agy_profiles=None):
    if agy_profiles is None:
        agy_profiles = load_antigravity_profiles(ANTIGRAVITY_MODEL_CONFIG)
    skills = sorted(p for p in (ROOT / ".claude/skills").glob("*/SKILL.md")
                    if p.parent.name not in CLAUDE_ONLY_SKILLS)
    names = {p.parent.name for p in skills}
    if names != set(SKILL_NAMES):
        raise ValueError(f"SKILL_NAMES 를 원본 스킬과 맞춘다: 추가={sorted(names - set(SKILL_NAMES))}, "
                         f"없음={sorted(set(SKILL_NAMES) - names)}")
    roles = sorted((ROOT / ".claude/agents").glob("*.md"))
    role_names = {p.stem for p in roles}
    if role_names != set(profiles):
        raise ValueError(f".codex/agent-models.json 의 roles 를 .claude/agents 와 맞춘다: "
                         f"추가={sorted(role_names - set(profiles))}, 없음={sorted(set(profiles) - role_names)}")
    if role_names != set(agy_profiles):
        raise ValueError(f".antigravity/agent-models.json 의 roles 를 .claude/agents 와 맞춘다: "
                         f"추가={sorted(role_names - set(agy_profiles))}, 없음={sorted(set(agy_profiles) - role_names)}")
    expected = {ROOT / ".agents/skills" / p.parent.name / "SKILL.md": skill_content(p, profiles, agy_profiles)
                for p in skills}
    expected.update({ROOT / ".agents/roles" / p.name: role_content(p) for p in roles})
    expected.update({ROOT / ".codex/agents" / f"{codex_name(p.stem)}.toml": codex_agent_content(p, profiles)
                     for p in roles})
    expected.update({ROOT / ".agents/agents" / p.name: antigravity_agent_content(p, agy_profiles) for p in roles})
    expected[ROOT / "AGENTS.md"] = agents_md_content(ROOT / "CLAUDE.md")
    expected[ROOT / "GEMINI.md"] = gemini_md_content(agy_profiles)
    return expected, len(skills), len(roles)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true", help="생성본을 다시 쓴다. 없으면 어긋남만 검사한다")
    parser.add_argument("--model-catalog", type=Path, help="Codex 로컬 models_cache.json 으로 모델 · 추론 강도를 대조한다")
    args = parser.parse_args(argv)
    try:
        profiles = load_codex_profiles(CODEX_MODEL_CONFIG)
        agy_profiles = load_antigravity_profiles(ANTIGRAVITY_MODEL_CONFIG)
        if args.model_catalog is not None:
            validate_catalog(args.model_catalog, profiles)
        expected, n_skills, n_roles = expected_files(profiles, agy_profiles)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))

    actual = (set((ROOT / ".agents/skills").glob("*/SKILL.md")) | set((ROOT / ".agents/roles").glob("*.md"))
              | set((ROOT / ".agents/agents").glob("*.md")) | set((ROOT / ".codex/agents").glob("*.toml")))
    standalone = {ROOT / ".agents/skills" / name / "SKILL.md" for name in STANDALONE_SKILLS}
    stale = actual - set(expected) - standalone
    failures = [f"도구 전용 스킬 누락: {p.relative_to(ROOT).as_posix()}"
                for p in sorted(standalone - actual)]
    for path, content in expected.items():
        if args.write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
        elif not path.exists() or path.read_bytes() != content.encode("utf-8"):
            failures.append(path.relative_to(ROOT).as_posix())
    failures.extend(f"stale(원본이 없는 생성본 — 지운다): {p.relative_to(ROOT).as_posix()}" for p in sorted(stale))
    if failures:
        print("Claude 원본과 Codex/Antigravity 생성본이 어긋난다:\n  " + "\n  ".join(failures))
        print(f"고치기: {SYNC_COMMAND}")
        return 1
    print(f"{'Synced' if args.write else 'Verified'} AGENTS.md, GEMINI.md, {n_skills} skills, {n_roles} roles, "
          f"{n_roles} Codex agents, {n_roles} Antigravity agents.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
