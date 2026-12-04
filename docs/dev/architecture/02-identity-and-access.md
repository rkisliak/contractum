# 02. Identity and access

This page explains how Contractum knows who is calling and decides what that caller may do. Read it
before you change sign-in, tokens, roles or any route's permission.

Every API call carries a bearer token. The service that receives it checks who the caller is
(**authentication**). It then asks the `identity` service whether this caller may do this action
on this folder (**authorization**). Permissions come only from role grants stored in the `identity`
database, never from the token. Grants are made on folders and flow down the tree. Every refusal
reaches the audit trail before the caller gets the answer.

![Seven numbered steps: a token arrives through the gateway, the service authenticates it, require() asks identity, identity's gate checks the caller is live, the authorizer decides from role grants, a denial is recorded and relayed to audit, and the caller gets 2xx, 404, 403 or 503](../../images/diagrams/02-identity-and-access-6.png)

The numbers match the picture:

1. **A request arrives** with `Authorization: Bearer <token>`. The Traefik gateway only routes it.
   The gateway does no authentication, so another gateway can replace it without losing any
   security check.
2. **The service authenticates the token** (`authenticate()` in `dc_auth`). The service checks a
   JWT against the **issuer registry** and the issuer's signing keys (JWKS). It sends an opaque
   `dcp_` token to `identity`, which says who owns it.
3. **The route's policy runs.** Every route declares `require(permission, target=...)` or
   `public()`. `require()` asks `identity` whether this caller may do this permission on this
   folder.
4. **The gate of `identity` checks that the caller is live.** The account must exist and be
   active. An Entra caller must also exist in Microsoft Graph and be registered.
5. **`identity` decides.** It reads the roles that the caller holds on the folder and its
   ancestors, directly or through groups, and maps them to permissions.
6. **A refusal is recorded first.** When the answer is not "allow", `identity` writes one
   `check.denied` audit row and commits it before it answers. The outbox relay later sends the row
   over NATS to the audit service.
7. **The caller gets the result.** Allow lets the handler run. "Not found" becomes 404 and
   "forbidden" becomes 403. When `identity` cannot answer, the result is 503: an outage never
   allows anything.

## Terms used on this page

| Term | Meaning |
|---|---|
| Principal | The verified caller: a person, an application or a machine credential. It has a stable id such as `local:<uuid>`, `entra:<tenant>:<object>` or `sa:<uuid>`. |
| Permission | A named action, for example `contract:publish` or `folder:read`. The full list is in `shared/dc-auth/src/dc_auth/roles.py`. |
| Role | A named set of permissions, for example `team_editor`. Someone grants it on a folder. |
| Grant | One row in `role_assignments`. It says that a principal or group holds a role on a folder. |
| PDP | Policy decision point: the one place that answers "allow or not". In Contractum, that place is `identity`. |
| Issuer registry | The list of token issuers that every service trusts (`DC_AUTH_ISSUERS`). |
| JWKS | JSON Web Key Set: the public keys that an issuer publishes so others can check its signatures. |
| PAT | Personal access token: an opaque `dcp_` token that acts for a person. |
| Service account key | An opaque `dcp_` token that acts for a non-human account (`sa:<uuid>`). |

## Who can call the API?

Six kinds of principal exist. Each one ends up as the same typed `Principal` object
(`shared/dc-auth/src/dc_auth/principal.py`). That object has **no roles and no groups** on purpose:
no code can read authority from it.

| Principal | Id form | How it proves itself | `via` |
|---|---|---|---|
| **Local user** | `local:<uuid>` | Username and password at the sign-in route of `identity`, which issues a short RS256 JWT and a refresh token. | `jwt` |
| **Bootstrap admin** | `local:<uuid>` (user `admin`) | A one-time secret file. It gives a restricted session that can only set a password. | `jwt` |
| **Entra user** | `entra:<tid>:<oid>` | A Microsoft Entra ID v2 access token with a delegated scope (`scp`). | `jwt` |
| **Entra service principal** | `entra:<tid>:<oid>` | An Entra v2 app-only token (`idtyp=app`, no `scp`), for daemons and pipelines. | `jwt` |
| **PAT** | the owner's id (`local:` or `entra:`) | An opaque `dcp_<public_id>_<secret>` token that `identity` looks up. | `pat` |
| **Service account key** | `sa:<uuid>` | An opaque `dcp_` token that belongs to a service account. | `api_key` |

The **contracts notifier** is a special service account. `identity` creates it at start-up with
the `notifier` role, which can only send mail and report the send result. The `contracts` service
uses it to send email through the `mail` service (see
[05-audit-and-events.md](05-audit-and-events.md) and
[06-platform-and-operations.md](06-platform-and-operations.md)).

> [!IMPORTANT]
> A token never carries authority. The JWTs of `identity` carry only `iss`, `sub`, `aud`, `iat`,
> `nbf`, `exp`, `jti`, `ptype`, `scope` and `name`. Verifiers never read `roles` or `groups` from
> any token. The development Entra stand-in (`mock-oidc`) even mints `roles: [global_admin]` on
> purpose, to prove that such a claim grants nothing.

### How does local sign-in work?

`identity` is a small identity provider of its own.

- **Sign-in**: `POST /api/v1/identity/auth/login` with `username` and `password`. `identity` hashes
  passwords with Argon2id. A successful sign-in returns two tokens:
  - an **access token**: an RS256 JWT, valid for 15 minutes (`access_token_ttl_s` = 900);
  - a **refresh token**: an opaque random string. It expires after 12 hours without use
    (`refresh_token_ttl_s` = 43200), and every refresh restarts that idle timeout. A session never
    lasts longer than 7 days from the sign-in (`session_max_s` = 604800). A Global admin can change
    both under **Settings > Sign-in & security**. `identity` stores only the SHA-256 digest of the
    refresh token.
- **Signing keys and JWKS**: `identity` signs with an RSA key loaded from a mounted secret file. It
  publishes the public key at `/.well-known/jwks.json`, with `kid` set to the key's RFC 7638
  thumbprint. The previous public key stays in the set, so tokens that are still live survive a
  key rotation. Services fetch this document directly from `http://identity:8000` on the internal
  network. The gateway never routes `/.well-known/*` or `/internal/*`.
- **Refresh**: `POST /api/v1/identity/auth/refresh` exchanges a refresh token for a new access token
  and a new refresh token, so each refresh token works once. A refresh token presented again after
  its rotation may have been stolen. `identity` then revokes the whole token family and answers 401.
- **Sign-out**: `POST /api/v1/identity/auth/logout` revokes the refresh-token family. It always
  answers 204, even for an unknown token.
- **Brute-force protection** lives inside `identity` (`throttle.py`), not only at the gateway. After
  5 failures per account or 20 per client IP, the lock grows exponentially up to 15 minutes, with a
  `Retry-After` header. `identity` answers 429 `too-many-attempts`. Through Traefik, the gateway
  renders the 429 as the generic `too-many-requests` problem.

### How does the first admin get a password?

On first start, `identity` creates the Root folder, the user `admin` and a `global_admin` grant at
Root. The admin has no password yet. Instead, `identity` reads a one-time secret from
`/run/secrets/bootstrap_admin_secret`. The `dev-init` container generates it in the Compose stack;
see [06-platform-and-operations.md](06-platform-and-operations.md).

![Sequence: the admin signs in with the bootstrap secret, gets a restricted 10-minute token, is refused everywhere else with 403 password-rotation-required, sets a new password and the bootstrap state is consumed](../../images/diagrams/02-identity-and-access-1.png)

The design keeps the secret useful for exactly one thing:

- The restricted session has no `api` scope, so `Principal.restricted` is true. Every
  `require(...)` route refuses it with 403 `password-rotation-required`. The only exception is
  `POST /auth/password`, which uses `allow_restricted=True`. This refusal happens before the PDP
  runs, so the audit trail does not record it as a denial.
- The secret works once. After the rotation, the bootstrap state is "consumed", and a second
  attempt is 409 `bootstrap-consumed`.
- A signed-in user who changes their own password must send `current_password`. Failed attempts
  count toward the same throttle as sign-ins.
- **Only the bootstrap admin must rotate.** Users that an admin creates with
  `POST /api/v1/identity/users` get a password that meets the policy and do not have to change it at
  first sign-in. New users hold no role until someone grants one.

### How are Entra users and service principals verified?

Entra is one more entry in the **issuer registry** (`DC_AUTH_ISSUERS`, read by every service;
`shared/dc-auth/src/dc_auth/issuers.py`). An entry names the `issuer`, `jwks_uri`, `audiences`, a
`namespace` and the `kind` (`oidc` or `entra`, plus a pinned `tenant_id` for Entra). Another identity
provider is another entry, with no service code change.

How a JWT is verified (`shared/dc-auth/src/dc_auth/verify.py`):

1. Before verification, the service reads only the token **header** (`alg` and `kid`), never the
   payload. **Full verification chooses the issuer.** The candidates are the registry entries whose
   `algorithms` allow the `alg`. Entries whose key set already holds the `kid` go first; when none
   does, every candidate is tried (for a key rotation or a cold start). The token belongs to the
   entry whose key verifies the signature and whose `aud`, `iss` and required claims all hold.
   - An unconfigured issuer is 401. So is a claim for one issuer signed with another issuer's key,
     and so is a garbage token.
   - The trade-off: an unknown `kid` while one issuer's key set is unreachable answers 503 instead
     of 401. The token might belong to that issuer, so the service refuses and the client retries.
2. The `alg` must be in the entry's allow-list. Only asymmetric algorithms pass, never `HS*` or
   `none`.
3. The `kid` selects a key from the **async JWKS cache** (`jwks.py`), which keeps keys for 5
   minutes. An unknown `kid` triggers a new fetch, at most once every 30 seconds per issuer. A known
   `kid` never triggers a fetch at another issuer. When the issuer cannot be reached and the key is
   not cached, the answer is 503, not 401, so clients retry.
4. The service checks the signature, `aud`, `iss`, `exp` and the required claims, with 30 seconds
   of clock leeway.
5. For an Entra entry, the token must be `ver` 2.0, and its `tid` must equal the pinned tenant. The
   key is `(tid, oid)`. An app-only token (`idtyp=app`, no `scp`) becomes a `service_principal`. A
   token with a non-empty `scp` becomes a `user`. Anything else, such as an ID token, is 401.

A valid Entra token proves only who the caller is. On every decision, the **PrincipalGate** of
`identity` (`identity/src/dc_identity/gate.py`) checks two more things:

- **Liveness**: `identity` asks Microsoft Graph about the object. An object that is missing or
  disabled gets 401. When Graph is unreachable, the answer is 503.
- **Admission**: the caller must have an active, direct registration of its own kind, or be a
  transitive member of a registered Entra group of the same tenant. Otherwise the answer is 403
  `principal-not-registered`. Registration admits the caller, but it **grants no role**.

**Groups come from Graph, not from the token.** The API app registration keeps
`groupMembershipClaims: null`, so tokens carry no `groups` claim. `identity` reads
`GET /users/{id}/transitiveMemberOf` or `GET /servicePrincipals/{id}/transitiveMemberOf`. It follows
the paged `nextLink` only on the Graph host. Groups never travel in the token, so Entra's 200-group
"overage" case cannot happen: no truncated claim needs repair.

`DirectoryCache` (`identity/src/dc_identity/directory/cache.py`) keeps Graph answers for 60 seconds
(`DC_DIRECTORY_CACHE_TTL_S`). The cache keys include the tenant, and concurrent requests share one
lookup. Failures are never cached. On a cache miss while Graph is down, the result is 503: no stale
grace period, no fallback to direct grants. `identity` gets its Graph token with the OAuth
client-credentials flow, using plain `httpx`. In development, `fake-graph` stands in for Microsoft
Graph and `mock-oidc` for Entra. To connect a real tenant, see
[Entra setup](../../admin/entra-setup.md).

![Sequence: an Entra user's token reaches contracts, which verifies it with the Entra JWKS and asks identity; identity verifies the token again and checks the user and groups in Graph through the 60-second directory cache before it decides](../../images/diagrams/02-identity-and-access-2.png)

### How do personal access tokens and service account keys work?

Both use the format `dcp_<public_id>_<secret>`: 16 lowercase hex characters, then 43 URL-safe
characters. The fixed prefix makes leaked tokens easy for secret scanners to find. `identity` stores
only the SHA-256 of the secret. It looks the token up by `public_id` and compares the hash with
`hmac.compare_digest`. No event, log line or later response carries the token, its secret, its hash
or its public id, and the platform logger also redacts `dcp_` values.

A service never parses a `dcp_` token itself. JWTs start with `eyJ`, so a token that starts with
`dcp_` is never treated as a JWT. The service forwards it to `POST /internal/v1/authz/principal` of
`identity` (`shared/dc-auth/src/dc_auth/opaque.py`, `RemoteOpaqueResolver`) on **every request,
with no cache**.

![Sequence: a pipeline calls validation with a dcp_ token; validation asks identity who owns it, identity checks the stored hash and the gate, then the access check runs with the same token and records a denial before it answers](../../images/diagrams/02-identity-and-access-3.png)

What a PAT and a key may do:

- **A PAT is never an identity of its own.** It acts as its owner, with the owner's current grants.
  On every request, the gate loads the credential again and checks that the owner is still live and
  admitted. A PAT never holds more than its owner holds now, and it never outlives the owner's
  access.
- **Read-only PAT**: created with `read_only: true`. It holds only the owner's permissions marked
  `access="read"` in `roles.py` (`READ_PERMISSIONS`). Every write is refused.
- **A service account key** acts as the account `sa:<uuid>`. It holds only what grants and
  local-group memberships give that id.
- **Interactive-only actions are refused for both** (see
  [Which actions need an interactive sign-in?](#which-actions-need-an-interactive-sign-in)).

## How do folders and roles decide access?

![A folder tree: ROOT, the Finance and Marketing Organizations, Projects and Teams. A grant at Finance flows down to its Projects and Teams, but never up to ROOT or sideways to Marketing](../../images/diagrams/02-identity-and-access-7.png)

Folders form a fixed tree with four levels, from the top down **Root**, **Organization**,
**Project** and **Team**. Contracts live in folders of any kind. Each folder stores a Postgres `ltree` path, so
"this folder and all its ancestors" is one indexed query (`identity/src/dc_identity/access.py`).
Folders never move and never change their slug.

A Global admin deletes a folder only when nothing live is inside it (`folder:delete`,
`DELETE /api/v1/identity/folders/{folder_id}`; never Root). `identity` asks `contracts` and
`validation` what the folder still holds, with the caller's own bearer token. When something live
remains, it refuses with 409 `folder-not-empty` and a `blockers` list. A glossary term that is
proposed, approved or deprecated is live too, so a folder that holds terms is never deleted.
Contracts that are already soft-deleted, archived cards, rule sets that are not mandatory and
glossary terms that were only ever rejected or withdrawn go with the folder. So does the
abbreviation list of an Organization folder, which never blocks a delete. The folder's grants go
in the same transaction, and one `folder.deleted` audit event keeps the record.

Grants follow four rules:

1. A **role is granted on one folder**: `POST /api/v1/identity/folders/{folder_id}/grants`. The
   grantee is a user (`local:` or `entra:`), a local group, an Entra group, an Entra service
   principal or a service account.
2. The role applies **on that folder and every folder below it**.
3. It **never reaches a parent or a sibling**. A caller with no role in the Marketing Organization
   cannot even see that its folders exist: they answer 404.
4. A **block-inheritance flag** cuts grants made above the folder
   (`PUT /api/v1/identity/folders/{folder_id}/block-inheritance`, Organization and Team folders
   only). Grants made at the blocked folder or below still apply, and `global_admin` is never cut.
   With this flag, an Organization can isolate itself from broad grants made higher up.

### Which level does each role bind to?

A role can be granted only at its own folder level. A wrong level is 422 `role-level-mismatch`.

| Level | Roles |
|---|---|
| Root | `global_admin`, `global_reader`, `notifier` (for the contracts notifier only) |
| Organization | `org_admin`, `org_reader` |
| Project | `project_admin`, `project_editor` |
| Team | `team_admin`, `team_editor`, `team_reader` |
| Any level | `policy_manager`, `data_steward`, `consumer` |

### Which permissions does each role hold?

The following tables show `shared/dc-auth/src/dc_auth/roles.py`, grouped by topic. `roles.py` is the
source: change a role there first, then these tables. ✔ means that the role holds the permission
on its folder and every folder below it. The column keys are the following:

- **GA** `global_admin`, **GR** `global_reader`;
- **OA** `org_admin`, **OR** `org_reader`;
- **PA** `project_admin`, **PE** `project_editor`;
- **TA** `team_admin`, **TE** `team_editor`, **TR** `team_reader`;
- **PM** `policy_manager`, **DS** `data_steward`, **CO** `consumer`.

#### Folders, grants and identities

| Permission | GA | GR | OA | OR | PA | PE | TA | TE | TR | PM | DS | CO |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `folder:read` (see the folder) | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ |
| `folder:create` | ✔ | | ✔ | | ✔ | | | | | | | |
| `folder:update` (rename) | ✔ | | ✔ | | ✔ | | ✔ | | | | | |
| `folder:set-block` (checked on the parent) | ✔ | | ✔ | | ✔ | | | | | | | |
| `folder:archive`, `folder:unarchive` | ✔ | | | | | | | | | | | |
| `folder:delete` (an empty folder, never Root) | ✔ | | | | | | | | | | | |
| `grant:read`, `grant:manage` | ✔ | | ✔ | | ✔ | | ✔ | | | | | |
| `group:create`, `group:read`, `group:manage` | ✔ | | ✔ | | | | | | | | | |
| `entra:read`, `entra:manage` (Entra registrations) | ✔ | | ✔ | | | | | | | | | |
| `service-account:create`, `:read`, `:manage`, `:manage-keys`, `:deactivate` | ✔ | | ✔ | | | | | | | | | |

#### Contracts and subscriber cards

| Permission | GA | GR | OA | OR | PA | PE | TA | TE | TR | PM | DS | CO |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `contract:read` (full content, drafts) | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | | ✔ | |
| `contract:read-metadata` | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | |
| `contract:read-published` | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | | ✔ | ✔ |
| `contract:view` (metadata by id) | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ |
| `contract:validate` (validation without a publish) | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | |
| `contract:create`, `:update`, `:publish`, `:delete` | ✔ | | ✔ | | ✔ | ✔ | ✔ | ✔ | | | | |
| `contract:restore` (undo a soft delete) | ✔ | | ✔ | | | | | | | | | |
| `card:create` | ✔ | | ✔ | | ✔ | | ✔ | | | | | ✔ |
| `card:manage` (folder admin of cards) | ✔ | | ✔ | | ✔ | | ✔ | | | | | |

#### Governance: templates, rule sets and impact

| Permission | GA | GR | OA | OR | PA | PE | TA | TE | TR | PM | DS | CO |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ruleset:read-published` | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ |
| `ruleset:read`, `:create`, `:update`, `:publish`, `:deprecate`, `:mandate` | ✔ | | | | | | | | | ✔ | | |
| `ruleset:dry-run` | ✔ | | | | | | | | | ✔ | | |
| `governance:drift-read` | ✔ | | ✔ | | | | | | | ✔ | | |
| `template:read-published` | ✔ | ✔ | | | | | | | | ✔ | | |
| `template:read`, `:create`, `:update`, `:publish`, `:deprecate` | ✔ | | | | | | | | | ✔ | | |

#### Business glossary

| Permission | GA | GR | OA | OR | PA | PE | TA | TE | TR | PM | DS | CO |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `glossary:read-approved` (approved terms) | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ |
| `glossary:read` (every term, proposals included), `glossary:propose` | ✔ | | ✔ | | ✔ | ✔ | ✔ | ✔ | | | ✔ | |
| `glossary:approve` (approve or reject, interactive sign-in only) | ✔ | | | | | | | | | | ✔ | |
| `glossary:approve-own`, `glossary:approve-downgrade` | ✔ | | | | | | | | | | | |
| `glossary:deprecate`, `glossary:curate` (import, abbreviations) | ✔ | | | | | | | | | | ✔ | |
| `glossary:mandate` (the glossary rule of a folder) | ✔ | | | | | | | | | ✔ | ✔ | |

#### Audit and platform

| Permission | GA | GR | OA | OR | PA | PE | TA | TE | TR | PM | DS | CO |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `audit:query` (audit events in your subtree) | ✔ | ✔ | ✔ | | ✔ | | ✔ | | | | | |
| `user:create`, `user:read`, `user:update`, `user:deactivate` (at Root) | ✔ | | | | | | | | | | | |
| `audit:read` (internal audit read, at Root) | ✔ | | | | | | | | | | | |
| `pat:read-all`, `pat:revoke-any` (at Root) | ✔ | | | | | | | | | | | |
| `mail:send` (at Root) | ✔ | | | | | | | | | | | |
| `mail:report-status` (the last send result, at Root) | ✔ | | | | | | | | | | | |
| `settings:read`, `settings:write` (platform settings, at Root) | ✔ | | | | | | | | | | | |
| `settings:seed-webhook-hosts` (the one-time webhook allow-list seed, at Root) | ✔ | | | | | | | | | | | |

`notifier` holds three permissions: `mail:send`, `mail:report-status` and
`settings:seed-webhook-hosts`.

What the tables mean in practice:

- A **Policy Manager** governs rules and templates and sees contract metadata. It never reads or
  writes contract content: it has no `contract:read`, `:update` or `:publish`.
- A **Data Steward** looks after the business glossary in its folders. It reads full contract
  content (so it can judge a term against real columns), and proposes, approves, rejects,
  deprecates and imports terms. It writes no contract and grants nothing.
- A **Consumer** sees only published versions. It can record what it depends on in subscriber cards
  (see [03-contracts-and-lifecycle.md](03-contracts-and-lifecycle.md)).
- **Principal-level permissions** are allowed for any signed-in caller whose session is not
  restricted. They are `folder:list`, `contract:list`, `template:list`, `group:list`, `entra:list`,
  `service-account:list`, `pat:list`, `pat:manage`, `me:read`, `me:update`, `principal:read-names`,
  `card:read`, `card:write`, `card:manage-secret`, `audit:list`, `settings:read-public`,
  `settings:read-runtime`, `glossary:list` and `glossary:write`. The handler then trims the rows to what the caller
  can see. A caller with no access gets an **empty page, not a 403**.
- A principal-level permission of the write class (`pat:manage`, `me:update`, `card:write`,
  `card:manage-secret`, `glossary:write`) is refused to a read-only personal access token. The
  handler still decides who may act on the object. For example, `glossary:write` lets a caller
  confirm that a term is still valid only as its owner or with `glossary:approve` at its folder.
- Two **special permissions** have their own rules. `password:rotate` is allowed only for a local
  user signed in with a JWT. `authz:check` is allowed for any caller whose session is not
  restricted; it lets services call the PDP.
- An **unknown permission string is always refused**, even for a Global admin.

**Four-eyes approval is data, not code.** No handler tests a role name. Approving a proposal needs
`glossary:approve` at the term's folder and an interactive sign-in: the PDP refuses it to a
personal access token or a service-account key. Approving your own proposal also needs
`glossary:approve-own`. Approving a proposal that lowers a term's classification, or turns its PII
flag off, also needs `glossary:approve-downgrade`. Only the Global admin holds those two, and the
handler reads them from the decision's permission set. So a Data Steward never approves its own
proposal, and a Global admin's self-approval is allowed and flagged in the audit log.

### How do groups grant access?

- **Local groups** belong to Root or to an Organization (`POST /api/v1/identity/groups`). A group
  can hold grants like a user. Members are users or service accounts. An Org admin manages only the
  groups of their own Organization.
- **Entra groups** are registered by their Graph object id (`POST /api/v1/identity/entra/groups`).
  Graph confirms the GUID first. `identity` reads membership live from Graph (see
  [How are Entra users and service principals verified?](#how-are-entra-users-and-service-principals-verified)).
  A person removed from the group in Entra loses access within the 60-second cache window.
- **Adding a member counts as granting** every role the group holds. `identity` checks the grant
  ceiling for each role and folder of the group, and nobody can add themselves to a group.

### What stops a caller from granting more than they hold?

Every write that changes authorization goes through the same guards, in this order
(`identity/src/dc_identity/guards.py`):

1. **One lock** (`lock_authz_writes`, a transaction-scoped Postgres advisory lock), so a grant and
   a block-flag change can never interleave.
2. **Archived folders** are read-only: 409 `folder-archived`.
3. **Level binding**: the role must fit the folder kind, otherwise 422 `role-level-mismatch`.
4. **Grant ceiling**: you may grant or revoke only roles below your own, per the following table.
   The check uses your roles at the target folder. Otherwise the answer is 403
   `grant-ceiling-exceeded`.

   | You hold | You may grant |
   |---|---|
   | `global_admin` | every role, including `global_admin` |
   | `org_admin` | `org_reader`, `project_admin`, `project_editor`, `team_admin`, `team_editor`, `team_reader`, `policy_manager`, `data_steward`, `consumer` |
   | `project_admin` | `project_editor`, `team_admin`, `team_editor`, `team_reader`, `policy_manager`, `data_steward`, `consumer` |
   | `team_admin` | `team_editor`, `team_reader`, `policy_manager`, `data_steward`, `consumer` |
   | any other role | nothing |

5. **No self-grant**, directly or through a group: 403 `self-grant-forbidden`.
6. **The last direct Global admin** cannot be removed: 409 `last-global-admin`.

### How are Organizations kept apart?

- Inheritance flows only down, so a grant in one Organization never reaches another.
- **Owned principals stay in their Organization.** A local group, an Entra registration or a
  service account that an Organization owns can be granted only on folders inside that
  Organization. Ones that Root owns can be granted anywhere.
- A **Global admin** may grant any owned principal on any folder. For everyone else, the owner
  confines the principal. An Org admin's own groups stay in their Organization, even for an admin
  of more than one Organization.
- A caller who can read the principal gets 422 `group-scope-mismatch` (or
  `principal-scope-mismatch`). Everyone else gets the same 404 as for an unknown principal.
  Subscriber-card member eligibility keeps the owner rule for everyone.
- An Organization or Team can set the **block-inheritance flag** to shut out grants made above it,
  except `global_admin`.

### Which actions need an interactive sign-in?

Some actions need a real sign-in: a JWT, `via == "jwt"`. A PAT or service account key that tries
one gets 403 `interactive-session-required`, whatever its owner holds. A stolen token cannot create
more credentials or change who has access. The interactive-only permissions are the following:

`grant:manage`, `group:manage`, `entra:manage`, `user:create`, `user:update`, `user:deactivate`,
`pat:manage`, `me:update`, `pat:revoke-any`, `card:manage-secret`, `service-account:create`,
`service-account:manage`, `service-account:manage-keys`, `service-account:deactivate` and
`settings:write`.

This check runs **only after** the normal decision would allow the action. A caller who cannot even
see the folder still gets the plain 404, so this refusal never reveals that a hidden folder exists.
`ruleset:mandate` and `contract:publish` are not interactive-only on purpose, so a pipeline can
still do them.

## How does every service ask `identity`?

`identity` is the single **policy decision point**. The other services (`contracts`, `validation`,
`audit` and `mail`) never compute permissions themselves. One place decides, so a rule changes in
one place; the cost is one internal HTTP call per protected request.

### How does a route declare its permission?

- Every service builds its routes on a `PolicyRouter` (`shared/dc-core/src/dc_core/policy.py`). A
  route without `require(...)` or `public()` **fails at import time**, so the service does not
  start. A walker test also checks the finished app, with an allow-list for public routes.
- `require(permission, target=resolver)` (`shared/dc-auth/src/dc_auth/deps.py`) is a FastAPI
  dependency. It does five things in order:
  1. authenticates the bearer token;
  2. refuses a restricted bootstrap session (403 `password-rotation-required`);
  3. resolves the target folder id with the route's resolver, for example "the folder of this
     contract";
  4. calls the authorizer and maps the outcome: `not_found` to 404 `not-found`, `forbidden` to 403
     `forbidden`, unavailable to 503 `service-unavailable`;
  5. stores the `Decision` (folder facts and the permissions held there) on the request, so the
     handler can narrow what it shows.

### What does the call to `identity` carry?

In `contracts`, `validation`, `audit` and `mail`, the authorizer is `RemoteAuthorizer`
(`shared/dc-auth/src/dc_auth/remote.py`). Each request gets its own instance. It forwards the
caller's own bearer token to the internal API of `identity`:

| Internal route | Purpose |
|---|---|
| `POST /internal/v1/authz/check` | Allow or not for one permission on one folder |
| `POST /internal/v1/authz/accessible-folders` | The set of folders where the caller holds a permission, for list filtering, and on request the folders above that set |
| `POST /internal/v1/authz/principal` | Who owns this `dcp_` token |
| `POST /internal/v1/authz/grantees` | Which identities the caller answers to: itself, its local and Entra groups (used for card membership) |
| `POST /internal/v1/authz/members/check` | Whether groups or service accounts may be linked at a folder |
| `POST /internal/v1/authz/principals/resolve` | Whether user and group names in a contract exist (`found`, `not_found` or `unverifiable`) |
| `POST /internal/v1/authz/principals/lookup` | The typed ids of user and group names, for owner fields; only names that match exactly one active principal |
| `POST /internal/v1/authz/principals/known` | Which typed ids name a live principal, for owner fields picked as ids |

The call has three design properties:

- **The service cannot ask on someone else's behalf.** The request body never carries the
  principal. `identity` verifies the forwarded token itself, so a service can ask only about the
  caller it acts for.
- **The audit trail gets context.** Each check body carries the asking `service` and the matched
  **route template**, never the raw URL. The service forwards the `X-Request-ID` header too, so a
  denial row links to the original request.
- **The call has a timeout**: `DC_AUTH_AUTHZ_TIMEOUT_S`, 2 seconds by default.

`principals/resolve` only says whether a name exists. An owner field, such as the owner of a
glossary term, must store a typed id instead, so `principals/lookup` turns names into ids
(`RemoteAuthorizer.lookup_principals`):

- A user matches by username, email or known Entra UPN. A group matches by local group name or
  registered Entra group display name. Matching ignores case and surrounding spaces.
- The answer is `{type, id}` in the shape the grants API uses: `user` with `local:<uuid>` or
  `entra:<tenant>:<object>`, `local_group` with the group's uuid, `entra_group` with the group's
  object id.
- Only a name that matches exactly one active principal is returned. An unknown, deactivated or
  ambiguous name is left out, with no reason. A name is ambiguous when, for example, a username
  equals a group name. The route cannot be used to list principals.
- It has the same gate (`authz:check`) and the same per-principal name budget as
  `principals/resolve`: at most 100 names of at most 254 characters per call, and 429 past the
  budget. A bigger request is a 422 that never repeats a name.
- Any problem on the call is 503 for the caller: an owner is never stored from a guess.

An owner picked in the UI arrives as a typed id instead of a name. `principals/known` checks such
ids (`RemoteAuthorizer.known_principals`):

- It answers the submitted ids that name a live principal. A user is active and written as the
  canonical `local:<uuid>` or `entra:<tenant>:<object>`. A local group exists, and an Entra group
  has an active registration. Any other id is left out, with no reason, including an id in another
  spelling or a service account.
- It has the same gate, the same budget and the same 503 rule as `principals/lookup`, with at most
  100 ids per call. Ids are random UUIDs the caller already holds, so the route lists nothing.

Inside `identity`, the authorizer is `LocalAuthorizer` (`identity/src/dc_identity/authz.py`), called
directly in the same process.

![Sequence: a publish reaches contracts, which forwards the caller's token, the request id, the permission and the folder to identity; identity gates the caller, reads the folder chain and the effective roles, then answers allow or records a denial and answers 404 or 403](../../images/diagrams/02-identity-and-access-4.png)

### How is a permission decision made?

The decision runs a fixed chain. The gate comes first: a caller that is not live or not admitted is
refused (and recorded), and a Graph outage answers 503 without a record. Then the special
permissions `password:rotate` and `authz:check` follow their own rules, and an unknown permission
is refused. Last, the permission's target type decides. A principal-level permission is allowed.
A Root permission must be held at Root. A folder permission needs the effective roles on the
folder chain. Interactive-only and read-only narrowing apply after that.

![Flowchart, first part: the gate, the special permissions password:rotate and authz:check, and the unknown-permission refusal; a known permission continues in the next picture](../../images/diagrams/02-identity-and-access-5.png)

A known permission then branches on its target. Every branch that allows ends with the
interactive-only check:

![Flowchart, second part: a principal permission refuses a write by a read-only PAT, a Root permission must be held at Root, and a folder permission needs an existing folder and a role that holds it, where the visible_via permission picks 403 or 404; an allowed request then passes the interactive-only check before ALLOW](../../images/diagrams/02-identity-and-access-8.png)

### Why does a refused caller get 404 rather than 403?

A 403 would tell the caller that the thing exists. Contractum answers 403 only when the caller can
already see the thing:

- Each permission has a `visible_via` permission. When the caller is refused but holds
  `visible_via` on the target, the answer is **403** ("you can see it, but you may not do this").
  Otherwise the answer is **404**, the same as for an id that does not exist.
- For most folder permissions, `visible_via` is `folder:read`. For contract writes, the
  `visible_via` is `contract:read`. A Consumer or Policy Manager who tries to update a contract gets the same 404 as
  for an unknown id. The API does not reveal which contracts exist.
- For reads such as `contract:read`, the permission is its own `visible_via`, so a refused read is
  **always 404**.
- Root permissions such as `user:create` are refused with 403.
- Some handlers refuse later, based on `Decision.permissions`, for example when a published-only
  reader asks for a draft. Such handlers call `recorded_refusal()`. It runs a real PDP check, so
  the denial is recorded, and then always answers the same uniform 404.

### What is cached, and how fast do changes apply?

| What | Cached? | Effect |
|---|---|---|
| Permission decisions (`check`) | **No.** Every check is live. | A revoked grant stops working on the next request. |
| `dcp_` token resolution | **No.** Services ask `identity` on every request. | A revoked PAT or key fails on its next request. |
| Credential rows in `identity` | **No.** Only `last_used_at` is batched in memory and flushed every 60 seconds. | None |
| Signing keys (JWKS) | Yes, 5 minutes per issuer. An unknown `kid` is fetched again at most every 30 seconds. | Services pick up a key rotation quickly. An outage with no cached key gives 503. |
| Entra directory (Graph) | Yes, 60 seconds (`DC_DIRECTORY_CACHE_TTL_S`; 0 turns the cache off). Failures are never cached. | An account disabled in Entra, or removed from a group, loses access within about 60 seconds. |

`require()` sends a `fresh` flag for requests that are not reads. `identity` accepts the flag, but
it has no effect, because no decision cache exists to bypass.

### How are lists filtered?

List routes cannot ask "allow?" for every row. They ask once for the caller's **scope** instead:
`POST /internal/v1/authz/accessible-folders` with a permission, for example `contract:read`. The
answer is compact (`FolderScope` in `shared/dc-auth/src/dc_auth/authorizer.py`):

- `all`: true when the caller holds the permission at Root;
- `excluded_subtrees`: folders that a block flag cuts away from `all`;
- `folder_ids`: the exact folders where the caller holds the permission.

The service then adds a `WHERE` filter to its own SQL query. Trimming a list is not a denial, so
this call never writes a denial row. A read-only PAT that asks for a write scope gets an empty
scope, and so does a PAT that asks for an interactive-only scope. When `identity` cannot answer,
the list route returns 503, never an unfiltered page.

Some lists also show what sits **above** the caller's folders: a Team user sees the glossary terms
of its Project, its Organization and Root. For those, the service sends `include_ancestors: true`
(`RemoteAuthorizer.accessible_folders_with_ancestors`, the `AncestorAuthorizer` protocol). The
answer then also carries `ancestor_ids`: every folder above a folder in the scope that the scope
does not already cover.

- The ancestors come from the folder tree, never from grants on those folders, so a block flag
  cannot hide Root or an Organization from a user below it.
- No sibling or descendant outside the scope is ever returned. A Global admin, whose scope is
  every folder, and a caller with an empty scope get no ancestors.
- `identity` computes them in one SQL statement from the folders the caller's grants are made on.
  A property test proves the statement equals `dc_auth.oracle.scope_ancestors`.
- Without the flag the answer keeps its old shape, with no `ancestor_ids` field. When `identity`
  cannot answer, the caller gets 503, as for the plain scope.

### What happens when `identity` cannot answer?

The service refuses. An outage is never an allow:

- `identity` unreachable, a timeout, a status other than 200 or a malformed answer becomes
  `AuthorizerUnavailable`, and the caller gets **503 `service-unavailable`**.
- The own 401 of `identity` and its known 403 problems (`principal-not-registered`,
  `interactive-session-required`) pass through unchanged. They are real answers about the caller,
  not outages.
- A JWKS outage gives 503, so a client with a valid token retries instead of discarding the token.

## How are refusals recorded?

**Every refused permission check reaches the audit trail before the answer goes out.**
`DenialRecorder` (`identity/src/dc_identity/denials.py`) does it in five steps:

1. `LocalAuthorizer.check` reaches an outcome other than ALLOW.
2. After its decision session has closed, it opens a new short transaction. It inserts one row into
   the **outbox** table of `identity` (`aggregate_type` `authz`, action `check.denied`). The outbox
   is the table where a service writes its audit events, in the same transaction as the change.
3. The transaction **commits**. Only then does `identity` return the decision or raise the refusal.
4. When the row cannot be written, the check answers **503** instead. `identity` never returns a
   refusal that was not recorded.
5. The outbox relay publishes the row to NATS as `audit.identity.authz.check.denied` on the `AUDIT`
   stream. The audit service stores it with category `denial`. Ingest is idempotent, so a
   redelivery is harmless (see [05-audit-and-events.md](05-audit-and-events.md)).

What the row contains:

| Field | Value |
|---|---|
| `detail.outcome` | `not_found`, `forbidden`, `gate_refused` (the gate's 401, or 403 `principal-not-registered`) or `interactive_required` |
| `detail.permission` | the permission that was asked for |
| `detail.service`, `detail.route` | the asking service and its route template, never a raw URL or query string |
| actor | the principal |
| `aggregate_id` | the folder id, `root` for a Root permission, or `none` |
| `scope_path` | the folder's ancestors, so auditors of that subtree can see the denial; `[ROOT]` for Root permissions; empty for unknown folders, which only Root auditors see |
| `request_id` | the caller's `X-Request-ID`, forwarded by the asking service |
| `before` and `after` | always null |

These outcomes are **not** recorded as a denial:

- ALLOW;
- the trimming of `accessible_folders`;
- a 503 from the gate (an outage is not a refusal);
- the `password-rotation-required` refusal inside `require()`, which happens before the PDP runs.

A gate refusal that arrives through the remote path is recorded once, as permission `authz:check`
on `/internal/v1/authz/check`. The guard of `identity` on that route runs the gate before it reads
the requested permission. The forwarded request id still links the row to the original request.

## How do machine identities work?

### What can a personal access token do?

| Action | Route | Who |
|---|---|---|
| Create | `POST /api/v1/identity/pats` (body `name`, `expires_at`, optional `read_only`) | A signed-in human user, local or Entra, with a JWT |
| List your own | `GET /api/v1/identity/pats` | Any caller |
| Revoke your own | `DELETE /api/v1/identity/pats/{credential_id}` | The owner, with a JWT |
| List all (metadata only) | `GET /api/v1/identity/admin/pats` | Global admin |
| Revoke anyone's | `DELETE /api/v1/identity/admin/pats/{credential_id}` | Global admin, with a JWT |

- **Every PAT expires.** The expiry must be later than now and at most `DC_CREDENTIAL_MAX_TTL_DAYS`
  away (365 by default). Otherwise the answer is 422 `expiry-out-of-range`.
- The 201 response shows the `dcp_` token **once**. Nothing can show it again.
- **Scope**: a PAT has either the owner's full current access or, with `read_only: true`, only its
  read permissions. No finer scopes exist.
- Listings show `status` (`active`, `expired` or `revoked`) and `last_used_at`. `last_used_at` can
  lag by up to the flush interval (`DC_CREDENTIAL_USAGE_FLUSH_S`, 60 seconds by default).

### How do service accounts and their keys work?

| Action | Route | Permission (on the owner folder) |
|---|---|---|
| Create account | `POST /api/v1/identity/service-accounts` (body `owner_folder_id`, `name`) | `service-account:create` |
| Rename | `PATCH /api/v1/identity/service-accounts/{id}` | `service-account:manage` |
| Create key | `POST /api/v1/identity/service-accounts/{id}/keys` (body `name`, `expires_at`) | `service-account:manage-keys` |
| List keys | `GET /api/v1/identity/service-accounts/{id}/keys` | `service-account:read` |
| Revoke key | `DELETE /api/v1/identity/service-accounts/{id}/keys/{key_id}` | `service-account:manage-keys` |
| Deactivate or reactivate | `POST .../{id}/deactivate`, `POST .../{id}/reactivate` | `service-account:deactivate` |

- Root or an Organization owns an account; a Project or Team owner is 422 `owner-not-allowed`. Its
  principal id is `sa:<uuid>`. It holds nothing until someone grants it a role.
- **At most two active keys** per account, so a pipeline can rotate without downtime. A third key is
  409 `credential-limit-reached`, even under concurrent requests, because `identity` locks the
  account row while it counts the keys.
- Key expiry follows the same rule as for PATs: required, at most 365 days. The key listing flags
  `expiring_soon` within 14 days (`credential_expiry_warning_days`).
- All management actions are interactive-only, so a key cannot create more keys.

### How fast does revocation take effect?

| Event | Takes effect |
|---|---|
| Revoke a PAT or key | On its **next request**. Nothing about a credential is cached. |
| Deactivate a local user | On the next request. The gate checks `is_active`, so even a live access JWT gets 401. Refresh tokens and PATs are revoked in the same transaction. |
| Deactivate a service account | On the next request. All its keys are revoked. |
| Deactivate an Entra user or service principal (in `identity`) | On the next request. The `is_active` flag of `identity` wins, even when Entra still says enabled. |
| Disable an account or remove it from a group in Entra | Within the directory cache window, about 60 seconds. |
| Revoke a grant or remove a group member | On the next request. Decisions are live. |
| Password rotation | Refresh tokens are revoked at once. An access JWT that was already issued stays valid until it expires, at most 15 minutes later. |
| Reactivation | Restores the account and its grants. Revoked tokens stay revoked, and every JWT issued at or before the reactivation is refused (`sessions_valid_after`). |

## Where in the code

| Topic | Location |
|---|---|
| Principal, issuer registry, JWT verification, JWKS cache | `shared/dc-auth/src/dc_auth/{principal,issuers,verify,jwks}.py` |
| `dcp_` token parsing and remote resolution | `shared/dc-auth/src/dc_auth/opaque.py` |
| `require()`, `recorded_refusal()`, `auth_lifespan` | `shared/dc-auth/src/dc_auth/deps.py` |
| `RemoteAuthorizer` and the internal wire models | `shared/dc-auth/src/dc_auth/remote.py`, `authz_wire.py` |
| Roles, permissions, grant ceiling, interactive-only | `shared/dc-auth/src/dc_auth/roles.py` |
| Reference model that the SQL is tested against | `shared/dc-auth/src/dc_auth/oracle.py` |
| `PolicyRouter`, `public()`, route walker | `shared/dc-core/src/dc_core/policy.py` |
| Sign-in, refresh, sign-out, password | `identity/src/dc_identity/api/auth.py`, `sessions.py`, `tokens.py`, `keys.py`, `throttle.py` |
| Bootstrap admin and the notifier account | `identity/src/dc_identity/bootstrap.py` |
| The PDP and the internal API | `identity/src/dc_identity/authz.py`, `internal_api.py` |
| Gate, Graph directory and cache | `identity/src/dc_identity/gate.py`, `directory/` |
| Effective roles over the `ltree` chain | `identity/src/dc_identity/access.py` |
| Escalation guards | `identity/src/dc_identity/guards.py`, `grants.py`, `groups.py` |
| Denial recording | `identity/src/dc_identity/denials.py` |
| PATs, keys, service accounts, deactivation | `identity/src/dc_identity/credentials.py`, `service_accounts.py`, `deactivation.py` |
