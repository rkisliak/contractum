# identity (package `dc_identity`, workspace member `dc-identity`)

Local IdP, folder hierarchy, platform settings and the policy decision point (PDP) for the whole
platform.

## What this module owns

- Local accounts: bootstrap admin, password login, password rotation, opaque rotating refresh
  tokens with reuse detection, per-account and per-IP login backoff, and the browser session
  cookie.
- The RS256 access tokens it issues and `/.well-known/jwks.json`. The claim set is locked to
  `iss, sub, aud, iat, nbf, exp, jti, ptype, scope, name`; authority never travels in a token.
- The folder tree (ROOT → Organization → Project → Team; `ltree` path) and its audit trail.
- Users, role grants on folders (inherited down the tree, bounded by the grant ceiling), local
  groups with guarded membership, the block-inheritance flag on Organization and Team folders,
  and the effective-access view of a folder.
- The authorization decision API every service calls (`/internal/v1/authz/*`).
- Entra and machine identities: the `PrincipalGate`, the Microsoft Graph directory port,
  registrations of Entra groups, users and service principals, personal access tokens (optionally
  read-only), service accounts with at most two keys, and deactivation and reactivation.
- The contracts notifier service account (see "Contracts notifier" in the identity-auth skill).
- Platform settings (`/api/v1/identity/settings`), including the outgoing mail setup and its
  sealed secrets.
- Database `identity` (role `identity`), version table `alembic_version_identity`.

## What it must never import

Services import only the `dc_*` libraries (`dc_core`, `dc_auth`, `dc_odcs`). This module must not
import `dc_contracts`, `dc_validation`, `dc_audit` or `dc_mail`, and the `dc_*` libraries never
import any service. `uv run lint-imports` (part of `scripts/ci.sh`) enforces both directions.
Identity depends on `dc-odcs` only for the depth-capped `load_json` of the settings import.

## Key files and entry points

### App and routes

- `src/dc_identity/main.py`: `create_identity_app`
  (`uvicorn --factory dc_identity.main:create_identity_app`).
- `api/auth.py` (login, refresh, logout, password, the public `GET /auth/policy`),
  `api/folders.py` (including block inheritance and effective access), `api/users.py`,
  `api/grants.py`, `api/groups.py`, `api/credentials.py` (PATs), `api/service_accounts.py`
  (accounts and keys), `api/sessions.py`, `api/me.py`, `api/principals.py`, `api/settings.py`,
  `api/mail_settings.py`, `api/wellknown.py`, all under `src/dc_identity/`.
- `api/entra.py`: Entra group, user and service-principal registration and deactivation, plus:
  - `GET /entra/directory/search`: the same gate as registration, `search` on the directory port.
  - `GET /entra/groups/{registration_id}/members`: `entra:read` at the owner, `group_members` on
    the directory port over Graph `transitiveMembers`, cached 30 s, never stored.
- `internal_api.py`: the PDP wire API: `/internal/v1/authz/check`,
  `/internal/v1/authz/accessible-folders`, `/internal/v1/authz/grantees` (the caller's own,
  local-group and Entra-group identities), `/internal/v1/authz/members/check` (may these groups
  and service accounts be linked at a folder; the grant rules as one boolean each),
  `/internal/v1/authz/principal`, `/internal/v1/authz/principals/resolve` (existence only),
  `/internal/v1/authz/principals/lookup` (typed ids for owner fields, found only: a name that
  matches two principals, an unknown one and a deactivated one are absent; same gate, caps and
  throttle as resolve) and `/internal/v1/authz/principals/known` (which typed owner ids name an
  active user, an existing local group or an active Entra group registration; same gate, caps and
  throttle). `accessible-folders` with `include_ancestors` also answers
  `ancestor_ids`, the folders above the scope from the folder tree (`access.scope_ancestors`, one
  statement, equal to `dc_auth.oracle.scope_ancestors`); without the flag the field is left out.
- `migrate.py` and `migrations/`: `python -m dc_identity.migrate upgrade head`.

### Authorization

- `authz.py`: `LocalAuthorizer`, the decision point over `dc_auth.roles`. A denied target is 404
  unless `visible_via` is held, then 403. Principal-level lists are ALLOW and answer an empty
  page, never 403. Authority comes only from the `role_assignments` and `group_members` tables.
  It also holds the narrowing shared with `/me` (`narrow_read_only`, `capabilities_for`,
  `global_permissions_for`, `folder_capabilities`), so the capability answer equals the decision.
