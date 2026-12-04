---
name: identity-auth
description: Work on identity's login, token and authorization code (bootstrap admin, locked token claims, PDP rules) without ever reading authority from a token.
---

# identity-auth

Use when changing `identity/src/dc_identity/{bootstrap,sessions,tokens,authz,access,guards,users,grants,groups,throttle,gate,principal_ids,entra,credentials,service_accounts,deactivation,denials,principal_resolve}.py`,
`identity/src/dc_identity/directory/`, or the auth, user, grant, group, Entra, PAT,
service-account, deactivation and `/me` routes.

## Sign-in and tokens

1. **Bootstrap flow.** On first start, `bootstrap_hook` (lifespan) creates ROOT, the `admin` user
   and the `global_admin` role assignment at ROOT under an advisory lock, and emits one
   `system.bootstrapped` event.
   - It reads `/run/secrets/bootstrap_admin_secret` (at least 32 characters). The value is never
     logged or audited.
   - Logging in with that secret yields a restricted session: scope `password:rotate`, no
     refresh token.
   - The only call a restricted session may make is `POST /api/v1/identity/auth/password`. Every
     `require(...)` route refuses a restricted principal with `password-rotation-required`,
     unless it passes `allow_restricted=True`.
2. **Contracts notifier** (`ensure_notifier`). After `ensure_bootstrap`, the same hook provisions
   the identity of the contracts delivery worker.
   - Input: `/run/secrets/notifier_credential` (`notifier_credential_file`), one line
     `<16 hex public id>:<64 hex SHA-256 of the secret>`. Identity never sees the plaintext.
   - It creates the ROOT-owned service account `contracts-notifier`, one key (name `bootstrap`)
     with that public id and hash, and a ROOT grant of role `notifier`. The role holds exactly
     `mail:send`, `mail:report-status` (the mail service's write-back of the last send result)
     and `settings:seed-webhook-hosts` (the one-time webhook allow-list seed). It is bound to
     ROOT and grantable only by a Global admin.
   - All of it runs under the bootstrap advisory lock. One `system.notifier_provisioned` event
     (ids only, never the public id, hash or secret) is written when anything changed, none on a
     restart that changes nothing.
   - A missing, unreadable or malformed file never stops identity: it logs
     `notifier_credential_unavailable` with the reason only.
   - Rotation is a new file plus a restart: the new key is inserted and the previous `bootstrap`
     key revoked in the same unit. A public id owned by another credential logs
     `notifier_credential_conflict` and changes nothing. An inactive account logs
     `notifier_account_inactive` and is never reactivated.
   - Renewal: at every start, and then every `notifier_renewal_interval_s` (default 3600, task
     `notifier-key-renewal` in `bootstrap_hook`), identity renews the key in place (same row and
     public id, `expires_at = now() + notifier_key_lifetime_days`) when it has expired or expires
     within `credential_expiry_warning_days`. It logs `notifier_credential_renewed` with reason
     `expired` or `expiring` and lists `renewed_credential_id` in the event.
   - A key that lapses anyway (a failing renewal logs `notifier_renewal_failed`) shows as
     `mail-http-401` on email deliveries and as an expiring key in the service-account key list.
   - A revoked key is never revived: identity logs `notifier_credential_revoked` and changes
     nothing. Write a new pair (for dev-init, delete the canonical `notifier_public_id` and
     `notifier_secret` so they regenerate), then restart identity and contracts.
3. **Browser session cookie** (`api/auth.py`). Cookie delivery is opt-in.
   - `X-Token-Delivery: cookie` on login or refresh sets `__Secure-dc_refresh` (HttpOnly,
     Secure, `SameSite=Strict`, `Path=/api/v1/identity/auth`, `Max-Age` = `refresh_token_ttl_s`,
     set again on every rotation) and drops `refresh_token` from the body.
   - Clients without the header keep the body form on login, refresh and logout and never get a
     `Set-Cookie`.
   - Refresh and logout take the token from the body or, when the body has none, from the
     cookie. Both together is 422 `validation-error`. No token on refresh is 401
     `invalid-credentials`.
   - Every refresh 401 on the cookie path (and the no-token 401) carries a `Set-Cookie` that
     expires the cookie. Logout is always 204 and clears it on the cookie path.
   - CSRF lives here, not in the gateway. A token read from the cookie needs the header, and any
     request with the header (login included) needs `Sec-Fetch-Site` absent, `same-origin` or
     `none`. Otherwise the answer is 403 `csrf-check-failed`.
   - Rotation, reuse detection and family revocation are the same `sessions.py` code for both
     sources. A restricted bootstrap login never gets a refresh token or a cookie.
   - Never log or echo the cookie value. The contract is declared in OpenAPI
     (`identity/tests/unit/test_auth_openapi.py`) and tested branch by branch in
     `identity/tests/integration/test_login_cookie.py`.
4. **Password rotation** is one audited write (`user.password_rotated`) that revokes all
   sessions. Policy lives in `password_policy.py` (length, deny-list `data/common_passwords.txt`);
   hashing is Argon2id in `passwords.py`.
5. **Token claims are locked** to `iss, sub, aud, iat, nbf, exp, jti, ptype, scope, name`
   (`tokens.issue_access_token`). Never add `roles`, `groups` or permissions to a token. The
   verifiers in `dc_auth.verify` never read them either. The Compose mock IdP deliberately mints
   `roles: ["global_admin"]` to prove they grant nothing.

## Decisions

1. **Never read authority from claims.** Decisions come from `LocalAuthorizer` (`authz.py`) over
   the `role_assignments` and `group_members` tables, mapped through `dc_auth.roles`.
   - `access.effective_roles` collects the roles a principal holds at a folder from grants on the
     folder and its `ltree` ancestors: held directly, through local groups, or through the Entra
     groups the gate resolved from Graph (`ResolvedPrincipal.entra_groups`, fed into
     `Grantees.entra_groups`).
   - A block-inheritance flag cuts grants held strictly above the deepest blocked folder on the
     path. Grants at the blocked folder or below keep applying, and `global_admin` is exempt.
   - `dc_auth.oracle` is the literal reference the SQL is proven equal to.
   - A denial is `NOT_FOUND` (404) unless the permission's `visible_via` is held at the target;
     then it is `FORBIDDEN` (403). For contract and template reads, the read permission is its
     own `visible_via`, so a denied read is always 404.
   - Principal-level list permissions (`folder:list`, `contract:list`, `template:list`,
     `group:list`, `entra:list`, `service-account:list`, `pat:list`) are ALLOW for any
     non-restricted principal. The handler trims by scope, so a caller with no access gets an
     empty page, not a 403.
   - The principal-level `me:update` is a write (a read-only PAT is refused) and interactive-only,
     like `pat:manage`.
   - Root permissions are evaluated at ROOT: `user:create`, `user:read`, `user:update`,
     `user:deactivate`, `pat:read-all`, `pat:revoke-any`, `audit:read`, `mail:send`,
     `mail:report-status`, `settings:seed-webhook-hosts`, `settings:read` and `settings:write`
     (the `"root"` specs in `dc_auth.roles`). `folder:set-block` is evaluated on the parent
     folder.
   - `password:rotate` is ALLOW only for a local principal authenticated with an interactive JWT
     (`via == "jwt"`), never for a PAT, key or Entra principal. `authz:check` is ALLOW for any
     non-restricted principal.
   - Every check is live (no decision cache), and an unknown permission string is `FORBIDDEN`,
     even for a Global admin.
2. **Escalation guards** (`guards.py`). `grants.py`, `groups.py` and `folders.py` call them in
   this order:
   1. `lock_authz_writes`: one transaction-scoped advisory lock, so a block-flag write cannot
      interleave with a grant write.
   2. `reject_archived`: 409 `folder-archived`.
   3. Level binding: `role-level-mismatch`.
   4. The grant ceiling, checked against the actor's effective roles at the target folder:
      `grant-ceiling-exceeded`. Revoking follows the same ceiling. Adding a group member counts
      as granting every role the group holds, so the ceiling is checked per (role, folder) pair
      (`check_group_change`).
   5. No self-grant, directly or through a group: `self-grant-forbidden`.
   6. The last direct Global admin cannot be removed: `last-global-admin`.

   Grantees are users (`local:` or `entra:<tid>:<oid>`), local groups, Entra groups and service
   principals. For an Entra group the route first confirms the GUID with Graph in its
   registration's tenant; an unregistered GUID is 404 with no Graph call. Owned grantees are
   confined to their owner's Organization: `group-scope-mismatch` 422 for a caller who can read
   the registration, else 404. New users (`users.py`) hold no role until granted.
3. **PrincipalGate** (`gate.py`). `PrincipalGate.resolve` runs first in every `LocalAuthorizer`
   decision: `check` for every permission (`authz:check` and `password:rotate` included) and
   `accessible_folders`. So a refused principal never gets ALLOW or a scope from the internal PDP
   API, and `/internal/v1/authz/principal` resolves a forwarded `dcp_` token through it too.
   Liveness is proven for every kind of principal, on every request:
   - A local user must exist and be `is_active` (401 otherwise, so a JWT minted before a
     deactivation stops working).
   - An Entra user or service principal is looked up in the directory port first, outside any
     database session (not found or disabled: 401; directory failure: 503). It is then admitted
     only through an active, `directly_registered` `entra_registrations` row of its kind, or
     transitive membership of an active registered group of its tenant. Otherwise the answer is
     403 `principal-not-registered`, the same on every public route of every service and through
     `RemoteAuthorizer`. Registration grants no role.
   - A PAT (`via == "pat"`) is loaded live and its owner is proven again exactly as for a
     sign-in. A key (`via == "api_key"`) is loaded live and its `sa:<uuid>` account must be
     `is_active`.

   The directory is `GraphDirectoryClient` (`directory/graph.py`: Graph `transitiveMemberOf`
   paged, `nextLink` followed only on the configured Graph host, one client-credentials token per
   tenant) behind `DirectoryCache` (60 s, tenant-aware keys, single flight, failures never cached;
   `DC_DIRECTORY_CACHE_TTL_S=0` disables it). Graph trouble after the cache window is a 503: no
   stale grace, no direct-grants fallback. Startup raises when an Entra issuer has no
   `DC_GRAPH_CLIENT_ID`.

   After admission, `entra.py` writes the just-in-time records in their own `UnitOfWork`: the
   `entra_users` row (`entra_user.created` or `updated`) and, for a service principal admitted
   only through a group, a `directly_registered=false` row owned by its oldest admitting group's
   owner (`entra_registration.created`). A just-in-time row never admits; an inactive row answers
   401. `resolution_for(principal)` hands the gate's answer (`ResolvedPrincipal`: grantee type and
   id, Entra groups) to `access.grantees_for`, which raises `RuntimeError` for an Entra, `sa:`,
   PAT or API-key principal the gate has not resolved in the request. So a principal without a
   gate answer can never silently get a group-less identity. Generic OIDC principals (`fake:`,
   `mock:`) pass unchanged.
