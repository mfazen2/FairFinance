# Finance Dashboard

Privacy-first spending dashboard with supportive, optional savings advice.

**Start here:** [IMPLEMENTATION_PLAN.md](./IMPLEMENTATION_PLAN.md)

## Stack

- FastAPI + Python 3.12
- PostgreSQL + async SQLAlchemy + Alembic (Neon only for staging/production)
- Plaid Transactions / Recurring Transactions
- Auth0 (JWT authentication + scopes + per-user authorization)
- React + Vite + TypeScript + Tailwind

## Status

Phase 0 (foundation), Phase 1 (Auth0 and authorization), Phase 2 (Plaid connection and token security), Phase 3 (spending aggregation, protected categories, recurring services), and Phase 4 (AI advice and policy guardrails) are implemented.

Phase 0:

- Backend app with configuration, structured logging, request IDs, security headers, CORS, and error envelopes.
- `/health` and `/health/ready` endpoints; readiness checks Postgres.
- Alembic baseline and optional local Postgres via `compose.yaml`. Neon is a deployment concern only; no Neon account is needed for local development.
- Frontend Vite app with TypeScript, Tailwind, ESLint, Prettier, and Vitest.
- CI for lint, format, typecheck, tests, migrations, dependency audit, and secret scan.
- `gitleaks` directory scan passes locally (no leaks found).

Phase 1:

- Auth0 RS256 access-token verification with a cached JWKS, issuer/audience/expiry checks, and 30-second leeway.
- `require_scope` enforcement; `GET /v1/me` requires `read:spending`.
- Just-in-time user provisioning keyed only by the Auth0 `sub`; no email, name, or profile data is stored.
- 401/403/503 error envelopes, `WWW-Authenticate` challenges, and CORS allowlist tests.
- `users` migration and Postgres integration tests for idempotent/race-safe provisioning.
- Test-only HS256 mode gated to `APP_ENV=test`; startup fails if it is enabled elsewhere.

Phase 2:

- Async Plaid SDK wrapper that runs synchronous SDK calls in a worker thread and returns only needed fields.
- Link tokens for `connect` mode (Transactions only, 180 days requested, US/English) and `update` mode (decrypted access token stays server-side; reauthorization enabled for `ITEM_LOGIN_REQUIRED`).
- Public token exchange followed by `/item/get` for the institution ID only; institution names are resolved on demand via `/institutions/get_by_id` and never stored.
- AES-256-GCM token encryption with 12-byte random nonce, key version, and AAD binding `user_id:plaid_item_id`; `TOKEN_ENCRYPTION_KEY` is base64 of 32 random bytes, with rotation support via `TOKEN_ENCRYPTION_PREVIOUS_KEYS`.
- `plaid_items` and `webhook_events` migration (`20261217_0003`). Only ciphertext, nonce, key version, identifiers, status, and timestamps are stored.
- Endpoints: `POST /v1/plaid/link-token`, `POST /v1/plaid/exchange`, `GET /v1/plaid/items`, `DELETE /v1/plaid/items/{id}` (owner-only; cross-user access returns 404), and `POST /v1/webhooks/plaid` (Plaid ES256 JWT signature, raw-body SHA-256, 5-minute `iat` window, replay dedupe by payload hash).
- Safe Plaid error codes (`reauth_required`, `connection_error`, `rate_limited`, `unsupported_currency`); Plaid messages and request details are never returned. Token redaction covers access/public/link tokens.
- Backend test suite passes (148 tests at the end of Phase 2), including mocked Plaid SDK/service/API/webhook tests and Postgres integration tests for encryption roundtrip, tamper failure, ownership isolation, and webhook dedupe.

Phase 3:

- Plaid `/transactions/sync` adapter starts from an empty cursor on every refresh, strips each transaction immediately to `SpendTxn` (ID, date, amount, PFC primary/detailed, confidence, currency, pending, legacy category), paginates with `count=500` and PFC v2, and stops safely at 50 pages with a stale warning.
- Categorization uses banking-provided categories only: PFC v2 detailed → PFC primary → legacy Plaid category → `OTHER_OTHER`. Low/unknown confidence falls back to `OTHER_OTHER`. Internal groupings are display-only and never invent categories.
- Aggregation filters pending, non-USD (with warning), out-of-window, income, transfers, loan disbursements, and credit-card payments; deduplicates across items by transaction ID; nets refunds with Decimal; clamps category totals at 0.00; and replaces monthly snapshots transactionally.
- `spending_snapshots` migration (`20261218_0004`) stores only user ID, month period, internal category key, USD total, and timestamps. No raw transaction, merchant, location, account, balance, or PII columns exist.
- Policy constants define the exact advice-eligible allowlist (`dining`, `coffee`, `streaming`, `gaming`, `events`, `gifts`, `sporting_goods`) and protected-category checks. Summary responses expose buckets (`essential`, `flexible`, `other`) but no transaction-level data.
- Endpoints: `POST /v1/spending/refresh` (owner-only, `write:spending`, 10/hour per user, Plaid `/transactions/refresh` at most once/hour per item), `GET /v1/spending/summary?months=3` (`read:spending`; last N full months plus current month-to-date, averages over full months only), and `GET /v1/spending/recurring` (`read:spending`).
- Recurring services filter active USD outflows, normalize weekly/biweekly/semi-monthly/monthly/annual frequencies, hash stream IDs, and mark only `streaming`/`gaming` as review-eligible. Merchant names appear only in the immediate owner response with `Cache-Control: no-store` and a ≤5 minute in-memory cache; buckets contain only `{service_type, count, monthly_total}`.
- Summary cache lasts 6 hours with invalidation on refresh, new bank connections, disconnects, and Plaid webhooks (`TRANSACTIONS` updates mark the summary stale/refresh-pending; `RECURRING_TRANSACTIONS` updates clear recurring). Partial item failures, truncation, and timeouts return safe warnings and `stale=true` without failing the whole dashboard or logging raw data.
- Disconnect revokes and deletes the local item, then recomputes from remaining items; if none remain (or recompute fails/times out), snapshots are deleted so stale data is never retained.
- Backend test suite passes (247 tests), including Phase 3 policy/categorization, aggregation fixtures, SDK stripping/pagination, summary/cache/rate-limit/recurring service, API auth/scopes/cross-user isolation/no-store/redaction tests, webhook invalidation, disconnect cleanup, and Postgres snapshot store integration tests.

### Review pass (after Phase 3)

Design, authn+authz comparison, and API security review findings are recorded in [docs/REVIEW.md](./docs/REVIEW.md). Fixes applied in that pass:

- Per-user 10/hour rate limits on `POST /v1/plaid/link-token` and `POST /v1/plaid/exchange` (429 + `Retry-After`).
- Webhook size limits: 64 KiB body cap (413 `payload_too_large`, checked from `Content-Length` and during streaming) and 8 KiB `Plaid-Verification` header cap (401), both before any event storage.
- Failed webhook processing releases its dedupe claim so provider retries can process the event; completed events stay idempotent.
- `last_synced_at` is updated for items whose sync succeeded; failed items are left untouched.
- `GET /v1/plaid/items` resolves institution names concurrently.
- Log redaction now also scrubs `%`-formatted arguments and exception/stack text.

Phase 4:

- Migration `20261218_0005` adds `user_settings`, `advice_runs`, and `advice_feedback`; only the advice pause switch, validated advice output, canonical payload hash, model identifier, structured feedback, and timestamps are stored. No prompts, payloads, free text, merchants, or PII columns exist.
- Advice payload builder sends only the strict allowlist of flexible categories and generic recurring buckets. Pydantic models use `extra="forbid"`; the canonical payload hash is stored instead of the payload, and recurring merchant names never enter the payload.
- OpenAI structured-output adapter with a 20s timeout (configurable) and fail-closed provider availability; model failures never surface provider messages or raw output.
- Deterministic validator drops protected categories/keywords, banned tone phrases, URLs/contacts/markup, over-length text, duplicate categories, and tiny or invented savings; savings are clamped to 50% of the category monthly average and rounded to whole dollars. Includes one repair retry for invalid output, then stale-cache (`< 7 days`, `stale=true`) or safe fallback.
- Server-side thresholds (`insufficient_data`, `advice_disabled`, tight budget, no meaningful category) return supportive responses without an AI call. `not_for_me` feedback suppresses a category for 30 days; when all eligible categories are dismissed, an encouragement-only response is returned.
- Endpoints: `POST /v1/advice` (`write:advice`, 5 generations/day, one concurrent, cache hits free), `GET /v1/advice/latest` and `GET /v1/advice/{id}` (`read:advice`, owner-only 404s), `POST /v1/advice/{id}/feedback` (`write:advice`, 60/hour, category derived from the stored run), `PATCH /v1/settings` (`write:advice`), and `GET /v1/settings` (`read:advice`).
- Deterministic advice evals live in `backend/tests/evals/` and run in CI via `pytest`; no live model calls are made in CI.
- Backend test suite passes (305 tests), including eval cases, payload allowlist/privacy audits, validator/tone checks, cache/rate-limit/concurrency/fallback behavior, API auth/scopes/ownership/no-store/validation tests, and Postgres integration tests for advice tables and cascade deletion.

The live Auth0 tenant/API/SPA and live Plaid Sandbox credentials still need to be configured outside the repo; the code and mocked test flows are ready. Live LLM credentials (`LLM_API_KEY`, `LLM_MODEL`) are also required for real advice generation; without them the endpoint returns the safe fallback.

## Local development