- `access.py` (effective roles over the `ltree` chain with block cuts, visible folders),
  `guards.py` (`lock_authz_writes`, level binding, ceiling, `grantable_roles`, self-grant, last
  Global admin), `users.py`, `grants.py`, `groups.py`.
- `denials.py`: `DenialRecorder`. `LocalAuthorizer.check` writes one `authz` / `check.denied`
  outbox row (subject `audit.identity.authz.check.denied`, audit category `denial`) for every
  outcome that is not ALLOW, committed before the answer leaves identity. A row that cannot be
  written turns the check into 503.
  - The flat `detail` (`permission`, `outcome`, `service`, `route`) lives in the `outbox.detail`
    JSONB column (migration `0009_outbox_detail`, identity's outbox only).
  - `request_id` is the caller's own `X-Request-ID`, forwarded by `RemoteAuthorizer` with the
    asking `service` and route template (`dc_auth.authz_wire.CheckContext`).
  - Full rules: "Denial recording" in the identity-auth skill.
- `gate.py` (`PrincipalGate`: liveness and Entra admission before every decision),
  `directory/` (the directory port, the Graph client `graph.py`, the TTL cache `cache.py` and the
  test fake), `entra.py` (registration services plus just-in-time `entra_users` and
  service-principal rows), `principal_ids.py` (the one parser of `local:`, `entra:` and `sa:`
  ids), `credentials.py` (PAT and key issue, hash, resolve and batched `last_used_at`),
  `service_accounts.py` (owned `sa:` principals), `deactivation.py` (the revoking cascades and
  the `sessions_valid_after` reactivation cutoff), `principal_resolve.py` (`resolve_principals`,
  `lookup_principals` and `known_principals`).

### Sign-in, tokens and sessions

- `bootstrap.py` (idempotent ROOT, first admin and notifier), `sessions.py`, `tokens.py`,
  `passwords.py`, `password_policy.py`, `throttle.py`, `models.py`.
- `keys.py` (`SigningKeys`): dev-init and `create-secrets.sh` make RSA-3072 keys. The loader floor
  stays 2048, so a deployed key keeps working, and identity then logs
  `signing_key_below_recommended_size` at start. `DC_JWT_PREVIOUS_PUBLIC_KEY_FILE` keeps the old
  public key in the JWKS during a rotation.
- Browser session cookie (`api/auth.py`): opt-in `X-Token-Delivery: cookie` delivers the refresh
  token as the HttpOnly `__Secure-dc_refresh` cookie. Cross-site use is refused inside identity
  (`csrf-check-failed`). Clients that do not send the header keep the body form. Rules: the
  identity-auth skill, "Browser session cookie".
- `security_policy.py` merges the stored `security` section over the `IdentitySettings` env
  values into one frozen `SecurityPolicy` per request (`request_policy`):
  - Sign-in methods: local is on unless stored off, and forced on by
    `DC_SIGNIN_LOCAL_FORCE_ENABLED`. Microsoft needs a configured Entra issuer and is never turned
    on by a setting.
  - Credential ceiling, idle timeout (`DC_REFRESH_TOKEN_TTL_S`), session length
    (`DC_SESSION_MAX_S`, default 7 days), lockout thresholds and `PasswordRules`.
  - `max_active_tokens` (`DC_MAX_ACTIVE_TOKENS`, default 10, stored 1 to 1000) bounds the live PATs
    of each owner and each service account's keys (409 `token-limit-reached`). `GET /pats` adds
    `active_count` and `max_active`.
  - `check_signin_change` is the one lockout function (`PUT security` and import, dry run
    included): both methods off is 422; the actor's own method, local off without an Entra Global
    admin, or Microsoft off without a local one is 409. All are `signin-lockout-risk`, with no
    event.
  - Login and refresh answer 403 `sign-in-method-disabled` first, before the throttle, counting no
    failure. `gate.py` refuses an Entra user JWT with the same 403 when Microsoft is off
    (recorded as `gate_refused`; service principals, PATs and keys are unaffected).
  - `throttle.py` takes the policy (window at least twice the longest lock).
    `credentials.check_expiry(max_days=)` caps token lifetimes.
    `password_policy.check_password(rules=)` applies to new passwords only, never at login.
- Sessions: a session is a refresh-token family. `refresh_tokens` stores `session_started_at`
  (migration `0012`; a rotation after `session_max_s` is the plain expired-token 401),
  `client_summary` (a fixed-vocabulary summary of the User-Agent, at most 64 characters) and
  `access_jti` (migration `0013_refresh_session_client`). The cookie `Max-Age` is the idle
  timeout or the rest of the session.
  - Self-service: `GET /api/v1/identity/me/sessions` (`me:read`), `DELETE /me/sessions/{id}` and
    `POST /me/sessions/revoke-others` (`me:update`, interactive only).
  - Global admin, local users only: `GET /users/{id}/sessions` (`user:read`),
    `DELETE /users/{id}/sessions/{session_id}` and `POST /users/{id}/sessions/revoke-all`
    (`user:deactivate`, interactive only).
  - One `session.revoked` or `user.sessions_revoked` event per effective change (never a token,
    hash, jti or User-Agent), none for a no-op. 409 `current-session-unknown` when the caller's
    session cannot be identified. A revocation takes effect at the next refresh.
  - `security.max_sessions_per_user` (`DC_MAX_SESSIONS_PER_USER`, default 5, 1 to 100) ends the
    oldest sessions at password sign-in (`sessions.enforce_session_limit`, one
    `user.sessions_evicted` event). The Compose stack sets 100, because API seeding and parallel
    Playwright workers sign the same users in many times.

### Users, folders and self-description

- Users: `POST|GET /users` (created with no access). `PATCH /users/{id}` changes a local user's
  display name (`user:update`, Global admin only).
- `api/me.py`: `GET /api/v1/identity/me` (who the caller is, groups, readable assignments, global
  permissions, own `email`) and `GET /api/v1/identity/me/capabilities?folder_id=` (roles,
  PDP-equal permissions, `inheritance_blocked`, `grantable_roles`). Gated by `me:read`; an
  unreadable folder is the uniform recorded 404. The UI never decides access, and every write
  checks again.
  - `PATCH /api/v1/identity/me` (`me:update`, interactive only) renames the caller (one audited
    `user.display_name_changed`; an Entra principal gets 409 `display-name-managed-externally`).
  - `PUT /api/v1/identity/me/email` (`me:update`, no password) sets or clears the caller's own
    email, used for the mail test email (`users.change_email`: one `user.updated` event with
    `email_set`, never the address). Entra and service accounts get 409
    `email-managed-externally`.
  - `text.py` holds the shared `DisplayName` (1 to 200 characters under the `dc_core.names`
    rule). Group, service-account, PAT and key names also follow `dc_core.names`.
- `api/principals.py`: `POST /api/v1/identity/principals/names` turns at most 100 principal ids
  (`local:`, `sa:`, `entra:`) into display names for any non-restricted principal
  (`principal:read-names`). Only the display name leaves identity, and unknown ids are absent. The
  UI's `PrincipalName` batches every id on a screen into one call.
- Folder deletion: folders are never moved or renamed by slug, but a Global admin
  (`folder:delete`) deletes an empty one, never ROOT: `DELETE /api/v1/identity/folders/{id}` and
  `GET .../deletion-check`.
  - Only live things block: subfolders, owned groups, service accounts and Entra registrations
    here; live contracts, templates, live cards, glossary terms (`glossary_terms`: proposed,
    approved or deprecated) and mandatory rule sets in the other services. Soft-deleted contracts,
    archived cards, never-approved terms (`glossary_terms_withdrawn`: only ever rejected or
    withdrawn), an Organization's abbreviation list (`glossary_abbreviations`, never a blocker)
    and unused rule sets are purged with the folder.
  - `_CONTRACTS_USAGE_KEYS` and `_CONTRACTS_PURGE_KEYS` are strict: an answer without a key is a
    503. A new key on the contracts side therefore needs identity and contracts upgraded together,
    in one Helm release. `BLOCKER_KINDS` and `PURGE_KINDS` match the `Literal` kinds of
    `api/folders.py` and the labels in `ui/src/features/folders/copy.ts`.
  - `folder_usage.py`: `FolderUsagePort`, `HttpFolderUsage` (the caller's own bearer to
    contracts' and validation's internal `.../folders/{id}/usage` and `.../purge` routes) and
    `folder_usage_hook` (`app.state.folder_usage`; tests inject a fake through
    `create_identity_app(folder_usage=...)`). Any doubt from contracts or validation is a 503,
    and nothing is deleted. Settings `DC_CONTRACTS_URL`, `DC_VALIDATION_URL`,
    `DC_FOLDER_USAGE_TIMEOUT_S` (5).
  - `folders.collect_blockers` is the one blocker source for the check and the DELETE.
    `folders.delete_folder` takes `lock_authz_writes`, locks the folder, checks `folder:delete`
    again, removes the grants and writes one `folder.deleted` event. Migration
    `0010_folder_delete_guard` limits the delete-refusing trigger to ROOT.

### Platform settings

- `platform_settings.py`: the store over table `platform_setting` (migration `0011`). One row per
  section holds only stored overrides; a missing field means the owning service's Helm or env
  value. `SettingsStore` caches for 5 s and is cleared on local writes. Functions:
  `validate_section`, `diff`, `update_section`, `plan_import`, `apply_import`.
- `api/settings.py` under `/api/v1/identity/settings`: `GET ""`, `PUT /{section}` with `If-Match`
  `"<section>-r<rev>"`, `/public`, `/export`, `POST /import?dry_run=`, `/entra/overview`,
  `POST /entra/test`, `/about`, and `POST /notifications/preview` (`settings:read`, a shared
  renderer over a fixed sample, not audited). The internal
  `GET /internal/v1/settings/runtime?sections=` serves `RUNTIME_SECTIONS` only.
- Permissions: `settings:read` and `settings:write` are ROOT permissions held by the Global admin
  only (write is interactive only; a refused caller is 403, never 404). `settings:read-public` and
  `settings:read-runtime` are principal-level reads.
- One `settings.updated` or `settings.imported` outbox event per effective write (`before` and
  `after` are `{"<section>": {<stored overrides>}}`, ROOT scope); a no-op writes none.
- The Entra overview and the secret expiry are view only. The Graph port has `check_connection`
  and `application_secret_expiries`; only `endDateTime` leaves `graph.py`, never a hint.
- `DC_AUDIT_URL` and `DC_MAIL_URL` (defaults match the Compose and Helm Service names) feed About.
  Section defaults come from the services' About answers (`service_defaults`): contracts and mail
  for `notifications`, and validation, contracts and audit for governance and platform, with a
  built-in fallback.
- `/settings/public` carries `default_odcs_api_version`, `require_lifecycle_reason`,
  `credential_max_ttl_days` and `password_rules`.
- The `notifications` section is read at runtime by contracts and mail. Its
  `webhook_allowed_hosts` is mandatory: an empty list allows no host
  (`dc_core.platform_settings.webhook_host_allowed`).
- Webhook allow-list seed: `platform_settings.seed_webhook_hosts` backs the internal
  `POST /internal/v1/settings/webhook-hosts/seed` (`settings:seed-webhook-hosts`, held by the
  `notifier` role and the Global admin). Contracts calls it at start-up.
  - One transaction under the settings lock inserts the marker row `webhook_hosts` of table
    `platform_setting_seed` (migration `0014_settings_seed`). A conflict is a no-op
    `{seeded: false}`, so a host an admin removes is never put back.
  - A non-empty stored list is kept. Otherwise the valid hosts are stored (`check_host_pattern`,
    deduplicated and sorted; invalid ones and the overflow past 100 are counted as `skipped`) with
    one `settings.webhook_hosts_seeded` event. Hosts are never echoed.
- A new section: register the model in `dc_core.platform_settings.SECTIONS` (and in
  `RUNTIME_SECTIONS` if another service reads it); the routes, export and UI tabs follow.

### Outgoing mail setup

Files: `mail_settings.py`, `secret_store.py`, `mail_destination.py`, `mail_state.py`,
`mail_test.py`, `stepup.py`, `api/mail_settings.py`; migrations `0015_mail_secrets` and
`0016_mail_step_up`.

- Routes: `PUT` and `DELETE /api/v1/identity/settings/mail` (`settings:write`, `If-Match`
  `"mail-r<rev>"`, registered before `settings_router`), and the internal
  `GET /internal/v1/settings/mail` (`mail:send`; the active provider's destination and sealed
  secret; `If-None-Match` answers 304; always a fresh database read). Only these routes write the
  `mail` section and its secrets.
- **Identity seals but never decrypts.** A secret is sealed with the mail service's public key
  (`dc_core.secret_box`, RSA-OAEP bound to slot, key id and destination) and stored only as an
  envelope in `platform_secret`, never in `platform_setting` and never in an event.
  `secret_store.SecretSealer` loads the key from `DC_MAIL_SECRET_PUBLIC_KEY_FILE` on first use. A
  missing file, a weak key or a file holding private key material is 503
  `secret-store-unavailable` for a save with a secret, and never stops identity starting.
- `save_mail` checks in a fixed order under the settings lock:
  1. `If-Match`.
  2. The mail service's facts from its About (`service_defaults`, then `mail_facts`, passed in by
     the route). No facts is 503 `service-unavailable` and nothing is written; mode `helm` is 409
     `settings-managed-by-helm`; Mailpit mode still saves.
  3. The values. A changed SMTP host or port is checked by `mail_destination.py` with
     `dc_core.mail`'s guards and mail's allow-lists (fixed 422 messages, one lookup bound
     `LOOKUP_TIMEOUT_S`).
  4. The secret rules. A destination change (provider, host, port, TLS mode, user name, tenant,
     client id or mailbox), or an active provider with no stored secret, must carry that
     provider's secret, else 422 `mail-secret-required` at `/secrets/<slot>`. A secret for the
     other provider is 422.
  5. The sealing key: 503 `secret-store-unavailable` when its id is not in the facts' `key_ids`.
  6. The confirmation (`_confirm_change`) of a destination change or an entered secret: a local
     admin's own password through the login throttle, or an Entra admin's `step_up_grant` (403
     `step-up-required`, `step-up-invalid` or `step-up-unavailable`, never 401).
