# Route rules reference

This page lists the rules each HTTP route enforces beyond its permission. Read it when you change a
route. The [HTTP API reference](../user/reference/http-api.md) is generated from the code and lists
every route, its permission and whether it needs a token. This page adds what the generated
summaries do not carry: status codes, limits, headers and audit events. It also covers interactive
sessions, read-only tokens and existence hiding. A route whose only rule is its permission is not
listed. [API design decisions](api-design-decisions.md) explains why the rules look this way.

The permission each public route checks, and whether it needs a token, are only in the generated
[HTTP API reference](../user/reference/http-api.md). This page does not repeat them. An entry here
says where the permission is checked, who holds it and what a refusal looks like, when that matters.
Internal routes are not in the generated reference, so their entries name the permission.

## Sign-in

- `POST /api/v1/identity/auth/login`
  - Local login (bootstrap secret or password).
  - 403 `sign-in-method-disabled` (before the password is looked at, counting no failure) while a
    Global admin has turned local sign-in off.
  - With `X-Token-Delivery: cookie` the refresh token arrives as an HttpOnly cookie, see [Browser
    session cookie](api-design-decisions.md#browser-session-cookie).
- `POST /api/v1/identity/auth/refresh`
  - Rotates the opaque refresh token (from the body or, for a browser, the cookie).
  - 401 `invalid-credentials` for an unknown, expired or reused token, one whose session is older
    than the session length (`session_max_s`) and when no token is sent.
  - 403 `sign-in-method-disabled` while local sign-in is off.
- `GET /api/v1/identity/auth/policy`
  - Sends `Cache-Control: no-store`, and holds no secret.
  - Answers
    `{methods: {local, microsoft}, password_rules: {min_length, require_upper, require_lower, require_digit, require_symbol}}`.
  - `methods` lists the sign-in methods that are on. A stored setting can switch a method off, but
    never on without its capability. The break-glass `DC_SIGNIN_LOCAL_FORCE_ENABLED` forces local
    sign-in on.
  - `password_rules` are the rules a *new* password must meet.
  - The sign-in, rotate-password and change-password screens read it.
- `POST /api/v1/identity/auth/logout`
  - Revokes the refresh token (from the body or the cookie).
  - Always 204.
- `POST /api/v1/identity/auth/password`
  - The only call a bootstrap session may make.

## Folders

- `POST /api/v1/identity/folders`
  - Checked on the parent (Organization, Project or Team by depth).
  - `display_name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `GET /api/v1/identity/folders`
  - Checked at the principal level, with no target folder.
  - `?path=acme/payments/ingest` resolves a slug path.
- `GET /api/v1/identity/folders/{folder_id}`
  - Folders are addressed by UUID.
- `PATCH /api/v1/identity/folders/{folder_id}`
  - Only `display_name` changes (name rule, see [Names](api-design-decisions.md#names)), slugs are
    immutable.
- `POST /api/v1/identity/folders/{folder_id}/archive`
  - Subtree becomes read-only.
- `POST /api/v1/identity/folders/{folder_id}/unarchive`
  - Global admin only.
- `DELETE /api/v1/identity/folders/{folder_id}`
  - For the Global admin only. The route is a write, so a read-only PAT gets 403. A Team admin who
    can read the folder gets 403, and a caller who cannot read it the uniform 404.
  - Deletes a folder when nothing live is inside it, 204 without a body (see [Folder
    deletion](api-design-decisions.md#folder-deletion)).
  - 422 `validation-error` for ROOT (no remote call is made).
  - 409 `folder-archived` when a folder above the target is archived. An archived target folder
    can still be deleted.
  - 409 `folder-not-empty` with `blockers` `[{kind, count}]` while anything live is inside.
  - 503 `service-unavailable` when contracts or validation cannot answer, nothing deleted.
  - The folder's role grants are removed in the same transaction.
  - Audit `folder.deleted` (the allow-listed folder snapshot plus `slug_path`, `ancestors`,
    `removed_grants` and `purged`, `after` null).
- `GET /api/v1/identity/folders/{folder_id}/deletion-check`
  - The same permission, denials and ROOT 422 as DELETE.
  - 200 `{folder_id, deletable, blockers, purges}`: `blockers` is exactly what DELETE would refuse
    with, `purges` lists the leftovers that would be permanently removed with the folder
    (`[{kind, count}]`).
  - 503 `service-unavailable` like DELETE.
  - Writes nothing, no audit event.
- `PUT /api/v1/identity/folders/{folder_id}/block-inheritance`
  - Evaluated on the parent folder.
  - Audit `folder.block_set` / `folder.block_cleared`.
  - The body is the full folder, or only `{id, block_inheritance}` when the caller cannot read the
    folder.
- `GET /api/v1/identity/folders/{folder_id}/effective-access`
  - The caller's roles and permissions at the folder, `inheritance_blocked`, and
    `inheritance_blocked_at` (the cutting folder's id, null unless the caller can read that folder).

## Your account and sessions

- `GET /api/v1/identity/me`
  - A principal-level permission that every authenticated principal holds (JWT, PAT and key) unless
    restricted. A restricted bootstrap token is 403 `password-rotation-required`.
  - Answers `IdentityMeOut`:
    - `principal_id` in grant form. A PAT answers with its owner's ID.
    - `principal_type`: `user`, `entra_user`, `service_account` or `service_principal`, never `pat`
      or `system`.
    - `idp` (`local` or `entra`) and `via` (`jwt`, `pat`, `key`).
    - `display_name`, and `username` (local) or `preferred_username` (Entra, display only).
    - `read_only`, and `interactive`: `via` is `jwt` and the principal is a user, not a service
      principal.
    - `email`: the caller's own address, `null` when none is set or the account is not local, never
      another user's.
    - `groups`, and `assignments` trimmed to the folders the caller may read.
    - `global_permissions`: the principal-level and ROOT-evaluated permissions the caller holds,
      after narrowing for read-only tokens and interactive sessions.
  - Reads are not audited.
- `GET /api/v1/identity/me/capabilities`
  - Optional `?folder_id=<uuid>`, one folder; repeats are not supported.
  - With a folder, the access check first checks `folder:read` there. An unknown folder and a folder
    the caller cannot read are the same recorded 404 `not-found`, never a 403.
  - Answers `IdentityMeCapabilitiesOut`:
    - `roles` held at the folder;
    - `permissions`: the folder-evaluated ones the access check would allow. A read-only PAT lists
      no write, and a PAT, key or service principal lists no permission limited to interactive
      sessions;
    - `inheritance_blocked`;
    - `grantable_roles`: the roles the caller could grant there, by the same ceiling and level rules
      as the grant write. The list stays empty unless `grant:manage` survives the narrowing.
  - Without `folder_id`, it answers `folder_id` null, the ROOT roles and the same permissions as
    `global_permissions` of `/me`.
- `PATCH /api/v1/identity/me`
  - A principal-level write, for interactive sign-in only. A PAT or key gets 403
    `interactive-session-required`, a read-only token is refused, and a restricted bootstrap token
    is 403 `password-rotation-required`.
  - Body `{display_name}` only; `extra` fields are 422. The name has 1 to 200 characters under the
    name rule (see [Names](api-design-decisions.md#names)): trimmed, no emoji, control, format or
    bidirectional characters. A bad name is 422 `validation-error` at `/body/display_name`, naming
    the code point, never echoing the value.
  - Local accounts only. An Entra principal or a service account gets 409
    `display-name-managed-externally`, with no write and no event.
  - Answers `IdentityProfileOut` (`principal_id`, `display_name`, `username`, `updated_at`,
    `email`).
  - One `user.display_name_changed` event per effective change, with before and after from the
    allow-listed user fields, ROOT scope.
  - The current name again is a 200 no-op with no event. The access token's `name` claim keeps the
    old name until the next refresh (at most the access-token lifetime, about 15 minutes).
  - Nothing on the server or in the UI reads it, the UI reads `/me`.
- `PUT /api/v1/identity/me/email`
  - A principal-level write with the same gate as `PATCH /me`. Interactive sign-in only: a PAT or
    key gets 403 `interactive-session-required`, and a restricted bootstrap token 403
    `password-rotation-required`. It asks for no password.
  - The body is `{email}` only: a plain address or `null` to clear it. The address has at most 254
    ASCII characters, no display name and none of `<>()[],;:"\`. The field is required.
  - `extra` fields are 422 `validation-error`, and the value is never echoed.
  - Only local accounts may use it. An Entra principal or a service account gets 409
    `email-managed-externally`, with no write and no event.
  - Only the caller's own row changes. The address is where the test email of the mail settings
    goes.
  - Answers `IdentityProfileOut`.
  - Each effective change writes one `user.updated` event (ROOT scope). Its snapshot carries only
    the derived `email_set` flag, never the address. The same address again is a 200 no-op with
    no event.
- `GET /api/v1/identity/me/sessions`
  - Lists the caller's live sessions, newest activity first, at most 100. A session is one
    refresh-token family that is not rotated away, not revoked, not idle-expired, and started
    inside the session length.
  - Answers `IdentitySessionListOut`: `items`, `total`, `max_sessions` (the effective limit of
    concurrent sessions) and `access_token_lifetime_s`. Each item has:
    - `id`, the family ID;
    - `started_at`, `last_active_at` (the last sign-in or refresh), `idle_expires_at` and
      `expires_at` (the absolute end);
    - `client`: a device summary from a fixed vocabulary, such as "Chrome on macOS" or "API client
      (curl)", or null;
    - `current`.
  - The current session is the family whose row carries the `jti` of the caller's access token.
    Login and refresh store it.
  - A PAT or key lists its owner's sessions with none current.
  - An Entra or service-account principal gets an empty list. The raw User-Agent is never stored.
    Not audited.
- `DELETE /api/v1/identity/me/sessions/{session_id}`
  - A principal-level write, for interactive sign-in only. A PAT or key gets 403
    `interactive-session-required`.
  - Signs out one of the caller's sessions, by a family ID from the list. Answers 204 and writes one
    `session.revoked` event: `aggregate_type` `session`, before `{status: active, user_id}`, after
    `{status: revoked, user_id, reason: user_revoked}`, ROOT scope.
  - A session that already ended is 204 with no event.
  - An unknown id, another user's session and an Entra or service-account caller are the same 404
    `not-found`. Takes effect at the next refresh: an access token already issued stays valid until
    it expires (`DC_ACCESS_TOKEN_TTL_S`, 15 minutes by default).
- `POST /api/v1/identity/me/sessions/revoke-others`
  - For interactive sign-in only.
  - Signs out every live session except the one making the request. Answers 200
    `IdentitySessionsRevokedOut` `{revoked}` and writes one `user.sessions_revoked` event:
    `aggregate_type` `user`, before `{active_sessions}`, after
    `{active_sessions, reason: others_revoked, revoked_session_ids}`.
  - Nothing to revoke is 200 `{revoked: 0}` with no event, and so is an Entra principal. A local
    sign-in whose session cannot be identified (its row predates session tracking) is 409
    `current-session-unknown` and nothing changes. Takes effect at the next refresh: an access token
    already issued stays valid until it expires (`DC_ACCESS_TOKEN_TTL_S`, 15 minutes by default).
- `POST /api/v1/identity/principals/names`
  - Principal-level, held by every authenticated principal that is not restricted (JWT, PAT and
    key). A restricted bootstrap token is 403 `password-rotation-required`.
  - Body `IdentityPrincipalNamesIn` `{ids: [string]}`: 1 to 100 IDs of at most 200 characters.
  - Answers 200 `IdentityPrincipalNamesOut` `{items: [{id, display_name}]}`, sorted by ID. It lists
    the IDs it knows: a local user, a service account, a just-in-time Entra user, or a registered
    Entra user or service principal.
  - An unknown, malformed or other-namespace id is absent, never an error. Only the display name is
    returned. 422 `validation-error` for an empty list, more than 100 ids or an over-long id. Reads
    are not audited.

## Users

- `POST /api/v1/identity/users`
  - Evaluated at ROOT.
  - Audit `user.created`.
  - `display_name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `PATCH /api/v1/identity/users/{user_id}`
  - Root-evaluated, Global admin only, interactive sign-in only. A PAT or key gets 403
    `interactive-session-required`. An Org admin, a Team editor or a user with no grant gets 403.
  - Body `{display_name}` only, validated like `PATCH /me` (the name rule, see
    [Names](api-design-decisions.md#names); 422 `validation-error`).
  - Answers `IdentityUserOut`.
  - Only local users are addressable. An unknown ID and an Entra user's ID are 404 `not-found`,
    because an Entra user's name comes from Microsoft.
  - An inactive user may be renamed.
  - One `user.display_name_changed` event per effective change (`updated_by` is the admin).
  - The current name again is a 200 no-op with no event.
- `POST /api/v1/identity/users/{user_id}/deactivate`
  - Root-evaluated, Global admin only, interactive sign-in only: a PAT or key gets 403
    `interactive-session-required`.
  - One transaction turns the local user inactive and revokes every refresh token and PAT it owns.
    Its access JWT, refresh token and PAT then get 401 on the next request, on identity and through
    every other service.
  - The one `user.deactivated` event carries a `revoked` object
    `{refresh_tokens, refresh_token_ids, credentials, credential_ids}` with complete ID lists. It
    holds row IDs only, never a public ID, secret or hash.
  - Reactivation does not restore any revoked refresh token or PAT.
  - The last active direct Global admin is 409 `last-global-admin`.
  - An unknown user is 404.
  - An already inactive user is 200 with no event.
- `GET /api/v1/identity/users/{user_id}/sessions`
  - Root-evaluated, Global admin only. The same `IdentitySessionListOut` as `/me/sessions` for a
    local user (none is ever current). An unknown id or an Entra user's id is 404 `not-found`. Not
    audited.
- `DELETE /api/v1/identity/users/{user_id}/sessions/{session_id}`
  - Global admin only, interactive sign-in only: a PAT or key gets 403
    `interactive-session-required`. It uses the session half of deactivation.
  - Answers 204 and writes one `session.revoked` event with reason `admin_revoked` (the admin is the
    actor).
  - An ended session is 204 with no event.
  - An unknown user or session is 404 `not-found`. Takes effect at the next refresh: an access token
    already issued stays valid until it expires (`DC_ACCESS_TOKEN_TTL_S`, 15 minutes by default).
- `POST /api/v1/identity/users/{user_id}/sessions/revoke-all`
  - Global admin only, interactive sign-in only.
  - Signs out every live session of a local user: 200 `{revoked}` and one `user.sessions_revoked`
    event (reason `admin_revoked_all`).
  - None live is 200 `{revoked: 0}` with no event.
  - An unknown user is 404. Takes effect at the next refresh: an access token already issued stays
    valid until it expires (`DC_ACCESS_TOKEN_TTL_S`, 15 minutes by default).
- `POST /api/v1/identity/users/{user_id}/reactivate`
  - Root-evaluated, Global admin only, interactive sign-in only.
  - Restores the account and its grants, and writes one `user.reactivated` event.
  - Every revoked refresh token and PAT stays revoked.
  - Every access JWT and refresh token issued at or before the reactivation is refused with 401
    (`users.sessions_valid_after`). The cutoff has whole-second `iat` precision, so repeat a sign-in
    made within the reactivation's own second a second later.
  - The user signs in again and creates new PATs. An unknown user is 404.
  - An already active user is 200 with no event.

## Grants and groups

- `POST /api/v1/identity/folders/{folder_id}/grants`
  - Audit `grant.created`.
  - Body `principal_type` and `principal_id`, by type:
    - `user`: `local:<uuid>` or `entra:<tid>:<oid>` of an active user record. Instead of
      `principal_id`, the body may give the exact `username` of an active local user. It resolves
      like a group member's, and is 422 `unknown-principal` when it names nobody. So an Org admin
      without global `user:read` can grant to a user they know. Both or neither, or `username` with
      another type, is 422 `validation-error`.
    - `local_group`: the group ID.
    - `entra_group`: the GUID of an active group registration. The directory confirms it in the
      registration's tenant first. Unknown is 422 `unknown-principal`, an outage is 503, and an
      unregistered GUID is 404 with no directory call.
    - `service_principal`: `entra:<tid>:<oid>` of an active service-principal registration, direct
      or just in time; otherwise 404.
    - `service_account`: `sa:<uuid>` of an active local service account. Unknown or inactive is 422
      `unknown-principal`.
  - An owned group, service principal or service account is grantable only inside its owner's
    Organization. One owned by ROOT is grantable anywhere, and a Global admin may grant any of them
    on any folder.
  - An out-of-scope service account is 422 `principal-scope-mismatch` for a caller who can read it,
    otherwise 404.
- `POST /api/v1/identity/groups`
  - Checked on the owner (ROOT or an Organization).
  - Audit `group.created`.
  - `name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `PATCH /api/v1/identity/groups/{group_id}`
  - Audit `group.renamed`.
  - `name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `POST /api/v1/identity/groups/{group_id}/members`
  - Also needs the grant ceiling for every role the group holds.
  - Audit `group.member_added`.
  - Body: exactly one of `username` or `principal_id`, and `member_type` (`user` or
    `service_account`). A `principal_id` is one of these; anything else is 422
    `unknown-principal`:
    - `local:<uuid>` of an active user;
    - `entra:<tid>:<oid>` of an active Entra user record;
    - `sa:<uuid>` of an active service account.
  - An Organization-owned service account joins only groups owned by that Organization. Otherwise
    the answer is 422 `principal-scope-mismatch`, or 404 for a caller who cannot read the
    account.
  - A ROOT-owned account may join any group.
- `GET /api/v1/identity/folders/{folder_id}/grantable-groups`
  - Groups that may be granted at the folder: the ROOT-owned groups and the folder's Organization's
    groups, names included (accepted exposure; see [Deny
    semantics](api-design-decisions.md#deny-semantics)).

## Entra registrations

- `POST /api/v1/identity/entra/groups`
  - Checked on the owner (ROOT or an Organization).
  - Body `owner_folder_id`, `object_id` and an optional `tenant_id`, required when more than one
    Entra tenant is configured.
  - The directory confirms the GUID in that tenant first. Unknown is 422 `unknown-principal`, and an
    outage is 503.
  - Registration grants nothing.
  - Audit `entra_registration.created`.
- `GET /api/v1/identity/entra/groups`
  - Checked at the principal level, with no target folder.
  - Trimmed to owners where the caller holds `entra:read`.
  - Keyset-paginated in id order.
- `GET /api/v1/identity/entra/groups/{registration_id}/members`
  - Checked on the owner (the gate of the group detail, never weaker). The group's members LIVE from
    Microsoft Graph (`transitiveMembers`: nested groups are expanded and listed too).
  - Contractum never stores Entra membership.
  - Answers 200 `{items, truncated, total}` with at most 200 items. Each item is
    `{object_id, display_name, secondary, kind, account_enabled, registered, principal_id, record_id}`:
    - `kind` is `user`, `group`, `service_principal` or `other`.
    - `secondary` is the UPN or email, the mail of a group, or the application ID.
    - `account_enabled` is null for a group.
    - `registered` says that a Contractum record for the Entra user or service principal exists.
    - `principal_id` (`entra:<tid>:<oid>`) and `record_id` (the ID of that record, for the link)
      need the right to open the record. That is `user:read` at ROOT, or `entra:read` at the
      service principal's owner. Otherwise both are null and `registered` is false.
  - `truncated` says there were more than 200, `total` is Graph's count when known. 404 for an
    unknown or unreadable registration (also a service-principal or user id) and for a group Entra
    no longer knows.
  - 503 when the directory is unreachable, throttled, refuses the call or Entra is not configured.
    Cached for 30 seconds, a failure never.
  - Reads are not audited, member names are never logged.
- `DELETE /api/v1/identity/entra/groups/{registration_id}`
  - Checked on the owner, plus the grant ceiling for every role granted to the group.
  - Ends admission through the group and removes every grant made to its GUID in the same
    transaction.
  - Audit `entra_registration.deleted` (removed grant count, at most 20 ids).
- `POST /api/v1/identity/entra/users`
  - Evaluated at ROOT, Global admin only.
  - Body `object_id`, optional `tenant_id`. The directory confirms the user first.
  - The user's record is created or reused at once, so direct grants can precede the first sign-in.
  - A second registration is 409.
  - Audit `entra_registration.created`.
- `GET /api/v1/identity/entra/users`
  - Evaluated at ROOT.
  - Keyset-paginated in id order.
  - `registered_directly` shows whether an active registration exists.
- `POST /api/v1/identity/entra/users/{entra_user_id}/deactivate`
  - Evaluated at ROOT, Global admin only, interactive sign-in only: a PAT gets 403
    `interactive-session-required`.
  - The Entra user gets 401 on the next request without waiting for the directory and every PAT it
    owns is revoked. One `entra_user.deactivated` event carries a `revoked` object
    `{refresh_tokens, refresh_token_ids, credentials, credential_ids}` with the complete PAT row-id
    list (row ids only; `refresh_tokens` is 0). Reactivation does not restore any PAT. An unknown
    user is 404.
  - An already inactive user is 200 with no event.
- `POST /api/v1/identity/entra/users/{entra_user_id}/reactivate`
  - ROOT, Global admin, interactive only.
  - One `entra_user.reactivated` event. A reactivated Entra user must present a token issued after
    the reactivation: a token issued at or before it stays 401 (`sessions_valid_after`). An already
    active user is 200 with no event.
- `GET /api/v1/identity/entra/directory/search`
  - Searches the Entra directory for the register dialogs.
  - Query `kind` (`user`, `group` or `service_principal`), `q`, and the optional `tenant_id` and
    `owner_folder_id`. `q` has 2 to 100 characters. Quotes, backslashes and control characters are
    stripped. A pasted object ID is an exact lookup, and a service principal also matches its
    application ID.
  - The gate is never weaker than registration. `user` needs `entra:manage` at ROOT plus
    `user:create` (Global admin only).
  - `group` and `service_principal` need `entra:manage` on `owner_folder_id` (ROOT or an
    Organization, a Project or Team is 422 `owner-not-allowed`, a missing owner 422). Interactive
    sign-in only (a PAT gets 403 `interactive-session-required`). 200 `{items, truncated}` with at
    most 20 items `{object_id, tenant_id, display_name, secondary, kind, already_registered}`
    (`already_registered` is what the matching register call would answer 409 for).
  - 422 for a `q` with fewer than 2 searchable characters.
  - 503 when the directory is unreachable, throttled, refuses the call or Entra is not configured.
    Reads are not audited.
  - The query is never logged or echoed.
- `POST /api/v1/identity/entra/service-principals`
  - Checked on the owner (ROOT or an Organization).
  - Body `owner_folder_id`, `object_id`, optional `tenant_id`.
  - Graph-confirmed. A just-in-time row of the same owner becomes a direct registration (audit
    `entra_registration.updated`), of another owner or already direct is 409.
  - Otherwise audit `entra_registration.created`. Registration grants nothing.
- `GET /api/v1/identity/entra/service-principals`
  - Checked at the principal level, with no target folder.
  - Trimmed to owners where the caller holds `entra:read`.
  - Keyset-paginated.
  - Each row shows `directly_registered`.
- `POST /api/v1/identity/entra/service-principals/{registration_id}/deactivate`
  - Checked on the owner (interactive sign-in only: a PAT gets 403 `interactive-session-required`).
  - Acts on the registration row, directly registered or just-in-time, of kind `service_principal`
    (a group row or unknown id is 404). The principal gets 401 on the next request although a
    registered group still admits it. One `entra_registration.deactivated` event whose `revoked`
    object `{refresh_tokens, refresh_token_ids, credentials, credential_ids}` is empty (a service
    principal owns no credentials). An already inactive row is 200 with no event.
- `POST /api/v1/identity/entra/service-principals/{registration_id}/reactivate`
  - Checked on the owner (interactive only).
  - One `entra_registration.reactivated` event. A reactivated service principal must present an app
    token issued after the reactivation: a token issued at or before it stays 401
    (`sessions_valid_after`). An already active row is 200 with no event.

## Personal access tokens

- `POST /api/v1/identity/pats`
  - Checked at the principal level, with no target folder.
  - Body `name`, a required `expires_at` with a time zone, and an optional `read_only` (default
    false). `expires_at` must be ahead and at most `DC_CREDENTIAL_MAX_TTL_DAYS` (default 365) away.
  - Only a signed-in person (local or Entra user) may create one.
  - A PAT, a service principal or an API key gets 403. The 201 response carries the `dcp_` token
    once and never again.
  - Audit `credential.created`, with no token, secret, hash or public ID in the event.
  - A PAT works directly as `Authorization: Bearer dcp_...` and acts as its owner, with the owner's
    current access.
  - A `read_only` PAT holds only the read permissions its owner holds: those whose
    `PermissionSpec.access` is `read` in `dc_auth.roles`, exposed as `READ_PERMISSIONS`. Every write
    is refused at any folder, at ROOT and at principal level, and it has no writable folders. It
    still loses a read its owner loses, on the next request.
  - An owner holds at most `max_active_tokens` active (unrevoked, unexpired) PATs. The default is 10
    (`DC_MAX_ACTIVE_TOKENS`), with a stored override from 1 to 1000 in the `security` settings
    section. Each user counts separately, an Entra user by their own owner row.
  - One more is 409 `token-limit-reached` with `limit` and `active_count`, also under concurrent
    requests, because the owner row is locked `FOR UPDATE` before counting. Nothing is created or
    audited.
  - Tokens above a lowered limit are kept.
  - `name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `GET /api/v1/identity/pats`
  - Checked at the principal level, with no target folder.
  - The caller's own PATs only, keyset-paginated in id order (an empty page when there are none).
    Each item shows `status` (`active`, `expired` or `revoked`) and `last_used_at`, never the token
    or its secret. `last_used_at` is recorded in memory and flushed in batches, so it can lag by up
    to the flush interval (`DC_CREDENTIAL_USAGE_FLUSH_S`, default 60 s). The page also carries
    `active_count` (the caller's live PATs) and `max_active` (the effective limit), so a screen
    knows the cap without loading every page.
- `DELETE /api/v1/identity/pats/{credential_id}`
  - Checked at the principal level, with no target folder.
  - Revokes one of the caller's own PATs, effective on the next request.
  - Another owner's or an unknown id is 404, an already revoked one is 204 with no new event.
  - Audit `credential.revoked`.
- `GET /api/v1/identity/admin/pats`
  - Root-evaluated, Global admin only; a denial is 403, also for an Org admin.
  - Every user's PATs, keyset-paginated in id order, optional `owner` (a `local:` or `entra:`
    principal id) and `status` (`active`, `expired`, `revoked`) filters. Each item shows
    `owner_principal_id`, `name`, `read_only`, `expires_at`, `created_at`, `revoked_at`,
    `last_used_at` and `status`, and never a token, secret, public id or hash. A read, so a Global
    admin's PAT may list too.
- `DELETE /api/v1/identity/admin/pats/{credential_id}`
  - Root-evaluated, Global admin only, interactive sign-in only: a PAT or key gets 403
    `interactive-session-required`.
  - Revokes any user's PAT, effective on the next request.
  - An unknown id is 404, an already revoked one is 204 with no new event.
  - Audit `credential.revoked` with the admin as actor.

## Platform settings

- `GET /api/v1/identity/settings`
  - A ROOT permission: only a Global admin. Every other caller is 403, a Global reader and an Org
    admin included.
  - Answers `IdentitySettingsOut`: `sections`, the combined `etag` of all sections, and
    `choices.entra_tenants`.
  - `sections` follow the fixed tab order. Each is
    `{section, values, defaults, defaults_source, revision, etag, updated_at, updated_by}`. `values`
    are the stored overrides only, `defaults` the effective defaults, and `etag` is
    `"<section>-r<revision>"`.
  - The `mail` section also carries `mail`, a write-only state, and the other sections carry
    `mail: null`. The state shows:
    - the setup in force and its source, and the active server;
    - for each secret only `set`, `not-set` or `unreadable`;
    - the last test and send result;
    - the client secret expiry, with `days_left` and a `level`.
  - See the [settings reference](../admin/settings.md).
- `PUT /api/v1/identity/settings/{section}`
  - ROOT permission, Global admin only, interactive sign-in only: a PAT or key gets 403
    `interactive-session-required`. Body is the section's full overrides object (an omitted field
    resets to its default; unknown fields are 422 with a JSON Pointer). `If-Match` with the section
    ETag is required (428 without, 412 when stale). Unknown section 404
    `settings-section-not-found`.
  - 422 `validation-error` or `owner-not-allowed` for a tenant that is not configured or an owner
    that is not ROOT or a non-archived Organization. One audited `settings.updated` event per
    effective change (`before` and `after` are `{"<section>": {<stored overrides>}}`, ROOT scope).
  - The same values again is a 200 with no event.
  - The `mail` section is never saved here. It has its own route, which seals the secrets and asks
    for the admin's password. This route answers 409 `settings-dedicated-route` for it, with nothing
    written.
  - Answers `IdentitySettingsSectionOut` and an `ETag` header.
  - The `governance` section holds `mandatory_warn_days` (0 to 365), `default_odcs_api_version` (one
    of the vendored versions) and `require_lifecycle_reason`.
  - The `security` section is for identity only and never served to other services:
    - `local_signin_enabled` and `microsoft_signin_enabled`;
    - `credential_max_ttl_days` (1 to 3650) and `max_active_tokens` (1 to 1000, default 10, active
      access tokens per owner);
    - `max_sessions_per_user` (1 to 100, a strict integer, default 5, `DC_MAX_SESSIONS_PER_USER`). A
      password sign-in beyond it ends the user's oldest sessions with one `user.sessions_evicted`
      event, and never refuses the sign-in. A lowered limit touches nothing until that user's next
      sign-in;
    - `session_max_s` (3600 to 7776000), and `idle_timeout_s` (900 to 604800, at most the session
      length);
    - `lockout_account_threshold` (3 to 20), `lockout_ip_threshold` (10 to 500) and
      `lockout_max_lock_s` (60 to 86400);
    - `password_min_length` (12 to 128) and four `password_require_*` booleans.
  - The platform field `audit_retention_days` is `0` to keep events for ever, or else 90 to 36500.
  - The `notifications` section's `webhook_allowed_hosts` is a mandatory list of at most 100
    lowercase hostnames or `*.` wildcards, with no address, port or scheme. Contracts sends a
    webhook only to a listed host, and an empty list allows none. HTTPS only, no user information,
    globally routable addresses and the Helm private-host exemption stay the outer bound, and the
    list never widens it.
  - A deployment that already had webhook channels gets the list filled once, at first start:
    - Contracts posts the distinct hosts of its webhook channels that are not archived to identity's
      internal `POST /internal/v1/settings/webhook-hosts/seed`. The permission is
      `settings:seed-webhook-hosts`, on the notifier role only.
    - Identity seeds only when no list is stored. It writes a marker and one
      `settings.webhook_hosts_seeded` event, and never puts back a host an admin removed.
  - A deployment with no notifier key cannot read the list and allows no webhook host. The seed
    route is internal and not in the public path table. Saving `security` runs the sign-in lockout
    rules: both methods off is 422 `signin-lockout-risk`.
  - These changes are 409 `signin-lockout-risk`, with no event:
    - switching off the method the acting admin is signed in with;
    - turning local off without a configured Entra issuer and an active Entra Global admin;
    - turning Microsoft off without an active local Global admin.
