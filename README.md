# Trading Desk

**English** · [한국어](README.ko.md)

> Watch the multi-agent debate of [TradingAgents](https://github.com/TauricResearch/TradingAgents) **live, like a chat**,
> and keep the outcome (rating · entry · stop · target) **on a dashboard**. A trading desk built for one person.
>
> Enter one ticker and the analysts → bull / bear debate → trader → risk debate → portfolio manager speak in turn. When they finish you get
> **plans for four horizons: scalp, day trade, short swing and swing**. Next to them, live quotes, futures, investor flows, sectors and alerts
> show whether "the market right now agrees with that plan".

| | |
| --- | --- |
| Project | Trading Desk (trading-desk) |
| In one line | LLM multi-agent analysis debate + market and investor-flow dashboard |
| Shape | Built and used by one person (accounts are made only from the CLI), self-hosted in a homelab |
| Timeline | 2026-11 – ongoing (960+ commits, 600+ PRs) |
| Live instance | `https://trading.8llow8llowme.com` (the owner's; sign-in required) |
| Orders | **None, on purpose** — the broker port has no order methods. What must come first is [below](#execution-orders--not-yet-and-what-comes-first) |
| License | [Apache-2.0](LICENSE) |

> [!WARNING]
> **Not financial advice.** Trading Desk shows what language models argue and plan. The plans can be wrong, late or made up.
> Nothing here is a recommendation to buy or sell anything. You are responsible for your own decisions and for following the
> terms of every data source and broker API you connect.

**Start here:** [Getting started](docs/getting-started.md) (runs with no API keys) · [Contributing](CONTRIBUTING.md) ·
[Roadmap](ROADMAP.md) · [Working with Claude Code](docs/claude-code.md) · [Security policy](SECURITY.md)

## Design highlights

- **TradingAgents as a library**: the web, DB and broker code do not live inside a TradingAgents fork. The app depends on it pinned to a commit SHA. It compares each `stream_run()` state with the previous one and turns **a new field into that agent's message** (`events.StateDiffer`), so it breaks less when LangGraph node names change.
- **SSE replayed from the database**: the events table is the source of truth and the stream resumes from `Last-Event-ID` (= `seq`). A reload or reconnect keeps the whole debate. Between processes, PostgreSQL `pg_notify` carries the wake-up.
- **One image, three roles**: one backend runs as `DESK_ROLE=api | collector | analyst`. The screens (HTTP · SSE) never wait on model runs or data collection, and each role deploys on its own.
- **Demand-driven collection + shared cache**: the collector fetches from the sources (Toss, KIS) only the instruments a screen is reading right now and shares them through Redis. Close the screen and that collection stops — fast, inside the sources' rate limits.
- **Plans from structured output**: TradingAgents renders its result with fixed English labels (`**Entry Price**: 182.5`). The app reads them, fills prices the model left empty from ATR(14), and marks where each one came from.
- **The account belongs to the owner**: every route sits behind sign-in (session cookie · CSRF · attempt limits), and broker account data and the analyses that read it are shown to the first account only ([docs/security.md](docs/security.md), Korean).
- **Deploys after a merge to develop**: Jenkins waits for CI, ships only the roles that changed, waits for running analyses, swaps and checks, and rolls back to the previous image on failure. Production env comes from Vault.

## Features

> A walk-through of every feature as GIFs, in the order you use them, is in **[docs/FEATURES.md](docs/FEATURES.md)** (Korean). It was recorded by driving the live server with Playwright (2026-11-27, with a recording account that is not the owner — no account data).

### How it is used

```text
Sign in → dashboard (alerts · morning brief · today's call) → enter a ticker · start an analysis → watch the debate as a chat → four horizon plans · chart · evidence
       └→ live quotes · futures · flows · sectors: "does the market agree right now?" → alerts (web push · Telegram) → score with backtests · paper trading · call history
```

| Dashboard — alerts · morning brief · today's call · cards | AI analysis — four horizon plans · debate · chart · evidence |
| --- | --- |
| [<img src="docs/images/features/dashboard.gif" alt="Dashboard" width="420">](docs/FEATURES.md#1-대시보드) | [<img src="docs/images/features/analysis.gif" alt="AI analysis" width="420">](docs/FEATURES.md#2-ai-분석--토론--계획--차트) |
| **Live quotes — KIS real time · Binance estimate · long/short ratio** | **Mobile — dashboard · quotes · analysis · futures** |
| [<img src="docs/images/features/live.gif" alt="Live quotes" width="420">](docs/FEATURES.md#3-실시간-시세--시장-모니터) | [<img src="docs/images/features/mobile.gif" alt="Mobile" width="200">](docs/FEATURES.md#9-모바일) |

| Feature | See the GIF |
| --- | --- |
| KOSPI 200 futures, day and night sessions, 1 · 5 · 15-minute bars | [Futures](docs/FEATURES.md#4-코스피200-선물) |
| Charts without an analysis (support · resistance · trend lines · volume profile · indicators · chart reading) | [Charts](docs/FEATURES.md#5-차트) |
| Market flows (foreign · institutional · retail · program trading) · Korean flow board | [Flows](docs/FEATURES.md#6-수급) |
| Sector moves · constituents · biggest movers, weekly map | [Sectors](docs/FEATURES.md#7-섹터--주간-지도) |
| Beginner-friendly reports · backtests · paper trading · call history | [Reports · scoring](docs/FEATURES.md#8-리포트--백테스트--모의-투자--방향-기록) |

### Feature list

| Area | Features |
| --- | --- |
| AI analysis | Ticker search (Korean names · tickers) → analysis queue → TradingAgents debate shown live as a chat → four horizon plans (rating · bias · entry · stop · target · reward/risk). The same instrument runs one at a time, and runs slow down automatically after the model's rate limit. A re-analysis within 30 minutes reuses the news and fundamentals reports |
| Analysis view | Summary · chart (plan lines) · debate · evidence · plain-language view, Ask the AI (follow-up questions with the analysis as context) |
| AI chat | Answers by reading the desk's data (quotes · analysis history · flows · calendar) as tools. Model picker |
| Quotes | Live quote board (KIS WebSocket · Toss · Binance after-hours estimate · NXT), market monitor, favorites, small always-on-top window |
| Futures · flows | KOSPI 200 futures day and night minute bars, market flows · program trading, Korean short sales, Binance funding rates, US options, Korean and US flow boards |
| Market reading | Morning brief, today's call (Korean and US market probabilities), sectors and biggest movers, weekly map, macro and policy briefing, sector news, market calendar and earnings, margin debt and deposits, 13F institutional portfolios, halving cycle, regime |
| Alerts | Intraday flow swings · Nasdaq futures anomalies · weekly oversold · channel / trend-line signals · sector spikes · stop / take-profit on holdings. Web push (VAPID) · Telegram |
| Scoring · validation | Plan hit rate (scored every hour), call history, backtest snapshots, paper trading (a virtual account of 10 million KRW), trade review (fills ↔ analyses, owner only) |
| Account · security | Session cookie sign-in · CSRF · sign-in attempt limits · TOTP two-factor, account data for the owner only, protected mode |

The UI is in Korean today. An English UI is on the [roadmap](ROADMAP.md).

## Architecture

### Overview

![Trading Desk system architecture](docs/images/architecture.png)

**Main flows**

- Browser → homelab Nginx ingress (TLS · fail2ban) → web container (nginx + the React build) passes `/api` to the backend. The backend opens no host port. Because of SSE, the front proxies use `proxy_buffering off` and a long `proxy_read_timeout`.
- **Analysis**: `POST /api/runs` → the api writes the run row and a `queued` event and puts it in the queue → the analyst takes it, passes the per-instrument lock and the concurrency gate, and runs TradingAgents on a worker thread → writes an event per message and `pg_notify` → the api's SSE reads it from the DB and sends it → when finished, `plan` → `done`.
- **Quotes**: the api writes the instruments a screen reads to a demand list in Redis → the collector fetches them from Toss and KIS into the shared cache → the api reads local → Redis → source. KIS real-time ticks arrive on the api's WebSocket.
- **Alerts**: the collector judges flow, futures, trend-line and sector signals, sends web push and Telegram, and also puts them on the screen over the market stream (Redis pub/sub → api SSE).

The diagram is drawn from code — [docs/diagrams/generate-diagrams.mjs](docs/diagrams/generate-diagrams.mjs).

### Tech stack

| Area | Stack |
| --- | --- |
| Backend | Python 3.12 · FastAPI · Uvicorn · SQLAlchemy Core · Alembic · httpx · TradingAgents (LangGraph, pinned to a fork commit SHA) |
| LLM | ChatGPT subscription plan (OAuth sign-in) — provider and models from `TRADINGAGENTS_*` env |
| Frontend | React 18 · TypeScript · Vite · lightweight-charts · react-grid-layout · react-markdown · driver.js · PWA (service worker · web push) |
| Data | PostgreSQL (production) · SQLite (local) · Redis (shared cache · market stream) |
| Sources | Toss Securities Open API · Korea Investment & Securities KIS (REST · WebSocket) · Yahoo Finance · Binance · KRX OPEN API · Naver · GDELT · SEC EDGAR · Korea Financial Investment Association |
| Infra | Docker Compose · homelab Nginx ingress · Jenkins · HashiCorp Vault · GitHub Actions |
| Quality | ruff · pytest (2,600+ tests, also against PostgreSQL in CI) · `tsc --noEmit` · deploy script tests (fake docker) |

### Code layout

```text
backend/desk/
  api.py            FastAPI factory (create_app). Every route needs the session cookie (except /api/health · /api/auth/login)
  roles.py          background jobs per DESK_ROLE — api · collector · analyst
  runner.py         TradingAgents run (worker thread) · FAKE runner · RunManager (instrument lock · concurrency gate)
  run_queue.py      api → analyst analysis queue (DB)       run_events.py  event wake-ups over pg_notify
  events.py         stream_run state diff → chat events     plan.py        final state → rating · bias · prices
  levels.py         fills the entry · stop · target the model left empty from ATR(14)
  store.py · db.py  runs · events storage, schema (SQLAlchemy Core) · Alembic upgrade at start
  demand.py         screen demand → collector → Redis shared cache
  broker/           read-only broker port (toss · kis_stream real time · mock). No order methods
  …                 quotes · futures · flows · sectors · alerts · reports · morning brief · today's call · scoring modules
frontend/src/
  App.tsx           hash routing · menu (dashboard · market · analysis · chart · operations)
  pages/            Dashboard · RunView · Live · FuturesView · ChartView · KrFlowBoard · Sectors · Reports · Backtest · Paper …
```

Design notes (Korean): [git workflow](docs/git-workflow.md) · [security](docs/security.md) · [deployment](docs/deploy.md) · [market stream](docs/market-stream.md) · [shared cache operations](docs/shared-cache-operations.md) · [menus and where things live](docs/feature-navigation.md) · [today's call](docs/day-call.md)

## Local development

The full walk-through, with every optional integration, is in **[docs/getting-started.md](docs/getting-started.md)**. The short version:

```bash
cp .env.example .env            # then set DESK_FAKE_RUNS=true — a scripted debate goes through the same StateDiffer, no LLM calls

# backend
cd backend
python -m venv .venv && .venv/Scripts/activate      # Linux / macOS: source .venv/bin/activate
pip install -e ".[dev]"
ruff check desk tests && pytest -q
python -m desk.cli create-user <username>           # the sign-in account (there is no sign-up API)
uvicorn desk.api:create_app --factory --reload --port 8000

# frontend (another terminal)
cd frontend
npm install
npm run dev                     # http://localhost:5173 (/api is proxied to 8000)
npm run build                   # tsc --noEmit + vite build
```

<details>
<summary><b>Real runs on a ChatGPT plan · speed options</b></summary>

Set `DESK_FAKE_RUNS=false` and `TRADINGAGENTS_LLM_PROVIDER=chatgpt` in `.env` and sign in once.

```bash
cd backend && tradingagents login chatgpt     # signs in through the browser → ~/.tradingagents/chatgpt-auth.json
```

Pick model IDs from the list the `tradingagents` CLI shows in its Subscription menu after signing in, and put them in `TRADINGAGENTS_QUICK_THINK_LLM` / `TRADINGAGENTS_DEEP_THINK_LLM`.

The speed options (#171, fork branch `feat/parallel-openings`) are off by default. Do not turn them on before comparing quality (#171 item 8).

| env | When on |
|-----|---------|
| `TRADINGAGENTS_DEBATE_PARALLEL_FIRST_ROUND=true` | Bull and bear write their first turn at the same time (rebuttals start in round 2) |
| `TRADINGAGENTS_RISK_PARALLEL_FIRST_ROUND=true` | Aggressive, conservative and neutral give their first view at the same time |
| `TRADINGAGENTS_QUICK_THINK_REASONING_EFFORT` / `_DEEP_THINK_` | Reasoning effort per model tier (`low` · `medium` · `high`). Empty = `TRADINGAGENTS_OPENAI_REASONING_EFFORT`. quick = analysts · debaters · trader, deep = the two managers. The chat uses the deep value by default too |
| `DESK_CHAT_MODEL_TIER` | The tier the chat model runs on (`quick` · `deep`, default `deep`) — uses that tier's provider settings and reasoning effort. Runs do not read it (#404) |
| `DESK_CHAT_MODELS` / `DESK_CHAT_MODEL` | Models the chat window may pick (comma list, default `gpt-6-luna,gpt-6-sol`) and the default (#414). An empty default means the `DESK_CHAT_MODEL_TIER` tier's model (when listed), else the list's first. The model used is shown under each answer |
| `DESK_CHAT_REASONING_EFFORT` | Reasoning effort for the chat only (`minimal`–`xhigh`, openai · chatgpt providers only). Empty = that tier's `TRADINGAGENTS_*` value |
| `DESK_REUSE_REPORTS_MIN=30` | Re-analysing the same ticker · trading day · horizon · output language within 30 minutes reuses the earlier run's news and fundamentals reports ("reused the report from N minutes ago" in the chat). Price, technical and sentiment analysis run fresh every time. 0 = off |
| `DESK_MAX_CONCURRENT_RUNS=2` | Runs two different instruments at once. The same instrument (including a leveraged product and its underlying) waits for the run before it. After the model's rate limit (429), one at a time for `DESK_RATE_LIMIT_COOLDOWN_MIN` (default 30) minutes |

See the effect with `python -m desk.cli timing --last 20` (opening messages that arrive together count as one step). Signing in on a server (Docker) is in [docs/deploy.md](docs/deploy.md) section 5.

</details>

<details>
<summary><b>Backtest report snapshots</b></summary>

The backtest screen (`GET /api/backtest/reports`, #185) shows the reports committed to the repository as they are.
The server does not run backtests (fetching years of bars from Yahoo takes minutes). After changing the rules, rebuild them locally and commit.

```bash
cd backend
PYTHONIOENCODING=utf-8 .venv/Scripts/python -m desk.cli backtest --basket --horizon swing --from 2019-06-01 --out desk/data/backtest/swing.json
PYTHONIOENCODING=utf-8 .venv/Scripts/python -m desk.cli backtest --basket --horizon intraday --out desk/data/backtest/intraday.json
PYTHONIOENCODING=utf-8 .venv/Scripts/python -m desk.cli day-call backtest --market all --out-dir desk/data/day_call   # #572 today's call model · report (docs/day-call.md)
```

The file name is the horizon id (`desk/horizons.py`). They ship in the image as package data.

</details>

<details>
<summary><b>Rebuilding the README images</b></summary>

```bash
cd docs/diagrams && npm install
npm run build                                       # docs/images/architecture.png
npm run record                                      # records the live screens → frames/ (a non-owner recording account: DESK_DEMO_USER · DESK_DEMO_PASS)
npm run gif                                         # frames/ → docs/images/features/*.gif (Pillow)
```

Record only with a non-owner account — the server filters the account routes and account analyses, and the recording browser blocks the same routes and holding alerts once more. With the owner account the recorder refuses to start. Before committing, look through the frames for account values and personal data ([docs/FEATURES.md](docs/FEATURES.md#다시-녹화하기)).

</details>

## Deployment (homelab)

`https://trading.8llow8llowme.com` — the web and backend (api · collector · analyst) containers on the owner's `backend-server`, with the homelab PostgreSQL for the DB and the homelab Redis for the shared cache.
The procedure, server env, first account, ChatGPT sign-in, Toss IP registration, role split, shared cache and backups are in [docs/deploy.md](docs/deploy.md) (Korean).

A merge to develop makes Jenkins wait for CI and ship what changed (backend per role · web), and roll back to the previous image if the check fails. Production env comes from Vault.
Only when Jenkins or Vault cannot be used:

```bash
scripts/deploy.sh          # sends HEAD with git archive, builds and starts on the server (server .env.runtime)
```

This deployment is specific to the owner's homelab. A generic self-hosting path is on the [roadmap](ROADMAP.md).

## Why a separate project, not a TradingAgents fork

- **To keep taking upstream.** TradingAgents releases every week or two. Mixing web, DB and broker code into a fork would make every release a conflict.
- **The library boundary already exists.** Calling `TradingAgentsGraph.stream_run()` · `create_run_state()` · `save_reports()` in the same order as its CLI is enough.
- **When something needs fixing**, it is fixed on a branch of the fork (`shindonggeun/TradingAgents`) and only the commit SHA in `backend/pyproject.toml` moves. The current SHA is the tip of fork branch `feat/parallel-openings` (#171).
- **Secrets stay apart.** Toss keys and DB passwords live only in this app's server env (Vault).

## Execution (orders) — not yet, and what comes first

`broker/base.py` has no order methods, on purpose.

1. **Backtest first.** Check per-rating results on the target instruments (the backtest screen · call history).
2. **Paper operation.** Take the plans only as alerts and paper trades, for a while.
3. **Required before orders:** a kill switch, an idempotency key per order, hard caps on daily order count and amount, a human approval step (a dashboard button), and stops placed server-side as Toss conditional orders.
4. The LLM output is a **plan**; a rules engine decides when to enter.

## Contributing

Issues and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first — PRs target `develop`, and the checks are `ruff`, `pytest` and `npm run build`.
Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not in public issues.

## License

Licensed under the [Apache License, Version 2.0](LICENSE). Third-party notices are in [NOTICE](NOTICE).
