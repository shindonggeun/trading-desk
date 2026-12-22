# Working with Claude Code

Most of Trading Desk was built with [Claude Code](https://claude.com/claude-code) running the workflow in this repository:
an issue, a branch, a plan, an implementation, checks, a review and a pull request. The project ships that workflow as
**skills** (slash commands) and **subagents** in `.claude/`, plus generated copies for OpenAI Codex.
None of it is required to contribute — plain `git` and `gh` work the same way ([CONTRIBUTING.md](../CONTRIBUTING.md)).

The canonical, more detailed version is in Korean: [docs/claude-agents.md](claude-agents.md). This page is the English overview.

## What is in the repository

```text
CLAUDE.md                       project memory Claude Code loads in every session: what the app is, commands, architecture, rules
.claude/skills/<name>/SKILL.md  skills you call as /<name>
.claude/agents/<role>.md        subagents (role, model, effort, tools) the skills and the main session start
AGENTS.md, .agents/, .codex/    Codex copies, generated from the Claude files — except .codex/agent-models.json and
                                the Codex-only skills codex-team and cloud-supervisor
                                (.claude/skills/cloud-supervisor is a separate, Claude-only skill)
scripts/sync-agent-skills.py    generates and checks the Codex copies (CI: codex-check)
scripts/check_github_template.py  checks an issue or PR body against the real template before it is posted
```

All skill and agent instructions are written in Korean, as is the project's issue and PR language. Claude Code follows them
regardless of the language you type in.

## Skills

| Skill | What it does |
| --- | --- |
| `/orchestrator` | Classifies a task by type (SIMPLE · FEATURE · BUG · REFACTOR · ARCHITECTURE · LARGE_FEATURE) and complexity (T0–T3), then runs only the roles it needs: explore → plan → implement → verify → review → ship |
| `/issue` | Writes an issue from the Korean template, checks it, and creates it with `gh issue create` |
| `/issue-start <number>` | Reads the issue, creates the branch (or a worktree) from `origin/develop` with `--no-track`, and turns the issue's checklist into a work plan |
| `/pr 검증: ...` | Fills in the PR template and opens a PR to `develop`. It refuses to open one without verification results in the argument (`검증` = "verification"), e.g. `/pr 검증: pytest 24 passed · ruff OK · npm run build OK` |
| `/cloud-supervisor` | Supervises Claude Code cloud sessions (maintainer only, runs only when you call it): assigns issues every 5 minutes, checks PRs every minute and rebase-merges the approved ones |

A typical session:

```text
/issue add a CSV export to the backtest screen        → issue #N
/issue-start N                                         → branch (a worktree with --worktree) + plan
/orchestrator                                      → classify, implement, run checks, review
/pr 검증: ruff OK · pytest 2,6xx passed · npm run build OK
```

## Subagents

Each role has a fixed model and reasoning effort, matched to how heavy the work is. Read-only roles cannot edit files.

| Agent | Role | Model · effort | Writes |
| --- | --- | --- | --- |
| `explorer` | Find files, call paths and the blast radius of a change | Haiku · medium | No |
| `git-ops` | Branches, worktrees, commits, pushes, issues, PRs, post-merge cleanup | Haiku · low | Temp files only |
| `architect` | Cross-cutting design: boundaries, auth structure, storage, deployment | Fable · max | No |
| `implementer` | Simple changes (T0–T1) whose location, contract and check are already fixed | Sonnet · high | Yes |
| `senior-implementer` | Hard changes (T2–T3): auth, broker keys, schema, run concurrency, SSE replay | Opus · xhigh | Yes |
| `security-reviewer` | Auth, sessions, cookies, CSRF, secrets, broker keys, ingress | Opus · xhigh | No |
| `reviewer` | Final review of the whole diff: correctness, regressions, tests | Opus · xhigh | No |

### How the orchestrator decides

| Tier | Meaning | Depth |
| --- | --- | --- |
| T0 | Local change, location and check known | Main session, targeted test |
| T1 | Ordinary change inside one module | Implement + targeted test |
| T2 | Several modules, a frontend-facing API, or the schema | Implement + 1–2 reviews |
| T3 | Two or more high-cost signals | Design first, then implement, every relevant review + `reviewer` |

High-cost signals: authentication and sessions; broker keys, account data or order paths; DB schema and migrations; API contracts the
frontend reads; the TradingAgents SHA or the `events.py` / `plan.py` mapping; run concurrency (RunManager, Hub, worker threads);
deployment and secrets; an incident with an unknown cause.

### Principles the skills enforce

- Subagents do not see the conversation. The prompt carries paths, branch, issue number and check results.
- A subagent saying "tests pass" is not evidence. The main session runs the checks itself before calling work done.
- Independent read-only work (exploration, reviews) runs in parallel; two writers never edit the same file at once.
- Heavy checks (full `pytest`, `npm run build`, Playwright, backtests) run one at a time.
- UI changes are checked in a browser with `DESK_FAKE_RUNS=true`.

## Using it on your fork

The skills and agents are tuned for the maintainer's setup. On a fork, change these before relying on them:

| Where | What to change |
| --- | --- |
| `.claude/skills/issue/SKILL.md` | The fixed assignee (`shindonggeun`) and the path of the separate infrastructure repository |
| `.claude/skills/*`, `CLAUDE.md` | The repository name `shindonggeun/trading-desk`, the live domain and homelab hosts |
| `.claude/agents/*.md` (`model:`) | Full model IDs. Use ones your plan offers; some (e.g. Fable) may bill usage credits. With `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1` the frontmatter `model` is ignored, and `CLAUDE_CODE_EFFORT_LEVEL` overrides `effort` |
| `gh` | Sign in with `gh auth login`; the skills create issues, labels and PRs through it |

After editing `CLAUDE.md` or anything in `.claude/`, regenerate the Codex copies in the same commit — CI checks them:

```bash
python -X utf8 scripts/sync-agent-skills.py --write    # generate
python -X utf8 scripts/sync-agent-skills.py            # check (same as CI)
```

## Codex

Codex reads `AGENTS.md`, `.agents/skills/*` (called as `$issue`, `$issue-start`, `$pr`, `$orchestrator`) and `.codex/agents/*.toml`.
Role model tiers are set in `.codex/agent-models.json`. The Codex-only skills `$codex-team` and
`$cloud-supervisor` coordinate local sessions and Codex Cloud workers, respectively. Details and the role mapping are in
[docs/claude-agents.md](claude-agents.md#codex).