- `PUT /api/v1/identity/settings/mail`
  - A ROOT permission, Global admin only, interactive sign-in only. A PAT or key gets 403
    `interactive-session-required`.
  - The router sits before `/settings/{section}`, so the generic route never sees this path.
  - Body `{values, secrets?, current_password?, step_up_grant?}`:
    - `values` is the mail section. `provider` is `smtp`, `graph` or `null`, with the matching
      `smtp` or `graph` object.
    - `secrets` holds the write-only `smtp_password` and `graph_client_secret`, at most 256 UTF-8
      bytes each. A longer or empty one is 422 with a fixed message, and the value is never echoed.
    - `current_password` is the acting local admin's own password.
    - `step_up_grant` is the single-use grant of an Entra admin's fresh Microsoft sign-in.
  - The checks run in this fixed order, under the settings lock:
    1. `If-Match` with the mail ETag `"mail-r<revision>"` is required: 428 without it, 412 when
       stale.
    2. What the mail service reports about itself. When it cannot be asked, the save is 503
       `service-unavailable`, so a save never goes ahead blind. While Helm manages mail, the save
       is 409 `settings-managed-by-helm`. Mailpit evaluation still accepts a save.
    3. The values.
    4. The secret rules. A change of provider needs that provider's secret in the same request. So
       does a change of SMTP host, port, encryption or user name, or of Graph tenant, client ID or
       mailbox. A provider with no stored secret needs one too. Without it, the save is 422
       `mail-secret-required` with the pointer of the missing slot. A stored secret is never kept
       for a new destination. A secret for the other provider is 422 too.
    5. For SMTP, a changed host or port is checked with the rules of `dc_core.mail`:
       `smtp_port_allowed`, `smtp_host_allowed`, a fresh `getaddrinfo` and `denied_address` on
       every answer. An IP literal is judged by its own address. The allow-lists come from the mail
       service's About, and the lookup is bound to 5 seconds. A refusal is 422 `validation-error`
       at `/body/values/smtp/port` ("This port is not allowed.") or `/body/values/smtp/host` ("This
       host could not be used."). The text is the same for every cause and never names the host or
       an address. An unchanged host or port is not checked again, and a Graph save is not
       resolved.
    6. The key that seals the secret: 503 `secret-store-unavailable` when the key is missing or the
       mail service cannot open it.
    7. The step-up. A destination change or any entered secret needs a confirmation (see the next
       bullet).
  - The step-up confirmation:
    - A local admin sends their own password. A missing one is 403 `step-up-required`. A wrong one
      is 403 `step-up-invalid` and counts on the same sign-in lockout as a login. A locked account
      is 429 `too-many-attempts` before any hashing.
    - An Entra admin sends `step_up_grant`. None is 403 `step-up-required`. A grant that is
      unknown, used, expired, of another principal or not a grant is 403 `step-up-invalid`.
    - The grant is spent by one atomic update inside the save's own transaction, so a refused or
      rolled-back save leaves it usable.
    - An account with neither path gets 403 `step-up-unavailable`.
    - None of these is a 401, so the UI keeps its session.
    - A change to the Graph secret expiry date alone needs neither a secret nor a password.
  - Saving one provider removes the other provider's sealed secret and keeps its non-secret fields.
  - The same values again is a 200 with no write and no event. Entering a secret again always bumps
    its generation.
  - One effective save writes one `settings.updated` event (audit target `mail`, ROOT scope):
    - `before` and `after` hold the non-secret values and, per secret, `{set, generation}`;
    - `after.mail_secret_changes` names each changed secret as `set`, `replaced` or `cleared`,
      never a value, hash or fragment.
  - Answers the mail section as `IdentitySettingsSectionOut` (values and write-only state) with the
    new `ETag`.
  - The generic `PUT /settings/{section}` and the settings import cannot change where mail goes.
- `POST /api/v1/identity/settings/mail/step-up/start` and
  `POST /api/v1/identity/settings/mail/step-up`
  - `settings:write`, the same gate as the save, for an Entra admin only. A local admin gets 403
    `step-up-unavailable`, and a PAT or key 403 `interactive-session-required`.
  - `start` answers `{nonce, expires_at}`. The nonce is `secrets.token_urlsafe(32)`, valid 5
    minutes and bound to the principal and the purpose `mail-settings`. An admin has at most five
    open.
  - The second call takes `{id_token}`, at most 8192 characters (a longer one is 422). It checks the
    token, then answers `{grant, expires_at}`: valid 10 minutes, single use.
  - The token check:
    - It allows `RS256` only. The key comes from the Entra issuer entry, through the verifier's
      async key cache.
    - It requires the entry's `iss`, and an `aud` from `DC_MAIL_STEP_UP_AUDIENCES` or the entry's
      audiences. The chart renders `DC_MAIL_STEP_UP_AUDIENCES` from `ui.entra.clientId`.
    - It requires the claims `exp`, `iat`, `nonce`, `oid` and `tid`. Then `tid` and `oid` must
      equal the caller's.
    - A token with `scp` is an access token and is refused.
    - The nonce is spent in its own transaction by the first verified token that names it, so a
      later refusal cannot be retried with it.
    - `auth_time` is mandatory. Missing is 403 `step-up-unavailable`. Older than
      `DC_MAIL_STEP_UP_MAX_AUTH_AGE_S` (300, allowed 60 to 900), or later than the clock, is 403
      `step-up-invalid`.
  - Every other failure is 403 `step-up-invalid`, never 401. Only a Microsoft key outage is 503
    `service-unavailable`.
  - Table `mail_step_up` stores only SHA-256 digests. No token reaches a log, an event or an error
    body.
  - The request field `step_up_grant` of the save carries the grant.
- `DELETE /api/v1/identity/settings/mail`
  - The same gate as the save, and `If-Match` is required. Returns mail to the Helm default: clears
    the stored values and both sealed secrets. It needs no confirmation, works under Helm management
    and when the mail service cannot be asked. Writes one `settings.updated` event that lists each
    removed secret as `cleared`.
  - Resetting a section that holds nothing is a 200 with no write and no event. Answers the mail
    section and its `ETag`.
- `GET /internal/v1/settings/mail`
  - `mail:send` (the mail service's own permission). The active provider's destination and its
    sealed secret envelope (`{v, kid, ct}`), never a plaintext secret, with the ETag
    `"mail-r<revision>"`.
  - A matching `If-None-Match` is 304. It reads the database directly, so a save is seen by the next
    pull on any identity replica. Not routed by the gateway.
- `POST /api/v1/identity/settings/mail/test`
  - The same gate as the save: only a Global admin, with an interactive sign-in. A PAT or key gets
    403 `interactive-session-required`.
  - The body model has no fields (`extra="forbid"`, and a body is optional), so a request can never
    name a recipient.
  - The recipient comes from the acting principal. A local user gets the stored email. An
    Entra user gets the sign-in name, when the mail service would accept it as an address.
    Otherwise the answer is 409 `mail-test-no-address` or `mail-test-address-unusable`, before
    anything is sent or counted.
  - The limiter runs after that check: 5 tests per 10 minutes per principal, and 30 per hour per
    process (429 `too-many-attempts` with `Retry-After`).
  - Identity calls the mail service with the caller's own bearer token and a fixed subject and body.
    It waits at most `DC_MAIL_TEST_TIMEOUT_S` (30).
  - Every result is a 200 `{outcome, sent_to, tested_at}`. The outcome is `accepted`, or a
    `MAIL_FAILURE_CODES` value read from a 503 `mail-delivery-failed` problem. The other outcomes:
    - `config-unavailable` for 503 `mail-config-unavailable`;
    - `recipient-deferred` and `recipient-refused`, from the counts of a 200;
    - `mail-unreachable` for anything else: a code outside the closed set, a timeout or an
      unreadable answer.
  - No server text is passed on. `sent_to` is set only for `accepted`.
  - One unit of work stores the last test (outcome, time, principal ID) in `mail_status`. It writes
    one `settings.mail_test` event whose `after` is `{outcome}`, with no address.
  - The mail service's write-back reports the same send as the last send.
- `POST /internal/v1/settings/mail/status`
  - `mail:report-status`: a ROOT write held by the `notifier` role and the Global admin, not
    limited to interactive sessions. Internal, and never routed by the gateway.
  - The body is `MailStatusIn{outcome}` with a `MailOutcome` value. An unknown value or an extra
    field is 422. The answer is 204.
  - It writes `last_send_outcome` and the database time to `mail_status`. One identity process
    writes at most once per outcome change, or once a minute for the same outcome.
  - It records status, not a change, so it writes no audit event.
- `GET /api/v1/identity/settings/public`
  - A principal-level read: any signed-in principal that is not restricted.
  - Answers the active announcement banner (`null` outside its window), and the Entra default tenant
    and owner that fill in the Register dialogs.
  - It also answers the effective `default_odcs_api_version`, `require_lifecycle_reason`,
    `credential_max_ttl_days` and `password_rules`. Each is the stored value, or else the owning
    service's environment default as last reported, or else the built-in one.
  - `Cache-Control: private, max-age=30`.
- `GET /api/v1/identity/settings/export`
  - A versioned download `contractum-settings-<UTC date>.json`:
    `{format: "contractum-settings", format_version: 1, exported_at, sections}` with the stored
    overrides of every section only (no secret, no view-only data; the `mail` section is values
    only).
- `POST /api/v1/identity/settings/import`
  - Body is an export file (capped at 256 KiB, parsed with the depth-capped loader; 413 over the
    cap). `?dry_run=true` (the default) answers the field-level diff
    `{dry_run, changes[{section, field, before, after}], etag}` and writes nothing.
  - `dry_run=false` needs `If-Match` with the combined ETag: 428 without it, 412 when stale. It runs
    in one transaction and writes one `settings.imported` event (`aggregate_id` `import`).
  - An unknown format, version, section or field is 422 `settings-import-invalid` with a JSON
    Pointer. A section missing from the file stays unchanged.
  - A `mail` section cannot say where mail goes. The import is 422 `settings-import-invalid` at the
    field's pointer, also on a dry run, when a field differs from the saved setup. The fields are
    the provider, the SMTP host, port, encryption and user name, and the Graph tenant, client ID and
    mailbox. An example pointer is `/sections/mail/smtp/host`.
  - Of the mail setup, import can change only the expiry date of the Graph client secret, and an
    import never touches a secret.
  - A `security` section runs the same lockout rules as the PUT, with the importing admin as the
    actor, also on a dry run. Both methods off is 422 `settings-import-invalid`; the other lockout
    cases are 409 `signin-lockout-risk`.
- `GET /api/v1/identity/settings/entra/overview`
  - View only.
  - Answers the configured Entra tenants (issuer, audiences), and whether the Graph client and its
    secret file are configured, never the content.
  - It also answers the client secret expiry
    `{status: known|unknown|not-configured, expires_at, days_left, reason}`, read from Graph
    (`endDateTime` only). The value is cached for 10 minutes, or 60 seconds after a failure.
  - Never returns a secret or a credential hint.
- `POST /api/v1/identity/settings/entra/test`
  - Interactive. Requests a Graph token and one Graph call.
  - Answers `{result, tenant_id, checked_at}` with `result` one of `ok`, `not-configured`,
    `token-refused`, `graph-forbidden`, `graph-throttled`, `graph-unreachable`, `graph-error`. At
    most 6 per minute per principal (429 `too-many-attempts` with `Retry-After`). Not audited (it
    changes no state).
- `GET /api/v1/identity/settings/about`
  - Answers the version, commit, build time, database state and migration head of identity,
    contracts, validation, audit and mail.
  - Identity asks the other services in parallel, with the caller's own bearer token and 3 seconds
    each. A failure reads `status: "unreachable"`.
- `POST /api/v1/identity/settings/notifications/preview`
  - Global admin only.
  - Body `{event_type, subject?, body?}`. `event_type` is one of the seven notice types or
    `generic`. An omitted `subject` or `body` previews the default.
  - Renders the template with the shared safe renderer over a fixed sample, and answers
    `{subject, body}`. The sample has the ODCS ID `orders`, the SemVer `1.2.0` and the card
    "Analytics team". It adds a sunset 30 days ahead, two detail lines and, for the breaking type, a
    two-line breaking block.
  - An invalid template is 422 `validation-error` with the pointer `/subject` or `/body`.
  - 422 for an unknown `event_type` or extra field. Not audited (it changes no state).
- `POST /api/v1/contracts/settings/test-email`
  - A ROOT permission for the Global admin only, with an interactive sign-in. A PAT or key gets 403
    `interactive-session-required`, and any other caller 403.
  - Body `{to}`: a plain ASCII address of at most 254 characters, with no display name and none of
    `<>()[],;:"\`. Anything else is 422 `validation-error`, extra fields included. The body is
    capped at 1 KiB (413).
  - Sends the fixed message `[Contractum] Test email` through the mail service, with the **caller's
    own** bearer token. The sender is the stored sender of **Admin > Settings > Notifications**, or
    else `DC_SMTP_FROM`.
  - Answers `{outcome, error_code}`. `outcome` is `sent`, `refused`, `unavailable` or
    `not-configured`, and `error_code` is a fixed delivery code or null.
  - The codes are `mail-<code>` for a closed mail failure code, `mail-config-unavailable`,
    `mail-http-<status>` and `mail-recipients-refused`. The closed code `smtp-not-configured`
    answers `not-configured`, and `recipient-refused` answers `refused`. Every other failure answers
    `unavailable`.
  - At most 5 per 10 minutes per principal, and 30 per hour per process (429 `too-many-attempts`
    with `Retry-After`).
  - Every attempt that reaches the send step writes one `settings.test_email_sent` event:
    `aggregate_type` `platform_settings`, `aggregate_id` `notifications`, and an empty scope, so
    only ROOT sees it. Its `after` is `{recipient_domain, outcome, error_code}`.
  - The full address is never stored, logged or audited.

## Service accounts

- `POST /api/v1/identity/service-accounts`
  - Checked on the owner (ROOT or an Organization; Global admin or the Organization's admin;
    interactive sign-in only: a PAT or key gets 403 `interactive-session-required`).
  - Body `owner_folder_id`, `name` (1 to 100 characters). The principal id is `sa:<uuid>`
    (`principal_id` in the response). A Project or Team owner is 422 `owner-not-allowed`, another
    Organization is 404, the same name (case-insensitive) twice under one owner is 409 `conflict`.
  - Audit `service_account.created`.
  - `name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `GET /api/v1/identity/service-accounts`
  - Checked at the principal level, with no target folder.
  - Trimmed to owners where the caller holds `service-account:read`.
  - Keyset-paginated in id order, optional `owner_folder_id` filter.
  - An empty page when the caller can read none.
- `GET /api/v1/identity/service-accounts/{service_account_id}`
  - Checked on the owner.
  - An unknown id and an unreadable one are the same 404.
- `PATCH /api/v1/identity/service-accounts/{service_account_id}`
  - Checked on the owner (interactive sign-in only).
  - Body `name` only.
  - Audit `service_account.renamed` (no event when unchanged).
  - `name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `POST /api/v1/identity/service-accounts/{service_account_id}/keys`
  - Checked on the owner (interactive sign-in only).
  - Body `name` and a required `expires_at` with a time zone. It must be ahead and at most
    `DC_CREDENTIAL_MAX_TTL_DAYS` away (422 `expiry-out-of-range`).
  - An account holds at most two active (unrevoked, unexpired) keys, also under concurrent requests.
    A third is 409 `credential-limit-reached`.
  - When the effective `max_active_tokens` is below two, an account at that limit gets 409
    `token-limit-reached` (`limit`, `active_count`) instead.
  - A deactivated account is 409 `conflict`. The 201 response carries the `dcp_` token once.
  - Audit `credential.created` (no token, secret, hash or public id).
  - Every service accepts the key as `Authorization: Bearer dcp_...`, as principal `sa:<uuid>`.
    It holds only what grants to that ID allow, directly or through a local group.
  - `name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `GET /api/v1/identity/service-accounts/{service_account_id}/keys`
  - Checked on the owner.
  - Answers both keys with `status` (`active`, `expired`, `revoked`), `expiring_soon` and the
    batched `last_used_at`. So an owner sees which key a pipeline still uses before revoking the
    other.
  - `expiring_soon` means active and expiring within `DC_CREDENTIAL_EXPIRY_WARNING_DAYS` (default
    14). `last_used_at` can lag by `DC_CREDENTIAL_USAGE_FLUSH_S`.
  - Never the token, public id, secret or hash.
- `DELETE /api/v1/identity/service-accounts/{service_account_id}/keys/{key_id}`
  - Checked on the owner (interactive sign-in only).
  - Revokes one key, effective on its next request.
  - A key of another account or an unknown id is 404, an already revoked one is 204 with no new
    event.
  - Audit `credential.revoked`.
- `POST /api/v1/identity/service-accounts/{service_account_id}/deactivate`
  - Checked on the owner: a Global admin, or the Org admin of an account owned by an Organization.
    Interactive sign-in only: a PAT or key gets 403 `interactive-session-required`. An unreadable or
    unknown account is 404.
  - One transaction turns the account inactive and revokes every key it owns, so each key gets 401
    on the next request.
  - The one `service_account.deactivated` event carries a `revoked` object
    `{refresh_tokens, refresh_token_ids, credentials, credential_ids}`. It lists every revoked key
    row ID in ID order. `refresh_tokens` is 0, and it never holds a public ID, secret or hash.
  - An already inactive account is 200 with no event.
  - Creating a key on an inactive account is 409.
- `POST /api/v1/identity/service-accounts/{service_account_id}/reactivate`
  - Checked on the owner (interactive only).
  - One `service_account.reactivated` event. Revoked keys stay revoked: new keys must be created
    after reactivation. An already active account is 200 with no event.

## Contracts

- `POST /api/v1/contracts/folders/{folder_id}/contracts`
  - Checked at the target folder: any kind (ROOT, Organization, Project or Team), not archived.
  - The document's top-level `name` follows the name rule (see
    [Names](api-design-decisions.md#names)), 422 `validation-error` at `/name`.
- `POST /api/v1/contracts/folders/{folder_id}/contracts/from-template`
  - JSON body `template_id`, `template_version`, `odcs_id` (1 to 255 characters), `overrides`.
  - The document's top-level `name` follows the name rule (see
    [Names](api-design-decisions.md#names)).
- `POST /api/v1/contracts/folders/{folder_id}/contracts/starter`
  - JSON body `odcs_id` (1 to 255 characters, `dc_odcs.MAX_ODCS_ID_LENGTH`), `name`, optional
    `notation` (`odcs`).
  - A server-generated ODCS starter (`apiVersion` v3.2.0, version `0.1.0`, status `draft`).
  - `name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `POST /api/v1/contracts/folders/{folder_id}/contracts/from-version`
  - Checked at the target folder: any kind (ROOT, Organization, Project or Team), not archived.
  - JSON body `source_contract_id`, exactly one of `source_version` (SemVer) or `source_draft_id`,
    and `odcs_id`.
  - The source needs `contract:read-published` (published versions), `contract:publish` (unpublished
    versions) or `contract:read` (drafts) at its folder, else the unknown-contract 404. Content is
    copied with only the top-level `id` replaced, never linked.
  - The origin (`origin.contract_id`, `origin.version_id`) is recorded.
  - One access event on the source contract, scoped to the source folder.
  - `odcs_id` is 1 to 255 characters.
  - The copied document's top-level `name` follows the name rule (see
    [Names](api-design-decisions.md#names)).
- `GET /api/v1/contracts/contracts`
  - Checked at the principal level, with no target folder.
  - List / search, keyset-paginated.
  - Three scopes decide the rows: `contract:read-metadata`, `contract:read` and
    `contract:read-published`.
  - A caller who holds only `contract:read-published`, such as a Consumer, sees a contract only once
    it has a Latest. Every field, and every `q`, `name`, `status`, `domain` and `tags` match, then
    comes from the Latest, never from a newer draft.
  - 503 `service-unavailable` when identity cannot answer a scope (never an unfiltered page).
  - The `odcs_id` filter is at most 255 characters.
- `GET /api/v1/contracts/contracts/{contract_id}`
  - Held by every role that can see contracts, so a denied view is always 404.
  - Metadata as JSON, content fields redacted for a `contract:read-metadata` holder without
    `contract:read`.
  - A caller who holds only `contract:read-published` gets the Latest with content visible, and the
    unknown-contract 404 for a contract that has no Latest.
  - `latest_version` (`version_id`, `semver`) is null before the first publish.
  - `version` and the content fields describe the head row. Once a Latest exists, the head row is
    the Latest for every caller; before that, the newest draft. Read newer drafts through the
    drafts routes.
- `DELETE /api/v1/contracts/contracts/{contract_id}`
  - Visible via `contract:read`. Editors and admins hold the permission. A Team reader gets 403. A
    Consumer, a Policy Manager and anyone who cannot read the contract get the unknown-contract 404.
  - Soft delete, 204 without a body (see [Soft delete](api-design-decisions.md#soft-delete)).
  - An already deleted contract is the unknown-contract 404.
  - A contract with drafts only can be deleted.
  - 409 `folder-archived` in an archived subtree.
  - 409 `contract-referenced` while another contract's published version links to it (see [Contract
    references (delete guard)](api-design-decisions.md#contract-references-delete-guard)).
  - 409 `contract-pinned` while any card has an active pin on any of its versions (`reasons` array
    naming every pinning card; no notice and no event).
  - Audit `contract.deleted` (metadata only).
- `POST /api/v1/contracts/contracts/{contract_id}/restore`
  - Held by Organization admins and Global admins only, with its own visibility. An editor, a Team
    admin, a Project admin, anyone else and an unknown ID get the same unknown-contract 404.
  - Restores a soft-deleted contract (see [Soft delete](api-design-decisions.md#soft-delete)).
  - 200 with the contract metadata.
  - Restoring a contract that is not deleted is a 200 no-op without an event.
  - 409 `folder-archived` in an archived subtree.
  - 409 `contract-referenced` when a published version of the contract links to a soft-deleted
    contract (`deleted_target_count`, never named; restore the target first).
  - Audit `contract.restored` (metadata only).
- `GET /api/v1/contracts/contracts/{contract_id}/document`
  - Original bytes by default, `Accept` converts.

## Drafts

- `GET /api/v1/contracts/contracts/{contract_id}/drafts`
  - The contract's drafts with declared version, revision and ETag.
  - Drafts are never shown to `contract:read-published`-only callers.
- `GET /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}`
  - Draft metadata, `ETag` header.
  - Never shown to `contract:read-published`-only callers.
- `GET /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/document`
  - The exact draft bytes (`Accept` converts, with a `-json`/`-yaml` ETag),
    `Cache-Control: private, no-cache`.
  - Never shown to `contract:read-published`-only callers.
- `POST /api/v1/contracts/contracts/{contract_id}/drafts`
  - JSON body: exactly one of `from_version` or `from_draft_id`, plus `bump`. `from_version` is the
    SemVer of a published or unpublished version, and `from_draft_id` a draft of the contract.
    `bump` is `major`, `minor` (the default), `patch` or `none`.
  - 201 with the draft (revision 1, `base_version_id` the source id), the structural report and the
    advisory `validation` report, `Location` the new draft, `ETag` `"r1"`.
  - The copy keeps the source bytes and media type, with only the top-level `version` token
    changed. `none` copies the bytes verbatim. A source `version` that is not valid SemVer is copied
    unchanged.
  - 409 `draft-limit-reached` at `DC_MAX_DRAFTS_PER_CONTRACT` (default 25).
  - Audit `contract.draft_created`.
- `PUT /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}`
  - Body is the raw document.
  - `If-Match` with the draft's strong ETag (`"r<revision>"`) is required (428 without, 412 when
    stale or weak; see [Conditional requests](api-design-decisions.md#conditional-requests)).
  - The document `id` must stay the contract's ODCS ID.
  - The response carries the structural report and the advisory `validation` report (see [Validation
    on save](api-design-decisions.md#validation-on-save)).
  - Audit `contract.draft_updated`.
- `DELETE /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}`
  - Discards a draft.
  - `If-Match` with the draft's strong ETag is required (428 without, 412 when stale or weak).
  - 204 without a body.
  - 409 `draft-already-published` for a published id and 409 `last-draft-protected` for the only row
    of a never-published contract.
  - Audit `contract.draft_deleted`.
- `POST /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/validate`
  - A Policy Manager without a contract role gets the same 404 or 403 as for any unreadable draft.
  - The answer, the 404 for a published or unknown draft and the 503 are in
    [Validation on save](api-design-decisions.md#validation-on-save).
- `POST /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/publish`
  - `If-Match` with the draft's strong ETag is required (428 without, 412 when stale).
  - The stored bytes first go through the publish gate (see
    [The publish gate](api-design-decisions.md#the-publish-gate)). A refusal is 422
    `contract-validation-failed` with the report and `run_id`, audited as
    `contract.version.publish_refused`. When validation cannot answer, the answer is 503
    `validation-unavailable`.
  - The draft is published in place and the first publish becomes the Latest.
  - 201 body `version_id` (the draft id), `contract_id`, `semver` (the document's own `version`),
    `status` (`latest`), `lifecycle` (`published`), `content_sha256`, `etag` (`"<content_sha256>"`),
    `fetch_url`.
  - `Location` is `fetch_url`.
  - The version records `validation_run_id`, `pinned_rule_sets`, `engine_version` and `schema_sha`
    and the audit event `contract.version_published` carries `validation_run_id` and
    `pinned_rule_sets`.

## Attached rule sets

- `GET /api/v1/contracts/contracts/{contract_id}/rule-sets`
  - Checked at the contract's folder, so a Policy Manager reads it without content access. A caller
    who cannot read the contract, and an unknown or deleted contract, get the same 404.
  - The rule sets attached to the contract, `{items, attachments_revision}`, each item
    `{rule_set_id, rule_set_name, version ("latest" or a number), attached_by, attached_at}`,
    ordered by lower-cased name then id.
  - A contract without attachments is `{"items": [], "attachments_revision": 0}` (see [Attached rule
    sets](api-design-decisions.md#attached-rule-sets)).
- `PUT /api/v1/contracts/contracts/{contract_id}/rule-sets/{rule_set_id}`
  - 403 for a reader, 404 for a caller who cannot read the contract, 409 `folder-archived`.
  - Optional body `{"version": "latest" | n}` (default `latest`).
  - The rule set must be a published rule set visible at the contract's folder, with a version that
    is not deprecated. Otherwise the answer is 422 `rule-set-not-attachable`. The answer is the same
    for an unknown set, another branch's set, a set never published and a deprecated choice.
  - 422 `validation-error` when a new attachment would exceed `DC_MAX_ATTACHMENTS` (default 50, the
    same limit validation applies to a run) attached rule sets.
  - Answers one of these:
    - 201 `created` with `Location`;
    - 200 `updated`: another version spec;
    - 200 `unchanged`: the same spec, with no write and no event;
    - 200 `mandatory`: the set already applies to the folder as mandatory, with no row and no
      event.
  - Body `{attachment, status, attachments_revision}`.
  - 503 `validation-unavailable` when validation cannot say whether the set is visible.
  - Audit `contract.ruleset_attached`.
- `DELETE /api/v1/contracts/contracts/{contract_id}/rule-sets/{rule_set_id}`
  - 403, 404 and 409 as for attaching.
  - Answers 204.
  - 404 when the rule set is not attached (a mandatory set is never an attachment, so it cannot be
    detached).
  - Audit `contract.ruleset_detached`.

## Versions

- `GET /api/v1/contracts/contracts/{contract_id}/versions`
  - A Consumer holds the permission.
  - Every visible version as `items`, highest SemVer precedence first (`2.0.0` > `2.0.0-rc.10` >
    `2.0.0-rc.2` > `1.2.0`), unpaginated and without a count.
  - Each item has `version_id`, `contract_id`, `semver`, `status`, `lifecycle`, `deprecated`,
    `deprecated_at`, `sunset_date`, `content_sha256`, `etag`, `size_bytes`, `media_type`,
    `odcs_api_version`, `published_at`, `published_by` and `fetch_url`.
  - `status` is derived: `latest`, `preview` or `older`. `lifecycle` is `published`, or
    `unpublished` only for holders of `contract:publish`.
  - `validation_run_id`, `pinned_rule_sets`, `engine_version` and `schema_sha` say what the version
    was checked against. They are null for a version published before the publish gate recorded
    them.
  - Drafts are never listed.
  - An empty `items` list is returned only to `contract:read` holders, a caller with only
    `contract:read-published` gets the unknown-contract 404 when the contract has no Latest.
- `GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}/metadata`
  - The same fields as one list item (the four validation fields included), `ref` as on the fetch
    route.
  - A draft, an unknown ref and a contract without a Latest (for a published-only caller) are the
    same 404.
- `GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}`
  - `ref` is the `latest` alias or a strict SemVer 2.0.0 string.
  - Serves published rows (and, for `contract:publish` holders only, unpublished ones).
  - A draft, an unknown ref, an unreadable contract and, for a caller without `contract:read`, a
    contract with no Latest are the same 404.
  - Answers the stored bytes, byte for byte, with the stored `Content-Type`. `Accept` for the other
    format returns a converted rendering (see
    [Document representations](api-design-decisions.md#document-representations)).
  - Headers: the strong `ETag` `"<content_sha256>"`, with a `-json` or `-yaml` suffix for a
    conversion, plus `Vary: Accept`, `X-Content-Type-Options: nosniff` and
    `Cache-Control: private, no-cache`.
  - `If-None-Match` follows [Conditional requests](api-design-decisions.md#conditional-requests). A
    304 has no body and carries the same `ETag`, `Vary` and `Cache-Control`.
  - Build metadata in `ref` is ignored (`1.0.0+x` is `1.0.0`) and a ref that is not `latest` or
    strict SemVer is the unknown 404.
- `GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}/validation-report`
  - The same policy and visibility as the version fetch. A Policy Manager without a contract role,
    and an editor of another team, get the 404 of an unknown contract.
  - `ref` is `latest` or strict SemVer.
  - 200 `contract_id`, `version_id`, `semver`, `run_id`, `content_sha256`, `engine_version`,
    `dsl_version`, `schema_sha`, `validated_at`, `pins`, `report` (the stored publish report with
    `compatibility` and `ref_facts`, see [Validation runs and
    reports](api-design-decisions.md#validation-runs-and-reports)).
  - The 404 `validation-report-not-recorded`, the `ETag`, the 304 and the 503 are in
    [Stored validation reports](api-design-decisions.md#stored-validation-reports).
- `GET /api/v1/contracts/contracts/{contract_id}/diff`
  - A ref is strict SemVer, `latest`, or a draft id for a caller holding `contract:read` at the
    folder.
  - Each ref follows the version visibility rules. These all get the same 404:
    - an unknown draft ID;
    - a Policy Manager without a contract role;
    - a Consumer that names an unpublished version or a draft.
  - Answers 200 with these members:
    - `from` and `to`: `ref`, `kind` (`version` or `draft`), `version_id`, `semver` and
      `content_sha256`;
    - `classifier_version`;
    - `required_bump`: `major`, `minor`, `patch` or `none`, from the change classes;
    - `counts`, `changes` (the change shape of the report) and `changes_total`;
    - `truncated`: more than 10,000 changes;
    - `next_cursor`.
  - An invalid `limit` or `cursor` is 422.
  - Direction, paging, ordering and the `ETag` are in
    [Changelog between two versions](api-design-decisions.md#changelog-between-two-versions).
- `POST /api/v1/contracts/contracts/{contract_id}/versions/{ref}/promote`
  - Visible via `contract:read`: a Consumer or Policy Manager gets the unknown-contract 404, a Team
    reader 403, an archived folder 409 `folder-archived`.
  - Write routes address a version by strict SemVer only, the `latest` alias is read-only (404).
  - Promotes a published Preview or older version to the Latest, and clears the promoted version's
    deprecation. The previous Latest becomes `preview` or `older` by SemVer, so exactly one Latest
    exists at all times.
  - 200 with the version's metadata (`status` `latest`).
  - Promoting the current Latest is a 200 no-op without an event.
  - 409 `version-not-published` for an unpublished version.
  - The contract row is locked first.
  - Audit `contract.version_promoted` (before/after name the old and new Latest id and SemVer, never
    document content).
- `POST /api/v1/contracts/contracts/{contract_id}/versions/{ref}/unpublish`
  - With the same visibility and denial rules as promote. A Team reader gets 403, a Consumer and a
    Policy Manager the 404 of an unknown contract, and an archived folder 409 `folder-archived`.
    `ref` must be a SemVer.
  - Hides a published version from every caller without `contract:publish` (list, metadata and fetch
    answer the unknown-contract 404) while the row and its bytes stay.
  - Owners still list and fetch it with `lifecycle` `unpublished`.
  - 200 with the metadata.
  - Already unpublished is a 200 no-op without an event.
  - 409 `latest-version-protected` for the current Latest (promote another version first; the
    database also rejects it).
  - 409 `version-pinned` while any card actively pins the version. The `reasons` array names every
    pinning card. The cards are notified through a `contract.version_unpublish_blocked` event,
    throttled per card and version (see [Blocked lifecycle
    operations](api-design-decisions.md#blocked-lifecycle-operations)).
  - A number is never reused (a draft declaring it gets 409 `semver-conflict`).
  - The body is an optional `{"reason"}`: 1 to 500 characters, trimmed, and extra fields are 422.
  - The reason is **required** while the Global admin setting "require a reason" is on. Without it,
    the answer is 422 `lifecycle-reason-required`, before any lock is taken.
  - Audit `contract.version_unpublished` (`after.reason` when given).
  - A refused unpublish with pinning cards records one `contract.version_unpublish_blocked` event
    (`version_id`, `semver`, `notify_card_ids`).
- `POST /api/v1/contracts/contracts/{contract_id}/versions/{ref}/republish`
  - With the same visibility and denial rules as promote. A Team reader gets 403, a Consumer and a
    Policy Manager the 404 of an unknown contract, and an archived folder 409 `folder-archived`.
    `ref` must be a SemVer.
  - Restores an unpublished version with the same bytes and ETag as a Preview or an older version by
    SemVer, never automatically the Latest.
  - 200 with the metadata.
  - Republishing a published version is a 200 no-op without an event.
  - 409 `contract-referenced` when the version links to a soft-deleted contract
    (`deleted_target_count`, never named).
  - Audit `contract.version_republished`.
- `POST /api/v1/contracts/contracts/{contract_id}/versions/{ref}/deprecate`
  - Same visibility and denial rules as promote.
  - JSON body `{"sunset_date": "YYYY-MM-DD", "reason"?}`. Unknown fields are 422.
  - `reason` has 1 to 500 characters and is trimmed. The service requires it while the Global admin
    setting "require a reason" is on: 422 `lifecycle-reason-required` before any lock is taken. The
    event records it, and the deprecated notice carries it as `{reason}`.
  - The date must be today or later in UTC (422 `invalid-sunset-date`).
  - Flags a published version as deprecated (the "Deprecated" status is this `deprecated` flag plus
    `sunset_date`, orthogonal to latest, preview and older).
  - The current Latest may be deprecated.
  - List and metadata show `deprecated` true, `deprecated_at` and `sunset_date`.
  - Every fetch of the version (200 and 304) and its metadata carry the
    [deprecation headers](api-design-decisions.md#deprecation-headers):
    `Deprecation: @<unix seconds of deprecated_at>` (RFC 9745) and
    `Sunset: <HTTP-date at 23:59:59 GMT of the sunset date>` (RFC 8594).
  - The file is never edited and stays fetchable before and after the sunset date.
  - The same date again is a 200 no-op without an event, a different date changes only `sunset_date`
    (one event, `deprecated_at` kept).
  - Promoting a deprecated version clears the deprecation.
  - 409 `version-not-published` for an unpublished version.
  - Audit `contract.version_deprecated` (`after.reason` when given).

- `GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}/meanings`
  - The version fetch's policy (`contract:read-published` at the contract's folder) and its
    visibility: an unpublished version is the reader's 404, recorded under `contract:publish`.
  - One best-effort access event per 200, like a document read (`media_type`
    `application/json`).
  - The four term text fields only for terms the caller may read; otherwise `available` is
    false. The term scopes are read only when a bound term is in the contract's chain.
- `GET /api/v1/contracts/contracts/{contract_id}/glossary-updates`
  - `contract:update` at the contract's folder; a refusal is the uniform 404.
- `GET /api/v1/contracts/glossary-updates?cursor=`
  - Principal-level `contract:list`, trimmed in SQL to the caller's `contract:update` scope. An
    empty scope is an empty page; an outage is 503. Keyset pages of 50 by contract id, no count.

## Rule impact

- `POST /api/v1/contracts/governance/rule-set-dry-runs`
  - Held by the Policy Manager and the Global admin, checked at the rule set's folder. Contracts
    learns the folder from validation's `GET /api/v1/validation/rule-sets/{rule_set_id}`, with the
    caller's token. An unknown ID, a rule set the caller cannot read and a platform set get the same
    404. No contract is queried before the check.
  - JSON body `{rule_set_id, version: n \| "draft", folder_id?, cursor?}`. The body is read only
    after authentication, and capped at `DC_IMPACT_REQUEST_MAX_BYTES` (4096; 413
    `payload-too-large` above it).
  - Unknown fields, a version other than a positive integer or `"draft"`, and a malformed cursor are
    422 `validation-error`.
  - Lists the next page of contracts that are not deleted and have a Latest version, under the rule
    set's folder, inside the caller's `ruleset:dry-run` scope. With `folder_id`, the page also stays
    under that folder. A `folder_id` outside the rule set's subtree is an empty page with no
    evaluation.
  - Checks each Latest as if the version were enforced, and answers 200
    `{rule_set_id, version, scope_folder_id, items, summary, next_cursor, total_in_scope}`:
    - each item is
      `{contract_id, name, odcs_id, folder_id, latest_semver, status, would_block, counts {fail, error, warn}, failing_rules}`;
    - `summary` is `{would_fail, would_error, pass, hidden}`.
  - Pointers, hidden contracts, the counts and the audit event `governance.rule_set_dry_run` are in
    [Rule impact](api-design-decisions.md#rule-impact-dry-runs-and-compliance-drift).
- `GET /api/v1/contracts/governance/drift`
  - Held by the Policy Manager, the Org admin and the Global admin, checked at `folder_id`.
  - A missing or malformed `folder_id` is 422 before any authorization call. A folder the caller
    cannot see is 404, and a folder reader without the permission gets 403.
  - Pages through the published contracts under the folder, inside the caller's
    `governance:drift-read` scope. Each Latest is checked against the current mandatory resolution
    of its own folder.
  - Answers 200
    `{folder_id, items: [{contract_id, name, odcs_id, folder_id, latest_semver, status: drifted\|at_risk\|unparseable, counts, failing_rules, pinned_rule_sets, current_versions: [{rule_set_id, name, version_no, mode}]}], summary {drifted, at_risk, compliant, unparseable, hidden}, next_cursor, total_in_scope}`.
  - Compliant contracts are counted, not listed. Pointers and the audit event
    `governance.drift_read` are in
    [Rule impact](api-design-decisions.md#rule-impact-dry-runs-and-compliance-drift).

## Subscribers of a contract

- `GET /api/v1/contracts/contracts/{contract_id}/subscribers`
  - Checked at the contract's folder (Team reader and up, Org and Global reader, editors, admins).
  - A Consumer, a Policy Manager, a caller who cannot read the contract and an unknown or deleted
    contract all get the same unknown-contract 404.
  - Lists the cards with an **active** pin on the contract; ended pins never appear.
  - Keyset-paged with `limit` (1 to 100, default 50) and an opaque `cursor`, with no total. An
    invalid limit or cursor is 422.
  - Pages follow the order of subscription IDs (UUIDv7), and each page is grouped by version. So a
    version's cards may continue on the next page, and the same `version_id` can appear on
    consecutive pages. Clients merge entries by `version_id`. Walking every page visits each active
    pin exactly once.
  - Body `{contract_id, versions, next_cursor}`:
    - each version is `{version_id, semver, deprecated, sunset_date, cards}`, by SemVer precedence,
      highest first within a page;
    - each card is exactly
      `{card_id, subscription_id, name, description, contacts, pinned_at, pinned_by}`, ordered by
      `pinned_at`, then `card_id`;
    - `subscription_id` is the pin's own ID, the one the remove route takes, and `contacts` are as
      stored.
  - A card of another organization shows only its pins on this contract: never its members, delivery
    channels, webhook URL or its subscriptions to other contracts.
  - A contract with no active pins is `{"contract_id": ..., "versions": [], "next_cursor": null}`.
- `POST /api/v1/contracts/contracts/{contract_id}/subscriptions/{subscription_id}/remove`
  - Checked at the contract's folder; no new permission. A Team reader gets 403. A Consumer, a
    Policy Manager and a caller who cannot read the contract get the 404 of an unknown contract. An
    archived folder is 409 `folder-archived`.
  - JSON body `{"reason": "..."}` is required (stripped, 1..500 characters, control characters other
    than newline refused, unknown fields 422).
  - A subscription of another contract or an unknown id is the unknown 404.
  - Ends the pin with `end_reason` `removed_by_admin`, `end_note` the reason and `ended_by` the
    caller. Answers 200 with the ended pin, the same body as unsubscribe.
  - Writes one `card.subscription_removed` event on the card, scoped to the contract's folder path.
    Its `after` carries `card_id`, `contract_id`, the subscription `id`, `version_id`, `semver` and
    `reason`.
  - The request writes no notice, the card is told once through that event as a
    `card.subscription.removed` notice carrying the reason and `removed_by`.
  - Removing an already ended pin is a 200 no-op without an event or notice and leaves its end
    reason and note unchanged.
  - The contract row is locked first.

## Templates

- `POST /api/v1/contracts/folders/{folder_id}/templates`
  - Body is the raw document.
  - Audit `template.created`.
- `GET /api/v1/contracts/templates`
  - Checked at the principal level, with no target folder.
  - Optional `folder_id`, keyset-paginated.
- `GET /api/v1/contracts/templates/{template_id}`
  - Draft fields null and `draft_redacted` true without `template:read`.
  - Then `name`, `updated_by` and `updated_at` come from the latest published version.
- `GET /api/v1/contracts/templates/{template_id}/document`
  - The draft bytes.
- `PUT /api/v1/contracts/templates/{template_id}/draft`
  - Replaces the draft, last-write-wins.
  - Audit `template.draft_updated`.
  - An optional `name` query parameter follows the name rule (see
    [Names](api-design-decisions.md#names)).
- `GET /api/v1/contracts/templates/{template_id}/versions/{version_no}/document`
  - The published bytes.
- `GET /api/v1/contracts/folders/{folder_id}/available-templates`
  - Published, non-deprecated templates held at the folder or an ancestor.
- `GET /api/v1/contracts/folders/{folder_id}/available-templates/{template_id}/versions/{version_no}/document`
  - The published bytes of an available version.

## Business glossary

Contracts serves these routes under its second prefix, `/api/v1/glossary/`.

- `POST /api/v1/glossary/folders/{folder_id}/terms`
  - Checked at the path folder. Editors, admins and Data Stewards may propose. A reader of the
    folder gets 403, anyone else the uniform 404.
  - JSON body; an unknown field is 422. Required: `name` (1 to 120 characters, the name rule),
    `meaning` (1 to 2000), `logical_type`, `classification`, `pii` and `owner` (`{type, id}`).
  - Optional: up to 20 `synonyms` (like the name), up to 10 `examples` (1 to 200 characters),
    `format` (64), up to 100 `allowed_values` (1 to 200 characters), `unit` (32) and up to 20
    `related_term_ids`. Synonyms, allowed values and related terms may not repeat.
  - Each related term must be another approved term the caller can see. An unknown id, a hidden
    term, a term that is not approved and the term itself all answer the same 422 at
    `/body/related_term_ids`. Identity is asked for the caller's scopes for any non-empty list.
  - The owner is the caller or a typed id that identity confirms. Any other owner is 422 at
    `/body/owner`; an identity outage is 503.
  - An archived folder is 409 `folder-archived`.
  - Name check against the approved terms the caller can see in the folder chain: the folder, the
    folders above it and the folders below it. A normalised name or synonym equal to the name or a
    synonym of such a term is 409 `term-name-taken`, naming that term. Identity is asked for the
    caller's scopes only when the chain holds a conflict. A conflict the caller cannot see passes
    here; approval refuses it.
  - 201 with `Location: /api/v1/glossary/terms/{term_id}`. The term is `proposed` with a
    provisional version 1.0. Audit `glossary_term.proposed`.
- `POST /api/v1/glossary/folders/{folder_id}/imports?dry_run=true|false`
  - Checked at the path folder (`glossary:curate`), held by Data Stewards and the Global admin. A
    reader or editor of the folder gets 403, anyone else the uniform 404. An archived folder is 409
    `folder-archived`.
  - Raw body, `text/csv` or `application/json` (parameters such as `charset` are ignored); any
    other type is 415. The body is read after the policy check with a cap of
    `DC_GLOSSARY_IMPORT_MAX_BYTES` (1048576), 413 above it. More than
    `DC_GLOSSARY_IMPORT_MAX_ROWS` terms (500) is 413 `payload-too-large`.
  - The file must be strict UTF-8 (a byte order mark is allowed) without a NUL. CSV needs a header
    row naming only the import columns, each once, with `name`, `meaning`, `logical_type`,
    `classification`, `pii` and `owner` present; a CSV cell is limited to 21124 characters. JSON is
    an array, parsed by `dc_odcs.loader.load_json` (duplicate keys, `NaN` and nesting deeper than
    128 refused). Anything else is 422 `import-unreadable`; an unknown column is named by its
    position only.
  - Each row has the limits of the propose route. A row problem is `{row, field, problem}` with a
    fixed text that never repeats a value. Owners (username, e-mail or group name) resolve through
    identity's found-only lookup, in one batched call; unknown and ambiguous names get the same
    error, and an identity outage is 503. Related terms (names or ids) must each be one approved
    term the caller sees. A name or synonym an approved term the caller sees in the folder chain
    holds is an error; a hidden one is left to the approval. Two rows with one normalised name are
    both errors. Visible terms that resemble the name are warnings `{row, similar_term_id,
    similar_name, folder_id}`.
  - `dry_run=true` (the default) answers 200 and writes nothing. `dry_run=false` with any row error
    is 422 `import-invalid` with the errors in `row_errors`, and writes nothing.
  - Otherwise one transaction inserts every row as a `proposed` term (version 1.0, `proposed_by`
    the caller, `import_id` on the version) and answers 201 with `imported`, `import_id` and
    `term_ids`. One audit event `glossary_import.completed` (type `glossary_import`, keyed by
    the import id) carries `folder_id`, `count`, at most 200 `term_ids` and `content_sha256` of
    the checked rows, never a name or a meaning. No term gets an event of its own; each term's
    history shows the import.
- `POST /api/v1/glossary/proposals/{version_id}/approve`
  - Checked at the term's folder. Data Stewards and the Global admin may approve, with an
    interactive sign-in only. A token or key gets 403 `interactive-session-required`, an editor
    403, a reader the uniform 404.
  - Optional body `{review_by}`: a `YYYY-MM-DD` date, not before today (UTC). The default is 12
    months after today. A past date is 422 at `/body/review_by`.
  - Optional `change_type` (`minor` or `breaking`) for a change proposal. The default is the
    server's verdict (`computed_change`). A lower choice than the verdict is 422
    `change-type-too-low`. A new term takes none: sending one is 422 at `/body/change_type`.
  - Approving one's own proposal is 403 `self-approval-refused`, unless the caller holds
    `glossary:approve-own` (the Global admin). That approval sets `self_approved` on the version
    and in the event.
  - A proposal flagged `classification_lowered` needs `glossary:approve-downgrade` (the Global
    admin), else 403 `classification-downgrade-refused`. The flag stays on the version and in the
    event.
  - A proposal that is no longer pending is 409 `term-proposal-decided`. An archived folder is 409
    `folder-archived`.
  - Name check over the whole folder chain, whatever the approver can see. The version's name and
    synonyms are compared with the names and synonyms of every approved term in the chain, the
    term itself aside. Abbreviation spellings never count, and a deprecated term reserves nothing.
    One transaction advisory lock per normalised key, taken in sorted order, makes two approvals
    that share a key take turns.
  - A conflict is 409 `term-name-taken`. The unit is rolled back before identity is asked for the
    approver's scopes. Only when the approver can see the conflicting term does the answer name it
    in `detail` and in `conflicting_term` (`{id, name, folder_id}`). Otherwise the detail is a
    fixed text and nothing else differs.
  - The term row is locked first, so two approvers take turns. The first approval makes the
    version 1.0. A change gets the number after the current approved version: `x.y+1` for minor,
    `x+1.0` for breaking. The current version becomes `superseded`. Audit
    `glossary_term.version_approved`.
- `POST /api/v1/glossary/proposals/{version_id}/reject`
  - The same policy as approve. Data Stewards and the Global admin reject, with an interactive
    sign-in only. A token or key gets 403 `interactive-session-required`.
  - JSON body `{reason}`: 1 to 1000 characters after trimming, line breaks allowed, no other
    control character. A missing, empty or longer reason is 422 at `/body/reason`.
  - Rejecting one's own proposal is 403 `self-approval-refused`, unless the caller holds
    `glossary:approve-own`. A lowered classification does not stop a rejection.
  - The term row is locked first, then the version is read again. A proposal that is no longer
    pending is 409 `term-proposal-decided`. An archived folder is 409 `folder-archived`.
  - The version becomes `rejected` with `decided_by`, `decided_at` and the reason. A
    never-approved term becomes `rejected`; an approved term stays `approved`, and its pending
    slot is free again. Audit `glossary_term.version_rejected`, without the reason.
- `POST /api/v1/glossary/proposals/{version_id}/withdraw`
  - Checked at the term's folder (`glossary:propose`). A caller who cannot propose there gets
    the uniform 404.
  - No body. Only the proposer may withdraw: anyone else, the Global admin included, gets 403
    `proposal-not-yours`.
  - The same lock and 409 `term-proposal-decided` as approve. An archived folder is 409
    `folder-archived`.
  - The version becomes `withdrawn`, with no decider. A never-approved term becomes `withdrawn`;
    an approved term stays `approved` and takes a new proposal. Audit
    `glossary_term.proposal_withdrawn`.
- `POST /api/v1/glossary/terms/{term_id}/deprecate`
  - Checked at the term's folder (`glossary:deprecate`), held by Data Stewards and the Global
    admin. An editor gets 403, a reader and an unknown term the uniform 404.
  - Optional body `{replaced_by_term_id}`. The successor must be another approved term the
    caller can see. An unknown, hidden, unapproved or same term is one 422 at
    `/body/replaced_by_term_id`, so a hidden term looks like a missing one. The caller's scopes
    are read before any lock.
  - The term row (and the successor's) is locked in id order. A deprecated term answers 200 and
    changes nothing, with no event. A term that is not approved is 409 `term-not-approved`; one
    with a pending proposal is 409 `term-has-pending-proposal`. An archived folder is 409
    `folder-archived`.
  - The term becomes `deprecated` with `deprecated_at`, `deprecated_by` and the successor. That
    state is terminal, and the term is never deleted: `GET /terms/{term_id}` and the stable
    address keep answering. The term no longer reserves its name or synonyms. Audit `glossary_term.deprecated`, whose `after`
    carries `replaced_by_term_id`.
- No route deletes a term: `DELETE /api/v1/glossary/terms/{term_id}` is 405.
- `POST /api/v1/glossary/terms/{term_id}/proposals`
  - Checked at the term's folder (`glossary:propose`). A reader of the folder gets 403, anyone
    else and an unknown term the uniform 404.
  - The body is the full new content, with the fields and limits of a new term. The folder is not
    part of it: a term never moves.
  - The term row is locked first. A deprecated term is 409 `term-deprecated`. A term with a
    pending proposal, including a new term's first one, is 409 `term-has-pending-proposal`. The
    partial unique index on pending versions answers the same 409. A rejected or withdrawn term
    that was never approved is proposed again: see below. Any other term that is not approved is
    409 `term-not-approved`.
  - The server classifies the change against the current approved version. Breaking: logical
    type, format, unit, classification, PII, and an allowed value added or removed. Minor: name,
    meaning, synonyms, examples, related terms and owner. Lists compare as sets. Content equal to
    the approved version is 422 at `/body`.
  - A lower classification, or PII from yes to no, sets `classification_lowered`.
  - The owner and the related terms are checked as for a new term; the term itself is never a
    related term. An archived folder is 409 `folder-archived`.
  - Related ids of the current version (of the newest one for a term proposed again) that the
    caller cannot see are kept, after the ids sent. The change check keeps them too, so neither
    reports them as a change.
  - The state checks run once without a lock, so they answer before the related terms and the
    name check. Then the name
    and synonyms are checked like a new term's, the term itself aside, so a rename gets the same
    409 `term-name-taken`. Approval checks the whole chain again.
  - 201 with `Location: /api/v1/glossary/terms/{term_id}`. The term stays `approved`; its
    `proposal` carries the provisional number, `computed_change` and `reason_codes`. Audit
    `glossary_term.version_proposed`, whose `after` lists `changed_fields` by name only.
  - Proposing again: for a rejected or withdrawn term that was never approved, the body is a new
    proposal on the same term id. The term is `proposed` again, the version is a new-term
    proposal with the provisional number 1.0 and no classification, and search finds the new
    name. Audit `glossary_term.proposed`, whose `before` shows the old state.
- `POST /api/v1/glossary/terms/{term_id}/change-check`
  - The same policy, body and state checks as a change proposal, without the owner and related
    term checks. A
    rejected or withdrawn term is 409 `term-not-approved`: proposing it again is not a change.
  - Answers `{change, reason_codes, classification_lowered, provisional_version}`. No row, no
    lock and no event.
- `GET /api/v1/glossary/terms`
  - Checked at the principal level (`glossary:list`). The rows are trimmed in SQL by the same
    visibility rule as the single read.
    - Approved and deprecated terms: the caller may read approved terms or proposals in the
      folder, or the folder lies above that scope.
    - Every other state: the caller may read proposals in the folder.
  - A caller who can see nothing gets an empty page and no query runs. An identity outage is 503.
  - Query parameters:
    - `q` (at most 200 characters) and `letter` (`A` to `Z` or `#`).
    - `state`: `approved` (the default), `proposed`, `deprecated`, `rejected`, `withdrawn` or
      `any`.
    - `classification`, `pii`, `folder_id`, and `owner_type` with `owner_id`. One owner field
      without the other is 422.
    - `limit` (1 to 100, default 50) and `cursor`.
  - `q` of three or more characters matches the search keys (name, synonyms and their abbreviation
    spellings) by trigram word similarity, or the meaning by English text search. A shorter `q`
    matches names by prefix.
  - Order: by name without `q`, by relevance with `q`. The cursor carries the sort values of the
    last row, so the next page never reads that row. A changed cursor, or one from the other
    order, is 422.
  - The answer is `{items, next_cursor, letters}`, with no total or count. `letters` are the first
    letters among the visible terms under the same filters, the letter filter aside.
