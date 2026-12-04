# API design decisions

This page explains how the Contractum HTTP API is designed and why. Read it before you change a
service. Three other pages cover the rest:

- The [API guide](../user/api-guide.md) is for API users: sign-in, roles, versions, formats,
  paging, caching, every problem type and the validation report.
- The [HTTP API reference](../user/reference/http-api.md) is generated from the code. It lists
  every route with its permission.
- The [route rules reference](route-rules.md) lists the rules each route enforces beyond its
  permission: status codes, limits, headers and audit events.

Pipelines, the Python SDK and the merged OpenAPI document depend on these conventions. Changing
one after routes exist breaks a published contract, so each convention is one-way.

## Public URL scheme

Public routes carry a module prefix: `/api/v1/<module>/...`, where `<module>` is `identity`,
`contracts`, `validation` or `audit`. The contracts service also owns a second prefix,
`/api/v1/glossary/`, for the business glossary. Each service mounts its real routes under its
prefixes itself.
The gateway strips no prefix, and no service sets `FastAPI(root_path=...)`. So the services do not
depend on the gateway, and the gateway stays replaceable.

The merged API documentation is the one public path outside a module prefix:
`/api/v1/openapi.json` and `/api/v1/docs/`. The gateway's `api-docs` container serves it, not a
service.

## Errors: problem details