4. **Principal ids.** `principal_ids.py` is the only parser of `local:<uuid>`,
   `entra:<tid>:<oid>` and `sa:<uuid>` (canonical lowercase only). Never split an id elsewhere,
   and never key anything on an email or UPN (`username_hint` is display only).
5. **Credentials** (`credentials.py`, `service_accounts.py`). A PAT or key is
    `dcp_<public_id>_<secret>`.
    - Only the SHA-256 of the secret is stored, looked up by public id and compared with
      `hmac.compare_digest`. No event, log line or response after creation carries the token,
      secret, hash or public id (`dc_core.logging` also redacts `dcp_` values).
    - Creating a key locks the service-account row `FOR UPDATE` before counting live keys, so two
      concurrent requests cannot exceed two active keys (409 `credential-limit-reached`).
    - `create_pat` locks the owner row `FOR UPDATE` and counts the owner's live PATs against the
      effective `max_active_tokens` (`SecurityPolicy`, default 10, stored `security` override 1
      to 1000). At the limit the answer is 409 `token-limit-reached` (`limit`, `active_count`)
      before anything is minted. A service account's keys use the same limit under the account
      lock; below two it wins over `credential-limit-reached`. Existing tokens above a lowered
      limit are never touched.
    - `last_used_at` is batched in memory and flushed, never written per request. Nothing about a
      credential is cached, so a revocation applies on the next request.