- `GET /api/v1/glossary/similar`
  - Checked at the principal level (`glossary:list`), then `glossary:read-approved` at the
    `folder_id` query folder. An unknown folder and a folder the caller cannot read are the same
    404, and identity records the refusal. An identity outage is 503.
  - Query parameters: `name` (1 to 120 characters), `folder_id`, and an optional
    `exclude_term_id` (the term being edited). A name under three characters after trimming, or
    one with no letter or digit, answers an empty list.
  - Candidates: approved and proposed terms in the folder chain that the caller can see, by the
    same visibility rule as the list. A folder below the query folder counts only when visible;
    a sibling folder never counts.
  - A term matches when its normalised name or a synonym equals the name, or when their trigram
    `similarity` reaches 0.5 (a transaction-local threshold). Abbreviation spellings do not count.
  - Each item is `{id, name, folder_id, state, reason, blocking}`. `reason` is `same_name`,
    `synonym_of` or `similar_to`. `blocking` is true for an exact match with an approved term,
    which approval would refuse.
  - At most 5 items, exact matches first, then the most similar. The answer is `{items}` with no
    count. No row is written and no event is recorded.
- `GET /api/v1/glossary/terms/{term_id}`
  - Checked at the principal level, then by visibility. An approved or deprecated term is visible
    where the caller may read approved terms in its folder, or when its folder lies above the
    caller's scope. A never-approved term is visible only to callers who may read proposals there.
  - A hidden term is the 404 of an unknown id. Identity records the refusal under
    `glossary:read-approved`, or `glossary:read` for a never-approved term.
  - `proposal` and `pending_proposal` (`{version_id, version, proposed_by, proposed_at}`) are set
    only for callers who may read proposals in the folder; both are null for everyone else.
  - `related` lists `{id, name, state}` for the related terms of the approved version, or of the
    newest version while the term was never approved, that the caller can see. A related term
    the caller cannot see is left out, with no placeholder. Every answer that returns a term
    carries `related` and `pending_proposal` by the same rules.
  - Every answer trims the ids of other terms to the ones the caller can see. This covers
    `related_term_ids` in each version: term, proposal, version list and single version. It also
    covers `replaced_by_term_id` in the history, which is null for a hidden successor.