Prerequisites: Python 3.12, [uv](https://docs.astral.sh/uv/), Node 24, pnpm 9, and Docker (or a local Postgres 16+ instance).

```bash
# Start local Postgres (compose.yaml)
docker compose up -d db
```

```bash
# Backend
cd backend
cp .env.example .env          # defaults to local Postgres; no Neon setup needed
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000
```

```bash
# Frontend (second terminal)
cd frontend
cp .env.example .env
pnpm install
pnpm dev
```

Open http://localhost:5173 and http://localhost:8000/health.

`/health` works without a database. `/health/ready` returns 503 until local Postgres is running, then 200 once the connection succeeds.

Neon is only configured during deployment prep (Phase 7). Until then, use local Postgres; the schema and migrations stay portable.

### Windows / WSL Docker note

On this machine, Docker Engine runs inside WSL Ubuntu rather than Docker Desktop:

- `DOCKER_HOST=tcp://127.0.0.1:2375` is set for the user.
- A scheduled task named `FinanceDashboard Docker Engine` starts WSL and dockerd at logon.
- If Docker stops responding, start it manually:

```powershell
wsl -d Ubuntu -u root -- bash -lc "systemctl start docker; exec sleep infinity"
```

Docker Desktop is an alternative if you prefer it; the compose file is unchanged.

### Auth0 setup

1. Create an Auth0 API with identifier `AUTH0_AUDIENCE`.
2. Add scopes: `read:spending`, `write:spending`, `write:connections`, `read:advice`, `write:advice`, `delete:account`.
3. Create an Auth0 SPA (Authorization Code + PKCE). Add local and production callback/logout/web origins.
4. Set `AUTH0_DOMAIN`, `AUTH0_AUDIENCE`, and optionally `AUTH0_ISSUER` in `backend/.env`.
5. Keep access tokens short-lived (≤ 60 minutes) and use the API identifier as the audience.

Until Auth0 is configured, authenticated routes return 503. For local backend tests only, you can enable the gated verifier:

```text
APP_ENV=test
AUTH_TEST_MODE=true
AUTH_TEST_SECRET=<32+ random characters>
AUTH0_DOMAIN=test.local
AUTH0_AUDIENCE=finance-dashboard-test
```

Then sign an HS256 token with `sub`, `iss=https://test.local/`, `aud=finance-dashboard-test`,
`iat`, `exp`, and `scope=read:spending`. `AUTH_TEST_MODE` fails startup outside `APP_ENV=test`.

### Plaid setup (local Sandbox)

1. Create a Plaid developer account and use Sandbox credentials only.
2. Set in `backend/.env`:

```text
PLAID_CLIENT_ID=your-sandbox-client-id
PLAID_SECRET=your-sandbox-secret
PLAID_ENV=sandbox
PLAID_CLIENT_NAME=Finance Dashboard
PLAID_WEBHOOK_URL=
PLAID_REDIRECT_URI=http://localhost:5173/plaid-oauth
```

3. Generate a token encryption key and set `TOKEN_KEY_VERSION=1`:

```bash
python -c "import base64,os; print(base64.b64encode(os.urandom(32)).decode())"
```

4. For local webhooks, expose the API over HTTPS with ngrok/cloudflared and set `PLAID_WEBHOOK_URL=https://<tunnel>/v1/webhooks/plaid`. Without a tunnel, the Link token simply omits the webhook.
5. Use Plaid Sandbox test credentials (`user_good` / `pass_good`) only; never use real bank credentials in development.

Until Plaid credentials are configured, bank connection endpoints fail closed with 503. To rotate the token encryption key, set the new key in `TOKEN_ENCRYPTION_KEY`, increment `TOKEN_KEY_VERSION`, and put old keys in `TOKEN_ENCRYPTION_PREVIOUS_KEYS` as JSON (for example `{"1":"<old-base64-key>"}`). Old versions stay decryptable so rows can be re-encrypted before the old key is removed.

### Spending aggregation settings

Optional tuning in `backend/.env` (defaults shown in `.env.example`):

```text
SPENDING_CACHE_TTL_SECONDS=21600        # 6-hour summary cache
RECURRING_CACHE_TTL_SECONDS=300         # 5-minute in-memory recurring cache
SPENDING_REFRESH_LIMIT_PER_HOUR=10      # per-user manual refresh limit
PLAID_LINK_TOKEN_LIMIT_PER_HOUR=10      # per-user link-token limit
PLAID_EXCHANGE_LIMIT_PER_HOUR=10        # per-user token-exchange limit
PLAID_REFRESH_MIN_INTERVAL_SECONDS=3600 # Plaid /transactions/refresh throttle per item
LLM_TIMEOUT_SECONDS=20                  # advice model timeout
ADVICE_GENERATIONS_PER_DAY=5            # per-user advice generations (cache hits free)
ADVICE_FEEDBACK_LIMIT_PER_HOUR=60       # per-user feedback limit
```

Set `LLM_PROVIDER=openai`, `LLM_API_KEY`, and `LLM_MODEL` to enable live advice generation. Without them, `POST /v1/advice` returns the safe fallback response rather than calling a model.

The spending endpoints are `/v1/spending/refresh`, `/v1/spending/summary?months=3`, and `/v1/spending/recurring`. Summary and recurring responses are sent with `Cache-Control: no-store` and `Pragma: no-cache`. After connecting a bank, call `POST /v1/spending/refresh` to aggregate; webhooks invalidate cached totals until the next refresh.

### Checks

```bash
cd backend
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run pytest
```

```bash
cd frontend
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```

## Non-negotiables

- Never store raw transactions, merchant names, locations, account numbers, balances, or PII.
- Encrypt Plaid access tokens with AES-256-GCM; use TLS and database at-rest encryption.
- Send only discretionary category totals and generic recurring buckets to the AI.
- Never suggest reducing rent, insurance, groceries, medical care, debt payments, or other essentials.
- Validate every AI response deterministically; fail closed.
- Every deal link must come from search results; rewards programs must include a terms/agreement URL.
- Require Auth0 authentication and object-level authorization on every financial route.

Build the phases in the implementation plan in order. Security, privacy, and advice-safety checks are launch gates.
