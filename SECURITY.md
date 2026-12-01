# Security policy

Trading Desk can hold a broker account's read access, an LLM subscription's sign-in and the owner's market data,
so security reports are taken seriously.

## Reporting a vulnerability

**Please do not open a public issue, pull request or discussion for a vulnerability.**

Report it privately through GitHub: on the repository page open **Security → Report a vulnerability**
([direct link](https://github.com/shindonggeun/trading-desk/security/advisories/new)). Include:

- what is affected (route, file, configuration) and the commit or date you tested,
- steps to reproduce, and what an attacker gains,
- whether you have already shared it with anyone.

If that page is not available, open a regular issue titled **"Security contact request"** with **no details** about the problem.
The maintainer will reply there with a private channel.

Do not include real credentials, tokens or account data in the report, and do not test against the owner's live instance
(`trading.8llow8llowme.com`) — run the app locally instead ([docs/getting-started.md](docs/getting-started.md)).

You can expect an acknowledgement within 7 days. Fixes land on `develop` first and are deployed from there;
the advisory is published after the fix is deployed, with credit to you unless you prefer otherwise.

## Supported versions

Only the latest `develop` (which is what is deployed) receives security fixes. There are no released versions yet.

## Scope

In scope: authentication, sessions, CSRF, sign-in attempt limits, TOTP, authorization (owner-only account data),
secret handling, the SSE routes, the container and proxy configuration in this repository.

Out of scope: the upstream TradingAgents library (report to [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents)),
third-party APIs (Toss, KIS, KRX, Yahoo, Binance …), and the homelab infrastructure that is not in this repository.

The design rules this app follows are in [docs/security.md](docs/security.md) (Korean).