- `GET /api/v1/glossary/terms/{term_id}/versions/{ref}`
  - The same visibility. `ref` is `<major>`, the newest approved or superseded minor of that
    major, or `<major>.<minor>`, in canonical numbers.
  - Any other `ref`, and a version that was never approved, is the uniform 404.
  - This is the stable address a contract keeps (`stable_url` in every answer).
- `GET /api/v1/glossary/terms/{term_id}/versions`
  - The same policy and visibility as the term read; a hidden term is the same recorded 404.
  - Lists the approved and superseded versions, newest first. A caller who may read proposals in
    the term's folder also gets the proposed, rejected and withdrawn versions.
  - Each item is a full version with `decision_reason`: the rejection reason on a rejected
    version, else null.
  - `limit` (1 to 100, default 50) and `cursor`. A changed cursor is 422. The answer is
    `{items, next_cursor}`, with no total.
- `GET /api/v1/glossary/terms/{term_id}/history`
  - Checked at the principal level (`glossary:list`), then `glossary:read` at the term's folder.
    Editors, admins and Data Stewards of the folder hold it. Every other caller gets the 404 of
    an unknown term, and identity records the refusal under `glossary:read`.
  - Reads contracts' own outbox rows of the term, and of the glossary imports that list it,
    newest first. It does not call the audit service.
  - Each item is `{id, occurred_at, action, actor {type, id}, version, version_state,
    term_state, change_type, classification, pii, self_approved, classification_lowered,
    changed_fields, replaced_by_term_id, review_by}`. These fields come from an allow-list, and
    a field the event does not carry is null or empty. Meaning, examples, synonyms, allowed
    values and reasons never appear.
  - `limit` (1 to 100, default 50) and `cursor`. A changed cursor is 422. The answer is
    `{items, next_cursor}`, with no total.
