# Getting started

This guide takes you from a fresh clone to a running desk on your own machine. The first part needs **no API keys and no LLM quota**:
the backend runs a scripted debate (`DESK_FAKE_RUNS=true`) that goes through the same event pipeline (`events.StateDiffer`) as a real run,
so every screen of the analysis flow works end to end.

[한국어 README](../README.ko.md) · [README](../README.md) · [Contributing](../CONTRIBUTING.md)

## 1. Requirements

| Tool | Version | Notes |
| --- | --- | --- |
| Python | 3.11+ (CI uses 3.12) | The backend installs TradingAgents from GitHub, so `git` must be on `PATH` |
| Node.js | 22 (what CI uses) | For the frontend (Vite) |
| Git | any recent | |
| Docker | optional | Only to try the PostgreSQL path locally (section 6) |

Windows, Linux and macOS all work. Commands below show the Windows virtual-env path (`.venv/Scripts/...`);
on Linux and macOS use `.venv/bin/...` instead.

## 2. Configure

```bash
git clone https://github.com/shindonggeun/trading-desk.git
cd trading-desk
cp .env.example .env
```

Open `.env` and set:

```dotenv
DESK_FAKE_RUNS=true          # scripted debate, no LLM calls
```

Leave everything else as it is for now. In particular:

- `DESK_COOKIE_SECURE=true` must **stay true**. The session cookie uses the `__Host-` prefix, which browsers only accept with `Secure`.
  Browsers treat `http://localhost` as secure, so open the app as **`http://localhost:5173`**, not a LAN IP.
- `DESK_DATABASE_URL=sqlite:///data/desk.db` creates `backend/data/desk.db` on first start. Migrations run automatically.
- `DESK_BROKER=mock` means no broker account is read.

The backend reads `.env` from the repository root (it searches upward from the backend package), and real environment variables win over it.

## 3. Run the backend

```bash
cd backend
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"

# create the sign-in account (there is no sign-up API). Password: at least 12 characters.
.venv/Scripts/python -m desk.cli create-user demo

.venv/Scripts/uvicorn desk.api:create_app --factory --reload --port 8000
```

`create-user` asks for the password twice. For scripts, put it in `DESK_NEW_PASSWORD` instead.
The app is only built through its factory (`--factory`).

Check it is up:

```bash
curl http://localhost:8000/api/health        # {"ok":true}
```

Every other route needs the session cookie, so a `401 login required` from them is expected until you sign in.

## 4. Run the frontend

In another terminal:

```bash
cd frontend
npm install
npm run dev          # http://localhost:5173 — /api is proxied to 127.0.0.1:8000
```

Open `http://localhost:5173`, sign in with the account from step 3, enter a ticker (for example `NVDA`) and start an analysis.
The scripted analysts, debaters, trader and portfolio manager speak in turn, and the run ends with a plan (rating, bias, entry, stop, target).
Reload the page mid-run: the debate is replayed from the database.

`DESK_FAKE_DELAY` (seconds between scripted turns, default `0.6`) makes the fake run faster or slower.

The AI chat answers with a scripted reply in fake mode too. Screens that need keyed market sources (live quotes from KIS / Toss,
KOSPI 200 futures and investor flows, broker holdings, web push, Telegram) stay empty or show placeholders until you add those keys
(section 7). Fake mode also switches off the background jobs that would call an LLM (generated reports, the morning brief).

## 5. Checks before a pull request

```bash
cd backend
.venv/Scripts/python -m ruff check desk tests
.venv/Scripts/python -m pytest -q                       # SQLite; add -n auto (pytest-xdist) to use more cores
.venv/Scripts/python -m pytest tests/test_plan.py -q    # one file

cd ../frontend
npm run build        # tsc --noEmit + vite build — the only type check
```

See [CONTRIBUTING.md](../CONTRIBUTING.md) for the rest of the workflow.

## 6. Optional: PostgreSQL locally

Production runs on PostgreSQL (schema `desk`). To try that path on your machine:

```bash
docker compose -f docker-compose-local.yml up -d --wait
```

Then in `.env`:

```dotenv
DESK_DATABASE_URL=postgresql+psycopg://desk:desk@localhost:55432/trading_desk?options=-csearch_path%3Ddesk
```

To run the tests against it, set `DESK_TEST_DATABASE_URL` to the same URL (the tests drop and recreate the tables).
Reset with `docker compose -f docker-compose-local.yml down -v`. The `desk/desk` account is a fixed local-only one.

## 7. Optional: real analyses and data sources

Each integration is off while its keys are empty. Put values **only** in your `.env` — never in issues, commits or screenshots.
Key names and short notes are in [`.env.example`](../.env.example).

