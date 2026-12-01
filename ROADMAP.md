# Roadmap

Trading Desk began as a desk for one person on one homelab. The direction now is to keep it that good for its owner
while making it something **anyone can run, read and extend on their own machine**. This page lists the stages in order;
there are no dates. Work is tracked as GitHub issues — an item here becomes an issue before anyone starts it.

Status: ✅ done · 🚧 in progress · 🔜 next · 💭 later / open question

## Stage 0 — Open-source baseline

| | Item |
| --- | --- |
| 🚧 | Apache-2.0 `LICENSE` and `NOTICE` (third-party attribution) |
| 🚧 | English `README.md` (Korean kept as `README.ko.md`), not-financial-advice notice |
| 🚧 | `CONTRIBUTING.md`, `SECURITY.md` with private vulnerability reporting |
| 🚧 | [Getting started](docs/getting-started.md): run with no keys in fake mode |
| 🚧 | [Working with Claude Code](docs/claude-code.md): the project's skills and subagents |
| 🔜 | GitHub repository settings: description and topics in English, private vulnerability reporting on |

## Stage 1 — Runnable by anyone

The app works today, but parts of it assume the owner's setup.

| | Item |
| --- | --- |
| 🔜 | Separate owner- and homelab-specific values (domain, private IPs, Vault paths, Jenkins jobs) from the defaults, so a fork does not inherit them |
| 🔜 | A generic single-host Docker Compose (web + backend + PostgreSQL + Redis) with a sample reverse-proxy config for SSE |
| 🔜 | Sample data for fake mode, so market screens (quotes, flows, futures, sectors) show something without broker keys |
| 🔜 | English UI: extract the Korean strings and add an English locale |
| 💭 | English versions of the core design docs (`docs/security.md`, `docs/deploy.md`, `docs/git-workflow.md`) |
| 💭 | Issue and PR templates that accept English as well as Korean |

## Stage 2 — Extensible

| | Item |
| --- | --- |
| 🔜 | Document the read-only broker port (`backend/desk/broker/base.py`) so other brokers can be added next to `toss` and `mock` |
| 🔜 | Document LLM providers other than the ChatGPT plan (TradingAgents already reads `TRADINGAGENTS_*`) and their cost limits |
| 💭 | Market packs: keep the Korean-market sources (KIS, KRX, Naver) optional so a US-only setup stays light |
| 💭 | Keep following upstream TradingAgents releases; move fork patches upstream where they fit |

## Stage 3 — Measured quality

The value of the desk is whether its plans hold up. Before any of Stage 4:

| | Item |
| --- | --- |
| 🚧 | Plan scoring against later bars, call history and backtest snapshots (in place; keep extending) |
| 🔜 | Quality comparison of the speed options (#171) before turning them on by default |
| 💭 | Publish aggregate scoring (hit rate per rating and horizon) in the docs, refreshed from the snapshots |

## Stage 4 — Execution (gated)

There is **no order placement**, on purpose. It is considered only after Stages 1–3 and only with every condition in the README's
["Execution (orders)"](README.md#execution-orders--not-yet-and-what-comes-first) section: backtests, a paper-trading period,
a kill switch, idempotency keys, hard daily caps, a human approval step and server-side stops. The LLM output stays a plan; a rules engine decides entries.

## Good places to start contributing

- Docs: translating a design doc, fixing a step in [getting started](docs/getting-started.md) that did not work for you.
- Tests: cases for `backend/desk/plan.py` (label parsing) and `backend/desk/events.py` (state diff) with unusual model output.
- Fake-mode sample data for a screen that is empty without keys.
- Accessibility and mobile layout fixes (check with `DESK_FAKE_RUNS=true`).

Open an issue to say what you want to pick up, so work is not duplicated. Workflow: [CONTRIBUTING.md](CONTRIBUTING.md).