- `GET /api/v1/glossary/review-queue`
  - Checked at the principal level (`glossary:list`). Identity gives the caller's
    `glossary:approve` scope. When that scope is not empty, it also gives the
    `glossary:approve-own` scope. The rows are trimmed in SQL by those scopes, never in Python.
  - Lists the pending proposals whose term folder the approve scope covers. The caller's own
    proposals appear only where the approve-own scope covers the folder too. A Data Steward never
    sees their own; the Global admin sees theirs with `flags.own` true.
  - A proposal that lowers the classification is listed with `flags.classification_lowered`
    true, also for a Data Steward who cannot approve it, because they may reject it.
  - A caller without `glossary:approve` anywhere gets an empty page without a query, never a 403.
  - Each item is `{version_id, term_id, name, version, base_version, computed_change, flags
    {own, classification_lowered}, folder_id, proposed_by, proposed_at}`. `base_version` is null
    for a new term.
  - Oldest first by `(proposed_at, id)`. `limit` (1 to 100, default 50) and `cursor`; a changed
    cursor is 422, checked before identity is asked. The answer is `{items, next_cursor}`, with no
    total. An identity outage is 503.
- `GET /api/v1/glossary/review-queue/summary`
  - The same policy, scopes and rows as the queue, counted as
    `SELECT count(*) FROM (SELECT 1 ... LIMIT 100)`. The answer is `{pending}`, 0 to 100.
  - This is the only count the glossary answers. It counts proposals inside the caller's own
    approve scope, which the caller can list anyway, and the cap keeps it cheap whatever the
    backlog. Every other glossary list has no total.