| Integration | What it adds | Keys |
| --- | --- | --- |
| LLM (ChatGPT plan) | Real TradingAgents debates and the AI chat | `DESK_FAKE_RUNS=false`, `TRADINGAGENTS_LLM_PROVIDER=chatgpt`, `TRADINGAGENTS_QUICK_THINK_LLM`, `TRADINGAGENTS_DEEP_THINK_LLM`, then `tradingagents login chatgpt` once |
| Other LLM providers | TradingAgents reads its own `TRADINGAGENTS_*` variables; see the [TradingAgents README](https://github.com/TauricResearch/TradingAgents) | Provider-specific. An empty provider falls back to `openai` and **bills `OPENAI_API_KEY`** |
| Toss Securities Open API | Read-only holdings and quotes. Calls only work from the IP registered with Toss | `DESK_BROKER=toss`, `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET`, `TOSS_ACCOUNT_SEQ` |
| Korea Investment & Securities (KIS) | Real-time trades over WebSocket, KOSPI 200 futures | `DESK_KIS_APP_KEY`, `DESK_KIS_APP_SECRET` (mock-trading keys need `DESK_KIS_WS_URL`, `DESK_KIS_REST_URL`) |
| KRX OPEN API | End-of-day index, derivatives, ETF and bond history ([docs/krx.md](krx.md)) | `DESK_KRX_API_KEY` |
| Redis | Shared cache and market stream between the api, collector and analyst processes | `DESK_REDIS_URL` (or Sentinels) and `DESK_REDIS_CACHE_KEY` |
| Web push | Browser notifications | `DESK_VAPID_PUBLIC_KEY`, `DESK_VAPID_PRIVATE_KEY`, `DESK_VAPID_SUBJECT` (`npx web-push generate-vapid-keys`) |
| Telegram | Alerts to a chat | `DESK_TELEGRAM_BOT_TOKEN`, `DESK_TELEGRAM_CHAT_ID`, `DESK_PUBLIC_URL` |
| TOTP two-factor | Second sign-in step | `DESK_OTP_KEY` (`python -m desk.cli otp-key`) |
| Report pictures | Images in generated reports (OpenAI image API) | `OPENAI_API_KEY` — keep `TRADINGAGENTS_LLM_PROVIDER=chatgpt` so analyses do not bill it |

A run on a ChatGPT plan uses that plan's quota. `DESK_MAX_CONCURRENT_RUNS` (default 1) and `DESK_RATE_LIMIT_COOLDOWN_MIN` keep runs inside it.
More run options are in the README section "Real runs on a ChatGPT plan · speed options".

The first account created is the **owner**: broker account data and analyses that read it are shown to that account only ([docs/security.md](security.md), Korean).

## 8. Deploying

The repository's deployment (`docs/deploy.md`, Jenkins, Vault, `scripts/deploy.sh`) targets the owner's homelab: an external Docker network,
an Nginx ingress in front, PostgreSQL and Redis on other hosts. The images themselves are generic
(`backend/backend.Dockerfile`, `frontend/frontend.Dockerfile`), and the compose files (`backend/docker-compose-backend.yml`,
`frontend/docker-compose-frontend.yml`) require `DESK_DATABASE_URL`, `DESK_DOCKER_NETWORK` and `DESK_WEB_PORT`.
If you put it on your own server, keep these from [docs/deploy.md](deploy.md) and [docs/security.md](security.md):

- The backend opens **no host port**; only the web container reaches it over the Docker network. Opening it lets a client forge
  `X-Forwarded-For` and get around the sign-in attempt limit.
- The proxy in front needs `proxy_buffering off` and a long `proxy_read_timeout` for SSE (`frontend/nginx.conf.template`).
- Serve it over HTTPS (the session cookie is `Secure`).

A generic self-hosting compose is on the [roadmap](../ROADMAP.md).

## 9. Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| Sign-in succeeds but the next request is `401` | The browser dropped the `__Host-` cookie. Keep `DESK_COOKIE_SECURE=true` and open the app from a browser on the same machine as `http://localhost:5173` — not through a LAN IP or another device |
| `pip install` fails on `tradingagents @ git+https://...` | `git` is not on `PATH`, or GitHub is unreachable |
| Analyses stay `queued` | Another run of the same instrument is still running, or `DESK_MAX_CONCURRENT_RUNS` runs are busy. In fake mode a run takes well under a minute |
| A real run fails at once | Not signed in to the LLM provider (`tradingagents login chatgpt`), or a model ID your plan does not list |
| Toss returns `403` | The calling public IP is not the one registered with Toss |
| A run was `running` and is now `failed` after a restart | Expected: worker threads die with the process, so unfinished runs are marked failed at start |