- Microsoft re-authentication (`stepup.py`, table `mail_step_up`, SHA-256 digests only):
  `POST .../settings/mail/step-up/start` gives an Entra admin a 5-minute single-use nonce.
  `POST .../settings/mail/step-up` verifies the ID token (RS256 with the Entra issuer's keys
  through `TokenVerifier.signing_key`; `iss`, `aud`, `tid`, own `oid`, nonce, a mandatory fresh
  `auth_time`, no `scp`) and gives a 10-minute single-use grant. `consume_grant` spends it with one
  atomic `UPDATE` in the save's own transaction. Settings `DC_MAIL_STEP_UP_AUDIENCES` (Helm renders
  it from `ui.entra.clientId`) and `DC_MAIL_STEP_UP_MAX_AUTH_AGE_S`.
- A save stores the new setup and deletes the other method's secret row (its non-secret fields
  stay). One `settings.updated` event records the non-secret values, per secret
  `{set, generation}`, and `after.mail_secret_changes` (`set`, `replaced` or `cleared` per changed
  slot; none for a no-op, `{}` for an expiry-only edit).
- `DELETE` (`reset_mail`) needs no password and no facts, works under Helm management and records
  the cleared slots; an empty section is a no-op with no event. Both routes answer the mail
  section as `IdentitySettingsSectionOut` (built by `api.settings.section_out`) with the new
  `ETag`, and never repeat a secret.