- `GET /api/v1/glossary/proposals/{version_id}`
  - Checked at the principal level (`glossary:list`), then `glossary:read` at the term's folder
    with one identity check. Editors, admins and Data Stewards of the folder hold it. Every other
    caller gets the 404 of an unknown id, and identity records the refusal under `glossary:read`.
  - Any version has a page, also a decided one. The answer is `{proposal, base, folder_id,
    state, computed_change, reason_codes, flags {own, classification_lowered}, near_duplicates,
    decision, can_approve, can_reject, approve_blocked_reason}`.
  - `base` is the version the proposal was classified against (`base_version_id`), null for a
    new term. While a change waits, that is the current approved version.
  - `near_duplicates` are the items of the similar-terms route for the proposal's name in the
    term's folder chain, the term itself left out: visible terms only, at most 5.
  - `decision` is `{by, at, reason}` once the proposal was approved or rejected; `reason` is the
    rejection reason. A withdrawn proposal has no decision.
  - The three hints come from the permissions identity reports at the term's folder
    (`Decision.permissions`), never from a role name. Without `glossary:approve`, or once
    decided, both are false and the reason null. An own proposal without `glossary:approve-own`
    gives both false and `own`. A lowered classification without `glossary:approve-downgrade`
    gives approve false, reject true and `downgrade`.
  - The hints only shape the screen. The approve and reject routes check everything again with
    a fresh decision.
- `GET /api/v1/glossary/overdue`
  - Checked at the principal level (`glossary:list`). Identity gives the caller's grantees (the
    user and its groups), the `glossary:approve` scope and the two visibility scopes.
  - Lists approved terms whose `review_by` is before today (UTC). The owner of the approved
    version is one of the caller's grantees, or the approve scope covers the term's folder. The
    rows are also trimmed by the visibility rule, in SQL. A caller with neither gets an empty
    page without a query.
  - Each item is `{term_id, name, folder_id, version, owner {type, id}, review_by, days_overdue,
    is_owner, last_confirmed_at, last_confirmed_by}`.
  - Most overdue first by `(review_by, id)`, served by `ix_glossary_term_overdue`. `limit` (1 to
    100, default 50) and `cursor`; a changed cursor is 422, checked before identity is asked. The
    answer is `{items, next_cursor}`, with no total. An identity outage is 503.
- `POST /api/v1/glossary/terms/{term_id}/confirm`
  - Checked at the principal level (`glossary:write`, a write, so a read-only PAT gets 403). The
    term must be visible to the caller; otherwise the 404 of an unknown term, recorded by identity
    under the decisive read permission.
  - A term that is not approved is 409 `term-not-approved`.
  - Authority is data: the owner of the approved version is one of the caller's grantees, or a
    fresh `glossary:approve` check at the term's folder allows. Anyone else is 403 `forbidden`.
    `glossary:approve` is interactive-only, so a steward's token gets 403
    `interactive-session-required`. Identity is asked before the term lock.
  - Optional body `{review_by}` (`YYYY-MM-DD`, today or later, else 422 at `/body/review_by`);
    the default is 12 months from today, clamped to the end of the month.
  - Locks the term, sets `review_by`, `last_confirmed_at` and `last_confirmed_by`, and creates
    no version. 200 with the term. Audit `glossary_term.review_confirmed`, whose `before` and
    `after` carry the old and new `review_by`.
  - Confirming does not check whether the folder is archived: it changes no content.
- `GET /api/v1/glossary/my-proposals`
  - Checked at the principal level (`glossary:list`). Lists the versions whose `proposed_by` is
    the caller, in SQL; nobody else's row is read.
  - Each item is `{version_id, term_id, name, version, base_version, computed_change,
    change_type, folder_id, state, term_state, proposed_at, decided_by, decided_at,
    rejection_reason, withdrawable}`. `rejection_reason` is set on a rejected version only, and
    `withdrawable` is true while the version is pending.
  - Newest first by version id (UUIDv7), served by `ix_glossary_term_version_proposed_by`.
    `limit` (1 to 100, default 50) and `cursor`; a changed cursor is 422. No total.
- `GET /api/v1/glossary/notices`
  - Checked at the principal level (`glossary:list`). Lists the caller's versions that someone
    else approved or rejected in the last 30 days and that the caller has not dismissed. A
    decision the caller made on their own proposal is not a notice.
  - Each item is `{version_id, term_id, name, version, folder_id, outcome, decided_by,
    decided_at, reason}`. `outcome` is `approved` (also for a version superseded since) or
    `rejected`; `reason` is set for a rejection.
  - Newest decision first by `(decided_at, id)`. `limit` (1 to 100, default 50) and `cursor`; a
    changed cursor is 422. No total. Nothing is sent by email.
- `POST /api/v1/glossary/notices/{version_id}/dismiss`
  - Checked at the principal level (`glossary:write`, so a read-only PAT gets 403).
  - A version the caller did not propose, or one nobody decided, is the uniform 404.
  - Inserts a `glossary_notice_dismissal` row for the caller with `ON CONFLICT DO NOTHING`, so a
    second dismissal is the same 200. The row is a preference: no audit event.
- `GET /api/v1/glossary/abbreviations`
  - Checked at the principal level (`glossary:list`). Lists the 27 built-in rows and the rows of
    every Organization whose terms the caller reads. A built-in row has `source` `builtin` and no
    `id`, `organization_id`, `added_by` or `added_at`.
  - The caller reads an Organization's terms when they may read approved terms or proposals in
    its folder, or when the folder lies above that scope. Trimmed in SQL; another Organization's
    rows never appear. An identity outage is 503.
  - `organization_id` keeps the built-in rows and that Organization's rows. An Organization the
    caller cannot read adds no rows, so it answers like one without a list, never 403. `q` (1 to
    64 characters) keeps rows whose abbreviation or word contains it, case-insensitively.
  - Order: abbreviation (byte order), then the built-in row, then the Organization id. `limit`
    (1 to 100, default 50) and `cursor`; a changed cursor is 422. The answer is
    `{items, next_cursor}`, with no total.
- `POST /api/v1/glossary/organizations/{organization_id}/abbreviations`
  - Checked at the path folder (`glossary:curate`), held by Data Stewards and the Global admin.
    A reader or an Organization admin of the folder gets 403, anyone else the uniform 404. A
    folder that is not an Organization (a Project, a Team, ROOT) is the same 404. An archived
    Organization is 409 `folder-archived`.
  - Body `{abbr, expansion}`, no other field. `abbr` is 1 to 12 lowercase letters or digits.
    `expansion` (at most 64 characters) is normalised like a term name and must then be one word
    of letters or digits, different from `abbr`; "Settlements" is stored as `settlement`.
    Anything else is 422.
  - An `abbr` in the built-in list or already in the Organization's list is 409
    `abbreviation-exists`. Two Organizations may use one `abbr` for different words.
  - 201 with the new row. The same transaction rebuilds the abbreviation keys of every term of
    the Organization, so the next search finds them by the new short form. No other
    Organization's keys change.
  - Audit `glossary_abbreviation.added`: type `glossary_abbreviation`, keyed by the row id, scope
    the Organization's chain. It carries the abbreviation, the word and the Organization id.
- `DELETE /api/v1/glossary/organizations/{organization_id}/abbreviations/{abbreviation_id}`
  - The policy, the folder-kind check and the archived check of the add route. A row of another
    Organization, or an unknown id, is the uniform 404. Built-in rows have no id, so they cannot
    be removed.
  - Answers 204. The Organization's terms lose the short form's keys in the same transaction. Audit
    `glossary_abbreviation.removed`, whose `before` holds the removed row.
  - A list change takes a transaction-scoped advisory lock on the Organization's list. It then
    takes a share lock on each of its terms. A new term reads the list under that advisory lock in
    shared mode, and an approval reads it under the term's own lock. So a list change and a term
    write never miss each other.

- `GET /api/v1/glossary/candidates` and `GET /api/v1/glossary/candidates/{candidate_id}`
  - Principal-level `glossary:list`, then the caller's `contract:read-published` and
    `glossary:curate` scopes, read once per request. An identity outage is 503, never an
    unfiltered answer.
  - A candidate is listed only with at least one visible evidence row: contract evidence in the
    published-read scope, uploaded evidence in the curate scope. The label (the most common
    visible spelling), the inferred type and the evidence come from visible rows only.
  - The list is a keyset page by id with a strict `g:` cursor (a changed cursor is 422) and
    filters `state`, `partition_folder_id`, `q` (NUL is 422) and `limit` (1 to 100). It carries
    no count or total.
  - The detail returns at most 50 visible evidence rows. A hidden and an unknown candidate are
    the same 404. `can_act` is true when the curate scope covers the partition folder.

- `POST /api/v1/glossary/folders/{folder_id}/candidate-sources?dry_run=true|false`
  - Checked at the path folder (`glossary:curate`). A reader or editor of the folder gets 403 when
    the folder is visible to them, anyone else the uniform 404. An archived folder is 409
    `folder-archived`.
  - Raw body, `text/csv` or `application/json`, else 415. The body is read after the policy check
    with a cap of `DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_BYTES` (1048576); more than
    `DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_ROWS` columns (5000) or 1000 tables is 413
    `payload-too-large`. Parsing runs off the event loop.
  - Strict UTF-8 without a NUL, else 422 `import-unreadable`. Models refuse unknown fields. A
    table, column or type cell that starts with `= + - @`, a tab or a carriage return after NFKC,
    or holds a control character, is a row error. Row errors are fixed texts.
  - The dry run answers 200 and stores nothing. The real upload answers 422 `import-invalid` with
    `row_errors` on any row error.
  - Otherwise it answers 201. It writes one upload row and its evidence rows (table, column, key,
    type family, physical type) and removes older upload evidence of the same folder and table.
    It marks the partition dirty and records `glossary_candidate_source.uploaded` (ids, counts,
    content hash). The detector is woken after the commit.

- `PATCH /api/v1/glossary/candidates/{candidate_id}`, `POST .../merge`, `POST .../dismiss` and
  `POST .../promote`
  - The target resolver `candidate_partition` answers the uniform 404 for an unknown candidate and
    for one without a visible evidence row, before the policy runs. The policy is
    `glossary:curate` at the partition folder (403 when the caller sees that folder).
  - Each decision locks the candidate row first; one that is not open is 409
    `candidate-closed`. Merge locks both candidates in id order, then the moving key rows.
  - Merge into itself, an invisible, closed or foreign candidate is 422
    `candidate-merge-refused`. Dismiss takes a 1 to 500 character reason, stored only in the row.
  - Promote first checks `glossary:curate` at `folder_id`: outside the partition or not visible
    is 422 `candidate-target-refused`, visible without curate 403, archived 409.
  - Before the lock it also checks the owner, the related terms and the visible name conflicts
    (409 `term-name-taken`). Then it inserts a proposed term through
    `service.insert_proposed_term`. It answers 201 with the
    term and version ids and never approves or binds.
  - One event each: `glossary_candidate.updated` (changed field names), `.merged`
    (`keys_moved`), `.dismissed`, `.promoted` (term and version ids). No meaning text and no
    reason in any event.

- `GET /api/v1/glossary/terms/{term_id}/usage?cursor=&limit=`
  - Principal-level `glossary:list`, then the term's visibility rule: a hidden term is the same
    404 as an unknown one, after identity recorded the refusal. Then the caller's
    `contract:read-published` scope, read once; an outage is 503.
  - A keyset page by contract id (a strict cursor, a changed one is 422) of the live contracts in
    that scope whose published versions bind the term. `limit` is 1 to 100, 50 by default.
  - Each contract carries its newest binding version with the bound columns, at most 20 older
    binding versions and `more_versions`. No count or total.
- `GET /api/v1/glossary/proposals/{version_id}/impact?cursor=`
  - Principal-level `glossary:list`, then one `check(glossary:read, term folder)`, whose refusal
    identity records. An unreadable and an unknown proposal are the same 404. A decided or
    withdrawn proposal is 409 `term-proposal-decided`.
  - Pages of 25 candidates by contract id: live contracts with a Latest in the term's folder or
    below, inside the caller's `contract:read-published` scope. A page lists only the affected
    ones and keeps `next_cursor` while candidates remain. Nothing hidden is counted.
  - The documents are matched off the event loop after the database session is closed.

## Subscriber card routes

- `POST /api/v1/contracts/folders/{folder_id}/cards`
  - Checked at the folder, held by Consumers and by Team, Project, Organization and Global admins. A
    Team editor or reader of the folder gets 403, and a caller who cannot read the folder 404.
  - JSON body `name` (1..200), `description` (1..2000), optional `contacts` and `email_enabled`.
  - 201 with the card and `Location` `/api/v1/contracts/cards/{id}`.
  - The card belongs to the folder (any folder kind).
  - 409 `card-name-taken` for a second active card with the same name (case-insensitive) in the
    folder.
  - 409 `folder-archived`.
  - Audit `card.created` (the snapshot never carries a webhook URL).
  - `name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `GET /api/v1/contracts/cards/{card_id}`
  - Principal-level, then the handler: anyone who can read the owning folder gets the card.
  - Every other caller and an unknown id get the same unknown-card 404.
  - See [Subscriber cards](api-design-decisions.md#subscriber-cards) for the outage rule.
  - `webhook_url` is the full stored URL only for a manager: the creator or a holder of
    `card:manage`. Every other reader and member sees the scheme and host, for example
    `https://hooks.example.test`, because provider URLs can carry tokens in the path or query.
  - `webhook_secret_configured` says whether a signing secret exists and the secret itself is never
    in a read.
- `GET /api/v1/contracts/folders/{folder_id}/cards`
  - Checked at the folder (a caller who cannot read it gets 404).
  - The folder's cards in id order (uuidv7, so creation order), keyset-paginated with `limit`
    (1..100, default 50) and `cursor`, no total.
  - Archived cards are hidden unless `include_archived=true`.
  - An empty folder is `{"items": [], "next_cursor": null}`.
