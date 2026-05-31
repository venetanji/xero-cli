# Xero auth — OAuth2/PKCE, tokens, multi-tenant, and the wrong-org trap

## The OAuth2 model (Authorization Code + PKCE)

Xero uses standard OAuth2. This CLI uses the **Authorization Code flow with PKCE**:

1. **Authorize** — send the user to `https://login.xero.com/identity/connect/authorize`
   with `client_id`, `redirect_uri`, `scope`, `state`, and a PKCE
   `code_challenge` (S256 of a random `code_verifier`). `xero auth url` builds this and
   stashes `{state, code_verifier, redirect_uri, scope}` in `pending_auth.json`.
2. **Consent + org pick** — the user logs in and **chooses which organisation(s)** to
   grant. This screen is where wrong-org mistakes happen.
3. **Redirect** — Xero redirects to `redirect_uri?code=...&state=...`. The `redirect_uri`
   is typically a localhost URL with no listener, so the browser shows an error — that's
   fine; the `code` is in the address bar.
4. **Exchange** — `xero auth exchange '<url>'` POSTs the `code` + `code_verifier` +
   `client_secret` to `https://identity.xero.com/connect/token`, receiving
   `access_token` (~30 min) + `refresh_token` (long-lived, **rotates on every use**).

## Token lifecycle

| Token | Life | Notes |
|---|---|---|
| `access_token` | 30 min | Bearer on every API call. Auto-refreshed when <60s left. |
| `refresh_token` | up to 60 days | **Rotates on every refresh.** The old value survives a **30-minute grace window** (retry-if-save-failed), then dies. |
| `id_token` | 5 min | OIDC identity; unused for API calls. |
| auth `code` | 5 min | Single-use; exchange once. |

Stored fields (`tokens_path`): `access_token, refresh_token, obtained_at` (epoch int),
`expires_in, tenant_id, tenant_name, scope`.

**Consequence of rotation:** a *saved copy* of a refresh_token (a backup, a snapshot) is
worthless the moment the live client refreshes again — the saved value is already rotated
out and Xero answers `invalid_grant: Refresh token not found`. **You cannot restore a
connection from an old token backup.** Recovery is always a fresh `auth url` + `exchange`.

A dead refresh_token surfaces as a single actionable `XeroError`, not a traceback.

## Multi-tenant: one grant, N organisations

A single authorization can connect **multiple** organisations. `GET /connections`
(no tenant header) lists them; `?authEventId=<id>` filters to those connected in the current
auth flow. Every API call must send `Xero-tenant-id: <id>` to pick one. The CLI stores the
chosen `tenant_id` and prefers `expected_tenant_id` when selecting at exchange time.

- Uncertified apps are capped at **25 tenant connections** (lifted on partner certification).
- A connection whose `createdDateUtc` ≠ `updatedDateUtc` was disconnected and reconnected.
- `DELETE /connections/{connectionId}` removes **one** tenant without revoking the token.
- `POST https://identity.xero.com/connect/revocation` (body `token=<refresh_token>`; PKCE
  apps use `Authorization: Basic base64(client_id + ":")`) returns 200 empty and removes
  **all** of that user's tenant connections — full re-auth needed afterwards.
- Non-tenanted scopes (`app.connections`) and the `DELETE /connections` housekeeping use the
  **client_credentials** grant, usable when no user token is held.

## ⚠️ The wrong-org trap (why `assert_tenant` exists)

The expensive, silent failure: you authorize and the grant connects to the **wrong**
organisation — most often a freshly-created **TRIAL** org — instead of the real company
file. Symptoms:

- Auth "works" (200s, quota headers, broad scopes) **but every record 404s** or returns
  empty, because the data lives in a different tenant.
- A scheduled download silently burns daily quota 404-ing forever.

Defenses this tool bakes in:

- `config.json` pins `expected_tenant_id` (+ name).
- `XeroClient.assert_tenant()` raises unless the live tenant matches — **all `get`/`report`/`pdf`
  reads call it.** `--force` bypasses (rare).
- `xero auth status` cross-checks `/connections` vs expected **and** flags
  `Class == "TRIAL"`, returning a non-zero exit so cron/monitoring can alarm.

**Always run `xero auth status` after any re-auth and before trusting a batch run.**

## Scope regime (post-2026-03 granular scopes)

Xero split the broad `accounting.transactions` / `accounting.reports.read` into granular
per-type scopes. **New apps must request the granular scopes explicitly** — requesting a
broad scope returns `invalid_scope` (HTTP 500 at the authorize step), it is **not** silently
downgraded. Use the per-type set: `accounting.invoices[.read]`,
`accounting.payments[.read]`, `accounting.banktransactions[.read]`,
`accounting.manualjournals[.read]`, and per-report `accounting.reports.<name>.read`
(balancesheet, profitandloss, trialbalance, banksummary, executivesummary, budgetsummary,
aged, taxreports, tenninetynine). `scripts/xero`'s `DEFAULT_SCOPE` carries a proven set.
Permanently **unavailable** to new apps:

- `accounting.journals.read` → `/Journals` (the underlying GL) — inaccessible.
- `accounting.reports.bankstatement.read` → `/Reports/BankStatement` — inaccessible.

When a job needs the GL or a bank-statement report, document the gap and use alternative
procedures rather than assuming the scope can be obtained.

**Scopes are additive.** Each OAuth flow *adds* new scopes to those previously consented;
you cannot *remove* a scope from a live token — the only way to shrink is to revoke and
re-authorize. `offline_access` is required to receive a refresh_token at all. Web/PKCE apps
have been granular-only since March 2026; apps still on broad scopes may keep them until
**September 2027**, after which broad scopes sunset.

Authoritative reference: <https://developer.xero.com/documentation/guides/oauth2/scopes/>

**Third-party bank evidence (advanced):** the Finance API (`finance.bankstatementsplus.read`,
`finance.statements.read`, `finance.cashvalidation.read`) and Bank Feeds (`bankfeeds`) expose
bank statements + reconciliation data, but require Xero **partner certification + a security
self-assessment** — not freely grantable. Relevant where an audit needs independent bank
confirmation.