- Test email: `mail_test.py` owns `POST /api/v1/identity/settings/mail/test` (`settings:write`,
  empty body, `extra="forbid"`).
  - `resolve_recipient` takes the address from the acting principal only: a local user's
    `users.email`, or an Entra user's `username_hint` when `MailSendIn` accepts it. Otherwise 409
    `mail-test-no-address` or `mail-test-address-unusable`.
  - `MailTestLimiter`: 5 per 10 minutes per principal, 30 per hour per process, 429
    `too-many-attempts`.
  - `ask_mail_service` (the caller's own bearer, fixed subject and body,
    `DC_MAIL_TEST_TIMEOUT_S`) reduces the answer to a closed outcome (a `MAIL_FAILURE_CODES` value
    or `mail-unreachable`, never server text). `run_mail_test` stores the last test and writes one
    `settings.mail_test` event with the outcome only. `sent_to` is returned only for `accepted`.
- Send status: the internal `POST /internal/v1/settings/mail/status` (`mail:report-status`, 204,
  body `MailStatusIn`) records the mail service's last send through `record_send_status` behind
  `SendStatusThrottle` (one write per outcome change or per minute). It is not audited. Table
  `mail_status` holds one row of result codes and times; its model is exempt from the audit check
  at commit, and the last test is written together with its own event.