- `GET /api/v1/contracts/cards`
  - Principal-level, any authenticated caller.
  - Every card the caller could open by id, across folders: folders in
    `accessible_folders(folder:read)` plus cards the caller is a linked member of.
  - An empty page, never 403, when nothing is visible.
  - Filters:
    - `folder_id` with `subtree` (default `true`: that folder and everything below it). An
      unreadable folder is an empty page.
    - `q`: name or description contains, at most 200 characters.
    - `include_archived` (default `false`) and `has_active_subscriptions`.
  - ID order, with `limit` (1 to 100, default 50) and `cursor`.
  - Each item carries the folder ID, its `folder_ancestor_ids` from the root down,
    `active_subscription_count`, and the newest `pin_preview_limit` (5) active pins. A pin preview
    has `contract_id`, `version_id`, `semver`, and `contract_name` only when the caller may list the
    contract, else null.
  - `total_cards` and `total_folders` count the filtered visible cards only.
  - No audit or access event, because no document content is returned.
- `PATCH /api/v1/contracts/cards/{card_id}`
  - Principal-level. Then the manager rule. The card's creator, or a holder of `card:manage` at its
    folder (Team, Project, Organization and Global admins), edits `name`, `description`, `contacts`,
    `email_enabled`, `webhook_url` and `webhook_enabled`.
  - A folder reader who is neither gets 403 `forbidden`: readable, but not permitted. A caller who
    cannot read the card gets the 404 of an unknown card, and so does a creator who lost access to
    the folder.
  - Only the fields present change and an explicit null is 422.
  - A request that changes nothing is a 200 no-op without an event.
  - 409 `card-archived`, 409 `card-name-taken`, 409 `folder-archived`.
  - A read-only PAT is refused with 403.
  - The webhook fields follow [Webhook settings](api-design-decisions.md#webhook-settings):
    - A URL that fails the rules is 422 `invalid-webhook-url`, never echoed. An IP-literal URL is
      always `invalid-webhook-url`.
    - A host that is not on the Global admin's list of allowed webhook hosts is 422
      `webhook-host-not-allowed`. The list is mandatory, and an empty list allows no host. So card
      owners cannot add a webhook until an admin lists its host in **Settings > Notifications**.
      Every other rule still applies to a listed host.
    - The host check runs after the URL shape check and before DNS. Contracts reads the list from
      identity, with the caller's bearer token, on every URL edit.
    - The call is 503 `settings-unavailable` when the list cannot be read at all. The same holds
      while the one-time seed of the list at first start, from the existing channels, is not
      confirmed.
    - Turning on a webhook with no URL is the same 422 as a bad URL.
    - Turning it on without a deployment key is 503 `service-unavailable`.
  - The call that turns on the webhook for the first time answers with `webhook_secret`, shown once.
    Every other answer has `webhook_secret` null. Issuing that first secret needs an interactive
    sign-in (see [Webhook settings](api-design-decisions.md#webhook-settings)).
  - Every other edit works with a manager's read-write PAT, including turning a webhook that
    already has a secret off and on again.
  - Audit `card.updated` (before and after allow-listed fields, plus `webhook_host` and
    `webhook_secret_generation` when a URL is set; never the URL, the secret or its encrypted form).
  - A `name`, when sent, follows the name rule (see [Names](api-design-decisions.md#names)).
- `POST /api/v1/contracts/cards/{card_id}/archive`
  - The same manager rule and denials as PATCH.
  - Archives the card. The card is never deleted, and its name becomes reusable.
  - 200 with the card.
  - Archiving an archived card is a 200 no-op without an event.
  - 409 `folder-archived`.
  - Audit `card.archived`.
- `POST /api/v1/contracts/cards/{card_id}/webhook-secret`
  - Principal-level, interactive sign-in only. A PAT or a service-account key gets 403
    `interactive-session-required` before the card is looked up, so the refusal is the same for
    every card ID. A read-only PAT gets 403 `forbidden`.
  - Then the manager rule of PATCH. A signed-in member who is not a manager gets 403 `forbidden`.
    A caller who cannot read the card gets the unknown-card 404.
  - No request body.
  - Rotates the signing secret. Answers 200 `{webhook_secret, generation, previous_valid_until}`,
    where `webhook_secret` is the new `whsec_` value, shown once.
  - The previous secret stays valid until `previous_valid_until` (see [Webhook settings](api-design-decisions.md#webhook-settings)). Only one previous
    secret is kept, so a second rotation inside the window ends the oldest.
  - 409 `webhook-not-configured` for a card with no webhook URL, 409 `card-archived`, 409
    `folder-archived`.
  - 503 `service-unavailable` when identity cannot answer or the deployment has no
    `webhook_secret_key`.
  - Audit `card.webhook_secret_rotated` (the generation before and after, never a secret).
- `POST /api/v1/contracts/cards/{card_id}/members`
  - The manager rule of `PATCH`. A linked member who is not the creator or a folder admin gets 403
    `forbidden`. A caller who cannot read the card gets the 404 of an unknown card.
  - JSON body `member_type` (`local_group`, `entra_group` or `service_account`) and `member_id`
    (1..200 characters), unknown fields 422.
  - Identity's `members/check` decides eligibility. Each of these is 422 `invalid-member`, with no
    hint which one:
    - a group or account owned outside the card's Organization;
    - an unknown, inactive or malformed ID;
    - an Entra group that Graph does not know.
  - 201 with `{member_type, member_id, added_by, added_at}`, 200 when the member was already linked
    (no change, no event).
  - 409 `card-archived`, 409 `folder-archived`.
  - 503 when identity cannot answer (nothing is written).
  - Audit `card.member_added`.
- `DELETE /api/v1/contracts/cards/{card_id}/members/{member_type}/{member_id}`
  - The same manager rule and denials as POST members. A linked member who is not a manager gets 403
    `forbidden`, and a caller who cannot read the card 404.
  - `member_type` is `local_group`, `entra_group` or `service_account` (422 `validation-error`
    otherwise).
  - 204 without a body, also when the member was not linked (a no-op without an event).
  - The unlinked principal loses member access at once.
  - 409 `card-archived`, 409 `folder-archived`.
  - Audit `card.member_removed`.
- `POST /api/v1/contracts/cards/{card_id}/subscriptions`
  - The capability rule. A card manager or a linked member subscribes. A folder reader who is
    neither gets 403 `forbidden`, and a caller who cannot read the card gets the 404 of an unknown
    card.
  - JSON body `contract_id`, `version` (a concrete SemVer, never `latest`) and optional `mode`
    (`pinned` only), unknown fields 422.
  - The acting principal must itself hold `contract:read-published` at the contract's folder,
    otherwise the same 404 as an unknown contract, so the card adds no authority.
  - Latest, older and Preview versions may be pinned.
  - 201 with
    `{id, card_id, contract_id, version_id, semver, mode, pinned_by, pinned_at, ended_by, ended_at, end_reason, end_note, replaced_by_id}`
    and `Location` `/api/v1/contracts/cards/{card_id}/subscriptions/{id}`.
  - Pinning a version the card already actively pins is a 200 no-op (no row, no event).
  - 404 for `latest`, a non-SemVer reference or an unknown version.
  - 409 `version-deprecated` for a deprecated version; existing pins stay.
  - 409 `version-not-published` for an unpublished version, to a caller who may see unpublished
    versions. Everyone else gets 404.
  - 409 `card-archived`, and 409 `folder-archived` (managers only).
  - 503 when identity cannot answer for a caller who already sees the card.
  - Audit `card.subscribed` (before null, after the pin and its SemVer).
- `POST /api/v1/contracts/cards/{card_id}/subscriptions/{subscription_id}/move`
  - The same capability rule and denials as subscribe.
  - JSON body `{version}` (a concrete SemVer, unknown fields such as `contract_id` are 422).
  - The target obeys the subscribe rules (the acting principal's own read access, not deprecated,
    published).
  - Ends the old pin with `end_reason` `moved` and `replaced_by_id` set, and starts the new one, in
    one step. Answers 200 with the pin that is now active, and writes one `card.subscription_moved`
    event (before: the old pin, after: the new one).
  - Moving to the pinned version is a 200 no-op without an event.
  - Moving to a version the card already pins ends the old pin as `moved` with `replaced_by_id` set
    to the existing pin and adds no row.
  - 409 `subscription-ended` for an ended pin, 409 `version-deprecated`, 409 `card-archived`.
  - A pin of another card is the unknown 404.
- `POST /api/v1/contracts/cards/{card_id}/subscriptions/{subscription_id}/unsubscribe`
  - The same capability rule and denials as subscribe.
  - Optional JSON body `{note}` (1..500 characters, no control characters).
  - Ends the pin with `end_reason` `unsubscribed` and keeps the note, never deleting the row: 200
    with the ended pin and one `card.unsubscribed` event.
  - Unsubscribing an ended pin is a 200 no-op without an event.
  - 409 `card-archived`.
  - A pin of another card or an unreadable card is the unknown 404.
- `GET /api/v1/contracts/cards/{card_id}/subscriptions`
  - The card visibility rule (the unknown-card 404 for everyone else).
  - The complete pin record, active and ended, newest first (uuidv7 id order).
  - `state` `active`, `ended` or `all` (default), `limit` (1..100, default 50) and a keyset
    `cursor`, no total.
  - A card without pins is `{"items": [], "next_cursor": null}`. This is the full-record path: the
    card read embeds at most 500 rows and sets `subscriptions_truncated`, so clients page this route
    for the complete history.
- `GET /api/v1/contracts/cards/{card_id}/notices`
  - The card visibility rule (the unknown-card 404 for everyone else, identical bodies).
  - The card's recorded notices, newest first (uuidv7 id order), each
    `{id, event_type, contract_id, version_id, occurred_at, created_at, payload, deliveries}` with
    deliveries ordered by channel as
    `{channel, status, attempts, last_attempt_at, last_status, delivered_at, last_error}`.
  - `limit` (1..100, default 50) and a keyset `cursor`, no total, and no `since` filter, read
    position or acknowledgement.
  - A card without notices is `{"items": [], "next_cursor": null}`.
  - 422 for an invalid limit or cursor.

## Rule-set routes

- `POST /api/v1/validation/folders/{folder_id}/rule-sets`
  - Checked at the folder, held by a Policy Manager at the folder or an ancestor. A Team editor or
    reader gets 403 or 404, and a Policy Manager of a sibling Organization 404.
  - JSON body `{name, description}`.
  - 201 with the rule set, `Location` `/api/v1/validation/rule-sets/{id}` and `ETag` `"r0"`.
  - The folder, its kind and ancestry come from identity's folder facts, never from the body.
  - 409 `rule-set-name-taken`, 409 `folder-archived`.
  - Audit `ruleset.created`.
  - `name` follows the name rule (see [Names](api-design-decisions.md#names)).
- `GET /api/v1/validation/rule-sets/{rule_set_id}`
  - Drafts: authors only; an unknown id and a rule set the caller cannot read are the same 404.
  - The draft rules and `ETag` `"r<draft_revision>"`.
  - No check is run.
- `PUT /api/v1/validation/rule-sets/{rule_set_id}/draft`
  - The body is the whole draft as JSON or YAML: `{description, rules}`, with `Content-Type`
    `application/json` or `application/yaml`.
  - Unknown fields are 422 `validation-error` with JSON Pointers, and a bad document is 422
    `malformed-document`. A wrong type is 415, and a body above `DC_MAX_DRAFT_BYTES` (default
    2000000) is 413 `payload-too-large`.
  - `If-Match` is required (428 without, 412 stale).
  - 200 with the draft, the new `ETag` and the advisory `check` report, or `check`
    `{"status": "unavailable"}` when the sandbox is busy.
  - The save never fails because of rule problems.
  - 409 `folder-archived`.
  - Audit `ruleset.draft_updated` (rule keys and content hash only).
- `PUT /api/v1/validation/rule-sets/{rule_set_id}/draft/rules/{rule_key}`
  - Creates or replaces one rule of the draft under the draft's `If-Match` and `ETag` (the same as
    `PUT .../draft`: 428 without, 412 stale).
  - The body is one rule as JSON or YAML. `key` is optional, and the path key wins.
  - These are 422 `validation-error`: a different body key, unknown fields, and a bad path key. A
    path key has lowercase letters, digits and hyphens, and starts with a letter.
  - An existing key is replaced in place, a new key is appended.
  - 200 with the draft, the new `ETag` and the advisory `check`.
  - An identical rule is a 200 no-op without an event.
  - 413 `payload-too-large` above twice `DC_MAX_FIXTURE_BYTES` times `DC_MAX_FIXTURES_PER_KIND` plus
    64 KiB.
  - 409 `folder-archived`.
  - Audit `ruleset.draft_updated`.
- `DELETE /api/v1/validation/rule-sets/{rule_set_id}/draft/rules/{rule_key}`
  - Removes one rule from the draft under `If-Match` (428 without, 412 stale).
  - 200 with the draft, the new `ETag` and the advisory `check`.
  - A key that is not in the draft is 404 `not-found`.
  - 409 `folder-archived`.
  - Audit `ruleset.draft_updated`.
- `POST /api/v1/validation/rule-sets/{rule_set_id}/draft/check`
  - Runs the full check on the stored draft: read only, no write and no event.
  - 200 with the draft and the `check` report.
  - 503 `validation-unavailable` when the sandbox is saturated (`Retry-After: 1`) or cannot start.
- `POST /api/v1/validation/rule-sets/{rule_set_id}/publish`
  - `If-Match` is required (428 without, 412 stale).
  - Checks the draft in the sandbox and freezes exactly the checked content as the next immutable
    version. Answers 201 with the version and `Location`.
  - When the draft equals the newest version, it answers 200 with that version and records
    nothing.
  - 422 `rule-invalid` or `ruleset-fixtures-failed` with the per-rule `check` report.
  - 503 `validation-unavailable` with `Retry-After: 1` when saturated.
  - 409 `folder-archived`.
  - Audit `ruleset.version_published`.
- `GET /api/v1/validation/rule-sets/{rule_set_id}/versions/{version_no}`
  - A published version with its rules and fixtures (`version_no` 1..2147483647).
  - An unknown version is the same 404.
- `GET /api/v1/validation/folders/{folder_id}/rule-sets`
  - Checked at the folder (authors only: a Team editor or reader gets 403 or 404).
  - `{"items": [...]}` with the rule sets held at that folder, not its ancestors, each with
    `publish_counter` and `draft_revision`, ordered by lower-cased name and then id.
  - A folder without rule sets is `{"items": []}`.
- `GET /api/v1/validation/rule-sets/{rule_set_id}/versions`
  - The published versions newest first as
    `{version_no, content_sha256, rule_keys, deprecated_at, published_at, published_by}` (no rules).
  - A rule set that was never published is `{"items": []}` and its `versions/1` is 404.
- `POST /api/v1/validation/rule-sets/{rule_set_id}/versions/{version_no}/deprecate`
  - No body.
  - Stamps `deprecated_at` and `deprecated_by` on that version: 200 with the version.
  - An already deprecated version is a 200 no-op without an event.
  - A deprecated version stays readable, and keeps resolving wherever a pin names it.
  - 404 for an unknown version.
  - 409 `folder-archived`.
  - Audit `ruleset.version_deprecated`.
- `DELETE /api/v1/validation/rule-sets/{rule_set_id}`
  - Deletes a rule set that has no published version: 204 without a body.
  - 409 `rule-set-published` for a set with any published version: a contract version may pin
    it, so the set stays forever.
  - 409 `folder-archived`.
  - Audit `ruleset.deleted` (before is the allow-listed snapshot).
- `PUT /api/v1/validation/rule-sets/{rule_set_id}/mandatory`
  - Checked at the rule set's folder, held by a Policy Manager or Global admin at that folder or
    above. A lower level or a sibling Organization gets 403 or 404.
  - JSON body `{"mandatory": true\|false}` (unknown fields 422).
  - 200 with the rule set (`mandatory`, `mandatory_set_at`, `mandatory_set_by`).
  - Setting stamps `enforce_at` from the database clock (see [Mandatory rule sets and
    enforcement](api-design-decisions.md#mandatory-rule-sets-and-enforcement)), 422
    `rule-set-not-published` when the set has no published version.
  - Repeating the current state is a 200 no-op without an event and moves no date.
  - 409 `folder-archived`.
  - Audit `ruleset.mandatory_set` (version, `enforce_at` per version, `restored_version_no`) or
    `ruleset.mandatory_cleared` (the version that was enforced, the versions still warning).
- `POST /api/v1/validation/rule-sets/{rule_set_id}/versions/{version_no}/enforce-now`
  - No body.
  - Sets that version's `enforce_at` to the database's now so it blocks at once: 200 with the
    version.
  - A version that is already enforced is a 200 no-op without an event.
  - 409 `rule-set-not-mandatory` for a version with no `enforce_at` (its set is not mandatory).
  - 404 for an unknown version.
  - 409 `folder-archived`.
  - Audit `ruleset.enforced_early` (before and after, with the previous `enforce_at`).
- `POST /api/v1/validation/folders/{folder_id}/platform-rule-sets/{rule_set_id}/versions/{version_no}/enforce-now`
  - Checked **at the folder in the path, which must be the ROOT folder** (a Global Policy Manager or
    Global admin).
  - No body.
  - The same audited write as `enforce-now`, for the seeded platform rule sets
    (`odcs-consistency`, `odcs-references`, `odcs-publication`, `odcs-glossary`). They hold no
    folder, so the route scoped to a folder cannot reach them.
  - Answers 200 with the version. An already enforced version is a 200 that changes nothing and
    writes no event.
  - 404 for any other folder, a rule set that is not a platform set or an unknown version (one
    response).
  - 409 `rule-set-not-mandatory`.
  - Audit `ruleset.enforced_early`.
- `PUT /api/v1/validation/rule-sets/{rule_set_id}/versions/{version_no}/enforce-at`
  - Checked at the rule set's folder.
  - Body `{"enforce_at": "<timestamp with a timezone>"}` (a naive timestamp or an unknown field is
    422).
  - Moves that version's `enforce_at` to any date, earlier or later (see
    [Mandatory rule sets and enforcement](api-design-decisions.md#mandatory-rule-sets-and-enforcement)).
  - 200 with the version.
  - The same effective date again, or a past date for an already enforced version, is a 200 no-op
    without an event.
  - 409 `rule-set-not-mandatory` for a version with no `enforce_at`.
  - 404 for an unknown version or a platform set id.
  - 409 `folder-archived`.
  - Audit `ruleset.enforcement_rescheduled` (before and after, with `previous_enforce_at`,
    `previous_mode`, `mode` and `paused`).
- `PUT /api/v1/validation/folders/{folder_id}/platform-rule-sets/{rule_set_id}/versions/{version_no}/enforce-at`
  - Checked **at the folder in the path, which must be the ROOT folder** (a Global Policy Manager or
    Global admin).
  - The same body, rules and audited write as the folder-scoped `enforce-at`, for the platform rule
    sets (`odcs-structural`, `odcs-consistency`, `odcs-references`, `odcs-publication`,
    `odcs-glossary`).
  - Answers 200 with the version. A repeat is a 200 that changes nothing.
  - 404 for any other folder, a rule set that is not a platform set or an unknown version (one
    response).
  - 422 for a naive timestamp.
  - 409 `rule-set-not-mandatory`.
  - Audit `ruleset.enforcement_rescheduled`.
- `PUT /api/v1/validation/folders/{folder_id}/platform-rule-sets/{rule_set_id}/paused`
  - Checked **at the folder in the path, which must be the ROOT folder** (a Global Policy Manager or
    Global admin).
  - Body `{"paused": true\|false}` (an unknown field is 422).
  - Pauses or resumes a platform rule set (see [Pausing a platform rule
    set](api-design-decisions.md#pausing-a-platform-rule-set)): 200 with the rule set (`paused_at`,
    `paused_by`, null when not paused).
  - Repeating the current state is a 200 no-op without an event.
  - 404 for any other folder, a rule set that is not a platform set or an unknown id (one response).
  - 409 `rule-set-not-mandatory`.
  - Audit `ruleset.paused` or `ruleset.resumed`.
- `GET /api/v1/validation/folders/{folder_id}/available-rule-sets`
  - Checked at this folder. Every role that can read the folder holds the permission, such as the
    Team editor, Team reader, Consumer, Policy Manager and the admins. A caller with no grant gets
    404.
  - Answers `{"items": [...]}` with the published rule sets that apply here: those the folder or any
    ancestor holds, plus platform sets. Each item is
    `{id, scope, folder_id, folder_kind, name, description, latest_version, latest_active_version, versions, mandatory, paused, paused_at, resolved}`:
    - `versions` lists every published version, newest first, as
      `{version_no, content_sha256, rule_keys, deprecated_at, enforce_at, published_at, published_by}`.
    - `mandatory` is the rule set's flag.
    - `resolved` is, for a mandatory set, the entries that apply at this folder, as
      `[{version_no, mode, enforce_at, paused}]`, or `[]` for a set that is not mandatory. This
      shows the effective rules before any contract is validated.
    - `paused` is true for every entry of a paused platform set, whose mode is then `warn`.
    - `latest_active_version` is null when every version is deprecated.
  - Ordered by holder depth (platform, ROOT, then down to the folder itself), then lowercase name,
    then ID.
  - A set without a published version never appears, and no draft field is ever returned.
  - `[]` when nothing applies.
- `GET /api/v1/validation/folders/{folder_id}/available-rule-sets/{rule_set_id}`
  - Checked at this folder.
  - One entry of the `available-rule-sets` list.
  - A set held in a sibling branch or below this folder, one with no published version and an
    unknown id are the same 404.
- `GET /api/v1/validation/folders/{folder_id}/available-rule-sets/{rule_set_id}/versions/{version_no}`
  - Checked at this folder.
  - The published version with its rules, fixtures and messages (the same body as
    `GET .../rule-sets/{id}/versions/{n}`).
  - A deprecated version stays readable.
  - Any set or version that is not available here is the same 404.

## Audit

- `GET /api/v1/audit/events`
  - Principal-level; a PAT, a read-only PAT and a service-account key may query.
  - Rows are trimmed to `accessible_folders(audit:query)` (see [Audit
    visibility](api-design-decisions.md#audit-visibility)).
  - Optional filters, combined with AND:
    - `aggregate_type`, `aggregate_id` and `actor_id` (for example `sa:<uuid>`);
    - `service`;
    - `action`: exact, or a dotted prefix when it ends with a dot, such as `contract.version.`;
    - `category`: `change`, `access` or `denial`;
    - `from` and `to`: the half-open window `[from, to)` on `occurred_at`, RFC 3339 with an
      offset.
  - `limit` 1..200 (default 50) and `cursor` (the opaque `next_cursor` of the previous page). 200
    `AuditEventPageOut` `{items: [AuditEventOut], next_cursor}`, newest first by
    `(occurred_at, id)`.
  - `next_cursor` is non-null exactly when more rows exist.
  - No total. The empty page for a caller who can see nothing, and the 503 when identity cannot
    answer the scope, are in [Audit visibility](api-design-decisions.md#audit-visibility).
  - These are 422 `validation-error`:
    - a malformed or non-canonical cursor;
    - a time without an offset, or `from` after `to`;
    - a NUL character, or more than 256 characters, in a text filter;
    - a `limit` outside 1 to 200, or an unknown `category`.
  - `from` equal to `to` is an empty page.
- `GET /api/v1/audit/events/{event_id}`
  - One `AuditEventOut` when the event is in the caller's `audit:query` scope.
  - An unknown event and an invisible one are the same 404 `not-found` (the visibility predicate and
    the id are one SQL statement).
  - 503 as for the event list.

## Service versions and API docs

- `GET /api/v1/{identity,contracts,validation,audit}/version`
  - Answers `ServiceVersionOut` `{service, version, commit, built_at}`: the platform version, the
    git commit and the build time. They come from the `VERSION`, `GIT_SHA` and `BUILD_TIME` image
    build arguments (`DC_VERSION`, `DC_GIT_SHA`, `DC_BUILD_TIME`), or `"dev"` for a local build or
    an empty value.
  - Never a package version. The Release workflow builds every image of one release with the same
    `VERSION` (`X.Y.Z` or `X.Y.Z-rc.N`), the 12-character commit and the commit time.
  - The OpenAPI `info.version` of each service is the same `DC_VERSION`.
  - The merged document's stays `v1`, so the committed snapshot does not change per release.
    `Cache-Control: public, max-age=60`. Added by `create_app(version_route=True)`.
  - Mail is not routed and has none. The UI's "Versions" dialog reads all four plus the next route,
    and marks a component whose version differs from the UI build.
- `GET /api/v1/docs/version`
  - Public, no token. The generated reference does not list this route.
  - Answers the api-docs container's own build identity: the same
    `{service: "api-docs", version, commit, built_at}` shape and environment variables, with
    `Cache-Control: public, max-age=60`.
  - The existing `PathPrefix(/api/v1/docs/)` rule routes it. The merged document does not list it;
    api-docs serves it directly.
  - The UI types it locally.
- `GET /api/v1/openapi.json`
  - Public, no token. The generated reference does not list this route.
  - The merged OpenAPI 3.1 document of every service's public API (see [OpenAPI
    documents](api-design-decisions.md#openapi-documents)).
  - 503 problem+json until the first merge succeeds and while a merge collision exists, never a
    partial document.
- `GET /api/v1/docs/`
  - Public, no token. The generated reference does not list this route.
  - Swagger UI over the merged document (the dropdown also lists each service's own document).
  - `/api/v1/docs` without the slash answers 308 to `/api/v1/docs/`.
  - **Try it out** sends the bearer token the caller enters in the authorization dialog (JWT,
    PAT or service-account key) to the real routes.
  - The page calls no external validator.

## Routes outside the public prefix

None of these is routed by the gateway or listed in the OpenAPI documents.

- `/healthz`, `/readyz`
  - Liveness and readiness, for each service. Not routed publicly.
- `/.well-known/jwks.json`
  - Identity's JWKS endpoint.
- `POST /internal/v1/mail/send`
  - The mail service: `mail:send` (held by the `notifier` role and a Global admin), internal,
    backend network only, never routed by the gateway. JSON body `{to, subject, text}`
    (`dc_core.mail.MailSendIn`: 1..20 addresses, a subject without control characters, plain text,
    nothing else; unknown fields 422).
  - Answers 200 `{accepted, refused, deferred}`. A partial refusal is still 200. `deferred` is the
    part of `refused` that was a temporary SMTP 4xx refusal.
  - An invalid message is 422, and the offending value is never echoed. A caller that may not send
    gets 401, 403 or 404.
  - 503 `mail-delivery-failed` with a `code` member from the closed outcome set when the message was
    not delivered, never server text. 503 `mail-config-unavailable` when the stored mail setup
    cannot be read.
  - Only the contracts delivery worker calls it (see [Email
    delivery](api-design-decisions.md#email-delivery)).
- `GET /internal/v1/contracts/folders/{folder_id}/usage`
  - Folder usage for a folder delete. Identity calls it with the caller's forwarded bearer token.
  - `folder:delete` at the folder (Global admin only). Counts only. Internal, never in OpenAPI and
    never routed by the gateway.
  - Answers `{folder_id, contracts, templates, subscriber_cards, glossary_terms, deleted_contracts,
    archived_subscriber_cards, glossary_terms_withdrawn, glossary_abbreviations}`:
    - the first four count blockers and the last four count leftovers, as defined in
      [Folder deletion](api-design-decisions.md#folder-deletion).
    - `glossary_terms` counts terms that are proposed, approved or deprecated, and
      `glossary_terms_withdrawn` the terms that were only ever rejected or withdrawn.
    - `glossary_abbreviations` counts the rows of an Organization folder's abbreviation list that
      the purge removes. Any other folder answers 0.
    - Identity answers 503 when a key is missing, so identity and contracts are upgraded together.
- `POST /internal/v1/contracts/folders/{folder_id}/purge`
  - Permanent removal of a folder's leftovers. Identity calls it after every blocker is zero.
  - `folder:delete`, with the forwarded bearer token. 409 `folder-not-empty` (with `blockers`) if a
    blocker came back.
  - Removes the contracts service's leftovers listed in [Folder deletion](api-design-decisions.md#folder-deletion), and clears the origin link of
    copies made from a purged contract.
  - Idempotent.
  - Answers the removed counts, `glossary_terms_withdrawn` and `glossary_abbreviations` among
    them.
  - Audit `folder.purged` (counts only).
  - Locks the folder's contract and card rows, then the Organization list's lock, then the term
    rows. A list change takes the list lock before the term rows too, so the two never deadlock.
  - Immutable rows are deleted under the delete bypass of migrations 0017 and 0020 (see [Folder deletion](api-design-decisions.md#folder-deletion)).
- `GET /internal/v1/validation/folders/{folder_id}/usage`
  - The same for validation: `{folder_id, rule_sets, unused_rule_sets}`.
  - `rule_sets` counts folder rule sets that are in use (mandatory) and block a delete,
    `unused_rule_sets` the others.
- `POST /internal/v1/validation/folders/{folder_id}/purge`
  - Permanent removal of the folder's unused rule sets and all their published versions, under the
    delete bypass of migration 0008 (see [Folder deletion](api-design-decisions.md#folder-deletion)).
  - 409 `folder-not-empty` while a mandatory set is left.
  - Answers `{folder_id, rule_sets, rule_set_versions}`.
  - Audit `folder.purged` (counts only).
- `POST /internal/v1/validation/folders/{folder_id}/runs`
  - The validation run: `contract:validate` checked by validation with the caller's forwarded
    bearer, internal, never in OpenAPI and never routed by the gateway.
  - See [Validation runs and reports](api-design-decisions.md#validation-runs-and-reports).
- `GET /internal/v1/validation/runs/{run_id}?contract_id=`
  - The stored publish run, for the report fetch of contracts. Validation authorizes it itself with
    the caller's forwarded bearer token:
    - `contract:read-published` at the run's stored folder;
    - the stored contract ID must equal `contract_id`;
    - only publishable runs.
  - Everything else (unknown id, another contract, a refused publish attempt, a caller without the
    permission) is the same 404 `not-found`.
  - Internal, never in OpenAPI and never routed by the gateway.
- `POST /internal/v1/validation/rule-sets/{rule_set_id}/dry-run`
  - Rule-set dry-run page, called by contracts with the caller's forwarded bearer token.
  - `ruleset:dry-run` at the rule set's folder. An unknown ID and a platform set are the same
    404.
  - A `"draft"` version also needs `ruleset:read` there (404 otherwise).
  - An unknown version number is 404.
  - JSON body
    `{version: n \| "draft", scope_folder_id, items: [{contract_id, folder_id, media_type, document_b64}]}`.
    Unknown fields are 422.
  - `scope_folder_id` must be the rule set's folder or below it. Every item folder must lie under
    `scope_folder_id` and pass an access check of `ruleset:dry-run` with the caller's token.
    Otherwise the whole call is 404.
  - Each document is checked as if the version were enforced (source `mandatory`, mode `enforce`).
    Answers 200 `{rule_set_id, version, items, totals}`:
    - each item is
      `{contract_id, status: evaluated\|unparseable, would_block, counts {fail, error, warn}, failing_rules}`;
    - `totals` is `{would_fail, would_error, pass}`, and an unparseable document counts as
      `would_error`.
  - A failing rule is
    `{rule_set_id, version_no, mode, rule_key, severity, outcome, message, error_code, blocking, pointers, pointers_total}`,
    never a document value. `version_no` is null for a draft. `message` is the rule author's text,
    or the fixed text of `error_code`. `pointers` holds at most 20 JSON Pointers.
  - The page caps `DC_MAX_BATCH_ITEMS` (25), `DC_MAX_BATCH_FOLDERS` (20) and `DC_MAX_BATCH_BYTES`
    (4 MiB decoded) answer 422 `validation-error` at `/items`, before any check or evaluation.
  - A body over the base64 size of the byte cap is 413.
  - A saturated batch pool is 503 `validation-unavailable` with `Retry-After: 1`.
  - The batch pool is `DC_BATCH_SLOTS`. When unset, the pool is half of `DC_MAX_CONCURRENT_RUNS`,
    capped at `DC_EVAL_WORKERS - 1`, and at least 1. The service refuses to start when the pool
    could hold every worker or every run slot. This way, a worker is always left for save and
    publish runs.
  - A page stops before its next document when its caller has disconnected, or when its wall-clock
    budget `DC_BATCH_PAGE_BUDGET_S` is spent. The budget is 25 seconds, below the 30-second impact
    timeout of contracts. The answer is 503 `validation-unavailable` with `Retry-After: 1`.
  - Nothing is stored or audited. Internal, never in OpenAPI and never routed by the gateway.
- `POST /internal/v1/validation/folders/{folder_id}/drift`
  - Compliance drift page, called by contracts with the caller's forwarded bearer:
    `governance:drift-read` at the path folder (Policy Manager, Org admin, Global admin). JSON body
    `{items: [...]}` (the dry-run item shape).
  - Every item folder must lie under the path folder and pass an access check of
    `governance:drift-read`. Otherwise the answer is 404.
  - Each document is checked against the current mandatory resolution of its own folder. That is
    the [What applies](api-design-decisions.md#what-applies) rule at the database clock, with no
    attachments and no compatibility check.
  - Answers 200 `{folder_id, items, totals}`:
    - each item is
      `{contract_id, folder_id, status, counts, failing_rules, current_versions: [{rule_set_id, name, version_no, mode}]}`;
    - `totals` is `{drifted, at_risk, compliant, unparseable}`. `drifted` means a blocking finding
      under an enforced version, `at_risk` only findings of error severity from versions in `warn`
      mode, and `compliant` neither.
  - The same caps, 413, 503 and value-free results as the dry-run.
  - Nothing is stored, audited or notified. Internal, never in OpenAPI and never routed by the
    gateway.
- `/internal/v1/...`
  - Service-to-service routes, never routed by the gateway:
    - `/internal/v1/authz/check` and `/internal/v1/authz/accessible-folders`. With
      `include_ancestors: true` the scope answer also lists `ancestor_ids`: the folders above the
      scope, from the folder tree only, never a folder the scope covers. Without it the answer has
      no such field;
    - `/internal/v1/authz/grantees`: the groups and identities a forwarded caller answers to;
    - `/internal/v1/authz/members/check`: may a group or service account be linked at a folder;
    - `/internal/v1/authz/principal`: resolves a forwarded `dcp_` token, never cached;
    - `/internal/v1/authz/principals/resolve`: up to 100 user names and 100 group names, each
      answered `found`, `not_found` or `unverifiable` and nothing else. Over the caps the answer is
      422, and over the budget per principal 429 `too-many-requests`;
    - `/internal/v1/authz/principals/lookup`: up to 100 names of at most 254 characters, the same
      gate and budget as resolve. It answers `found` with the typed id (`{type, id}`) of each name
      that matches exactly one active user or group, and nothing for any other name;
    - `/internal/v1/authz/principals/known`: up to 100 typed ids (`{type, id}`, ids of at most 200
      characters), the same gate and budget as resolve. It answers the ids that name an active
      user, an existing local group or an active Entra group registration, and nothing for any
      other id;
    - `/internal/v1/events`: `audit:read`, Global admin only, kept for polling on the internal
      service network. The public `GET /api/v1/audit/events` is the supported way to read events;
    - `/internal/v1/settings/runtime?sections=a,b`: identity only, `settings:read-runtime`. The
      stored overrides of the runtime sections that other services read; any other section is 422;
    - `GET /internal/v1/about`: every service, `settings:read`. Version, commit, build time,
      database state and migration head, answered to the forwarded caller.
