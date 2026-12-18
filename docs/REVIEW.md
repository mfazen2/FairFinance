# Design, Usability, and Security Review (Phases 0–3)

Reviewed on 2026-12-18 against `IMPLEMENTATION_PLAN.md` after Phase 3 completion.

## 1. Scope and method

- Walked every registered API route in `backend/app/api/routes` and its dependencies.
- Reviewed Auth0 token verification, scope enforcement, ownership checks, error envelopes, security headers, CORS, logging redaction, Plaid token encryption, webhook verification/deduplication, spending aggregation, caches, and rate limits.
- Compared the authentication/authorization model with common patterns in Auth0-backed multi-tenant SPAs, Plaid sample integrations, self-hosted personal finance apps, and privacy-first budgeting tools.
- Priorities: **P1** = release-blocking security/authorization defect; **P2** = hardening or privacy requirement that should land before production; **P3** = usability or operational improvement.

## 2. Executive summary

The current Phase 0–3 backend has a strong privacy and authorization baseline: every financial route requires a verified bearer token and scope, every query is scoped to the local user, non-owned or unknown resources return 404, tokens are encrypted with AES-256-GCM and AAD bound to `user_id:plaid_item_id`, responses use `Cache-Control: no-store`, and error bodies never echo input.

No P1 authorization bypass was found. This pass fixed four P2 issues (Plaid link/exchange rate limits, webhook size caps, missing `last_synced_at` updates, and permanently stuck failed-webhook claims) plus two smaller hardening items (log redaction of formatted arguments/exceptions, concurrent institution-name lookups). Remaining P2 items are retention jobs, single-instance limits/caches, and live external verification; these are tracked below.

| Priority | Finding | Status |
| --- | --- | --- |
| P2 | `POST /v1/plaid/link-token` and `POST /v1/plaid/exchange` had no per-user rate limit (plan requires 10/hour each). | **Fixed** — 10/hour per user per endpoint, 429 + `Retry-After`, configurable. |
| P2 | Public webhook route read an unbounded body and accepted an unbounded `Plaid-Verification` header before verification. | **Fixed** — 64 KiB body cap (Content-Length + streaming, 413) and 8 KiB header cap (401); no event stored. |
| P2 | A failed webhook processing attempt left a `failed` row that blocked provider retries as `duplicate`. | **Fixed** — claim is released on processing/finalization exception so retries can process; completed events remain idempotent. |
| P2 | `last_synced_at` was exposed but never updated. | **Fixed** — updated only for items whose sync succeeded; failed items remain unchanged. |
| P2 | Log scrubber only scanned `record.msg`, so secrets passed through `%`-style args or exception text could reach logs in edge cases (e.g., local exception traces). | **Fixed** — formatted message, exception, and stack text are scrubbed; args are cleared after formatting. |
| P3 | `GET /v1/plaid/items` resolved institution names serially. | **Fixed** — resolves names concurrently. |
| P2 | Retention requirements (webhook events 30 days, snapshots 180 days) have no scheduled/opportunistic purge yet. | **Open** — add a cleanup job in deployment prep; see §6. |
| P2 | Rate limits and all caches are process-local, so multiple workers/instances would split limits and serve inconsistent caches. | **Accepted MVP constraint** — run one worker until Redis is added (matches plan). |
| P3 | Partial item failure recomputes snapshots from reachable items, temporarily dropping a failed item's prior totals (warning + `stale=true` shown). | **Accepted MVP tradeoff** — preserves fresh data for working items; revisit if per-item snapshot attribution is added. |
| P3 | Token rotation has no automatic re-encryption job; old keys stay required until rows are re-encrypted. | **Open operational note** — add a re-encryption command before removing old keys. |

## 3. Security review by API route