- The `mail` section is in `SECTIONS` and `SECTION_ORDER` (after `notifications`), never in
  `RUNTIME_SECTIONS`. `update_section` refuses it (409 `settings-dedicated-route`). An import
  refuses a mail section that changes the provider or a bound field (422
  `settings-import-invalid`, pointer under `/sections/mail`); only `graph.secret_expires_at` may
  change, and no import touches `platform_secret`.
- `mail_state.py` builds the write-only state `GET /settings` adds to the mail section
  (`IdentityMailStateOut`): source (Helm, admin, default), active method, Mailpit evaluation,
  active server, each secret as `set`, `not-set` or `unreadable` (an envelope whose key id the
  mail service does not list), the last test and send, and the Graph secret `expiry_level` (days
  from identity's UTC date). The mail service's side comes from `setting_defaults["mail"]` of its
  About (`mail_facts`); no answer or a malformed one counts as unreachable.

## Tests

- Unit (no Docker): `uv run pytest -m unit identity`
- Integration (needs Docker, real Postgres 18): `uv run pytest -m integration identity`
- Route policy walker: `identity/tests/unit/test_route_policies.py`.
- Platform settings: `identity/tests/integration/test_platform_settings.py` and
  `identity/tests/unit/test_graph_settings_probes.py` (respx).
- Mail setup, all under `identity/tests/`:
  - `integration/test_mail_settings.py`. The `mail_keypair` and `mail_about` fixtures in
    `conftest.py` stand in for the mail service: a generated key pair and a respx About answering
    the facts a test sets.
  - `integration/test_mail_test.py` (the test email and the status write-back, mail as a respx
    stand-in) and `unit/test_mail_test_helpers.py`.
  - `integration/test_mail_stepup.py` (the Microsoft re-authentication, ID tokens minted by
    `FakeIssuer`).
  - `integration/test_mail_save_guard.py` (the save-time host and port check; the `mail_dns`
    fixture keeps every name lookup off the network).
  - `integration/test_mail_canary.py`: a planted SMTP password and Graph secret must reach no
    identity body, header, ETag, outbox row, log line or table column, in text, hex or base64.
  - `unit/test_mail_secret_store.py`.
- Folder delete: `identity/tests/integration/test_folder_delete.py` (fake usage port),
  `identity/tests/unit/test_folder_usage_client.py` (respx), and the whole chain in
  `contracts/tests/integration/test_folder_usage.py`.
- Denial recording: `identity/tests/integration/test_denial_recording.py`. On the running stack:
  - `bash scripts/e2e.sh tests/e2e/test_phase7_denial_guarantee.py`: exactly one record per
    denied check, across a NATS outage and an identity restart.
  - `tests/e2e/test_phase7_authz_load.py`: a load profile at concurrency 25, sized to one identity
    worker. It is marked `performance` and runs only with `DC_PERFORMANCE=1`, because Docker on
    development hardware cannot hold its budgets.
- Whole repo gate: `bash scripts/ci.sh`.

## Platform rules that apply here

- Every route is declared with `require(...)` or `public()` on a `PolicyRouter` and listed in the
  walker test (`ALLOWED_PUBLIC` for public ones). A route with neither fails at import time.
- Every authz-mutating write (grants, revokes, group changes, block flags) takes
  `guards.lock_authz_writes` first.
- One `uow.audit(...)` per business write. Snapshots come only from the model's
  `__audit_fields__` allow-list, so secrets (hashes, tokens) never reach an event.
- Errors are RFC 9457 `application/problem+json` with `urn:dc:problem:<slug>` types listed in
  `docs/user/api-guide.md` ("Problem details").
- This module has its own migrations and version table; never touch another service's database.
- No security control lives only in the gateway: identity throttles logins itself.

## Skills

- `.claude/skills/identity-auth/SKILL.md`: bootstrap flow, notifier, cookie, token claims, PDP
  rules, escalation guards, denial recording, sessions.
- Repo-level skills (run-stack, add-route, add-migration, keep-docs-current, security-first)
  live in the root `.claude/skills/`.