Every error a client sees is `application/problem+json` (RFC 9457), with the type
`urn:dc:problem:<slug>`. This includes the errors the gateway generates itself: unknown route, body
too large, rate limited and upstream failure (see [Gateway-generated
errors](#gateway-generated-errors)). A slug is one-way once shipped. When no route returns a slug
any more, the slug stays documented as retired and is never reused.

The full list of slugs, with status and meaning, is in the
[API guide](../user/api-guide.md#problem-details).
`tests/repo/test_problem_slugs_documented.py` fails when code raises a slug that the guide does not
list, so add the row there in the same change.

**Malformed JSON comes before sign-in.** A JSON body with broken syntax, on a route with a Pydantic
body, returns 422 before authentication runs. Routes without a Pydantic body authenticate first.

## Names

One rule decides what a user-entered name may contain: `dc_core.names` (`NameRule`,
`check_name`). Without it, a name could spoof a "by whom" cell, a title or an audit row. The UI
applies the same rule before submit (`ui/src/components/form/nameRule.ts`), with the message
"Use letters, numbers, spaces and - _ . , ( ) & ' / : # + @ only." The server stays
authoritative.

- **Allowed:** letters, marks and numbers of any script (Unicode L\*, M\*, N\*), the regular space
  U+0020 and the punctuation `- _ . , ( ) & ' / : # + @`.
- **Refused:**
  - emoji and pictographs;
  - symbols (So, Sk, Sc, and Sm other than `+`);
  - control characters (Cc), tabs and newlines included;
  - format characters (Cf): the bidirectional embedding, override and isolate points U+202A to
    U+202E and U+2066 to U+2069, zero-width characters, ZWNJ, ZWJ and BOM;
  - private-use, unassigned and surrogate code points;
  - line and paragraph separators;
  - every space other than U+0020, so a no-break space too;
  - the variation selectors (U+FE00 to U+FE0F, U+E0100 to U+E01EF) and the combining enclosing
    marks (U+20DD to U+20E4). They are marks, but they turn allowed characters into emoji;
  - the typographic apostrophe U+2019: use `'`.
- **Order:** the rule first checks every character of the value as sent, so a tab or newline at
  an end is refused. Then it strips regular spaces at both ends, and refuses a blank result. The
  stored value is the trimmed one.
- **Refusal:** 422 `validation-error` with `errors[{pointer, detail}]`. The pointer names the field,
  for example `/body/display_name`, `/query/name`, or `/name` for the name inside an uploaded
  contract. The detail is one of two texts:
  - "Contains U+202E, which is not allowed. Use letters, numbers, spaces and - _ . , ( ) & ' / : #
    \+ @ only." It names the first offending character as `U+XXXX`, with at least four upper-case
    hex digits, and never echoes the character itself.
  - "Must not be blank."
- **Stored names stay as they are and never block anything.** Reads return names as stored. A write
  that keeps a legacy name is not checked again. Examples are a draft save with the contract's
  stored name, or a card `PATCH` without a name. Only a new or changed name is checked.
- **Fields covered:**
  - folder `display_name` (create, rename);
  - user `display_name` (create, `PATCH /users`, `PATCH /me`);
  - the names of local groups, service accounts, access tokens (`POST /pats`) and service-account
    keys;
  - the notification sender name (`PUT /settings/notifications`, settings import);
  - the contract starter `name`, and the top-level `name` of an uploaded, from-template or
    from-version document (on a draft save only when the name changes);
  - contract template `name` (create and draft save);
  - subscriber card `name` (create, `PATCH`);
  - rule-set `name`.
- **Not covered:**
  - card contact names and Entra display names, which are directory data;
  - email template subject and body, which are message text;
  - rule keys and slugs, which have their own patterns.

## Browser session cookie

Identity can keep a browser signed in without page JavaScript ever reading the refresh token. The
mode is opt-in. A client that does not send the header gets exactly the body behavior of `login`,
`refresh` and `logout`, and never a `Set-Cookie`.

- **Opt-in header.** Send `X-Token-Delivery: cookie` on `POST /auth/login` or
  `POST /auth/refresh`. The answer is the usual token body without `refresh_token`, plus this
  cookie: `__Secure-dc_refresh=<token>; HttpOnly; Secure; SameSite=Strict;
  Path=/api/v1/identity/auth; Max-Age=<refresh token lifetime>`. Each rotation sets the cookie
  again. A restricted bootstrap login (`password:rotate`) never gets a refresh token or a cookie,
  with or without the header. Any other value of the header is 422 `validation-error`.
- **One token source.** `POST /auth/refresh` and `POST /auth/logout` read the refresh token from
  the body. When the body carries none, they read the cookie. A body token and a cookie together
  are 422 `validation-error` (pointer `/refresh_token`). A refresh with no token anywhere is 401
  `invalid-credentials`.
- **Clearing.** Every refresh 401 on the cookie path, and the no-token 401, carries a `Set-Cookie`
  that expires the cookie (`Max-Age=0`, same attributes). A stale cookie cannot loop. Logout always
  answers 204, also for an unknown token, and on the cookie path it expires the cookie.
- **Cross-site request forgery (CSRF) checks.** Identity runs three layers itself, because the
  gateway is replaceable and does not authenticate:
  1. A refresh or logout that reads the cookie must carry `X-Token-Delivery: cookie`. A
     cross-origin script cannot send this custom header without a CORS preflight, and the gateway
     does not allow that preflight.
  2. Identity refuses every request with that header, login included, when `Sec-Fetch-Site` is
     present and is neither `same-origin` nor `none`.
  3. The cookie is `SameSite=Strict`.

  A refused request is 403 `csrf-check-failed`.
- **Reuse detection works the same way.** Presenting an already rotated cookie value revokes the
  whole token family. The body form does the same: 401 and one `session.reuse_detected` event.

## Caching

Every JSON and problem answer a service sends carries `Cache-Control: no-store`. The service sets
it itself, in the `SecurityHeadersMiddleware` of dc-core, next to `X-Content-Type-Options: nosniff`.
This way a browser or proxy keeps no copy of a token, a list or an error. The middleware fills the
header only when the header is absent, so a route that sets its own `Cache-Control` keeps it:

| Route | Value | Why |
|-------|-------|-----|
| `GET /.well-known/jwks.json` (identity) | `public, max-age=300` | verifiers cache the signing keys |
| `GET /api/v1/<service>/version` | `public, max-age=60` | the UI shows the build |
| `GET /api/v1/identity/settings/public` | `private, max-age=30` | public settings, per browser |
| contract and draft document fetches and validation reports (ETag) | `private, no-cache` | consumers use conditional GET; the answer is revalidated every time and never shared |
| `GET /api/v1/<service>/openapi.json` | none | a public document, left cacheable |

The UI's nginx and the api-docs server serve static files, not JSON API answers, and keep their
own headers.

## Gateway-generated errors

Every error the gateway generates for a well-formed request is RFC 9457
`application/problem+json`, with no exception. The gateway stays thin and replaceable, so
configuration does this, plus one small responder that uses only the Python standard library
(`gateway/problem-responder/responder.py`). The gateway itself holds no logic.

- **Unrouted paths.** Each module has one `PathPrefix` router with a trailing slash, such as
  `/api/v1/identity/` and `/api/v1/contracts/`. The trailing slash keeps `/api/v1/identity-evil/`
  from matching a module router. A catch-all router with priority 1 answers everything else with
  `404 not-found`. This covers `/internal/...`, `/healthz`, `/readyz`, `/.well-known/...`, unknown
  modules and sanitized dot-segment paths. The catch-all's only target is the problem responder, so
  it can never reach an application service.
- **413, 429 and 5xx.** The `gateway-problems` errors middleware sits outside the body limit and the
  rate limiters. It renders the statuses `413`, `429` and `500-599` again through the responder.
  The slugs are `payload-too-large`, `too-many-requests`, `internal-error`, `bad-gateway`,
  `service-unavailable`, `gateway-timeout`, and `gateway-error` for any other status in range.
- **Everything else passes through unchanged.** The middleware does not intercept problems that a
  service renders with its own detail. These are 400, 401, 403, 404, 405, 406, 409, 415 and 422.

`tests/e2e/test_gateway.py` proves these consequences for clients:

- The middleware cannot tell whether a 413, 429 or 5xx came from the gateway or from a service. So
  it renders both with a generic `detail`. Upstream headers are dropped, including `Retry-After` on
  a throttled login and the service's `X-Request-ID` response header. A caller that talks to a
  service directly, on the internal service network, still sees the service's own response. The
  internal network is the cluster network under Helm and the Compose network in the local stack.
- Send your own `X-Request-ID`: the responder echoes a well-formed one as `request_id` in the
  problem body. It reflects nothing else from the request.
- For a body above the 2 MiB gateway cap, Traefik answers 413 after reading only part of the body.
  It then resets the connection while the client is still sending. A client that finishes writing
  before it reads may see a connection error instead of the problem. A client that reads while it
  sends gets the 413.
- Gateway-generated `application/problem+json` carries CORS headers, so a browser client that the
  CORS allow-list allows can read it.

**Accepted exception.** No configuration can cover one class of request: requests that are not valid
HTTP or URI syntax. Examples are malformed %-encoding such as `/api/v1/identity/%zz`, oversized
headers, and CONNECT or opaque targets. Traefik refuses them before routing, with its own empty 400,
431 or 501 (plain text, `Connection: close`). These answers are not problem+json. They never reach a
service, and every well-formed request gets problem+json.

## OpenAPI documents

Each service serves its own OpenAPI 3.1 document at `/api/v1/<module>/openapi.json` (`identity`,
`contracts`, `validation`, `audit`, `mail`). One post-processor in dc-core
(`dc_core.openapi.build_openapi`) generates each of them the same way:

- **Coverage.** Every public route appears. Internal routes (`/internal/v1/...`) and the health
  routes (`/healthz`, `/readyz`) never do. A service with no public route (mail) serves a valid
  document with an empty `paths` object and the shared components.
- **Tags.** Each operation carries at least one tag: the module name, unless the route sets a finer
  one. Every `operationId` is unique across all services.
- **Security.** `components.securitySchemes.bearerAuth` is `{"type": "http", "scheme": "bearer"}`.
  The bearer is a JWT, a personal access token or a service-account key (`dcp_...`). Routes declared
  `public()` (login, refresh, logout) carry `security: []`. Every other operation carries
  `security: [{"bearerAuth": []}]`. The declaration comes from the route's own policy, never from
  hand-written text.
- **Errors.** Every 4xx and 5xx response is documented as `application/problem+json` with
  `$ref: "#/components/schemas/Problem"`. The schema has `type`, `title`, `status`, `detail`,
  `instance`, `request_id` and `errors[{pointer, detail}]`, and allows more properties such as
  `report`, `run_id` and `reasons`. FastAPI's `HTTPValidationError` schema is not used: a 422 is a
  problem body. The `Problem` component is byte-identical in every service document, so the
  merged document holds one copy.
- **Statuses.** Every operation declares 400 and 429. Every authenticated operation declares 401,
  403 and 503. An operation with a path parameter declares 404, one with parameters or a body 422,
  and one with a body 413. Each route declares its own specific statuses, such as 406, 409, 412 and
  428, with their own description. No operation has a `default` response.
- **Merged document.** The gateway's `api-docs` container fetches four service documents at start:
  identity, contracts, validation and audit. It merges them and serves the result at
  `GET /api/v1/openapi.json`, with Swagger UI at `/api/v1/docs/`. Identical components are kept
  once. Three cases are a collision:
  - the same schema name with different content;
  - a path or `operationId` declared by two services;
  - a path outside its service's `/api/v1/<module>/` prefix, or, for contracts, outside
    `/api/v1/glossary/` too. No other service may publish a path under `/api/v1/glossary/`.

  On a collision, the container stays unhealthy and its log names both owners. The document then
  answers 503 problem+json, never a partial document. Model names are unique to their module, such
  as `AuditEventOut` and `ContractVersionOut`, so collisions do not happen in practice.
- **Conformance.** Schemathesis checks the merged document against the running stack
  (`tests/e2e/test_phase7_schemathesis.py`). It requires no server error, and documented status
  codes, content types and response schemas for every operation. The operation coverage gate
  (`tests/e2e/test_zz_operation_coverage.py`) needs every public `operationId` to succeed in an
  e2e test, with a 2xx or 3xx answer and not only refusals. An operation can instead be listed with
  a reason in `tests/e2e/operation_exemptions.json`.

## Document representations

`GET /api/v1/contracts/contracts/{contract_id}/document` returns the submitted bytes with the
submitted media type by default. That covers an absent `Accept`, `*/*`, and any type the document
is already stored as. Every YAML alias matches a YAML document: `application/yaml`,
`application/x-yaml` and `text/yaml`.

Ask for the other format to get a converted rendering: `Accept: application/json` on a YAML
document, or `Accept: application/yaml` on a JSON document. The service parses the stored bytes
again to produce it. The original key order stays, and YAML 1.1 look-alikes such as `NO` stay
strings. So the rendering is equal as data but not byte-faithful, and comments and formatting are
lost. Quality values are honored, and a tie goes to the original. An `Accept` that names no
representation the service can produce is `406 not-acceptable`, answered only after
authorization. Every response carries `Vary: Accept`.

A contract created from a template (`POST .../contracts/from-template`) is the one case where the
stored document is not the submitted bytes. The service stores it as JSON, serialized again from
the template's parsed document, with the new `id` and any permitted overrides applied. YAML
comments and formatting are lost. Later template edits, publishes or deprecations never change a
contract already created from the template. Template drafts follow last-write-wins: a
`PUT .../draft` replaces the draft with no version check, and unchanged bytes record nothing.
Published template versions are immutable raw bytes.

## Deny semantics

Why does a refused read answer 404 and not 403? A 403 would tell the caller that the object
exists. The API answers so that a caller learns nothing about objects they cannot read.

- **401 `unauthenticated`:** no credentials, or invalid ones.
- **404 `not-found`:** the caller cannot read the target object. The body is identical whether
  the object exists or not, so it leaks no existence. "Read" is the permission named in the
  route's `visible_via`. Usually that is `folder:read` at the target folder. For contract and
  template reads, the read permission itself decides (`contract:read`, `contract:read-metadata`,
  `contract:view`, `contract:read-published`, `template:read-published`, `template:read`), so a
  denied read is always 404.
- **403 `forbidden`:** the caller can read the target but may not perform the action.
- **List and search endpoints** (`folder:list`, `contract:list`, `template:list`, `group:list`,
  `audit:list`) have no target object, and every authenticated caller gets an answer. They return
  only the items the caller can see. When nothing is visible, the answer is an empty 200 page,
  never a 403, and never a count or total that leaks existence.
- **Metadata-only callers** hold `contract:read-metadata` but not `contract:read`, such as a Policy
  Manager without a contract role. They get the metadata, with `content_redacted` true and the
  fields derived from content set to null: `api_version`, `domain`, `tags`, `media_type`,
  `content_sha256` and `size_bytes`. The document answers `404`. Template reads follow the same
  pattern with `draft_redacted`, for callers who hold `template:read-published` without
  `template:read`. Such a caller sees `name`, `updated_by` and `updated_at` of the newest published
  version, not those of the unpublished draft.
- **Published-only callers** hold `contract:read-published` without `contract:read-metadata` or
  `contract:read`, such as a Consumer. `contract:view` admits them to `GET /contracts/{id}`, and
  they get the Latest only. A contract with drafts only answers the same 404 as an unknown contract,
  on that route and on the drafts routes. The list omits it.
- **Accepted exception:** `GET .../grantable-groups` lists the groups owned by ROOT and by the
  Organization of the folder. Any caller who holds `grant:manage` at the folder gets the list. That
  includes a Team admin who has no `group:read` at the owning Organization, whose `GET /groups/{id}`
  is 404 and whose `GET /groups` omits these groups. This is deliberate. The grant route accepts any
  group owned by an ancestor of the folder. The list is how a grant manager finds the groups they
  may grant. It shows the group ID, the owner folder ID and the name, never the members.
- **Capabilities only inform the UI.** `GET /me` and `GET /me/capabilities` tell a client what the
  access check would answer, with the same narrowing. A UI never keeps a copy of the role
  matrix. The answer is never an authorization. The server checks every write again, and the write
  can still answer 403 or 404, for example after someone revokes a grant.
- **Checks on the parent or at ROOT:** some routes check their permission on the parent
  (`folder:set-block`) or at ROOT (`user:create`, `user:read`). The [route rules](route-rules.md)
  name them. The parent rule can allow a caller who cannot read the target. An example is an
  Organization admin whose grants a Team's own block flag cuts. So `PUT .../block-inheritance`
  returns only `{id, block_inheritance}` to such a caller. `effective-access` names the cutting
  folder (`inheritance_blocked_at`) only when the caller can read it, and `inheritance_blocked`
  reports the cut either way. Neither response may show more than the `GET` of the same folder.

## Roles and inheritance

`shared/dc-auth/src/dc_auth/roles.py` holds the role names, the folder kinds where each role can
be granted, the permission registry and the map from roles to permissions. That file is the source
of truth, and this page does not copy the matrix. Role names appear in the grant API, so they are
one-way once shipped.

A grant at a folder applies to that folder and everything below it. Grants add up: access is the
union of every grant the caller holds directly or through a group. No rule denies access to a
single principal.

### Block inheritance

An Organization or Team folder can carry a block flag. A block on folder F
stops the grants held on F's strict ancestors from applying at F or below. Grants made at F or
below keep applying. A Global admin is exempt. The flag affects access grants only: template
visibility and inherited mandatory rules flow through a block. `PUT .../block-inheritance` sets the
flag, and its permission is evaluated on the parent, so the flag never locks out the admin who can
clear it.

### Folder deletion

Exactly the roles that hold `folder:archive` hold `folder:delete`: the Global
admin. Organization, Project and Team folders can be deleted. ROOT never can: the API answers 422,
and a trigger in the database refuses it.

Only **live** things block a deletion, listed as `blockers` in the `folder-not-empty` problem:

- subfolders, archived ones too;
- contracts that are not soft-deleted, in any lifecycle state, drafts included;
- templates;
- subscriber cards that are not archived;
- glossary terms that are proposed, approved or deprecated;
- rule sets that are **in use**, that is mandatory;
- the local groups, service accounts and Entra registrations the folder owns.

A rule set can only be attached to or pinned by contracts in its own folder or below. Live
contracts and subfolders already block, so once they are gone, no live contract can reference the
folder's rule sets. Pins on soft-deleted contracts go with those contracts.

**Leftovers are purged, not blockers.** The deletion permanently removes these with the folder:

- contracts that were already soft-deleted, with their versions, references, attachments and ended
  pins;
- archived subscriber cards, with their members, notices, webhook secret and ended pins;
- glossary terms that were only ever rejected or withdrawn, with their versions, search keys and
  notice dismissals. A term that was approved once is never deleted, not even by this purge;
- the abbreviation list of an Organization folder. The list never blocks. The purge keeps it
  while a term of the Organization is left in a folder below, so that term's search keys stay
  true. A delete through identity never meets that case, because subfolders block it;
- rule sets that are not mandatory, with every published version.

A copy made from a purged contract lives on and loses only its origin link. The check
(`deletion-check`) lists the leftovers as `purges`, so the UI can say so before the click.

The deletion runs in this order:

1. Usage counts from contracts and validation, with the caller's own bearer token.
2. Identity's own blockers.
3. The purge in contracts and validation. Each purge is idempotent and writes one `folder.purged`
   audit event with counts only.
4. Identity's own transaction: grants removed, folder deleted, `folder.deleted`.

Anything unclear from contracts or validation is 503, and the folder stays: a timeout, an error
status or a malformed body. A purge that already ran is accepted, because it removed only things
that were already deleted or unused. A contract, card or rule set created in the folder during the
milliseconds of the round trip could be left orphaned. Nobody can reach it, because the folder no
longer resolves for any permission check, and the audit trail records it.

Published versions of live contracts stay immutable. The delete bypass of the migrations contracts
0017 and 0020 and validation 0008 is local to the transaction. It applies only to these rows:

- rows of a soft-deleted contract;
- an ended pin of an archived card or a deleted contract;
- a glossary term, and its versions, that never had an approved version;
- a folder rule set that is not mandatory.

### The `notifier` role

This platform role holds only `mail:send`, `mail:report-status` (the mail
service writes back its last send result) and `settings:seed-webhook-hosts`. Only a Global admin
grants it, at ROOT; no admin below can. Identity's bootstrap gives it to the service account
`contracts-notifier`. The `dcp_` key of that account reaches the contracts delivery worker as the
secret file `mail_api_key`. The role cannot read or write a contract, a card or a folder.

### Rule-set and validation permissions

`dc_auth.roles` registers eight permissions as data:
`ruleset:read` (drafts), `ruleset:read-published`, `ruleset:create`, `ruleset:update`,
`ruleset:publish`, `ruleset:deprecate`, `ruleset:mandate` and `contract:validate`.

- A Policy Manager holds all eight, and still holds none of `contract:read`, `contract:update` or
  `contract:publish`. A Global admin holds them all through the Global admin role.
- `ruleset:read-published` always goes with `folder:read`. Every role that can read a folder can
  read the published rules that apply there, so an editor can read the rule that blocks them.
- `contract:validate` goes with `contract:read` (readers, editors and admins at every level) and
  with the Policy Manager. A Consumer and the notifier do not hold it.
- `contract:validate` is a read, so a read-only personal access token may run a validation.
  `ruleset:mandate` is a write that is not limited to interactive sessions, so a Policy Manager's
  pipeline may switch enforcement.
- Grants inherit downward only. A Policy Manager at an Organization manages and mandates rule sets
  there and below, and is refused at its parent and at a sibling Organization. So a lower level can
  never edit or weaken a higher level's rule set.
- Mandatory rule sets flow through block flags; a block cuts only access grants.
- Two read permissions for rule impact complete the set. `ruleset:dry-run` is held by the Policy
  Manager and the Global admin, and visible through `ruleset:read`. `governance:drift-read` is held
  by the Policy Manager, the Org admin and the Global admin, and visible through `folder:read`.
  Neither gives any contract content. Impact results carry IDs, counts, rule keys and fixed texts.
  They carry JSON Pointers only where the caller also holds `contract:read`, which a Policy Manager
  never does.

### Audit permissions

Two permissions control the audit trail:

- `audit:list` is a read permission at the principal level. It gates `GET /api/v1/audit/events`
  and `GET /api/v1/audit/events/{event_id}` for any authenticated caller.
- `audit:query` is a read permission evaluated per folder, and never gates a route. The audit
  service asks `accessible_folders` for it and shows the events of those folders. The Global admin,
  Global reader, Org admin, Project admin and Team admin hold it. No other role does: not the Org
  reader, Team reader, editors, Policy Manager, Consumer or notifier. A Policy Manager stays out
  of the trail, in line with the metadata-only rule in [Deny semantics](#deny-semantics). The
  permission inherits down, and block flags cut it like every other permission.

The root `audit:read` (Global admin only) stays on the internal read `GET /internal/v1/events`.
[Audit visibility](#audit-visibility) has the full rule.

### Grant ceiling

An admin may grant and revoke roles only inside their own subtree, at their own
level and below, and never their own admin role. Only a Global admin grants Global roles and Org
admin. The check uses the granter's effective roles at the target folder, block flags included.

- Granting to yourself is refused (`self-grant-forbidden`), also through a group you belong to.
- Adding any member to a group counts as granting every role the group holds. So the actor must be
  within the ceiling for each of them.
- At least one local user must hold Global admin by a direct grant (`last-global-admin`).
- Authorization writes serialize on one advisory lock.

## Entra and machine identities

Four kinds of principal reach the API. Each has a stable ID that is never an email address or a
user principal name (UPN):

| Kind | Principal ID | How it authenticates |
|------|--------------|----------------------|
| Local user | `local:<uuid>` | Access JWT from identity's local login, or a personal access token |
| Entra user | `entra:<tid>:<oid>` | Entra v2 access token for the API app registration, or a personal access token |
| Entra service principal | `entra:<tid>:<oid>` | Entra v2 app token (client credentials) |
| Service account | `sa:<uuid>` | A service-account key (`Authorization: Bearer dcp_...`) |

### Entra issuer entry

An Entra tenant is one `DC_AUTH_ISSUERS` entry with `kind: entra` and a
`tenant_id` (a lowercase GUID). A second tenant is a second entry.

- `namespace` is configurable, and `entra` is the convention. The principal ID always starts with
  `entra:`. The namespaces `entra` and `sa` are reserved, so no generic OIDC issuer may mint them.
- Only v2 access tokens are accepted. The required claims are `exp, iss, aud, iat, nbf, sub, oid,
  tid, ver`. Entra tokens carry `uti`, not `jti`.
- A token that fails any check is the generic 401: an ID token without `scp`, a wrong audience, the
  wrong tenant or an expired token.
- The principal type (`user` or `service_principal`) comes from `idtyp` and `scp`. It never comes
  from a `roles` or `groups` claim, which grants nothing.

### Admission

Registration is admission, not access. An Entra principal is admitted in one of two ways:

- someone registered it directly (`POST /entra/users`, `POST /entra/service-principals`);
- the principal is a transitive member of a registered Entra group of its tenant
  (`POST /entra/groups`).

- An Entra principal that is not admitted gets 403 `principal-not-registered` on every public route
  of every service. Both internal access-check routes answer it (`/internal/v1/authz/check`,
  `/internal/v1/authz/accessible-folders`), and so does `RemoteAuthorizer`. The answer is never a
  401 and never a 404. Only the generic 401 for a bad token and the 503 for a directory outage
  differ.
- Identity writes no record for a refused principal.
- Registration grants no role. Access comes only from grants. A grant can go to the user, to the
  service principal, or to a local group the principal belongs to. It can also go to the registered
  Entra group (`principal_type: entra_group`, the group GUID).
- After admission, identity writes records just in time. Every admitted Entra user gets an
  `entra_users` row (`entra_user.created`). A service principal admitted only through a group gets a
  registration row, owned by the owner of the oldest admitting group. Such a row never admits by
  itself. It lets the principal be named in a grant, or deactivated.

### Graph membership

Group membership always comes from Microsoft Graph, with one
client-credentials token per tenant. The call is `transitiveMemberOf`, paged, so a user in more
than 250 groups needs no handling of token overage.

- Answers are cached for 60 seconds per tenant and principal (`DC_DIRECTORY_CACHE_TTL_S`). Failures
  are never cached.
- Once the cached answer has expired, a Graph outage is a 503, never an admission from stale
  data or from direct grants alone.
- A principal that is disabled or deleted in the directory is deactivated. Its token is 401 once
  the cache window has passed.
- A registration may carry an optional `tenant_id`, required when more than one tenant is
  configured.

### Personal access tokens

Send `Authorization: Bearer dcp_...` to any service.

- A signed-in person creates a token with `POST /pats`. Its `expires_at` is mandatory and at most
  `DC_CREDENTIAL_MAX_TTL_DAYS` away (365 by default). The token is shown once and stored as a hash.
- It acts as its owner, with the owner's current access. Identity resolves it on every request,
  with no cache. A token can neither outlive nor exceed its owner.
- A `read_only` token holds only the read permissions (`dc_auth.roles.READ_PERMISSIONS`), so every
  write is refused.
- `last_used_at` is recorded in memory and flushed in batches.

### Service-account keys

A service account (`sa:<uuid>`) is owned by ROOT or an Organization. It
holds at most two active keys, so a key can be rotated without downtime: create key 2, move the
pipeline, revoke key 1. A third key is 409 `credential-limit-reached`. The account holds only what
is granted to its `sa:` ID, directly or through a local group. A revoked key stops on its next
request.

### Permissions limited to interactive sessions

Only a person signed in with a JWT, a local or Entra user, may manage credentials, memberships,
registrations or deactivations. These callers are refused, whatever roles they hold:

- a personal access token;
- a service-account key;
- the app token of an Entra service principal, which is a JWT but a machine credential.

In the [route rules](route-rules.md), "interactive sign-in only: a PAT or key
gets 403" covers the service principal too.

- The permissions are `pat:manage`, `pat:revoke-any`, `user:create`, `user:deactivate`,
  `grant:manage`, `group:manage`, `entra:manage`, `service-account:create`,
  `service-account:manage`, `service-account:manage-keys` and `service-account:deactivate`.
- `password:rotate` is allowed only for a local principal signed in with an interactive JWT.
- The refusal is 403 `interactive-session-required`. Identity raises it only where the caller could
  otherwise have acted, so an invisible target still gets the 404 of an unknown target.

### Deactivation

`POST .../deactivate` exists for local users, Entra users, Entra service
principals and service accounts. It runs in one transaction:

- The account turns inactive.
- Every refresh token, personal access token and key it owns is revoked.
- One event records it, with a `revoked` object that lists the ID of every revoked row in full.

The identity gate refuses an inactive principal on every request. So its access token stops on the
next request, without waiting for the directory. Grants and memberships stay in place and do
nothing.

Reactivation restores the account, but never a secret. Revoked tokens and keys stay revoked. The
`sessions_valid_after` cutoff keeps refusing every access token and refresh token issued at or
before the reactivation. So a reactivated Entra user or service principal must present a token
issued after the reactivation. The cutoff only ever narrows access.

## Audit trail and the API surface

The platform answers "who changed, read or was refused what, and when", and makes the whole API
discoverable at the gateway. Each part is specified here:

- **Reading the trail:** the notes on `GET /api/v1/audit/events` and
  `GET /api/v1/audit/events/{event_id}` in the [route rules](route-rules.md#audit),
  [Audit permissions](#audit-permissions), and
  [Audit visibility](#audit-visibility) (visibility, ordering, refusal when scope is unknown).
- **Change events:** one for each business write. A publish that the gate refuses is recorded as
  `contract.version.publish_refused` (see [The publish gate](#the-publish-gate)). Glossary events
  carry no term content (see [Business glossary](#business-glossary)).
- **API documentation:** `GET /api/v1/openapi.json` and `/api/v1/docs/` ([route
  rules](route-rules.md#service-versions-and-api-docs)) and [OpenAPI documents](#openapi-documents),
  which explains how each service document is generated, merged and checked.
- **Every principal type** can call every operation its grants allow. The types are the JWT of a
  local or Entra user, an Entra service principal, a personal access token and a service-account
  key. A read-only token works on reads. Permissions limited to interactive sessions refuse a
  personal access token, a key or a service principal with 403 `interactive-session-required`.
  `tests/e2e/test_phase7_principal_matrix.py` proves this area by area.

### Denials in the trail

Identity's access check records denials: category `denial`,
`aggregate_type` `authz`, action `check.denied`, and `before` and `after` null.

- Every permission check whose outcome is not ALLOW is exactly one denial event. The outcomes are:
  - `not_found`: a 404 because the target is not visible;
  - `forbidden`: a 403;
  - `gate_refused`: an inactive, stale or unregistered principal;
  - `interactive_required`: the refusal of a permission limited to interactive sessions.

  Probe checks inside a handler also count. Examples are validation's batch folder facts, the source
  checks of contracts and subscription reads. The card `folder:read` check of a caller who is not a
  linked member counts too. One request can record more than one denial. A linked card
  member without a folder role is answered by membership, without the `folder:read` check. So a
  member's successful read of a card, notice or subscription records no denial. A member's refused
  card write still makes the check and records one `folder:read` `not_found` denial.
- A route can derive a refusal from the permissions that its decision returned. That refusal is
  recorded too. Before it answers the uniform 404, the service asks the access check for the
  deciding permission at the same folder (`dc_auth.deps.recorded_refusal`). So the row names that
  permission. This covers these cases:
  - a published-only reader who asks for a contract without a Latest, its version list or its
    metadata (`contract:read`, `contract:read-metadata`);
  - an unpublished version by fetch, in a diff or as the source of a create-from-version
    (`contract:publish`);
  - a draft ID in a diff (`contract:read`);
  - a template that was never published (`template:read`);
  - a draft dry-run without `ruleset:read` (validation).

  The answer stays the uniform 404, and a denial that cannot be recorded is 503. One exception:
  the refusal to pin an unpublished version (subscribe and move) is decided under the contract
  lock, where no identity call is made. That 404 has no denial row.
- `detail` holds exactly `permission`, `outcome`, `service` (the service that asked) and `route`.
  The route is the route template, for example `/api/v1/contracts/contracts/{contract_id}/drafts`,
  never a raw URL or query string. `aggregate_id` is the target folder ID: `root` for a root
  permission, `none` without a target. `scope_path` is that folder's chain. So the auditors of the
  protected folder see the denial, not the refused caller's own admins. A denial with no known
  folder has an empty `scope_path`, and only callers at ROOT see it.
- `request_id` is the caller's own `X-Request-ID` (a UUID4). This holds on identity's routes and on
  every other service, which forwards it to identity with the check. Send one to find the denial of
  your request.
- A gate refusal on the remote path appears once, as permission `authz:check`, service `identity`,
  route `/internal/v1/authz/check`. Identity refuses the forwarded principal before it reads the
  checked permission. The forwarded request ID still links the row to the caller's request.
- When a denial cannot be written, the request answers 503 `service-unavailable`. A refused
  request is never answered without its record. A directory outage (gate 503) is unavailability,
  not a denial, and records nothing.
- These are not denials:
  - trimming a list or search to what the caller can see, because an empty page is not a refusal;
  - a 401 for a missing, invalid, expired or revoked token, because authentication fails before
    any check. A deactivated principal's token is a gate refusal and is recorded;
  - the `password-rotation-required` refusal of `require()` for a bootstrap session. `require()`
    decides it from the token's `restricted` session before any permission check. It only means
    "rotate your password first" for the one bootstrap account, whose rotation is in the trail as
    `user.password_rotated`. A restricted session holds no authority it could probe with.

### Access events

Every 200 that returns contract content records one access event:
`.../versions/{ref}` including converted renderings, `.../document` and
`.../drafts/{draft_id}/document`. The event has category `access`, action `read`, `aggregate_type`
`contract`, and `before` and `after` null. Its `detail` holds `contract_id`, `version_id` or
`draft_id`, `semver`, `ref` and `media_type`, never content. `ref` is `latest`, the resolved
SemVer, `head` or `draft`.

A successful create-from-version (`201` from `.../contracts/from-version`) records one access
event on the **source** contract, scoped to the source folder. It holds the source ID, plus either
the copied `version_id` and SemVer with `ref` the SemVer, or the `draft_id` with `ref` `draft`. So
the source's auditors see who copied it, also across Organizations.

These reads are not access events: a 304 revalidation, any error, and metadata, list, search, diff
and report reads. Access events are best effort and sent in batches about once a second. A broker
outage can lose some, and it never fails or slows a read. To see what a pipeline read, query
`?actor_id=sa:<uuid>&category=access`.

## Audit visibility

`GET /api/v1/audit/events` answers "who changed, read or was refused what, and when". Its parameters
and errors are in the [route rules](route-rules.md#audit). This section explains what a caller sees.

- **One store, three categories.**
  - `change`: business writes. Each service writes the event in the same transaction as the
    change (the outbox), and a relay sends it on.
  - `access`: reads of contract content, best effort.
  - `denial`: denied permission checks, recorded by identity's access check.

  The `category` filter selects one; without it, every category is returned. Access and denial rows
  have `before` and `after` null and a small flat `detail`.
- **Visibility rule.** The audit service asks identity for
  `accessible_folders(caller, "audit:query")`. An event is visible when its own folder, the last
  element of `scope_path`, is in that scope. A scope that covers ROOT (`all`) covers every folder
  except the blocked subtrees in `excluded_subtrees`, plus any `folder_ids` added back inside them.
  The rule is one SQL predicate over the stored `leaf_folder_id` and `scope_path`, with no filtering
  afterwards. `audit/tests/integration/test_visibility_property.py` proves it equal to the access
  reference model.
- **Events only ROOT sees.** Two kinds of events are visible only to callers who hold `audit:query`
  at ROOT: a Global admin and a Global reader. The first kind has an empty `scope_path`, for example
  a personal access token or a probe of an unknown folder. The second has `scope_path` `[root]`:
  users, credentials, sessions, Entra registrations and bootstrap. An Org admin never sees them.
- **Block flags cut audit visibility too.** A Global reader does not see the events of a blocked
  Organization or Team. A grant inside the blocked folder brings them back. A Global admin is never
  cut.
- **Empty scope, empty page.** A caller with no `audit:query` anywhere, such as a Team editor or a
  Policy Manager, gets `{"items": [], "next_cursor": null}`, never a 403. One event by ID outside
  the scope is the same 404 as an unknown ID.
- **Refused when the scope is unknown.** If identity cannot answer the scope, the route answers 503
  `service-unavailable`. It never returns an unfiltered page.
- **Snapshots as stored.** `before`, `after`, `changes` and `detail` come back exactly as the store
  holds them. They hold metadata only by design, so the query adds no redaction.
- **Ordering and late arrivals.** Pages are newest first by `(occurred_at, id)`, with an opaque
  keyset cursor. Ordering by occurrence time is deliberate. An event held in a producer's outbox
  during a broker outage arrives later with its original `occurred_at`. It can then land behind a
  page that a client has already read. When completeness matters, poll a window again, for example
  `from` a little before the last `occurred_at` you saw.
- **Who may call.** Every principal type: local and Entra users, Entra service principals, personal
  access tokens (read-only ones included) and service-account keys. Two typical calls:
  - `?aggregate_type=contract&aggregate_id=<id>&from=<t-7d>`: who touched this contract last week;
  - `?actor_id=sa:<uuid>&category=access`: what this pipeline read.

## Business glossary

The glossary routes live under the second contracts prefix, `/api/v1/glossary/`. Four decisions
shape them.

- **The version address is permanent.** `/api/v1/glossary/terms/{term_id}/versions/{major}` is
  written into published contracts, whose bytes never change. So the address can never move or
  change meaning. `{major}` resolves to the newest approved minor of that major; a breaking change
  gets a new major, so a contract that keeps the address never sees one.
  `{major}.{minor}` names one exact version. Only approved and superseded versions resolve.
- **One read, one existence rule.** A single term or version read checks only that the caller is
  signed in, then applies the visibility rule. A folder target cannot serve these reads: a Team
  user holds nothing at a ROOT term's folder, yet may read the term. A hidden term answers the same
  404 as an unknown id. Identity records the refusal under `glossary:read-approved`, or
  `glossary:read` for a term that was never approved.
- **Events never carry term content.** Each write records one event. Its snapshots carry ids,
  states, version numbers, change types, the technical fields, the classification, the PII flag,
  the owner, the content digest, the flags and the name. The meaning, examples, synonyms, allowed
  values and decision reasons stay in the version row. `tests/repo/test_audit_no_secrets.py`
  refuses an allow-list that names them.
- **The list counts nothing.** `GET /api/v1/glossary/terms` applies the visibility rule in SQL,
  pages by keyset and answers no total. Its one summary, `letters`, comes from the same query as
  the page, so it shows only first letters of terms the caller could list anyway. Each term
  stores its search keys (name, synonyms and their abbreviation spellings) at proposal and at
  approval, so a query never looks up an Organization's abbreviation list.
- **Abbreviations stay in their Organization.** A term's abbreviation spellings come from the
  built-in list and its own Organization's list only, never from another Organization's list or
  from a list above a ROOT term. A change to an Organization's list rewrites that Organization's
  abbreviation keys in the same transaction, so search changes at once and only there. The list
  route shows only the lists of Organizations whose terms the caller reads, and an unreadable
  Organization answers like one without a list. The list goes with its Organization folder (see
  [Folder deletion](#folder-deletion)).

Four eyes is data, not a role check. Approving one's own proposal needs `glossary:approve-own`,
which only the Global admin holds. Such an approval is flagged on the version and in its event.
**Accepted residual.** An Organization admin can satisfy four eyes alone: create a service
account, propose with its key, grant themselves Data Steward and approve. Blocking that route
would add little, because the admin can also create a second local user. Every one of those
steps is audited.

Rejecting follows the same rule, so nobody else's review is skipped; the proposer withdraws
instead. A steward may reject a lowered classification, because a rejection changes nothing that
contracts keep.

No route deletes a term, and an approved term is never deleted. Published contracts may hold its
address, so an approved term can only be deprecated, and a deprecated term keeps answering. A term
that was only ever rejected or withdrawn goes only with its folder (see
[Folder deletion](#folder-deletion)). Deprecation frees the name, so a new term can take it over;
the optional successor points readers to that term.

A name conflict tells no more than the caller may see. One folder chain holds one approved term
per name, so approval must check folders the approver cannot read. The 409 `term-name-taken`
names the other term only when the approver may see it; otherwise its detail is a fixed text. The
residual is one bit: an approver above a blocked subtree learns that some approved term below
uses the name. Proposals are checked only against terms the proposer sees, and the near-duplicate
list shows only visible terms.

The server decides the size of a change. A change proposal is classified against the current
approved version by the term's own rule table, apart from the contract diff. The approver may
raise a minor change to breaking but never lower it, so a breaking change cannot slip into an
address that contracts keep. A lower classification, or PII turned off, needs
`glossary:approve-downgrade`, again a permission only the Global admin holds, and stays flagged.

The review queue holds the glossary's only count. The navigation badge needs a number, so
`GET /api/v1/glossary/review-queue/summary` counts the proposals in the caller's own approve
scope and stops at 100. The caller can list those proposals anyway, so the number reveals
nothing new, and the cap keeps the query cheap whatever the backlog. The review page tells the
screen whether to offer Approve and Reject. It computes that from the permissions identity reports
at the term's folder, never from a role name. The decision routes still check everything again.

A term's history comes from contracts' own outbox, not from the audit service. The term page
shows editors and Data Stewards who changed a term and when. They do not hold `audit:query`, and
granting it would open the whole audit trail of their folders. So
`GET /api/v1/glossary/terms/{term_id}/history` reads the outbox rows of that term and of the
imports that list it. It needs `glossary:read` at the term's folder. Each row passes through an
allow-list: who, when, the action, the version, the change type, the flags and the changed field
names. Any other key is dropped, even if a future event carries one. This works because the
outbox keeps every row after the relay publishes it; the relay only stamps `published_at`. If the
outbox is ever pruned, the history must move to rows of its own first. Two partial indexes keep
the read off a full outbox scan. The SQL writes the event kinds it filters on as constants, so a
prepared statement on a generic plan still uses them.

### Candidate authority

Candidates are shared per Organization, so decisions on them are too. Fixing a meaning, merging,
dismissing and promoting need `glossary:curate` at the candidate's partition folder: the
Organization folder, or the ROOT folder for ROOT columns. That is the authority of the
Organization's abbreviation list, held by its Data Stewards and the Global admin. A Data Steward
of one Team holds no authority over a candidate that columns of other Teams also feed.

- **Evidence visibility stays per folder.** Whoever decides still sees only the columns of
  folders they may read. A candidate hidden from the caller answers 404 before the authority
  check runs, so a 403 never confirms that a hidden candidate exists.
- **The UI reads `can_act`.** The candidate detail says whether the caller curates the partition
  folder. The screen only hides or disables with it; every decision route checks again.
- **Promotion stays in the Organization.** The term's folder must be the partition folder or one
  below it, and the caller must curate it too. Column names of one Organization never become a
  term of another or a company-wide term.
- **Promotion is a proposal.** It writes the term through the propose path and never approves or
  binds it, so four eyes still apply. Its one event belongs to the candidate and names the term
  and version, so the term's own history starts with its first decision.
- **Uploads hold names and types only.** A column list is untrusted input. It keeps the table,
  column and type, refuses any other field and any cell that could act as a spreadsheet formula,
  and is visible only to the folder's curators.

### Column bindings

**Context.** The field picker in the draft editor writes a link to a glossary term into a column
of the author's own document, and the publish gate resolves it. Both need one fixed format,
recorded before the first link is written, because published bytes never change. Deployments
change host names, and other tools read the same document. Data Contract CLI keeps `glossary`
links as plain links. It fetches `semantics`, `definition` and `businessDefinition` links without
signing in, so it fails on an address that needs a sign-in.

**Decision.**

- A binding is one entry of a schema property's `authoritativeDefinitions`:
  `{type: glossary, url: https://<host>/api/v1/glossary/terms/<id>/versions/<major>, description:
  <term name>}`. A property is any `schema[].properties[]` entry, a nested `properties` entry or an
  array's `items`.
- Contractum recognises a binding by the URL path on any host, never by `type`. The path ends at
  the major, with at most one trailing slash. The major is 1 to 999999 without a leading zero.
- Only a major is a binding. An exact `{major}.{minor}` address, a query, a fragment or a further
  segment makes the entry a plain link. So does a glossary URL at the document root or on a schema
  object.
- A binding is not a contract link and never counts as one. The two detectors are disjoint, and
  the corpus `shared/dc-odcs/tests/golden/term_bindings.json` proves it in both directions.
- Each kind is capped at 1000 per document, counted apart. A document over either cap is refused
  with 422 `too-many-links` at ingest, in contracts and in validation. No list is ever cut off.
- The server never writes a binding into a document. The editor inserts the text, and the stored
  bytes stay the author's.

**Consequences.** A contract keeps its bindings when the deployment moves to another host. Data
Contract CLI lint and test runs do not try to fetch a binding. A link past a cap can no longer slip
past the reference index, the delete guard or the facts a rule sees. A document with more than 1000
links of one kind must be split. `dc_odcs.terms` (`parse_term_binding_url`, `iter_properties`,
`extract_term_bindings`) is the one implementation the services use.

An opt-in oracle proves the outside view. `shared/dc-odcs/tests/oracle/test_lint_oracle.py` runs
Data Contract CLI 1.2.11 `lint` on two contracts whose columns are the ones the field picker
writes, for ODCS 3.1.0 and 3.2.0. Both pass with no warning. Their glossary links point at a host
that never resolves, so the run also shows that the CLI does not fetch a binding.

## Where contracts live

A contract can be created in, and lives in, a folder of any kind, from ROOT down to a
Team. An archived subtree stays read-only (409 `folder-archived`). `contract:create` is checked at
the target folder like any other permission. So whoever holds the role at that folder or above it
holds the permission, and nothing is added to the role matrix.

**ODCS ID scope.** An ODCS ID is unique inside its scope. Contracts at an Organization, its Projects
and its Teams share that Organization's scope. Contracts directly at ROOT share one ROOT scope. The
same ID may exist in the ROOT scope and in an Organization, or in two Organizations. A duplicate
inside one scope is 409 `duplicate-contract-id`. `organization_id` appears in the contract metadata
and in the `contract.created` event. Its value is the Organization ID for any contract at or below
an Organization, and null for a contract directly at ROOT.

**Visibility.** Visibility and permissions follow normal downward inheritance only: a grant at a
folder covers that folder and the folders below it. No rule makes a contract visible to the folders
below it. So a principal whose grants sit only at a Project or Team cannot see a contract at the
Organization above (404, no list row).

## Versions and lifecycle

Every contract version is one `contract_version` row. The lifecycle state lives in the row, never
in the ODCS document, whose own `status` field is unrelated.

**States and transitions.** `draft -> published <-> unpublished`. Publishing turns a draft into a
version in place, so the version ID is the draft ID. The bytes are immutable from then on: the
database refuses any change to a published row except its lifecycle columns, and refuses every
delete. Consumers get published versions only. Unpublished ones stay visible to holders of
`contract:publish`.

**Derived status and the deprecated flag.** A published version is `latest`, `preview` or `older`.
Each contract has exactly one `latest`, its Latest. A `preview` has a SemVer precedence above the
Latest. The status is computed on every read, never stored, and it moves when another version is
promoted. "Deprecated" is a separate flag with a `sunset_date`, independent of the status. Any
published version, the Latest included, may be deprecated, and it stays fetchable.

**SemVer rules.**

- The document's top-level `version` must be a quoted SemVer 2.0.0 string. `1.0`, `v1.0.0` and an
  unquoted number are refused with 422 `invalid-version`.
- At publish, the version must be strictly greater than every published or unpublished version of
  the contract. Otherwise the answer is 409 `semver-conflict`, and the body names
  `highest_semver`.
- Build metadata is ignored, so `1.0.0+x` is `1.0.0`. A number is never reused, not even after an
  unpublish.
- A new draft started from a version bumps the minor part by default (`bump`: `major`, `minor`,
  `patch` or `none`).

**Write routes address a version by SemVer only.** `latest` is an alias for reads only, on the
fetch and metadata routes. Promote, unpublish, republish and deprecate answer 404 for it, and for
any `ref` that is not strict SemVer. The current Latest cannot be unpublished (409
`latest-version-protected`): promote another version first. Republishing an unpublished version
makes it a Preview or an older version, never the Latest.

**Who sees which version.** Drafts need `contract:read`. Unpublished versions need
`contract:publish`. Published versions need `contract:read-published`, which a Consumer holds. A
caller who may read only published versions gets the 404 of an unknown contract for a contract that
has no Latest. This way, a contract with drafts only cannot be discovered. Every denial of a
contract the caller cannot see is the same 404 body (see [Deny semantics](#deny-semantics)).

Deleting a contract is covered in [Soft delete](#soft-delete) and
[Contract references (delete guard)](#contract-references-delete-guard).

### The publish gate

`POST .../drafts/{draft_id}/publish` runs the stored bytes through the
validation service before any lock is taken. Contracts first parses them again locally (the ODCS
acceptance check, with the usual errors). Then it calls validation's internal run route in publish
mode, with the caller's own bearer token and the raw bytes. The same `If-Match` and content-hash
checks still apply under the locks. The hash that validation answers with must equal the hash that
contracts gated.

A contract that fails an enforced mandatory rule, an attached rule of error severity or its ODCS
schema gets **422 `contract-validation-failed`**. The problem body carries `report` and `run_id`.
`report` is validation's report, where every finding names its rule, rule-set name and version,
folder and JSON Pointer. `run_id` names the stored run. The draft stays untouched, and nothing is
published.

The refusal is audited. After the refused unit is rolled back, contracts records one
`contract.version.publish_refused` event on the contract, scoped to the contract's folder chain.
Its `after` holds only these members, never a message, pointer or document value:

- `draft_id`, and `semver`: the declared version, at most 256 characters;
- `run_id` and `blocking`;
- at most 50 `{rule_key, code}` pairs of the blocking findings. `code` is the finding's
  `error_code`, or else its `outcome`. A schema failure adds
  `{rule_key: "odcs-json-schema", code: "structural"}` first.

A failure to record the event never changes the 422. No other outcome records it: 201, 409, 412,
428, 404 or 503.

A validation service that is unreachable, slow, saturated or failing gives **503
`validation-unavailable`**. A validation answer for different bytes gets the same 503. `Retry-After`
is copied when sent. Publish never passes without a verdict, and the real gate is installed even
when `DC_VALIDATION_URL` is wrong. The settings are:

- `DC_VALIDATION_URL`: default `http://validation:8000`, on the internal service network, never
  the gateway;
- `DC_VALIDATION_PUBLISH_TIMEOUT_S`: 12;
- `DC_VALIDATION_SAVE_TIMEOUT_S`: 3.

### What a version records

A published version records what validation checked it against, in the
same transaction as the publish: `validation_run_id`, `engine_version`, `schema_sha` and
`pinned_rule_sets`.

- `pinned_rule_sets` is a JSON array of
  `{rule_set_id, name, folder_id, scope, version, source (mandatory|explicit), mode (enforce|warn), dsl_version}`.
  A pin taken while its platform set was paused adds `"paused": true`; otherwise the key is absent.
- The array is ordered like the report: holder depth, rule-set name, rule-set ID, enforce before
  warn, version number.
- Every evaluated version of a mandatory rule set is its own entry. So a version still in its
  warning window is pinned with `mode: warn`.
- A database trigger keeps these four fields immutable after the publish.
  `contract.version_published` carries `validation_run_id` and `pinned_rule_sets` in its `after`.

Consumers see the same four fields in `GET .../versions` and `GET .../versions/{ref}/metadata`
(`contract:read-published`). So a consumer can tell exactly which rule-set versions a version was
validated against. All four are `null` for a version published before the publish gate recorded
them, because nothing filled them in afterwards.

### Validation on save

Six routes create or save a draft and embed the advisory report in save
mode as `validation`, next to the local `structural_validation`:

- `PUT .../drafts/{draft_id}`;
- `POST .../drafts`;
- `POST /folders/{folder_id}/contracts` (upload);
- `.../contracts/from-template`, `.../contracts/starter` and `.../contracts/from-version`.

`validation` is validation's report for the stored bytes under the contract's current attachments,
or exactly `{"status": "unavailable"}`. The report has `status` `completed`, `structural`,
`findings`, `rule_sets` and `summary`. `summary.publishable` says whether a publish would pass now.

- The embed is requested after the save committed. An identical save writes nothing: its
  transaction ends and the draft lock is released first.
- The request uses the caller's own bearer token, holds no lock or transaction, and has
  `DC_VALIDATION_SAVE_TIMEOUT_S` (3 seconds) to finish.
- When validation is unreachable, slow or busy, or answers anything but a clean 200, the save still
  succeeds with `{"status": "unavailable"}`.
- A run in save mode is never stored, and a report is never cached. So every save asks validation
  again.

`POST .../contracts/{contract_id}/drafts/{draft_id}/validate` (`contract:read`) validates a stored
draft on demand without changing it. It answers 200 with `draft_id`, `content_sha256`,
`engine_version`, `schema_sha`, `pins` and `report`. A published or unknown draft is 404. An outage
is 503 `validation-unavailable`, because the caller asked for the report explicitly. A Policy
Manager holds `contract:validate` but not `contract:read`. So they can check only their own uploads
through `POST /api/v1/validation/folders/{folder_id}/validate`, never a stored draft.

### Attached rule sets

A contract owner raises the bar above the mandatory governance by attaching
extra published rule sets to one contract (`PUT .../contracts/{id}/rule-sets/{rule_set_id}`). The
set can come from the contract's folder, any ancestor, ROOT or the platform.

- Validation decides visibility. Before any lock is taken, contracts forwards the caller's own
  bearer token to `GET /api/v1/validation/folders/{folder}/available-rule-sets/{id}`. So a set from
  a sibling branch is exactly as unattachable as an unknown one (422 `rule-set-not-attachable`).
- `version` is `latest`, resolved at every publish to the newest version that is not deprecated, or
  an exact version number that is not deprecated.
- The rows belong to contracts (`contract_ruleset_attachment`), with a snapshot of the name and no
  foreign key to validation. Every attach, change of pin and detach takes the contract lock, bumps
  `attachments_revision` and writes one audit event.
- A rule set that already applies to the folder as mandatory is reported as
  `status: "mandatory"` and never becomes a row. So a contract owner cannot detach or pin away a
  mandatory set.
- An attached set has no warning period. Its failures of error severity block a publish exactly
  like an enforced mandatory rule (findings carry `source: "explicit"`, `mode: "enforce"`). Its
  warning and info findings never block.
- A publish sends validation the attachments and the `attachments_revision` it read. Under the
  contract lock, it compares that revision with the contract's own. A different value is **409
  `rules-changed`**: nothing is published, and the retry validates the new set.
- The published version pins every attached set that validation checked it against, with
  `source: "explicit"`.
- A change to the mandatory rule sets between the validation run and the publish lock is not
  checked by revision. The version's pins record exactly what validation checked it against, and the
  next publish sees the new state.

### Publish compatibility

A publish compares the draft with the baseline: the highest published
version of the contract by SemVer precedence. Preview, Latest and deprecated versions count;
unpublished versions and drafts never do. Contracts sends validation the bytes of that version,
together with the `stable_major_floor`: the highest major among published versions that are not
prereleases.

- A breaking change needs a declared major above the floor. No override exists: no request field,
  header or role publishes a breaking change without it (422 `contract-validation-failed`, with the
  report finding `semver-breaking-change`).
- A first publish has no baseline and no floor.
- Runs in save mode, a draft save and `POST .../drafts/{draft_id}/validate`, send the same baseline
  and floor. The report of a saved draft already says which version the publish needs.
- Contracts reads the baseline in the same unlocked block as the attachments, and reads it again
  under the contract lock. A different baseline or floor is **409 `baseline-changed`**: nothing is
  published, and the retry validates against the new baseline.

Every run also carries `ref_facts` for the document's contract links, scoped to the caller. A
target the caller cannot read is `not_found`, exactly like a missing one.

- When identity cannot answer the caller's scopes, a save or a draft check sends no facts. Every
  link is then `unverifiable`, and the report is advisory.
- A publish in that case is **503 `service-unavailable`** before validation is called.
  `unverifiable` never fails a rule, so a link rule must not pass during an outage.
- Under the lock, contracts reads the link facts again from its own database, with the scopes
  already fetched. This way, no identity call happens under a lock. It does so after it has locked
  the linked contracts and their version rows. A fact that got worse since the first read is the
  same **409 `baseline-changed`**, for example a linked version unpublished or a linked contract
  deleted. Nothing is published, and the retry validates the new facts.
- A fact that got better is accepted, for example a target published in the meantime. The verdict
  is then stricter than the truth.

This table maps validation's answer to the publish answer. Only the first row publishes. In every
other row, the draft stays a draft and no `contract.version_published` event is written.

| Validation | Publish |
| --- | --- |
| 200, `summary.publishable` true, `content_sha256` equal to the gated hash | 201, version published with its pins |
| 200, not publishable | 422 `contract-validation-failed` with `report` and `run_id` |
| 200 with a different `content_sha256`, or a body that is not a report | 503 `validation-unavailable` |
| unreachable, connection error, no answer within `DC_VALIDATION_PUBLISH_TIMEOUT_S` | 503 `validation-unavailable` |
| 500 or any 5xx, 408, 429 | 503 `validation-unavailable` |
| 503 busy with `Retry-After` | 503 `validation-unavailable`, `Retry-After` copied |
| 401 | 401 `unauthenticated` |
| 403 `principal-not-registered` or `interactive-session-required` (identity's problems) | the same problem, 403 |
| any other 403 | 403 `forbidden` |
| any other 4xx, such as 400, 404, 413, 415 or 422: a limit mismatch or a bug between the services, never the caller's permission | 503 `validation-unavailable`; the status and validation's problem type are logged |

The token and the body of a failed answer never appear in a problem detail or a log line. A
personal access token (`dcp_...`) publishes through the same gate. Contracts forwards the caller's
own bearer token, and validation resolves it through identity like every service. Contracts' own
policy refuses a read-only token before validation is called.

### Stored validation reports

`GET .../versions/{ref}/validation-report` returns the report a
version was published with, to anyone who can fetch that version.

- The route requires `contract:read-published` at the contract's folder. It resolves `ref` with the
  same visibility rules as the fetch. So a Consumer reads the report of a published version, and an
  owner (`contract:publish`) also that of an unpublished one. A Policy Manager without a contract
  role gets the 404 of an unknown contract, because reports carry change paths and allow-listed
  values.
- Contracts then reads the version's `validation_run_id` and calls validation's internal run read
  with the caller's own token. Validation checks the permission again at the run's stored folder,
  and a run ID never opens another object (no insecure direct object reference).
- A version published before the gate recorded runs has none: 404
  `validation-report-not-recorded`.
- The report is immutable, so the strong `ETag` is `"run-<run_id>"`. `Cache-Control: private,
  no-cache` keeps shared caches away and makes every reuse revalidate. A matching `If-None-Match`
  gets 304 only after authorization and visibility. A caller who may not read the version still
  gets the 404.
- An unreachable or failing validation service is 503 `validation-unavailable`. An empty report is
  never served.

### Changelog between two versions

`GET /contracts/{contract_id}/diff?from=&to=` classifies every change from `from` to `to`. It uses
the same classifier as publish (`dc_odcs.diff`, with `classifier_version` in the answer). Changes
have the same shape as in the `compatibility` section of a stored report. The diff is computed on
the fly and never stored.

- The list is not capped below the hard limit of 10,000 changes. `changes_total` and `counts` are
  always the true totals, and `truncated` says when the list stops early.
- JSON is the only format.
- A ref is a strict SemVer string or `latest`, resolved with the visibility rules of the version
  fetch. It can also be a draft ID, which only a holder of `contract:read` may name. Anything the
  caller cannot see is the 404 of an unknown object.
- `from` newer than `to` is allowed, and the diff then runs in that direction. A property removed in
  one direction is added in the other.
- `required_bump` is the bump the changes call for: `major` for any breaking change, `minor` for
  warnings, `patch` for info only, `none` for no change. It does not judge the declared version.
- Changes are ordered by path, code and attribute, so the answer is deterministic. Pages hold at
  most `limit` changes (1 to 1,000, default 500). `next_cursor` is opaque and `null` on the last
  page, and it continues without skipping or repeating a change.
- The strong `ETag` comes from the two content hashes and the classifier version, with
  `Cache-Control: private, no-cache`. `If-None-Match` gets 304 only after authorization and
  visibility.

### Rule impact: dry-runs and compliance drift

Contracts runs both reports as paged, synchronous
evaluations:

1. It lists the next keyset page of contracts in scope: not deleted, with a Latest version, ordered
   by contract ID.
2. It sends their stored Latest documents to validation's internal batch route, with the caller's
   own bearer token.
3. It answers the page with `next_cursor` (opaque, `null` on the last page) and `total_in_scope`.
   That is the number of candidates for the whole walk, computed with the same filter.

Walking every `next_cursor` visits each contract exactly once. No snapshot spans pages, and nothing
is stored.

- **Page limits.** A page holds at most `DC_IMPACT_PAGE_SIZE` contracts (default 25),
  `DC_IMPACT_PAGE_MAX_FOLDERS` distinct folders (default 20) and `DC_IMPACT_PAGE_MAX_BYTES` of
  stored documents (default 4 MiB). It always holds at least one contract. Contracts refuses at
  startup any value above validation's default batch caps (`VALIDATION_BATCH_CAPS` in contracts'
  settings; a repository test pins them to validation's defaults). Contracts cannot read
  validation's settings. When you lower `DC_MAX_BATCH_ITEMS`, `DC_MAX_BATCH_FOLDERS` or
  `DC_MAX_BATCH_BYTES` on validation, lower the matching `DC_IMPACT_PAGE_*` on contracts too.
  Otherwise every impact page is a 422 there and a 503 here.
- **Scope.** Candidates are filtered by the caller's scope for the route permission, so a blocked
  subtree never reaches validation. A scope with no candidates answers an empty page without calling
  validation.
- **Names follow least privilege.** A contract's ID, name, ODCS ID, folder and Latest SemVer are
  shown only when the caller's `contract:read-metadata` scope covers it. Otherwise the contract is
  left out of `items` and counted in `summary.hidden`, while its outcome still counts in the totals.
- **No content.** Results carry metadata, outcomes, rule keys and the rule author's messages, or the
  fixed text of an error code, never document content.
- **Pointers.** A failing rule also carries at most 20 JSON Pointers (`pointers`,
  `pointers_total`), but only for a contract inside the caller's `contract:read` scope. A pointer
  says where a target written by the author matched, so it locates document values. For every
  other contract, the failing rule keeps its verdict and keys, `pointers` is empty,
  `pointers_total` is 0 and `pointers_withheld` is true. The scope is asked of identity's access
  check, and an outage is 503 `service-unavailable`, never pointers.
- **Accepted residual risk.** A verdict still tells the caller one bit about a document they may not
  read: whether their own rule passes on it. That risk is accepted, and every call is audited.
- **Dry-run counts.** `would_fail` counts contracts with a failing rule of error severity.
  `would_error` counts those blocked only by rule errors or an unparseable document. `pass` counts
  the rest.
- **Drift lists** `drifted` contracts, with a blocking finding under an enforced version, and
  `at_risk` ones, where only versions in `warn` mode fail. Each shows the version's
  `pinned_rule_sets` next to `current_versions`, so the reader sees which rule set moved.
- **Audit.** Starting a page changes no state and sends no notice, but every answered page is
  audited. The event is `governance.rule_set_dry_run` (`aggregate_type` `rule_set`) or
  `governance.drift_read` (`aggregate_type` `folder`). It holds the actor, the scope folder in
  `scope_path` and the page's counts in `after`: `continued`, `listed`, `total_in_scope` and the
  summary counts. It never holds a contract ID, name, rule key or pointer. The audit row commits
  after the evaluation, so no transaction stays open in the meantime.
- **Failures.** A saturated batch pool in validation is 503 `validation-unavailable` with
  validation's `Retry-After`. An unreachable or slow validation service is 503
  `validation-unavailable` too (`DC_VALIDATION_IMPACT_TIMEOUT_S`, default 30 seconds). So is an
  unreadable answer, or an answer for other contracts than were sent. An identity outage is 503
  `service-unavailable`.

### Conditional requests

- Draft routes use a strong ETag `"r<revision>"`. `PUT`, `DELETE` and `publish` need `If-Match` with
  it, with strong comparison, where `*` matches. Without the header, the answer is 428
  `precondition-required`, before the body is read. A stale or weak tag is 412
  `precondition-failed`.
- Version routes use the strong ETag `"<sha256 of the stored bytes>"`, with a `-json` or `-yaml`
  suffix for a converted rendering. Each representation has its own validator, so the original's
  tag never revalidates a conversion. `If-None-Match` uses weak comparison (a list of tags, or
  `*`), and a match is 304 with no body.
- Every version fetch and every 304 carries `ETag`, `Vary: Accept` and
  `Cache-Control: private, no-cache`. A deprecated version's 200, 304 and metadata also carry the
  deprecation headers. A 304 never reveals what authorization or visibility would hide, because the
  conditional check runs after both. It also runs after the `Accept` decision, so an unacceptable
  `Accept` stays 406.
- Through the gateway, 304, 412 and 428 pass unchanged; the gateway renders only 413, 429 and 5xx
  again. The CORS configuration lets a browser send `If-Match` and `If-None-Match` and read `ETag`,
  `Deprecation` and `Sunset`.

### Deprecation headers

A deprecated version carries two headers:

- `Deprecation: @<unix seconds>` (RFC 9745), the moment of the first deprecation;
- `Sunset: <HTTP-date>` (RFC 8594), 23:59:59 GMT on the sunset date.

The sunset date must be today or later in UTC (422 `invalid-sunset-date`). The file is never edited
and stays fetchable after the sunset date.

## Soft delete

`DELETE /api/v1/contracts/contracts/{contract_id}` marks the contract deleted (`deleted_at` and
`deleted_by`). No contract or version row is removed or rewritten.

- A deleted contract is hidden from everyone. Every route scoped to the contract answers the 404 of
  an unknown contract, byte-identical to an ID that never existed. This covers metadata, document,
  drafts, versions, version metadata and every lifecycle write. The contract appears on no list or
  search result.
- Its ODCS ID stays taken in its Organization, or in the ROOT scope for a contract directly at ROOT.
  A create with that ID is 409 `duplicate-contract-id`.
- A deleted contract is never the source of a create-from-version (404).
- Deleting a deleted contract is 404.

An Organization admin or a Global admin restores it with
`POST .../contracts/{contract_id}/restore`, and everything is visible again as before. Everyone
else gets the 404 of an unknown contract from restore, editors and Team and Project admins
included. This way, a deleted contract's existence is never revealed to them.

## Contract references (delete guard)

A contract cannot be deleted while a published version of another contract links to it. ODCS has no
native link from one contract to another. The platform recognizes two forms of link instead. It
looks for them in the `relationships[].to` field (a string or a list of strings) and the
`authoritativeDefinitions[].url` field, at any depth of the document:

- the platform URL of the target: a value that contains `/api/v1/contracts/contracts/<uuid>`,
  optionally followed by `/versions/...`;
- a file reference named after the target's ODCS ID: `<odcs-id>.yaml#...` or `<odcs-id>.yml#...`.
  The name is the last path segment before `#`, without the suffix. A URL prefix is allowed. The ID
  may use letters, digits, `.`, `_`, `-` and `:`, so URN-style IDs work.

**Resolution.** A platform URL names its target by UUID, in every Organization. A file name resolves
to the contract with that ODCS ID in the referrer's own scope, when one exists. That scope is the
referrer's Organization, or the ROOT scope for a referrer directly at ROOT. ODCS IDs are unique per
scope and stay taken after a delete. Otherwise the file name names every contract with that ODCS ID
in any Organization. An ambiguous link blocks, rather than leave a dangling reference.
Links are stored as text when a version is published, and resolved when a delete asks. So a contract
created after its referrer was published is still protected.

**What blocks.** Only a *published* version of another contract that is not deleted. Drafts,
unpublished versions, soft-deleted referrers and a contract that links to itself never block. So a
contract with drafts only can always be deleted. At most 1000 distinct links are indexed per
version. Links are indexed once, at publish, so a version published before the guard existed is not
indexed.

**The refusal** is 409 `contract-referenced`.

- Referrers whose folder the caller can see, through `contract:read-metadata` or
  `contract:read-published`, are listed as `referrers` (`contract_id`, `odcs_id`, ordered by
  contract ID).
- The others are only counted in `hidden_referrer_count`. No folder, path or Organization is ever
  returned.
- Visibility limits what is named, never whether the delete is refused.
- A refused delete changes nothing and records no event.

**Bringing links back.** Unpublished versions and deleted referrers do not block. So their links
must not come back into force after a target was deleted. Two operations are refused with 409
`contract-referenced`, `deleted_target_count` and a `reasons` entry with the same count:

- republishing an unpublished version whose stored links resolve to a soft-deleted contract, by the
  resolution rule;
- restoring a contract whose published versions have such links.

A deleted contract is never named. Restore the target first (an Organization or Global admin can),
or publish a new version without the link. Both checks run under the referrer's contract lock and
take `FOR KEY SHARE` on every live target. So a concurrent delete of a target is either seen or
refused. A refusal changes nothing and records no event.

**The second blocker.** A card with an active pin on any version of the contract also blocks the
delete. The answer is 409 `contract-pinned`, with a `reasons` entry that names every pinning card
(see [Blocked lifecycle operations](#blocked-lifecycle-operations)). When the contract is both
referenced and pinned, the type stays `contract-referenced`. The top-level `referrers` and
`hidden_referrer_count` stay, and `reasons` lists the reference reason first and the pin reason
second. A blocked delete records no event and notifies no card, because the 409 already names the
cards to the owner. Ended pins never block.

### Blocked lifecycle operations

An unpublish or a delete that cannot go ahead answers one 409 that lists every reason.

- The body keeps the usual problem members and adds `reasons`. This array has a fixed order:
  `latest-version-protected`, `contract-referenced`, then the pin reason (`version-pinned` for an
  unpublish).
- The problem `type` is the slug of the first reason. So a client that knows the single slugs
  still recognizes them. The top-level keys `referrers` and `hidden_referrer_count` stay whenever
  the reference reason is present.
- A reason is `{"code": ...}` plus its own data. The reference reason carries `referrers` and
  `hidden_referrer_count`, and a pin reason carries `cards`.

Each entry of `cards` has these members:

- `card_id` and `name`;
- `contacts`: every contact, as `{name, kind, value}`;
- `pins`: `subscription_id`, `version_id`, `semver`, `pinned_at` and `pinned_by`, highest SemVer
  first.

Cards are ordered by `lower(name)`, then ID. Pinned cards are named whatever their Organization:
the pin sits on the caller's own contract, and the owner must be able to reach the consumer. A
card's members, channels and pins on other contracts are never included.

A refused unpublish with pinning cards records one `contract.version_unpublish_blocked` audit
event, written after the refused request released its locks. The notice consumer then gives each
listed card one `contract.version.unpublish_blocked` notice. A card that already holds such a notice
for the same version, recorded within `DC_BLOCKED_NOTICE_COOLDOWN_S` (default 86400) of the event,
gets no further one. Every attempt is still audited. A failure while recording never changes the
409 answer. Once a publisher removes the pins, with a reason, the same unpublish succeeds.

## Rule sets and the publish gate

Policy Managers author versioned, declarative rule sets, and those rule sets gate publishing. No
contract is published while it fails its ODCS schema, an **enforced mandatory** rule or an
attached **error-severity** rule. A mandatory version in warning mode, and warning or info
findings, are reported but never block. This table shows how the pieces fit, and which section
specifies each:

| Piece | Meaning | Where |
|-------|---------|-------|
| Rule sets | A draft plus immutable numbered versions of CEL rules over JSONPath targets, at any folder level | [Drafts and versions](#drafts-and-versions) |
| Mandatory sets | A flag applies the set to its folder and below. Each version warns first, then blocks. No level below can override it | [Mandatory rule sets and enforcement](#mandatory-rule-sets-and-enforcement) |
| Runs and reports | One report shape for save, publish and on-demand validation. A finding never quotes the document | [Validation runs and reports](#validation-runs-and-reports) |
| The platform rule set | `odcs-structural`: platform scope, mandatory, enforced from version 1, pinned by every published version | [The platform rule set](#the-platform-rule-set-odcs-structural) |
| On-demand validation | Upload a document to a folder, optionally with extra rule sets to try; nothing is stored | [On-demand validation](#on-demand-validation) |
| The publish gate and pins | Publish runs validation with the caller's own bearer token. A version records the run and the rule-set versions it passed | [The publish gate](#the-publish-gate), [What a version records](#what-a-version-records) |
| Attachments | A contract owner attaches extra published sets to one contract | [Attached rule sets](#attached-rule-sets) |
| Validation on save | Six routes that produce drafts embed the advisory report | [Validation on save](#validation-on-save) |

**Refused when the check cannot run.** A rule that errors, times out, exceeds its memory or budget,
or cannot be resolved has its own outcome. That outcome blocks wherever a failure would block.
When the validation service cannot answer, publishing answers 503 `validation-unavailable`. A
draft save still succeeds and reports `validation` as `{"status": "unavailable"}`. Publishing
never passes without a verdict.

### Drafts and versions

A rule set is one editable **draft** plus immutable numbered **versions**. A Policy Manager creates
it in a folder they manage, at any level, saves the draft under `If-Match` and publishes it. The
draft's `ETag` is `"r<draft_revision>"`, and every save that changes the draft bumps the revision.
Rules have no IDs of their own. Each has a `key` that is stable inside the set, and the set is
versioned as a whole.

**The check report.** `PUT .../draft` (advisory), `POST .../draft/check` and a refused publish all
carry the same shape:

```json
{
  "ok": false,
  "rule_set_problems": [{"code": "...", "detail": "..."}],
  "rules": [
    {"rule_key": "unique-property-names", "ok": false,
     "problems": [{"rule_key": "unique-property-names", "code": "fixture_misbehaved",
                   "detail": "...", "fixture_kind": "fail", "fixture_index": 0,
                   "error_code": null}]}
  ]
}
```

- `code` names the problem, for example `compile_error`, `fixture_misbehaved` or
  `missing_fail_fixture`.
- `detail` is a short message.
- `fixture_kind` (`pass` or `fail`) and `fixture_index` locate a fixture problem.
- `error_code` is the engine's error code when a fixture raised an evaluation error.

Absent keys are omitted. The report never contains a rule's condition or a fixture document.

**Which refusal slug.** Publishing is refused with 422 when `ok` is false. The slug is
`ruleset-fixtures-failed` only when **every** problem found is a fixture problem. The fixture codes
are in `dc_rules.checks.FIXTURE_CODES`. They cover a missing pass or fail fixture, too many or too
large fixtures, and a fixture that does not give the declared result. One other problem among them
makes the whole refusal `rule-invalid`: a compile error, a size or scale limit, an empty set or a
duplicate key. In both cases the report is the `check` member of the response, and no version row is
written.

**Draft saves never fail on rule problems.** A draft with a syntax error saves (200) and returns
`check.ok` false. Only a body of the wrong shape is 422, such as unknown fields or a missing `key`.
When the sandbox is saturated, the save still lands and `check` is `{"status": "unavailable"}`.

**Publishing again changes nothing.** When the draft's canonical content hash equals the newest
version's, the draft is not published again. The same version comes back with 200, with no row and
no event. Publishing twice in a row, or retrying after a lost response, is safe. A draft
that changed between the check and the lock makes the publish 412, never a publish of unchecked
rules.

**Who sees which rules.** Drafts are for authors only. Every route under `/rule-sets/{id}` and
`/folders/{id}/rule-sets` needs `ruleset:read`: the Policy Manager and the Global admin at the
folder that holds the set or above. Published versions are readable by anyone who holds
`ruleset:read-published` at the rule set's folder **or any folder below it**, but only through
their own folder. `GET /folders/{folder_id}/available-rule-sets...` checks the permission at the
folder in the path. It returns the sets that this folder, its ancestors or the platform hold. So
nothing has to compute descendants, and a sibling branch never matches. This is deliberate: rule
content is governance data, not contract content, and a contract editor must be able to read the
rule that blocks them.

**Overload.** The sandbox is a bounded pool. When no slot frees up within the queue wait, publish
and `draft/check` answer 503 `validation-unavailable` with `Retry-After: 1`. A check is never a
pass.

## Mandatory rule sets and enforcement

**The flag is on the rule set.** A Policy Manager or Global admin at the rule set's folder or above
sets it with `PUT /rule-sets/{id}/mandatory`. A mandatory set applies to its folder and to every
folder below it. The service finds the set through the structural `ancestor_ids` that identity
reports for the folder. So a block-inheritance flag, which cuts access grants only, never stops a
mandatory set.

No level can weaken a mandatory set from below. No override, exemption, severity lowering or bypass
for one contract exists. No route or setting lets a lower level, or a contract owner, remove, pause
or downgrade the set. Two deliberate, audited exceptions exist:

- A Global admin or Global Policy Manager may pause a platform set.
- Any holder of `ruleset:mandate` at the set's level or above may reschedule a version's date.

Both are described in the following paragraphs. A lower level can only add rule sets.

**The mode is computed, never scheduled.** Each published version of a mandatory set carries an
`enforce_at`. A version is `enforce` when `enforce_at` is at or before the database's now, and
`warn` before that. Each read runs one `SELECT now()`, and nothing the client sends is used. A
version with no `enforce_at` does not apply. The warning period is `DC_MANDATORY_WARN_DAYS`:
default 14, `0` enforces at once, and the service refuses a negative value at startup.

- Setting the flag stamps the newest published version with now plus the warning period.
- Publishing a new version on a mandatory set stamps that version the same way, in the publish
  transaction.
- `POST .../versions/{n}/enforce-now` moves a warning version's date to now. On a version that is
  already enforced, it changes nothing.
- **Reschedule:** `PUT .../versions/{n}/enforce-at` (sets in a folder) and
  `PUT /folders/{root_folder_id}/platform-rule-sets/{id}/versions/{n}/enforce-at` (platform sets)
  move a version's date to any timestamp, earlier or later. Any holder of `ruleset:mandate` at the
  set's level or above may do it. A future date warns until then. Now or a past date enforces at
  once, and a past date is stored as the database's now. Each change is audited as
  `ruleset.enforcement_rescheduled`.

### Pausing a platform rule set

`PUT /folders/{root_folder_id}/platform-rule-sets/{id}/paused`
with `{"paused": true}` makes a platform set **warn only**. A Global admin or Global Policy Manager
may call it, and the folder in the path must be the ROOT folder.

- The set still runs on every save, validation and publish, and its findings still appear. Each
  finding is `mode: "warn"`, `paused: true`, `blocking: false` and `enforce_at: null`, because a
  paused set has no effective date. A paused set never blocks publishing.
- `paused: true` also appears on the matching `rule_sets` entry of the report, on the run's pins
  and on `available-rule-sets` (`paused`, `paused_at`, `resolved[].paused`).
- The `pinned_rule_sets` entry of a published contract version carries `"paused": true` for a pin
  taken while the set was paused. The key is absent otherwise, so stored history is unchanged.
- A drift report shows the versions of a paused set as `warn`.
- Resume (`{"paused": false}`) restores the computed mode exactly. The pause never touches
  `enforce_at`, so an enforced version blocks again at once, and a version still ahead keeps
  warning until its date.
- Pause and resume are each one audited write (`ruleset.paused`, `ruleset.resumed`), with before,
  after and the actor. Repeating the current state is a 200 that changes nothing and writes no
  event.
- Only platform sets can be paused, and a database CHECK enforces this. Sets owned by a folder keep
  the clear and set break-glass that follows.

Pausing is the one change to a platform set that the API allows. Every other change to a platform
set ships as a migration.

### Seeded semantic sets

The seeded semantic platform sets start in their warning period. Migration
`0006_seed_semantic_rule_sets` seeds `odcs-consistency` and `odcs-references` (`cel-2`, mandatory,
platform scope). Their `enforce_at` is the migration time plus `DC_MANDATORY_WARN_DAYS`. So a
contract that breaks one of their rules gets a `warn` finding that does not block, until the warning
period ends. Platform sets hold no folder. So a Global Policy Manager or Global admin enforces one
early with
`POST /api/v1/validation/folders/{root_folder_id}/platform-rule-sets/{rule_set_id}/versions/{n}/enforce-now`,
where the folder in the path must be the ROOT folder. The migration stamps the date. If you set
`DC_MANDATORY_WARN_DAYS` for the validation service, set it on `validation-migrate` too.

### The publication rule set

A released version needs `status: active`. Migration `0009_seed_publication_rule_set` seeds
`odcs-publication`: `cel-2`, mandatory, platform scope, with the same warning period and
`DC_MANDATORY_WARN_DAYS` rule as the semantic sets.

- **Version 1** has one rule, `published-status-active`, with severity `warning`. It fires only in a
  publish run whose document has an ODCS `status` other than the string `active`. That covers
  `draft`, `proposed`, `deprecated`, an absent status and any other type.
- **Version 2** comes from migration `0010_publication_rule_set_v2`. It gets published the way every
  new version of a mandatory set is. Its `publish_counter` is 2, the draft becomes the new content,
  `enforce_at` is `now() + DC_MANDATORY_WARN_DAYS`, and one `ruleset.version_published` event is
  written. It adds the rule `released-status-active`, with severity `error`. This rule fails a
  publish run of a released version, that is a SemVer without a prerelease part, whose `status` is
  not `active`. `published-status-active` stays a warning and judges only prerelease publishes, so a
  Preview may keep `draft` or `proposed`.

Both rules read the document's own ODCS `version`. Contracts gates the exact stored bytes and
checks their hash again under the lock. It then publishes the SemVer those bytes declare, or
refuses the publish (`invalid-version`). Only a string shaped like a SemVer prerelease, such as
`1.2.0-rc.1`, counts as a Preview. A missing version, a version that is not a string or any other
version is judged as a release. The rule refuses when it cannot tell.

The platform never rewrites the author's `status`. The publish run is the only moment to check,
because promote never validates again and a published document is immutable. Until version 2's
`enforce_at`, version 2 is a `warn` entry next to version 1 that does not block. After
`enforce-now` or a past `enforce-at`, version 2 is enforced and version 1 drops out. The error then
blocks (`publishable: false`). A pause at ROOT turns version 2 back into a `warn` entry that does
not block. The messages are fixed text and never quote the document.

### What applies

For each mandatory set, the enforced version is the newest one whose `enforce_at`
has passed, and it can block. Every newer version whose `enforce_at` is still ahead is reported
too, each as its own `warn` entry that does not block. When no version is enforced yet, that means
every version. So a rollout never skips an intermediate version, and governance never drops while
a new version warns. Once a newer version is enforced, older ones drop out. A deprecated version
stays in while it remains the enforced one or inside its warning window.
`GET /folders/{id}/available-rule-sets` shows `mandatory` and the resolved
`[{version_no, mode, enforce_at}]` entries at that folder.

### Clearing and setting the flag again

Clearing the flag is the audited break-glass, and setting it again never lowers governance.

- Clearing the flag takes effect at once. It records which version was enforced at that moment
  (`cleared_enforced_version_no`) and sets `enforce_at` to null on every version, in one audited
  write. The `ruleset.mandatory_cleared` event names that version and the versions that were still
  warning.
- Setting the flag again restores that version as enforced at once. Only the versions newer than it
  get a new warning period, and `ruleset.mandatory_set` carries `restored_version_no`. If nothing
  was enforced when the flag was cleared, the set behaves like a set flagged for the first time.
- Setting a flag that is already set changes nothing. So clear then set is the only way to a new
  warning period, and it never weakens what was enforced.

## Validation runs and reports

Validation checks one document per run. This section covers the internal run route, the report
and the limits that keep a run bounded.

### The internal run route

The contracts service asks validation to check one document through
`POST /internal/v1/validation/folders/{folder_id}/runs`. The route exists on the internal service
network only: OpenAPI never lists it, and the gateway does not route it.

- The caller forwards the **end user's own bearer token**. Validation checks `contract:validate` at
  `{folder_id}` itself, through identity's access check.
- The method is POST, so the decision is fresh and never served from the cache, in save mode as
  well as in publish mode.
- The folder's ancestry and context come from the folder facts of the access check, never from the
  body. A caller cannot weaken governance by sending its own list of ancestors.
- Validation is a pure function of the request. It parses the document bytes again itself and never
  calls the contracts service.
- The service reads the body only after the policy has passed. The body cap (`run_body_cap`) is
  about 10 MB with the default document limit. It covers two base64 documents, the envelope, the
  link facts and the term-fact budget (`dc_odcs.TERM_WIRE_MAX_BYTES`, 2 MiB, plus 64 KiB).

```json
{"mode": "publish", "contract_id": "...", "draft_id": "...", "media_type": "application/yaml",
 "document_b64": "...", "attachments": [{"rule_set_id": "...", "version": "latest"}],
 "attachments_revision": 3}
```

**Request members.**

- `mode` is `save` or `publish`. Publish needs `contract_id` and `draft_id`, otherwise the answer is
  422 `validation-error` with a JSON Pointer.
- `version` in an attachment is `"latest"` or an exact version number. The service accepts at most
  `DC_MAX_ATTACHMENTS` attachments (default 50).
- Two optional members request a compatibility check (see [Compatibility and the native
  findings](#compatibility-and-the-native-findings)):
  - `baseline` is the published version before this one:
    `{"version_id": "...", "semver": "1.0.0", "media_type": "application/yaml", "document_b64": "..."}`.
    `semver` is optional and limited to plain version characters, at most `MAX_VERSION_CHARS`
    characters (255, in `dc_odcs`, shared with contracts). Contracts sends `null` for a longer
    version, and validation derives it from the baseline document. So a long published version never
    refuses a run.
  - `stable_major_floor` is an integer: the highest stable major published so far, or `null`
    while only prereleases exist.
- `term_facts` (optional) maps `"<term uuid>/<major>"` to what contracts resolved that bound term
  major to. Each fact has a `state`: `approved`, `superseded`, `deprecated`, `proposed` or
  `not_found`. A resolved version also carries `term_id`, `major`, `version` and the spec fields. At most 1000 entries; a key
  of another shape or an unknown field is 422. The report's `glossary` section lists each binding
  with the version and state it resolved to.

**The answer** carries these members:

- `run_id`, `mode`, and `content_sha256` of the bytes validation parsed;
- `engine_version` (`none` when no rule ran), `dsl_version`, and `schema_sha`, the hash of the
  vendored ODCS schema manifest;
- the echoed `attachments_revision`;
- `pins`: one entry for each rule-set version applied, with rule set, name, folder, scope,
  version, `source`, `mode`, `dsl_version`, `deprecated_version` and `paused`;
- the `report`.

A publish run is stored immutably and forever, with `run_id` set even when the report blocks. A
save run is never stored, and its `run_id` is null.

### The `ctx.operation` binding

A `cel-2` rule reads why the run happens as `ctx.operation`. The value is `"publish"` for the
publish gate. A draft save, the draft check route and the public
`POST /folders/{folder_id}/validate` bind `"save"`. The value is the run's mode on the server, never
a value from the caller.

- The batch dry-run and the drift evaluations bind `"publish"`, because they judge stored published
  versions as the gate would.
- A `cel-2` fixture binds its own `ctx.operation`, or `"save"`.
- The rule-set scale probe binds `"publish"`.
- A `cel-1` rule never sees the key, so published `cel-1` versions behave exactly as before.

Guard the key in a rule: `!has(ctx.operation) || ctx.operation != 'publish' || (...)`.

### The report

Every mode uses one shape. The [API guide](../user/api-guide.md#validation-reports)
describes the shape and the meaning of each field. The rules behind it follow.

`paused` (on findings, `rule_sets` entries and pins) is true when the rule set is a paused platform
set. Its entries are then `warn` and never block, and a finding's `enforce_at` is null.

Structural errors come from the ODCS JSON Schema. Each has a JSON Pointer, the schema `keyword` and
a **fixed text for each keyword**. For example, `required` gives "A required property is
missing.", and `type` gives "The value has the wrong type." The schema library's own message is
never forwarded, because it embeds the failing value. A finding's `message` is the rule author's
static message (`outcome` `fail`), or a fixed text for its `error_code` (`outcome` `error`):

| `error_code` | Fixed message |
|--------------|---------------|
| `no_such_key` | The condition referenced a field that does not exist. |
| `type_error` | The condition applied an operator or function to values of the wrong type. |
| `invalid_argument` | The condition raised an invalid argument error. |
| `budget_exceeded` | The condition exceeded the evaluation budget. |
| `memory_exceeded` | The condition exceeded the memory limit. |
| `timeout` | The rule did not finish within its time limit. |
| `not_boolean` | The condition did not produce true or false. |
| `too_many_matches` | The target matched more nodes than the limit allows. |
| `target_error` | The target could not be evaluated against the document. |
| `run_budget_exceeded` | The validation run exceeded its time budget before this rule ran. |
| `engine_error` | The rule engine reported an unexpected error. |
| `unresolvable_rule_set` | The rule set could not be resolved. |

**When a finding blocks.** `blocking` is true only for `severity: error` findings from one of these
sources:

- an **enforced mandatory** version;
- an **explicit** attachment;
- an **ad-hoc** set;
- a **native** finding (see [Compatibility and the native
  findings](#compatibility-and-the-native-findings)).

Everything else never blocks: warnings, info findings, and any finding of a version in `warn` mode.
An evaluation error follows the same rule as a failure. An error in a rule that would block, blocks,
because a check that cannot run is refused. The same error in a `warn` version is reported and does
not block. Every other rule of the set is still evaluated and counted. `publishable` is
`structural.valid and blocking_count == 0`, so ODCS schema violations make a run unpublishable in
every mode. `blocking_count` and `publishable` are computed before the findings cap.

### Compatibility and the native findings

Every report carries a `compatibility` section. Only a
report stored before the compatibility check existed lacks it, and such a report still loads. With
a `baseline` in the run request, validation compares the document with it, using the
`dc_odcs.diff` classifier off the event loop. The section lists the changes:

```json
{"compatibility": {
  "status": "compared", "baseline": {"version_id": "...", "semver": "1.0.0"},
  "classifier_version": "odcs-compat-2", "declared_version": "1.1.0",
  "required_bump": "major", "bump_ok": false,
  "counts": {"breaking": 1, "warning": 0, "info": 0},
  "changes": [{"code": "property-removed", "class": "breaking",
               "path": "schema.orders.properties.amount",
               "pointer_before": "/schema/0/properties/1", "pointer_after": null,
               "attribute": null, "before": null, "after": null}],
  "changes_total": 1, "changes_truncated": false}}
```

- `status` is `compared`, `no-baseline` or `unavailable`. `no-baseline` means no baseline was sent:
  no changes, and `bump_ok` true. `unavailable` means a baseline was sent but could not be used (see
  the native findings).
- `required_bump` is `major` for a breaking change, `minor` for a change of the warning class,
  `patch` for an info change, or `none`.
- `bump_ok` says whether `declared_version` satisfies the one enforced rule: a breaking change is
  publishable only when the declared major is above `stable_major_floor`. With a `null` floor (no
  stable release yet, prereleases only), any bump passes, and the changes are still listed.
- `changes` lists at most 200 entries. `changes_total` is the true number, and `changes_truncated`
  is true only when entries were cut. Exactly 200 changes are all listed; 201 list 200.
- A change names its element by a `path` keyed by name (`schema.<table>.properties.<column>`), and
  by JSON Pointers into the old and the new document.
- `before` and `after` are set only for a small allow-list of structural attributes. The list is
  `logicalType`, `physicalType`, `required`, `unique`, `primaryKey`, `primaryKeyPosition`, the
  length, range and size bounds, `enum` and a server's `type`. Strings are cut at 200 characters.
  Both are `null` for everything else, so descriptions, examples, quality SQL and other free text
  never enter a report.
- A glossary binding row carries the canonical `"<term id>/<major>"` as `before` and `after`,
  never the author's URL (see the binding rows below).
- `declared_version` and `baseline.semver` are shown only when they are plain version characters,
  at most 255 (`MAX_VERSION_CHARS`).

Once terms are governed, the glossary term a column is linked to is part of what the column
means. So the classifier also compares the bindings of each column that both documents have
(`dc_odcs.diff.bindings`). It pairs columns by the same name-keyed path, and only the term id and
the major count, so a different host is no change. The rows have `element_kind` `property` and
`attribute` `authoritativeDefinitions`:

| `code` | `class` | When |
|--------|---------|------|
| `term-binding-changed` | `breaking` | The column is linked to a different term |
| `term-pin-moved` | `breaking` | The column is linked to another major of the same term |
| `term-binding-removed` | `warning` | A binding was removed from the column |
| `term-binding-added` | `info` | A binding was added to the column |

A removed or added column gets no binding row, because its own change covers it. The rows count
like any change, so a rebinding published as a minor gets `semver-breaking-change`. They came with
classifier version `odcs-compat-2`. The `metadata-changed` rows for the definition entries stay as
they were.

Two **native findings** belong to the platform, not to a rule set. Their `source` is `native`,
`mode` `enforce`, `severity` `error` and `blocking` true, and every member of `rule_set` is `null`.
They are always on: no request field, setting, header or role skips or downgrades them. They count
in `blocking_count`, so a publish run with one is not publishable, and contracts answers 422
`contract-validation-failed`. They are listed first, so the findings cap never hides them.

| `rule_key` | When | Fixed message |
|------------|------|---------------|
| `semver-breaking-change` | The changes include a breaking one, and `declared_version` is not above `stable_major_floor`. Location `/version`. | A breaking change needs a new major version. The smallest passing version is `<floor + 1>.0.0`. |
| `compatibility-unavailable` | **Publish mode only**: a baseline was sent but is over `DC_MAX_DOCUMENT_BYTES`, does not parse or is not a supported ODCS document. The gate then refuses the publish. | The previous version could not be compared, so its compatibility cannot be checked. |

In save mode, an unusable baseline is only `status: unavailable`, with no finding. A breaking change
under a minor bump does show the native finding in save mode, still with `blocking` true. So an
editor sees what publish will do. Save mode stores nothing. `cel-2` rules in the run read the parsed
baseline as `previous`, and the full classified change list as `changes`, not the list cut at 200.
Without a usable baseline, `previous` is null and `changes` is `[]`. The publish run stored in
`validation_run.report` carries the section like any report.

### Reference facts

Before any rule runs, validation resolves what the document references into the `cel-2` `refs`
binding. The binding has five maps with string keys: `elements`, `servers`, `contracts`,
`principals` and `teams`. Each key is the reference as written. Two links to the same contract that
differ in text, such as pins of two versions, are two keys.

- Values are `found`, `not_found` or `unverifiable`, and only `not_found` can fail a rule. The
  exception is `contracts`, whose values are
  `{"state": "published" | "unpublished_or_draft_only" | "not_found" | "unverifiable", "pinned_version", "pinned_published"}`.
- Elements and servers resolve against the document itself. A prefix that points to an external
  file is `unverifiable`. A `customProperties` entry whose `property` is `server` references a
  server.
- People and teams are asked of identity with the caller's token and remembered for
  `DC_PRINCIPAL_CACHE_TTL_S` (45 seconds). `team.name` also matches the slug of the owning Team
  folder without asking.
- Contract links come only from the optional run-request member `ref_facts`:
  `{"contracts": {"<link as written>": {"state": "published", "pinned_version": null, "pinned_published": null}}}`.
  It holds at most 200 entries. Keys have at most 2,048 characters, and `pinned_version` at most
  `MAX_VERSION_CHARS` (255), shared with contracts, which reports a longer pin as `null`. Unknown
  members are 422 `validation-error`. A link without a fact is `unverifiable`, and validation never
  calls contracts.
- Each map resolves at most `DC_MAX_REFS_PER_KIND` (200) references. The rest are `unverifiable`.
- The report's optional `ref_facts` holds counts for each kind and state only, never a name.

### Attachment resolution

An explicit attachment must name a rule set that has a published version
and that the platform, the folder or one of its ancestors holds.

- `"latest"` is the newest version that is not deprecated. When every version is deprecated,
  `"latest"` is the newest version, flagged `deprecated_version: true` in its pin.
- An exact version resolves even when deprecated.
- An attached set that is already mandatory at the folder resolves once, as `mandatory`.
- An attachment that cannot be resolved is **never skipped**. That covers an unknown ID, no
  published version, a set held in a sibling branch or below, and a missing exact version. It
  becomes one blocking `error` finding with `error_code` `unresolvable_rule_set` and `rule_key` `*`,
  and the run is not publishable. The answer is the same for an unknown set and a set the caller may
  not see.

### Order and caps

- Rules are evaluated in a fixed order: holder depth (platform first, then ROOT down to the
  folder), rule-set name (ignoring case), then rule key. Each rule runs on its own in the sandbox.
- Findings are ordered by depth, name, rule-set ID, rule key and location, with unresolvable
  attachments first. The same input gives the same bytes.
- A report lists at most `DC_MAX_FINDINGS` findings (default 200). `findings_total` and
  `findings_truncated` say when findings were cut.
- A rule whose condition references `contract` is capped at `max_matches_with_contract` = 100
  matches; more is `too_many_matches`. Any other rule is capped at `max_matches` = 10,000.
- A saturated sandbox answers 503 `validation-unavailable` with `Retry-After: 1`. A run is never a
  pass.
- A document larger than `DC_MAX_DOCUMENT_BYTES` (default 1048576, measured after base64 decoding)
  is 413 `payload-too-large`.
- The internal run body cap is twice the base64 size of `DC_MAX_DOCUMENT_BYTES`, for the document
  and the baseline. On top come 64 KiB of envelope and room for 200 maximal `ref_facts` entries. So
  the cap never refuses a request that contracts builds.

**Validation's problems never quote the document.** A rejection from the ODCS ingest keeps its
status, slug, title and JSON Pointer. Validation replaces its detail with a fixed text for each
slug. The library's own detail can echo the submitted value, such as the declared `apiVersion`:

| Slug | Fixed detail |
|------|--------------|
| `unsupported-odcs-version` | The document's apiVersion is not a supported ODCS version. |
| `malformed-document` | The document is not valid YAML or JSON. |
| `unsupported-media-type` | Use application/yaml or application/json. |
| `payload-too-large` | The document exceeds the size limit. |
| `validation-error` | The document fails the ODCS acceptance check. |
| `too-many-links` | The document has more contract links or glossary bindings than the limit. |

Reports and stored runs hold locations, the authors' static messages and the texts in these tables,
never a document value.

## The platform rule set `odcs-structural`

Every validation report covers the official ODCS JSON Schema plus the platform's structural rules.
The rules ship as the rule set `odcs-structural`. Validation's migration 0005 creates it with the
system actor `system:validation-seed` and its `ruleset.version_published` outbox event.

- Its scope is `platform` (no folder), the set is mandatory, and version 1 is enforced from the
  moment it exists. Every run reports its findings with `rule_set.scope: "platform"`,
  `folder_id: null`, `source: "mandatory"` and `mode: "enforce"`, and pins `odcs-structural` v1.
  Nobody sets anything up.
- `GET /folders/{folder_id}/available-rule-sets` lists it first (depth 0) for any folder the caller
  can read.
- No folder holds a permission for it. So every authoring route by ID answers the uniform 404:
  read, draft, check, publish, versions, deprecate, mandatory, enforce-now, enforce-at and delete.
- The only way to change its schedule is the three routes scoped to ROOT: `enforce-now`,
  `enforce-at` and `paused` under `/folders/{root_folder_id}/platform-rule-sets/{id}`.
- A later platform version ships as a new migration.

Version 1 holds four rules. Each is guarded, so an unexpected JSON type is never an evaluation
error:

| Rule | Severity | Checks |
|------|----------|--------|
| `property-names-unique` | error | property names are unique |
| `schema-names-unique` | error | schema names are unique |
| `primary-key-positions-valid` | error | applies only when a primary key declares a position other than the ODCS default -1. Then every primary key needs one, unique and within 1 to the number of primary keys |
| `logical-type-option-bounds` | warning | `minLength <= maxLength`, `minimum <= maximum`, `minItems <= maxItems` |

## On-demand validation

`POST /api/v1/validation/folders/{folder_id}/validate` validates an uploaded contract at a folder
without saving it. The body is the raw document, with `Content-Type` `application/yaml` or
`application/json`; another type is 415 `unsupported-media-type`.

- The policy checks `contract:validate` at `{folder_id}` from the path **before** the service reads
  the body. A caller without the permission never makes the service buffer anything. A Consumer,
  for example, gets 403 or 404.
- The service then reads the body with a cap of `DC_MAX_DOCUMENT_BYTES` (413 `payload-too-large`
  above it).
- It parses the body with the same ODCS gate as contracts: 422 `malformed-document`,
  `unsupported-odcs-version` or `validation-error`, with the fixed details of
  [Validation runs and reports](#validation-runs-and-reports).

The 200 answer is the run's answer without a run: `content_sha256`, `engine_version`,
`dsl_version`, `schema_sha`, `pins` and the same `report` as save and publish. The route uses the
run pipeline in save mode, so it writes no validation run and no event. A Policy Manager holds
`contract:validate`, so they may check a document they upload themselves. That reveals no stored
content: the report covers the uploaded bytes only. A saturated rule sandbox answers 503
`validation-unavailable` with `Retry-After: 1`, instead of queueing without bound.

### Comparing with a previous document

The media type `application/vnd.dc.validate-pair+json` asks for a comparison. The same route
also accepts a JSON envelope with both documents as text. So an author can see the compatibility
section before saving:

```json
{"document": "<yaml or json text>", "document_media_type": "application/yaml",
 "previous_document": "<yaml or json text>", "previous_media_type": "application/yaml"}
```

- All four members are required, and no others are allowed. A wrong envelope is 422
  `validation-error`, with pointers and fixed texts, never an echo.
- Each document is capped at `DC_MAX_DOCUMENT_BYTES` after decoding (413 `payload-too-large`). The
  envelope itself may be larger, to leave room for JSON escaping.
- The answer is the usual one, with `report.compatibility` against the previous document.
  `baseline.semver` is the `version` of the previous document, and `version_id` is null.
- With no publish history, the floor comes from the previous document: its major version, or no
  floor when that document is a prerelease.
- A previous document that does not parse is `unavailable` and advisory.
- A plain YAML or JSON upload works as before and reports `compatibility.status` `no-baseline`.
- The route deliberately offers no multipart form. A form would need `python-multipart`, which the
  platform does not ship.

### Ad-hoc rule sets

The query parameter `rule_set` adds published rule sets to try,
on top of the folder's mandatory ones. `?rule_set=<id>` adds the newest version, and
`?rule_set=<id>@<version number>` exactly that version, even when deprecated. The parameter can
repeat, up to `DC_MAX_ADHOC_RULE_SETS` (default 10).

- A set resolves with the same visibility and version rules as an explicit attachment. It must be
  the platform's, the folder's own or an ancestor's, with a published version.
- Its findings carry `source` `adhoc`. Its failures of error severity block as if it were attached
  (`publishable` false), and the `pins` list it.
- A set that is already mandatory for the folder resolves once, as `mandatory`.
- A value that is not `<uuid>` or `<uuid>@<n>` (n from 1 to 2147483647), or more values than the
  cap, is 422 `validation-error`. The pointer is like `/query/rule_set/0`, with no echo of the
  value.
- A set that cannot be resolved is **never skipped**. The whole request is 422
  `rule-set-not-attachable` before any rule runs. The detail is "Rule set `<value>` is not a
  published rule set visible at this folder." The detail is the same in four cases: an unknown ID, a
  set of another branch, a set without a published version and a missing version. So the answer
  reveals nothing about other branches. A stored attachment on a contract differs: validation
  reports it as a blocking `unresolvable_rule_set` finding.

## Semantic checks and rule impact

Publishing also catches breaking changes and semantic inconsistencies, not only structural errors.
Policy Managers can see a rule's impact before and after it enforces. Nothing here adds an
override: no field, header, setting or role skips the compatibility gate or lowers a mandatory set.
This table shows how the pieces fit, and which section specifies each:

| Piece | Meaning | Where |
|-------|---------|-------|
| Breaking-change classifier | `dc_odcs.diff` compares two ODCS documents by element name, so reordering is no change. Each change is breaking, warning or info | [Compatibility and the native findings](#compatibility-and-the-native-findings) |
| The compatibility gate | A breaking change without a new major version is the blocking finding `semver-breaking-change` | [Compatibility and the native findings](#compatibility-and-the-native-findings) |
| Baseline under the lock | Contracts checks the baseline again under the publish lock: 409 `baseline-changed` | [Publish compatibility](#publish-compatibility) |
| Reference facts and `cel-2` | Links, people and teams are resolved into the three-state `refs` binding before rules run. Only `cel-2` rules read it | [Reference facts](#reference-facts) |
| Seeded semantic sets | `odcs-consistency` and `odcs-references`: platform scope, mandatory, warning period first | [Seeded semantic sets](#seeded-semantic-sets) |
| Publication status | `odcs-publication`: a released version needs ODCS `status: active` | [The publication rule set](#the-publication-rule-set) |
| Stored report and changelog | The report a version was published with, and a diff between any two readable versions | [Stored validation reports](#stored-validation-reports), [Changelog between two versions](#changelog-between-two-versions) |
| Rule impact | Would a rule-set version block the published contracts in scope, and which contracts fail the rules in force | [Rule impact](#rule-impact-dry-runs-and-compliance-drift) |
| Breaking-change notices | A card pinned to a version that the new publish breaks gets a notice listing the breaking changes | [Breaking-change notices](#breaking-change-notices) |

The journeys `tests/e2e/test_phase6_semantic_journey.py` and
`tests/e2e/test_phase6_rule_impact_journey.py` walk each piece through the gateway.

## Subscriber cards

A subscriber card records what a consuming team depends on. The contracts service enforces every
rule in this section itself, whatever sits in front of it.

### Ownership

A card belongs to one folder of any kind, from ROOT down to a Team. A
card at ROOT has no Organization, so `organization_id` is null in the card index (migration 0018).
`POST .../folders/{folder_id}/cards` needs `card:create` at that folder. Consumers and Team,
Project, Organization and Global admins hold it. Team editors and readers do not (403). Names are
unique per folder among cards that are not archived. They are compared with `lower()` and no
Unicode normalization (409 `card-name-taken`). An archived card's name can be reused.

### Visibility

Anyone who can read the owning folder reads the card. Everyone else gets the same
404 as for an unknown ID, in status, title, detail and type. The card's creator and the folder's
admins, who hold `card:manage` there, are its managers. A creator who lost access to the folder is
no longer a manager.

### Contacts

`contacts` is a typed list of at most 20 `{name?, kind, value}`, where `kind` is `email`, `url` or
`text`. A card may have more than one contact of each kind. Values are stored and returned exactly
as submitted, with no case folding and no trimming. A rejected contact is 422 `validation-error`
that names the pointer, and the problem body never echoes the value.

### Outage rule

The route gate `card:read` works at the principal level, so it asks identity before the card is
loaded. With identity fully down, every card route answers 503 `service-unavailable` for every card
ID, known or unknown, with identical bodies. When only the folder decision fails after the card was
loaded, the service answers the uniform 404, never 503 and never an allow. This way, an outage
cannot reveal which IDs exist. The same holds for the membership lookup of a caller whom the folder
decision did not allow. Only a caller who already sees the card gets 503 for a later identity
failure: a folder reader, or a manager who links a member.

### Members

A manager links local groups, Entra groups and service accounts with
`POST .../cards/{card_id}/members`. Identity decides who is linkable, with the grant rules:
confinement to the Organization, an active account, and Graph confirmation of an Entra group.

- Some principals read the card even with no role at its folder. They are a principal in a linked
  local group, a transitive member of a linked Entra group, and a linked service account. The
  folder's card list stays closed to them.
- Members are not managers. They cannot edit, archive or change the members of the card (403
  `forbidden`). A pipeline key cannot rewire its card.
- The card lists its members ordered by `member_type`, then `member_id`.
- Membership changes are audited (`card.member_added`, `card.member_removed`), never for a change
  that changes nothing.
- Members act through subscribe, move and unsubscribe only.

### Subscriptions and the parts switched off

A card pins concrete published versions with
`POST .../cards/{card_id}/subscriptions`.

- A card may hold more than one active pin, including pins on different versions of one contract.
  Pinning a version it already pins is a 200 that changes nothing.
- A pin needs the acting principal's own `contract:read-published` at the contract's folder. So a
  member who cannot read a contract cannot pin it, and the answer is the 404 of an unknown
  contract.
- Subscribing takes the contract lock that every lifecycle write takes first. So a subscribe
  never races an unpublish or delete.
- Some extension points exist and are switched off. A subscription's `mode` is `pinned` only, and
  `contract.subscription_policy` is `open` only. CHECK constraints enforce both, and a policy
  other than `open` would answer 403 `forbidden`.
- "A card grants access to what it pins" is the code constant
  `dc_contracts.subscriptions.CARD_GRANTS_ACCESS`. Its value is `False`, no setting changes it, and
  no code path reads it as a grant. Before anyone turns it on, the contract policy must move off
  `open`.

### History and access

Ending a pin never deletes it. Ended rows keep who started the pin and
when, which version, and who ended it, when and why (`moved`, `unsubscribed`, `card_archived`).
The database refuses deletes and every change except ending a row once.

- Archiving a card ends all its active pins with `card_archived`, in the same unit. The single
  `card.archived` event lists the ID of every ended subscription.
- A pin records dependency, not access. If the principal who pinned a version later loses read
  access, the pin stays on the card, and that principal's new pins are refused.
- No fetch is scoped to a card. Members fetch versions only through the version routes, with
  their own access, and no route under `/cards` returns a version or a document.

### Card notices

Lifecycle events are recorded on the cards that depend on them. Six event types exist, each with
its audience. [Breaking-change notices](#breaking-change-notices) are a seventh type.

| Event type | Audience |
|------------|----------|
| `contract.version.published` | every card with an active pin on any version of the contract |
| `contract.latest.changed` | every card with an active pin on any version of the contract |
| `contract.version.deprecated` | cards with an active pin on that version |
| `card.subscription.removed` | the one card whose pin an owner removed. The `card.subscription_removed` event carries it, with the owner's `reason` and `removed_by` in the payload |
| `contract.version.sunset_approaching` | see [Sunset-approaching notices](#sunset-approaching-notices) |
| `contract.version.unpublish_blocked` | see [Blocked lifecycle operations](#blocked-lifecycle-operations) |

- A card with more than one pin on one contract is notified once per event. An archived card is
  never notified.
- The operation's own audit event carries the audience as `notify_card_ids`: sorted card IDs,
  computed under the contract lock in the same transaction. So a rolled-back operation leaves
  neither event nor notice. Deprecations with the same date and promotes that change nothing
  write no event and notify nobody.
- The `contracts-notices` JetStream consumer hands each event to
  `dc_contracts.notices.handle_payload`. It creates one `card_notice` per card and event,
  deduplicated by event ID, so redelivery and replay create nothing.
- Each notice gets one pending `card_notice_delivery` for each channel the card has turned on at
  that moment (`email`, `webhook`). A card with both channels off still records the notice.
- Payloads carry contract and version identifiers, SemVer and event fields only, never document
  content, contacts or members.
- `GET .../cards/{card_id}/notices` reads the record. It has no `since` filter, read positions or
  acknowledgements.

### Breaking-change notices

A publish also records `contract.version.breaking_published`, besides
`contract.version.published`. It goes to every card whose active pin is on a version
that has at least one breaking change against the new one.

- The `contract.version_published` event carries `notify_pins` (`[{card_id, version_id}]`,
  identifiers only, read under the publish locks).
- The notice consumer compares each distinct pinned version with the new one, outside the publish
  path. It handles at most 25 distinct pinned versions per event, newest first, and
  `truncated_pins` counts the rest. A breaking publish is never delayed or failed by this work.
- Each card gets one notice (dedupe key `event:<event id>:breaking`). It has one section per
  affected pinned version, in SemVer precedence order: `semver`, `breaking_count`,
  `changes_total`, up to 50 `changes` and a `diff_url`. A change has `code`, a `path` keyed by
  name, `attribute`, and `before` and `after` only for the classifier's allow-list of values. The
  `from` and `to` of `diff_url` are query-encoded, so the `+` of build metadata survives. The
  payload also carries `classifier_version`.
- It never carries descriptions, examples, quality, queries or custom properties.
- Email lists at most 50 sanitized lines in all, then `and N more, see <diff URL>`. Webhooks
  carry the payload unchanged.

### Sunset-approaching notices

A scheduled job inside the service warns the cards pinned to a
deprecated version as its sunset nears. Sunset dates are UTC calendar dates.

- With `d = sunset_date - today` (UTC), a scan picks the smallest configured lead `L` (in days)
  with `d <= L`; the boundary is inclusive. When no lead qualifies, or the sunset has passed,
  nothing is recorded.
- Each active pin of a card that is not archived gets one `contract.version.sunset_approaching`
  notice per lead (dedupe key `sunset:<subscription_id>:<lead>:<sunset_date>`). So a pin held
  through the whole window is warned once at 30 days and once at 7. A pin created three days
  before the sunset is warned once (lead 7). A sunset that gets a new date warns again, because
  the date is part of the key.
- The payload carries `sunset_date`, `lead_days` and `days_left`, with the usual contract and
  version identifiers.
- These record nothing: ended pins, archived cards, versions whose deprecation a promote cleared,
  and sunsets beyond the largest lead.
- Settings: `DC_SUNSET_LEAD_DAYS` (JSON list, default `[30, 7]`, not empty and positive),
  `DC_SUNSET_SCAN_INTERVAL_S` (default 3600) and `DC_SUNSET_SCHEDULER_ENABLED` (default true).
- One replica scans, under the session advisory lock `dc-card-sunset`. Repeat scans and
  concurrent replicas add nothing, because a conflict on the notice dedupe constraint creates
  neither a notice nor a delivery row.
- No contract operation needs protection here. So the scheduler records notices directly through
  the same code as the consumer, and writes no outbox event.

## Notification channels

A card hears about its notices through two channels: webhook and email. Each recorded notice gets
one delivery for each channel the card has turned on.

### Webhook settings

This section covers the channel settings. [Webhook delivery](#webhook-delivery) covers what a
receiver sees.

- **URL rules.** `webhook_url` is accepted only when every one of these holds:
  - It uses `https` (`DC_WEBHOOK_REQUIRE_HTTPS`, default true; a development stack may set it to
    false).
  - It has a host and carries no user information.
  - It has at most 2048 characters, with no whitespace or control characters.
  - Every address its host resolves to is globally routable. So loopback, private, link-local and
    cloud-metadata addresses are refused, and so are the IPv6 forms that carry them (IPv4-mapped,
    6to4, NAT64, Teredo).

  A hostname listed in `DC_WEBHOOK_ALLOWED_PRIVATE_HOSTS` may resolve to private addresses. The
  list is JSON, empty by default and compared in lower case. Use it for a local receiver in
  development. Any failure is 422 `invalid-webhook-url`, and the body never repeats the URL. The
  sender never follows redirects.
- **The secret.** The first time a manager turns on the channel, the service generates a `whsec_`
  secret: base64 of 32 random bytes. It stores the secret encrypted with Fernet, with the key from
  the secret file `webhook_secret_key`, and returns it once in that `PATCH` answer. No later
  read, log line or audit event carries it. Audit events carry only `webhook_host` and the
  generation number. Without the key, a webhook cannot be turned on (503 `service-unavailable`),
  and nothing is stored. Turning the channel off keeps the secret. Changing the URL checks the URL
  again and keeps the secret.
- **Rotation and the overlap window.** `POST .../cards/{card_id}/webhook-secret` issues the next
  secret and returns it once, with its `generation` and `previous_valid_until`. The previous secret
  stays stored, encrypted, until `now + DC_WEBHOOK_SECRET_OVERLAP_S` (default 86400 seconds). So a
  receiver can switch without dropping events. Only one previous secret is kept. A card whose URL
  was set but never turned on gets generation 1 and no previous secret. Only managers can rotate,
  and rotation needs an interactive sign-in, like the first secret.
- **Interactive sign-in.** Issuing the first secret is credential management. So the `PATCH` that
  would create it asks identity's access check for `card:manage-secret`, which only an interactive
  sign-in holds. A personal access token or a service-account key gets 403
  `interactive-session-required` before anything is written. Other edits keep working with a
  manager's read-write token.
- **Who sees the URL.** Only managers see the full URL. Everyone else sees the scheme and host.

### Webhook delivery

Each recorded notice of a card whose webhook was on at the time becomes one request. The worker
inside the service sends it to the card's current `webhook_url`, read at send time, so a URL change
applies to deliveries still pending. The scheme is
[Standard Webhooks](https://www.standardwebhooks.com/), and consumers build their verifiers against
it.

- **Headers.**
  - `webhook-id` is `msg_<delivery id>`, identical on every retry. Use it for idempotency.
  - `webhook-timestamp` is the integer Unix time in seconds of this attempt.
  - `webhook-signature` is one or more `v1,<base64>` entries, separated by spaces.
  - `content-type` is `application/json`.
- **Signing.** Each entry is the base64 of HMAC-SHA256 over
  `<webhook-id>.<webhook-timestamp>.<body>`, keyed with the base64-decoded part of the `whsec_`
  secret. The signed bytes are exactly the sent bytes. A receiver should reject a timestamp far from
  its clock, and compare in constant time.
- **Overlap after a rotation.** While the previous secret's `previous_valid_until` has not passed,
  the header carries two entries, one per secret, the current secret first. A receiver accepts the
  request if any entry verifies. After that window, only the current secret signs.
- **Envelope.** The body is `{"type", "timestamp", "data"}`, with sorted keys and no whitespace.
  `type` is the notice event type, and `timestamp` the notice's event time (UTC, ISO 8601). `data`
  holds `schema_version`, `notice_id`, `card` (`id`, `name`) and the notice payload: contract and
  version identifiers, SemVer and event fields. `schema_version` is 1, and later changes only add
  members. The body never carries contacts, members, document content or another card's data.
- **The worker.** One replica at a time delivers, under the session advisory lock
  `dc-card-notifier`.
  - Due rows are claimed with `FOR UPDATE SKIP LOCKED` and leased for `DC_NOTIFY_LEASE_S` (default
    120), in a short transaction.
  - The request is sent outside any transaction, and the result is recorded in another one. So no
    row lock is held across the HTTP call, and a crashed worker's rows come back after the lease.
  - `DC_WEBHOOK_TIMEOUT_S` (default 10) bounds one request, and redirects are not followed.
  - `DC_NOTIFY_WORKER_ENABLED=false` keeps the loop off.
- **Outcome.** A 2xx answer marks the delivery `delivered`. Anything else is a failed attempt.
  - The delivery row, and `GET /cards/{card_id}/notices`, records `attempts`, `last_attempt_at`,
    `last_status` (the HTTP status when there was one) and `last_error`.
  - `last_error` is always a code from a fixed list, never a response body, a URL or a secret. The
    codes are `http-<status>`, `timeout`, `connect-error`, `tls-error`, `invalid-url`,
    `ssrf-blocked`, `dns-error`, `no-key`, `internal-error`, `channel-disabled` and `card-archived`.
  - A channel that is off, or has no URL, when the delivery comes due ends the delivery as
    `skipped`.
- **Checks and pinning at send time.** DNS can change after a URL was accepted, so every attempt
  resolves the host again.
  - If any resolved address is not globally routable, the attempt fails with `ssrf-blocked`. That
    covers private, loopback, link-local including 169.254.169.254, unique-local, unspecified,
    multicast and reserved addresses, and their IPv6 forms (IPv4-mapped, 6to4, NAT64 or Teredo).
  - A host that no longer resolves fails with `dns-error`.
  - Neither case opens a connection, and both follow the normal retry schedule.
  - The request is then **pinned**: it connects to the first checked address
    (`https://<ip>:<port><path>`). The `Host` header is the original host, and the TLS SNI and
    certificate check use the same hostname (the httpx `sni_hostname` request extension). So a DNS
    answer that changes between the check and the connect cannot redirect the request. The
    receiver's certificate is still checked against its own name.
  - A hostname in `DC_WEBHOOK_ALLOWED_PRIVATE_HOSTS` skips the address check and connects by name.
    Leave the list empty in production.
  - `contracts/tests/unit/test_webhook_pinning.py` proves the pinning: a certificate for another
    name, or an IP connection without `sni_hostname`, is refused. So no window for DNS rebinding
    remains for hosts outside the allow-list.
  - Redirects are never followed.
- **Retry policy.** A failed attempt is any answer other than 2xx, including 410, or a timeout, a
  connection error or a TLS error. The worker retries it after the wait from
  `DC_NOTIFY_RETRY_SCHEDULE_S`.
  - The schedule is a JSON list of seconds, default `[60,300,1800,7200,21600,43200]`. The wait after
    attempt N is entry N, and the last entry repeats. Each wait varies randomly by up to 10 percent.
  - After `DC_NOTIFY_MAX_ATTEMPTS` attempts (default 7), the delivery is `failed`.
  - `failed` ends that one delivery only. The channel stays on, the card keeps no failure count, and
    the next event is delivered again.
  - 410 Gone is not special. A receiver that wants no more events has the channel turned off on the
    card.
- **Delivery never blocks the owner.** A lifecycle operation only writes its outbox event. A
  receiver that is down or slow cannot delay or fail it.

### Email delivery

A card with the email channel on gets every recorded notice in its contacts' mailboxes. Contracts
never speaks SMTP. The path is **contracts delivery worker -> mail service -> SMTP server**. The
operator chooses the SMTP server for production. The development stack uses a mail catcher.

- **One message per notice.** The same worker sends an `email` delivery. It uses the same lease,
  retry schedule (`DC_NOTIFY_RETRY_SCHEDULE_S`, `DC_NOTIFY_MAX_ATTEMPTS`) and final `failed` state
  as a webhook delivery.
  - The worker posts `{to, subject, text}` to `DC_MAIL_URL` + `/internal/v1/mail/send`, with
    `Authorization: Bearer <mail_api_key>`.
  - `to` is every contact of kind `email` on the card at send time. The recipients see each other's
    addresses, because they are contacts of the same card.
  - `DC_MAIL_TIMEOUT_S` (default 10) bounds one call. The mail service never retries.
- **Configuration.** `DC_MAIL_URL` is the base URL of the mail service on the backend network.
  `mail_api_key` is the key of the `contracts-notifier` service account. The service reads it only
  from the secret file of that name in `/run/secrets`, which the Helm chart fills from the
  contracts Kubernetes Secret. It has no default. The service never logs it, stores it on a notice
  or delivery, or puts it in an error code. Without either value, a delivery fails with
  `mail-not-configured` and is retried. Fixing the configuration then delivers the backlog.
- **Content.**
  - The subject is a fixed template for each notice type. It holds the contract's ODCS ID (control
    characters removed, at most 80 characters), the SemVer and the event. An example is
    `[Contractum] <odcs id> 2.3.0 deprecated (sunset 2027-01-12)`.
  - The body is plain text: card name, contract ID, ODCS ID, version, the event's fields, the notice
    ID and the event time. It carries no document content, no members and nothing about other cards.
  - Every message is checked against the mail service's own request model before sending. So no
    CR or LF can reach a header.
- **Outcome.**
  - A 200 answer with no refused recipient marks the delivery `delivered`.
  - A 200 with some recipients refused permanently is also `delivered`, with `last_error`
    `mail-recipients-refused:<n>`. The accepted recipients never get a second copy.
  - Everything else is a failed attempt, retried like a webhook:

    | Answer | `last_error` |
    |--------|--------------|
    | a 200 with any recipient refused temporarily, such as greylisting or a full mailbox. The accepted recipients may get a second copy | `mail-recipients-deferred` |
    | a 200 with every recipient refused | `mail-recipients-refused` |
    | a 503 `mail-delivery-failed` problem | `mail-<code>`, with the problem's closed `code`, for example `mail-credentials-rejected`. A code outside `dc_core.mail.MAIL_FAILURE_CODES` is never trusted and counts as `mail-http-503` |
    | a 503 `mail-config-unavailable` problem | `mail-config-unavailable` |
    | any other status, for example 401 for a wrong key | `mail-http-<status>` |
    | a timeout | `mail-timeout` |
    | a connection error | `mail-connect-error` |
    | an unreadable answer | `mail-bad-response` |
    | a message the mail service would reject | `mail-invalid-message` |
    | missing configuration | `mail-not-configured` |

  - Contacts and the channel flag are read at send time. A card whose email channel was turned off
    after the notice ends `skipped` (`channel-disabled`). A card with email on but no email contact
    records the notice and ends `skipped` (`no-recipients`).
- **Never blocks the owner.** A mail service that is down costs a retry and nothing else. The
  lifecycle operation that caused the notice has already answered.