| Route | Authentication / authorization | Security assessment |
| --- | --- | --- |
| `GET /health` | Public by design. | Returns only service/version metadata. No DB or config disclosure. `no-store` headers applied. |
| `GET /health/ready` | Public by design. | Returns only ready/unready and database ok/unavailable; no connection details. Acceptable for probes. |
| `GET /v1/me` | Bearer JWT, `read:spending` scope, JIT user from `sub` only. | Returns only local UUID and created_at. No email/profile claims. Scope is checked before provisioning. |
| `POST /v1/plaid/link-token` | Bearer JWT + `write:connections`. | Validates mode/item_id; update mode resolves owned item (404 otherwise) and decrypts token server-side only. Link token returned without tokens/Plaid IDs. Rate limit added. |
| `POST /v1/plaid/exchange` | Bearer JWT + `write:connections`. | Public token length-bounded; exchanged access token encrypted immediately, never returned or logged; duplicate item returns 409 without revoking the existing stored Item. Rate limit added. |
| `GET /v1/plaid/items` | Bearer JWT + `read:spending`. | Lists only caller's items; exposes local UUID, institution name resolved on demand, status, timestamps. Never exposes `plaid_item_id`, ciphertext, or tokens. Institution lookups are now concurrent. |
| `DELETE /v1/plaid/items/{item_id}` | Bearer JWT + `write:connections`, owner-only lookup. | Cross-user or unknown UUID returns 404 before any Plaid call. Best-effort remote revoke; local delete and spending recompute/delete always run. Never reveals whether another user owns the ID. |
| `POST /v1/spending/refresh` | Bearer JWT + `write:spending`. | 10/hour per user, Plaid `/transactions/refresh` at most once/hour/item, timeout fallback keeps prior snapshots, only aggregates persisted. Safe warnings/codes; no raw data in logs/responses. `last_synced_at` now updated. |
| `GET /v1/spending/summary` | Bearer JWT + `read:spending`. | `months` constrained 1–12. Reads only caller's snapshots, returns category totals and months; no merchants/transactions/accounts. Cached 6h with invalidation on refresh/connect/disconnect/webhooks. |
| `GET /v1/spending/recurring` | Bearer JWT + `read:spending`. | Returns owner-only merchant names with `no-store`; stream IDs hashed; cached in memory ≤5 min; buckets nameless. Partial item failure is not cached. |
| `POST /v1/webhooks/plaid` | Plaid-signed ES256 JWT (no Auth0). | Verifies ES256 only, `kid` allowlist/shape, `iat` within 300s, raw-body SHA-256 with constant-time compare. New size limits prevent pre-verification resource abuse. Dedupe by body hash; failed processing now releases the claim for retry. Unknown/unrelated events acknowledged and recorded safely. |

### Cross-cutting controls checked

