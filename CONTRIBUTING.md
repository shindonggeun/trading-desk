# Contributing to Trading Desk

Thanks for your interest. Trading Desk started as a one-person project, so the workflow below is what the maintainer already uses
every day; outside contributions follow the same path. The maintainer's own, more detailed (Korean) version is
[docs/git-workflow.md](docs/git-workflow.md); parts of it (assignee, self-merge, deployment, syncing `main`) apply only to the maintainer.
If this page and that one disagree on anything else, open an issue so they can be brought back in line.

- New here? Run the desk first with no keys: [docs/getting-started.md](docs/getting-started.md).
- Where the project is heading: [ROADMAP.md](ROADMAP.md).
- Found a vulnerability? Do **not** open an issue — see [SECURITY.md](SECURITY.md).

## Language

Issues, pull requests, commit messages and most docs in this repository are written in **Korean**, and the issue and PR templates are Korean.
**English is welcome.** Write in whichever language you are comfortable with and keep the template's headings
(the maintainer's tooling checks bodies against them with `scripts/check_github_template.py`); the maintainer may add a Korean title or summary when merging.

## Ground rules

- **No orders.** The broker port (`backend/desk/broker/base.py`) is read-only on purpose. A PR that adds order placement will not be merged
  until the conditions in the README section ["Execution (orders)"](README.md#execution-orders--not-yet-and-what-comes-first) are met and agreed in an issue first.
- **No secrets, anywhere.** Never put API keys, account numbers, holdings, passwords, session tokens, `chatgpt-auth.json` or `.env` values
  in code, tests, issues, PRs, commits, logs or screenshots. Only key **names** go in [`.env.example`](.env.example).
- **Not financial advice.** Changes must not present model output as a recommendation; the app shows plans, the user decides.
- **Respect data sources.** Do not add scraping or API use that breaks a provider's terms or rate limits.

## Workflow

```text
issue → branch from origin/develop → commits → PR to develop → CI green → Rebase and merge
```

### 1. Open an issue first

Use a template in `.github/ISSUE_TEMPLATE/` (feature or bug). One issue = one PR, ideally **30 files or fewer**, with spec, code and tests together.
Backend and frontend parts of one feature get separate `[BE]` and `[FE]` issues that reference each other.

Title format: `[AREA] type: summary`

| Part | Values |
| --- | --- |
| `AREA` | `BE` · `FE` · `INFRA` · `DOCS` |
| `type` | `feat` · `fix` · `chore` · `refactor` · `docs` · `test` · `style` |

Example: `[BE] feat: add session cookie sign-in and sign-out API`

### 2. Branch

```text
<type>/<area>/<issue>-<summary>       e.g. feature/be/2-session-login
```

`type` is `feature` · `fix` · `chore` · `refactor` · `docs` · `test` · `style`; `area` is `be` · `fe` · `infra` · `common` (docs, or both sides);
`summary` is 2–4 English words in kebab-case.

```bash
git fetch origin
git switch --no-track -c feature/be/2-session-login origin/develop
```

`--no-track` keeps a bare `git push` from going to `develop`. External contributors work on a fork the same way and open the PR
from the fork's branch.

### 3. Commit

```text
[AREA] type: summary (#issue)

- what actually changed, one line per change
- call out auth, schema, API contract and compatibility decisions explicitly
```

- Split commits by meaning. PRs are merged with **Rebase and merge**, so every commit lands on `develop` as is — no "wip" or "fix typo" commits.
- Stage paths one by one (`git add <path>`), not `git add -A`, and check `git diff --cached --name-only` before committing.
- Commits that an AI tool helped write end with the matching `Co-Authored-By` trailer.
- Keep up with `develop` by rebasing: `git fetch origin && git rebase origin/develop`.

### 4. Pull request

- Base branch: **`develop`**. `main` only receives fast-forwards of approved `develop` commits; never open a PR against `main` or from `develop`.
- Fill in `.github/PULL_REQUEST_TEMPLATE.md`, including `Issue Number: #N` and what you ran under the verification section.
- Use the issue's title as the PR title.
- Over 30 files or 1,000 lines: say why in the description.

## Checks

Run these before pushing; CI runs the same and more.

```bash
cd backend
.venv/Scripts/python -m ruff check desk tests
.venv/Scripts/python -m pytest -q

cd ../frontend
npm run build        # tsc --noEmit + vite build — the only type check
```

Depending on what you touched:

| You changed | Also do |
| --- | --- |
| UI | Run the app with `DESK_FAKE_RUNS=true` and look at the screen in a browser, on desktop and phone widths |
| DB schema (`backend/desk/db.py`) | Add an Alembic revision in `backend/desk/migrations/versions/`. `tests/test_db.py` catches drift. Run the tests on PostgreSQL too (`DESK_TEST_DATABASE_URL`, see [getting started](docs/getting-started.md#6-optional-postgresql-locally)) |
| A new environment variable | Add the **name** to `.env.example` and to the `environment` of the compose file that needs it, in the same PR |
| Plan rules (modules `desk/backtest.py` imports) | Rebuild the backtest snapshots in `desk/data/backtest/*.json` (commands in the README) |
| Auth, sessions, cookies, CORS, broker integration | Read [docs/security.md](docs/security.md). Every route except `/api/health` and `/api/auth/login` must require the session |
| `CLAUDE.md` or `.claude/` | Regenerate the Codex copies: `python -X utf8 scripts/sync-agent-skills.py --write` (CI `codex-check` compares them) |
| The TradingAgents SHA in `backend/pyproject.toml` | Check the state field names in `events._SLOTS` and the labels `plan.py` parses. Confirm the SHA is on the fork branch and rerun `bash scripts/lock-backend.sh` ([docs/deploy.md](docs/deploy.md) 1-1) |
| Deploy scripts | `bash scripts/tests/deploy-compose.test.sh` |

## Code conventions

- All files are **UTF-8 without BOM, LF line endings** (`.editorconfig`, `.gitattributes`).
- Python 3.11+, formatted and linted by `ruff` (settings in `backend/pyproject.toml`). The FastAPI app is created only through `desk.api:create_app` (factory).
- TypeScript is strict; the build is the type check.
- Tests go next to what they test (`backend/tests/test_<module>.py`). Prefer fake runs, `fakeredis` and fixtures over real network calls — CI has no keys.
- TradingAgents is a pinned library. Do not vendor or patch it in this repository; library changes go to a branch of the fork, and only the SHA moves here.

## Using Claude Code or Codex

The repository ships project skills and subagents for Claude Code (and generated copies for Codex). They are optional.
How they fit together, and which values to change for your own fork, is in [docs/claude-code.md](docs/claude-code.md).

## License

By contributing, you agree that your contributions are licensed under the [Apache License, Version 2.0](LICENSE),
the same license as the project (section 5 of the license).