6. **`interactive_only`.** A permission with `PermissionSpec.interactive_only` is refused for a
    principal that is not interactive (`authz.is_interactive`: `via == "jwt"` and
    `type == "user"`, so a PAT, a key and an Entra service principal's app token are refused).
    The refusal comes only after the normal decision would have allowed it, so an invisible target
    is still 404 and a denial is never turned into `interactive-session-required`.
    `password:rotate` also needs `via == "jwt"`.
7. **Deactivation** (`deactivation.py`). One transaction per deactivation: the row turns
    inactive, every refresh token, PAT and key it owns is revoked, and one event carries the
    complete `revoked` listing (row ids only). Grants and memberships stay and become inert,
    because the gate refuses the principal. Reactivation flips `is_active` and sets
    `sessions_valid_after` on `users`, `entra_users` and service-principal `entra_registrations`
    rows. The gate compares it with the verified `iat` of a JWT, and refresh rotation compares it
    with the token's `created_at`. Revoked secrets are never restored, and the cutoff only
    narrows, never grants.
8. **Denial recording** (`denials.py`). Every `LocalAuthorizer.check` whose outcome is not ALLOW
    writes exactly one identity outbox row: `aggregate_type` `authz`, action `check.denied`
    (subject `audit.identity.authz.check.denied`, stored by audit as category `denial`).
    - The row is written in its own short transaction, committed before the decision is returned
      or the refusal raised. If it cannot be written, the check answers 503
      `service-unavailable` (logged as `denial_not_recorded` with the error class only). Never
      swallow that error or return an unrecorded denial. Over the remote path the 503 becomes
      `AuthorizerUnavailable` and `require()` answers 503.
    - The recorder opens its session only after `_decide`'s session has closed, so a check never
      holds two pooled connections. Do not move the write into `_decide`.
    - `detail.outcome` (`OUTCOMES`) is one of `not_found`, `forbidden`, `gate_refused` (the
      gate's 401 for an inactive principal or stale session, and 403 `principal-not-registered`)
      and `interactive_required` (the `interactive_only` refusal, recorded before the 403).
    - Not recorded: a gate 503 (directory or Graph outage is unavailability, not a denial; the
      503 propagates), ALLOW, `accessible_folders` (trimming is not a denial), and `require()`'s
      own `password-rotation-required` refusal, which happens before the PDP.
    - Content: `aggregate_id` is `root` for a root permission, else the target folder id, else
      `none`. `scope_path` is the target folder's ancestors when it exists, `[ROOT]` for a root
      permission, otherwise empty (only ROOT auditors see probes of unknown ids). `detail` has
      exactly `DETAIL_KEYS`: `permission` (at most 64 characters), `outcome`, `service` and
      `route` (the route template, never a raw URL or query string). `before` and `after` are
      null, and the actor is the principal.
    - `request_id` is the correlation id of the request identity is serving: the caller's own
      `X-Request-ID`, forwarded by `RemoteAuthorizer` (a UUID4, accepted by identity's
      `CorrelationIdMiddleware`). Identity's own routes record service `identity` and their route
      template. The internal check route takes `service` and `route` from the check body
      (`unknown` when missing or malformed).
    - A gate refusal over the remote path is recorded once, as permission `authz:check`, service
      `identity`, route `/internal/v1/authz/check`, because identity's own
      `require("authz:check")` runs the gate before the body's permission is read. The forwarded
      request id links it to the caller's request.
    - In-handler probe checks are recorded like any other denied check: validation's batch
      folder facts, contracts' source checks, subscription read checks and the card
      `folder:read` check of a non-member. Contracts answers a linked card member without a
      folder role from membership and `accessible_folders` (never recorded), without the
      `folder:read` check, so a member's successful read records no false denial.
9. **Self-description** (`api/me.py`). `GET /api/v1/identity/me` and
    `GET /api/v1/identity/me/capabilities` are gated by the principal-level `me:read` (every
    non-restricted principal; a restricted bootstrap token gets 403 `password-rotation-required`)
    and are not audited.
    - They never keep their own copy of the narrowing. `authz.narrow_read_only` (used by
      `LocalAuthorizer` itself), `authz.capabilities_for`, `authz.global_permissions_for` and
      `authz.folder_capabilities` produce the listed permissions. Interactive-only permissions are
      dropped for a non-interactive principal; the PDP still refuses them with its own 403.
    - So a change to `LocalAuthorizer._decide` also changes what `/me` says. The parity matrix in
      `identity/tests/integration/test_me.py` (five principals, four folder levels) fails when
      the two drift.
    - `/me/capabilities?folder_id=` runs the PDP `folder:read` check itself: every non-ALLOW
      outcome is the uniform recorded 404, never a 403.
    - `grantable_roles` is `guards.grantable_roles(roles, kind)`, built on the `can_grant` and
      `is_bound_to` predicates that the grant write's `check_ceiling` and `check_level_binding`
      use. It is empty unless `grant:manage` survives narrowing. `assignments` are trimmed with
      `accessible_folders("folder:read")`.
    - The writes are audited. `PATCH /api/v1/identity/me` (`me:update`): `users.change_display_name`
      locks the row and writes one `user.display_name_changed`; an Entra or service-account
      caller gets 409 `display-name-managed-externally`. `PUT /api/v1/identity/me/email` sets the
      caller's own email (see `identity/CLAUDE.md`).
    - The token's `name` claim is display only and refreshes with the access token; nothing reads
      authority from it. `principal_type` is derived from the resolved grantee and is never `pat`
      or `system`.

## Sessions and throttling

1. **Refresh tokens** are opaque (`secrets.token_urlsafe(32)`), stored as SHA-256 digests and
    rotated on use. Presenting a rotated token revokes the whole family and answers 401. Routine
    issuance writes no event; every revocation writes exactly one.
2. **Sessions list, sign-out and cap.** A session is a refresh-token family.
    - Rows also store `client_summary` (a fixed vocabulary from `summarize_user_agent`, never the
      raw User-Agent) and `access_jti`. Login and refresh pre-generate the access token's jti and
      store it, so `Principal.credential_id` finds the caller's family without a new claim.
    - `GET /me/sessions` (`me:read`) lists live families. `DELETE /me/sessions/{id}` and
      `POST /me/sessions/revoke-others` (`me:update`) end them. A Global admin lists (`user:read`)
      and ends (`user:deactivate`) a local user's sessions under `/users/{id}/sessions`.
    - Every write route is interactive-only, and the admin routes take local users only. Every
      effective revocation is exactly one event (`session.revoked`, `user.sessions_revoked`,
      `user.sessions_evicted`) built from ids, counts and a reason only.
    - A revocation takes effect at the next refresh; an access token already issued lives until
      it expires.
    - `security.max_sessions_per_user` (default 5): at password sign-in, `enforce_session_limit`
      locks the user row, counts live families by the list's rule and ends the oldest beyond the
      limit in the same unit of work. Sign-in is never refused, and the restricted bootstrap
      login never evicts.
3. **Throttle** (`throttle.py`) is enforced inside identity: per account and per client IP,
    exponential lock, `Retry-After`. The gateway's rate limit is an extra layer only; through the
    gateway a throttled login surfaces as the generic `too-many-requests` 429.

## Principal resolve

1. **Principal resolve** (`principal_resolve.py`, `POST /internal/v1/authz/principals/resolve`).
    Validation asks whether the owners, team members and teams a contract names exist.
    - The answer per submitted name is exactly `found`, `not_found` or `unverifiable`, keyed by
      the name as submitted. It never carries a display name, id, email, membership or activity.
      The route is a bounded existence check, not a directory read: never add an attribute to
      `PrincipalResolveOut`.
    - A user name matches, lower-cased and trimmed, a local user's username or email, or a known
      Entra user's UPN hint. An unmatched email-shaped name is `unverifiable` while an Entra
      issuer is configured (`app.state.entra_tenant_ids`), otherwise `not_found`. A group name
      matches a local group or a registered Entra group's display name, case-insensitively.
    - Guards: `authz:check`, the principal gate first (401, 403, 503), at most 100 users plus 100
      groups of at most 256 characters each (wire-model 422, no submitted value echoed), and a
      per-principal rolling-minute throttle in process memory
      (`principal_resolve_names_per_minute`, default 1000 names) answering 429
      `too-many-requests` with `Retry-After`.
    - Accepted residual risk: any authenticated principal can still probe names inside that
      budget, and the budget is per identity replica.
    - The client, `RemoteAuthorizer.resolve_principals`, turns a timeout, connection error, 429,
      5xx or unreadable answer into `unverifiable` for every name (only `not_found` may fail a
      rule). `dc_auth.testing.FakePrincipalDirectory` is the in-process fake.
2. **Principal lookup** (`lookup_principals`, `POST /internal/v1/authz/principals/lookup`).
    Owner fields (a glossary term's owner from the form or an import file) must store a typed id,
    which resolve never returns.
    - The same matching as resolve. The answer is `found: {name: {type, id}}` in the grants API's
      shapes (`user` with `local:<uuid>` or `entra:<tid>:<oid>`, `local_group` with the group's
      uuid, `entra_group` with the object GUID), keyed by the name as submitted.
    - Found only: an unknown name, a deactivated user or Entra group, and an ambiguous name (two
      distinct matches, for example a username equal to a group name, or one group name under two
      owners) are absent with no reason. Never add a reason or a candidate list.
    - Guards: `authz:check`, the gate first, 1 to 100 names of at most 254 characters (422 without
      echoing a name), and the resolve throttle (both routes spend one budget).
    - The client, `RemoteAuthorizer.lookup_principals`, raises `AuthorizerUnavailable` on any
      identity problem, so a caller answers 503 and never stores an owner from a guess.
3. **Known principal ids** (`known_principals`, `POST /internal/v1/authz/principals/known`). An
    owner picked in the UI arrives as a typed id; contracts never stores one that names nobody.
    - The answer is `known: [{type, id}]`, the submitted refs that name an active user (canonical
      `local:<uuid>` or `entra:<tid>:<oid>`, the user-grant rule), an existing local group or an
      active Entra group registration, in the order sent. Every other ref is absent with no
      reason.
    - Guards: `authz:check`, the gate first, 1 to 100 refs with ids of at most 200 characters,
      and the same throttle budget as resolve and lookup.
    - The client, `RemoteAuthorizer.known_principals`, raises `AuthorizerUnavailable` on any
      identity problem and on an answer that names a ref nobody asked about.

## Verify

1. After any change, run `uv run pytest -m unit identity`, then
    `uv run pytest -m integration identity`, then `bash scripts/e2e.sh tests/e2e/test_bypass.py
    tests/e2e/test_phase_goal_journey.py tests/e2e/test_phase4_entra_machine_journey.py` (the last
    one takes about two minutes: it waits out the directory cache).
    - A change to `authz.py`, `denials.py` or the gate also runs
      `identity/tests/integration/test_denial_recording.py` and
      `bash scripts/e2e.sh tests/e2e/test_phase7_denial_guarantee.py`.
    - A change to `DETAIL_KEYS` or `OUTCOMES` also updates `tests/repo/test_audit_no_secrets.py`
      and `docs/dev/api-design-decisions.md` ("Audit trail and the API surface").