- **Auth0 verification**: RS256-only in Auth0 mode, JWKS cache with refresh throttle, issuer/audience/expiry checks with 30s leeway; HS256 test mode gated to `APP_ENV=test`. Only `sub`, scopes, issuer/audience, and timestamps are trusted; scope check precedes provisioning.
- **Object-level authorization**: every user-linked query filters by `user_id`; `ensure_owned` adds a second check and standardizes 404. Cross-user access tests pass for link-token update, disconnect, and spending reads.
- **Transport and browser surface**: CORS limited to configured origin, methods/headers allowlisted, `allow_credentials=False` (Bearer tokens are not ambient cookies, so no CSRF token flow is needed). Security headers include CSP, `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `no-store`/`no-cache`, and HSTS outside local/test. Swagger/OpenAPI disabled outside local/test.
- **Error handling**: single error envelope; unhandled errors return a generic 500 with request ID; validation errors do not echo inputs. `Retry-After` exposed to the SPA.
- **Secrets and logging**: AES-256-GCM with random 12-byte nonce, key version, AAD binding; token fields excluded from `repr`; Plaid errors mapped to four safe kinds; redaction covers Bearer tokens, Plaid token prefixes, secret assignments, formatted args, and exception/stack text. Plaid SDK and HTTP clients are quieted.
- **Privacy**: persistence contains only encrypted tokens, identifiers, statuses, timestamps, webhook hashes/types/status, and monthly category totals. No transaction rows, merchant names, locations, account numbers, balances, income, or PII columns exist. Phase 3 privacy tests still pass.

### What is not yet covered (later phases)

- Account deletion, audit events, advice endpoints, settings/feedback endpoints, and the SPA itself are planned for later phases and are not present yet.
- No CSRF surface exists while the SPA uses Bearer tokens without cookies; if cookie sessions are ever introduced, add CSRF protection.
- Live Auth0 and Plaid Sandbox verification still requires external credentials/tunnel; only mocked and Postgres-backed tests exist locally.

## 4. Authentication and authorization comparison

| Pattern / peer category | Typical approach | This project | Assessment |
| --- | --- | --- | --- |
| Auth0-backed multi-tenant SPA/API (Auth0 quickstarts and common SaaS APIs) | RS256 access token verified against JWKS; middleware checks `iss`/`aud`; often stores email/name during user sync; scopes enforced per route. | Same RS256/JWKS/issuer/audience/expiry model with leeway; scope enforcement happens before user provisioning; JIT user keyed only by `auth0_sub` with no profile/email storage; 401/403/503 distinction and `WWW-Authenticate`. | At or above typical sample quality; leaner PII footprint than most user-sync implementations. |
| Plaid sample integrations | Access tokens often stored in app DB (sometimes plaintext) or cloud secret store; webhooks verified with Plaid JWT/body hash; link token created server-side. | Application-level AES-256-GCM with per-row nonce, key version, AAD binding to user+item, rotation support; only institution ID stored (name resolved on demand); ES256 webhook verification, `iat` window, raw-body hash, replay dedupe; safe error abstraction. | Stronger at-rest token design than typical samples; remaining gaps are operational (live Sandbox validation, key re-encryption job). |
| Self-hosted finance managers (e.g., Actual Budget, Firefly III) | Often session login local to the app; single-household or admin-managed users; authorization frequently implicit in single-user deployments. | Stateless OIDC delegation to Auth0, per-user ownership checks on every query, explicit scopes for read/write/connections, 404 for non-owned resources, no local passwords or email storage. | Better multi-tenant isolation and credential handling; tradeoff is dependence on external IdP and no app-level session revocation beyond token expiry/IdP action. |
| Privacy-first budgeting tools | Often store transactions locally/by user for offline analytics and sync. | Never persists raw transactions/merchants; only monthly category aggregates and transient owner-only recurring merchant names; webhook bodies never stored/logged. | Stronger data-minimization posture than typical budgeting apps; tradeoff is recomputation from Plaid per refresh and no saved transaction history. |

**Authn/authz gaps compared with mature deployments**

- No Redis-backed shared limiter/cache: must run a single worker for now (documented plan constraint).
- No automated audit-event trail yet (planned with later phases).
- No account-deletion endpoint yet (planned; cascades are already modeled in migrations).
- IdP-side controls (MFA, breached-password detection, session lifetime) remain Auth0 tenant configuration; the API already enforces short-lived Bearer tokens and audience/scope.

## 5. Design and usability review

**Strengths**

- Consistent JSON error envelope with `code`, safe `message`, and `request_id`; validation errors avoid echoing sensitive input.
- Clear separation of connection errors (`already_connected`, `reauth_required`, `connection_error`, `rate_limited`, `unsupported_currency`) from auth errors, with `Retry-After` on 429.
- Summary responses expose `stale`, `warnings`, `computed_at`, and month buckets, giving the future SPA enough state to explain partial or outdated data.
- `no-store` on every API response and explicit owner-only recurring cache behavior fit the privacy product promise.
- Disconnect semantics are safe: local deletion and snapshot cleanup happen even if Plaid revocation is unavailable.

**Usability concerns / recommendations for Phase 6+**

- **Empty and partial states**: when a sync partially fails, the dashboard should clearly surface `stale=true` and the warning while indicating which connection needs attention; `GET /v1/plaid/items` now provides a useful `last_synced_at` signal.
- **Sync latency/cost**: every refresh re-fetches from an empty cursor (up to 50 pages × 500). The 6-hour cache and manual refresh limit mitigate this, but Phase 6 should prompt users before long refreshes and show the computed time.
- **12-month selector vs retention window**: `months` allows up to 12, while snapshots are computed/retained for the 180-day window by default. The UI should either cap the selector to the available window or raise the snapshot config deliberately.
- **Recurring review eligibility**: only `streaming` and `gaming` are marked `review_eligible`, matching the MVP plan even though seven categories are advice-eligible. The UI copy should not imply other recurring charges (e.g., gym) are subscription-review candidates.
- **Disconnect feedback**: remote revocation is best-effort and silent to the user. Consider a non-blocking notice if Plaid revocation fails while local cleanup succeeds.
- **Rate-limit feedback**: surface `Retry-After` as a countdown/cooldown message on refresh and connection actions rather than a generic error.
- **Institution names**: resolved from Plaid on every list call (now concurrent). If the list grows or Plaid latency matters, add a short-lived in-memory name cache (not persistent, since names are intentionally not stored).
- **Accessibility/localization** are not assessable yet because the frontend is still the Phase 0 placeholder; evaluate when the dashboard is built.

## 6. Changes made in this review pass

- Added `app/core/rate_limit.py` (`SlidingWindowRateLimiter`, shared 429 error helper).
- Added configurable per-user limits `PLAID_LINK_TOKEN_LIMIT_PER_HOUR=10` and `PLAID_EXCHANGE_LIMIT_PER_HOUR=10`; enforced in `PlaidService` before any Plaid call; test fixtures override the limiter for isolation.
- Added webhook body/header limits: `MAX_WEBHOOK_BODY_BYTES = 64 KiB` enforced via `Content-Length` check and streaming read in the route (413 `payload_too_large`), also enforced in the service; `MAX_VERIFICATION_HEADER_BYTES = 8 KiB` enforced in `WebhookVerifier` (401).
- Added `PlaidItemStore.mark_synced`; spending refresh updates `last_synced_at` only for items whose sync did not fail.
- Added `WebhookEventStore.release_webhook`; `PlaidWebhookService.process` releases a claimed event when processing/finalization raises so provider retries can succeed.
- Added concurrent institution-name resolution in `GET /v1/plaid/items`.
- Hardened logging redaction to cover formatted arguments and exception/stack text.
- Left duplicate-exchange cleanup as discard-only after documenting why `/item/remove` must not be called for an already-linked Item (it would revoke the existing connection).
- Added regression tests for all fixes and extended Postgres integration tests for `mark_synced` ownership and webhook claim release.

### Deferred / accepted decisions

- **Partial failure snapshot replacement**: failed items' prior totals are temporarily omitted while reachable items are refreshed; response is `stale=true` with a warning and cache marked dirty. Replacing with prior snapshots would show stale data for working items; per-item attribution would require schema changes. Revisit only if users report missing totals.
- **Retention purge**: add a scheduled job (or opportunistic cleanup) to delete webhook events older than 30 days and snapshots outside the configured 180-day window, with Postgres integration tests. Plan this with deployment prep.
- **Token re-encryption command**: add an operational script/CLI to re-encrypt rows under the current key version so old `TOKEN_ENCRYPTION_PREVIOUS_KEYS` entries can be retired.
- **Shared rate limiter/cache**: add Redis before running more than one worker/instance.

## 7. Verification

- `ruff format --check .` (83 files formatted) and `ruff check .` pass.
- `mypy app` passes (51 source files).
- `pytest` passes: **247 tests** (including Postgres integration tests when local Postgres is available).
- `bandit -q -r app` passes; `pip-audit` reports no known vulnerabilities.
- `alembic current` at `20261218_0004 (head)`; `alembic check` reports no new upgrade operations.
