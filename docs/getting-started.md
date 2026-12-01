# Getting started

This guide takes you from a fresh clone to a running desk on your own machine. The first part needs **no API keys and no LLM quota**:
the backend runs a scripted debate (`DESK_FAKE_RUNS=true`) that goes through the same event pipeline (`events.StateDiffer`) as a real run,
so every screen of the analysis flow works end to end.

[한국어 README](../README.ko.md) · [README](../README.md) · [Contributing](../CONTRIBUTING.md)

## 1. Requirements

Install **Python 3.12**, **Node.js 22** (with npm), and Git. These are the versions used for this guide.
The first install needs access to GitHub for the pinned TradingAgents dependency and to the package registries.
Docker is optional for the [PostgreSQL exercise](#6-optional-postgresql-locally).

## 2. Start the backend

Start in a parent folder where you can create a fresh `trading-desk` clone. Use a terminal without
exported Trading Desk or provider settings, since environment variables take priority over `.env`.
The demo uses `backend/data/first-run.db` and ports 8000 and 5173.

### Windows PowerShell

```powershell
py -3.12 --version
node --version
git --version
git clone --branch develop https://github.com/shindonggeun/trading-desk.git
if ($LASTEXITCODE -ne 0) { throw 'Clone failed. Check Git and use a fresh parent folder.' }
Set-Location trading-desk -ErrorAction Stop
if (Test-Path .env) { throw 'Use a fresh checkout so its configuration is preserved.' }
@(
    'DESK_DATABASE_URL=sqlite:///data/first-run.db'
    'DESK_BROKER=mock'
    'DESK_COOKIE_SECURE=true'
    'DESK_FAKE_RUNS=true'
) | Set-Content -LiteralPath .env -Encoding ascii -ErrorAction Stop
Set-Location backend -ErrorAction Stop
py -3.12 -m venv .venv
if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.12 and rerun virtual environment creation.' }
./.venv/Scripts/python.exe -m pip install -e '.[dev]'
if ($LASTEXITCODE -ne 0) { throw 'Backend install failed. See Troubleshooting below.' }
./.venv/Scripts/python.exe -m desk.cli create-user demo@example.test
if ($LASTEXITCODE -ne 0) { throw 'Account setup failed. See Troubleshooting below.' }
./.venv/Scripts/python.exe -m uvicorn desk.api:create_app --factory --host 127.0.0.1 --port 8000
```

### Bash

On Linux or macOS, install `python3.12` on your PATH. Git Bash on Windows uses the `py` launcher.

```bash
node --version
git --version
case "$(uname -s)" in
  MINGW*|MSYS*) python312=(py -3.12); desk_python=./.venv/Scripts/python.exe ;;
  *) python312=(python3.12); desk_python=./.venv/bin/python ;;
esac
"${python312[@]}" --version &&
git clone --branch develop https://github.com/shindonggeun/trading-desk.git &&
cd trading-desk &&
( set -o noclobber
  printf '%s\n' 'DESK_DATABASE_URL=sqlite:///data/first-run.db' 'DESK_BROKER=mock' \
    'DESK_COOKIE_SECURE=true' 'DESK_FAKE_RUNS=true' > .env
) &&
cd backend &&
"${python312[@]}" -m venv .venv &&
"$desk_python" -m pip install -e '.[dev]' &&
"$desk_python" -m desk.cli create-user demo@example.test &&
"$desk_python" -m uvicorn desk.api:create_app --factory --host 127.0.0.1 --port 8000
```

When prompted, enter a new local password of at least 12 characters twice. Keep this terminal open after
the server starts. Open http://127.0.0.1:8000/api/health and check that it returns `{"ok":true}`.

## 3. Start the frontend

Open a second terminal at the root of the same clone.

**PowerShell**

```powershell
Set-Location frontend -ErrorAction Stop
npm.cmd ci
if ($LASTEXITCODE -ne 0) { throw 'Frontend install failed. See Troubleshooting below.' }
npm.cmd run dev -- --host localhost --strictPort
```

**Bash**

```bash
cd frontend &&
npm ci &&
npm run dev -- --host localhost --strictPort
```

## 4. Complete one fake analysis

Open **http://localhost:5173**. Use `localhost` so the browser accepts the secure `__Host-` session cookie on
loopback. Sign in as `demo@example.test`, enter `NVDA`, and start an analysis. The scripted debate streams into the analysis view.
When the run completes, look for the plan's rating, bias, entry, stop, and target. Reload the completed run to verify
that its messages are replayed from SQLite.

Optional integrations are listed in [`.env.example`](../.env.example). Broker-backed screens can show placeholders
without provider credentials. Fake mode also uses a scripted AI chat reply and disables background LLM reports and
the morning brief. Stop both local servers with Ctrl+C when you are finished.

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
| `pip install` fails on `tradingagents @ git+https://...` | Check Git and registry access, then rerun the install with the virtual environment interpreter from step 2 before starting the backend |
| `npm ci` fails | Check `node --version` is 22, that npm can reach its registry, and that the terminal is in `frontend`. Rerun `npm ci` using the committed lockfile |
| A local port is occupied | Stop the previous demo if you started it. Vite uses 5173 and its proxy expects the backend on 8000 |
| The demo account already exists | Verify the checkout and SQLite path first, then sign in with the existing local demo account |
| Analyses stay `queued` | Another run of the same instrument is still running, or `DESK_MAX_CONCURRENT_RUNS` runs are busy. In fake mode a run takes well under a minute |
| A real run fails at once | Not signed in to the LLM provider (`tradingagents login chatgpt`), or a model ID your plan does not list |
| Toss returns `403` | The calling public IP is not the one registered with Toss |
| A run was `running` and is now `failed` after a restart | Expected: worker threads die with the process, so unfinished runs are marked failed at start |
