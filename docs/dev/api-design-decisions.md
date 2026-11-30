# API design decisions

This page explains how the Contractum HTTP API is designed and why. Read it before you change a
service. API users need the [API guide](../user/api-guide.md) instead: sign-in, roles, versions,
formats, paging, caching, every problem type and the validation report. The route list is
generated into the [HTTP API reference](../user/reference/http-api.md). The last section,
[Route rules](#route-rules), is a reference list of the permission each route checks.

Pipelines, the Python SDK and the merged OpenAPI document depend on these conventions. Changing
one after routes exist breaks a published contract, so each convention is one-way.

## Public URL scheme

Public routes carry a module prefix: `/api/v1/<module>/...`, where `<module>` is `identity`,
`contracts`, `validation` or `audit`. Each service mounts its real routes under this prefix itself.
The gateway strips no prefix, and no service sets `FastAPI(root_path=...)`. As a result, the services do not
depend on the gateway, and the gateway stays replaceable.

The merged API documentation is the one public path outside a module prefix:
`/api/v1/openapi.json` and `/api/v1/docs/`. The gateway's `api-docs` container serves it, not a
service.

## Errors: problem details

Every error a client sees is `application/problem+json` (RFC 9457), with the type
`urn:dc:problem:<slug>`. This includes the errors the gateway generates itself: unknown route, body
too large, rate limited and upstream failure (see [Gateway-generated errors](#gateway-generated-errors)).
A slug is one-way once shipped. When no route returns a slug any more, the slug stays documented as
retired and is never reused.

The full list of slugs, with status and meaning, is in the
[API guide](../user/api-guide.md#errors-rfc-9457-problem-details).
`tests/repo/test_problem_slugs_documented.py` fails when code raises a slug that the guide does not
list, so add the row there in the same change.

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
- **Stored names stay as they are and never block anything.** Reads return names as stored. A
  write that keeps a legacy name is not checked again, for example a draft save with the
  contract's stored name or a card `PATCH` without a name. Only a new or changed name is checked.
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
- **Not covered:** card contact names and Entra display names (directory data), email template
  subject and body (message text), rule keys and slugs (they have their own patterns).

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
  whole token family, exactly as the body form does (401, one `session.reuse_detected` event).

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
  `/api/v1/identity/` and `/api/v1/contracts/`. As a result, `/api/v1/identity-evil/` matches nothing. A
  catch-all router with priority 1 answers everything else with `404 not-found`. This covers
  `/internal/...`, `/healthz`, `/readyz`, `/.well-known/...`, unknown modules and sanitized
  dot-segment paths. The catch-all's only target is the problem responder, so it can never reach
  an application service.
- **413, 429 and 5xx.** The `gateway-problems` errors middleware sits outside the body limit and the
  rate limiters. It renders the statuses `413`, `429` and `500-599` again through the responder.
  The slugs are `payload-too-large`, `too-many-requests`, `internal-error`, `bad-gateway`,
  `service-unavailable`, `gateway-timeout`, and `gateway-error` for any other status in range.
- **Everything else passes through unchanged.** The middleware does not intercept problems that a
  service renders with its own detail (400, 401, 403, 404, 405, 406, 409, 415, 422).

`tests/e2e/test_gateway.py` proves these consequences for clients:

- The middleware cannot tell whether a 413, 429 or 5xx came from the gateway or from a service. So
  it renders both with a generic `detail`. Upstream headers are dropped, including `Retry-After` on
  a throttled login and the service's `X-Request-ID` response header. A caller that talks to a
  service directly, inside the Compose network, still sees the service's own response.
- Send your own `X-Request-ID`: the responder echoes a well-formed one as `request_id` in the
  problem body. It reflects nothing else from the request.
- For a body above the 2 MiB gateway cap, Traefik answers 413 after reading only part of the body.
  It then resets the connection while the client is still sending. A client that finishes writing
  before it reads may see a connection error instead of the problem. A client that reads while it
  sends gets the 413.
- Gateway-generated `application/problem+json` carries CORS headers, so a browser client that the
  CORS allow-list allows can read it.

**Accepted exception.** No configuration can cover one class of request: requests that are not
valid HTTP or URI syntax. Examples are malformed %-encoding such as `/api/v1/identity/%zz`,
oversized headers, and CONNECT or opaque targets. Traefik refuses them before routing, with its own
empty 400, 431 or 501 (plain text, `Connection: close`). As a result, they are not problem+json. They never
reach a service, and every well-formed request gets problem+json.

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
  - a path outside its service's `/api/v1/<module>/` prefix.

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
strings. As a result, the rendering is equal as data but not byte-faithful, and comments and formatting are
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
  on that route and on the drafts routes, and the list omits it.
- **Accepted exception:** `GET .../grantable-groups` lists the groups owned by ROOT and by the
  Organization of the folder. Any caller who holds `grant:manage` at the folder gets the list. That
  includes a Team admin who has no `group:read` at the owning Organization, whose
  `GET /groups/{id}` is 404 and whose `GET /groups` omits these groups. This is deliberate: the
  grant route accepts any group owned by an ancestor of the folder, and the list is how a grant
  manager finds the groups they may grant. It shows the group ID, the owner folder ID and the name,
  never the members.
- **Capabilities only inform the UI.** `GET /me` and `GET /me/capabilities` tell a client what the
  access check would answer, with the same narrowing, so a UI never keeps a copy of the role
  matrix. The answer is never an authorization. The server checks every write again, and the write
  can still answer 403 or 404, for example after someone revokes a grant.
- **Checks on the parent or at ROOT:** some routes check their permission on the parent
  (`folder:set-block`) or at ROOT (`user:create`, `user:read`), as [Route rules](#route-rules)
  notes. The parent rule can allow a caller who cannot read the target. An example is an
  Organization admin whose grants a Team's own block flag cuts. As a result, `PUT .../block-inheritance`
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

**Block inheritance.** An Organization or Team folder can carry a block flag. A block on folder F
stops the grants held on F's strict ancestors from applying at F or below. Grants made at F or
below keep applying. A Global admin is exempt. The flag affects access grants only: template
visibility and inherited mandatory rules flow through a block. `PUT .../block-inheritance` sets the
flag, and its permission is evaluated on the parent, so the flag never locks out the admin who can
clear it.

**Folder deletion.** Exactly the roles that hold `folder:archive` hold `folder:delete`: the Global
admin. Organization, Project and Team folders can be deleted. ROOT never can: the API answers 422,
and a trigger in the database refuses it.

Only **live** things block a deletion, listed as `blockers` in the `folder-not-empty` problem:

- subfolders, archived ones too;
- contracts that are not soft-deleted, in any lifecycle state, drafts included;
- templates;
- subscriber cards that are not archived;
- rule sets that are **in use**, that is mandatory;
- the local groups, service accounts and Entra registrations the folder owns.

A rule set can only be attached to or pinned by contracts in its own folder or below. Live
contracts and subfolders already block, so once they are gone, no live contract can reference the
folder's rule sets. Pins on soft-deleted contracts go with those contracts.

**Leftovers are purged, not blockers.** The deletion permanently removes these with the folder:

- contracts that were already soft-deleted, with their versions, references, attachments and ended
  pins;
- archived subscriber cards, with their members, notices, webhook secret and ended pins;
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
0017 and validation 0008 is local to the transaction. It applies only to rows of a soft-deleted
contract, to an ended pin of an archived card or deleted contract, and to a folder rule set that is
not mandatory.

**The `notifier` role.** This platform role holds only `mail:send`, `mail:report-status` (the mail
service writes back its last send result) and `settings:seed-webhook-hosts`. Only a Global admin
grants it, at ROOT; no admin below can. Identity's bootstrap gives it to the service account
`contracts-notifier`. The `dcp_` key of that account reaches the contracts delivery worker as the
Docker secret `mail_api_key`. The role cannot read or write a contract, a card or a folder.

**Rule sets and validation.** `dc_auth.roles` registers eight permissions as data:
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
  there and below, and is refused at its parent and at a sibling Organization. As a result, a lower level can
  never edit or weaken a higher level's rule set.
- Mandatory rule sets flow through block flags; a block cuts only access grants.
- Two read permissions for rule impact complete the set. `ruleset:dry-run` is held by the Policy
  Manager and the Global admin, and visible through `ruleset:read`. `governance:drift-read` is held
  by the Policy Manager, the Org admin and the Global admin, and visible through `folder:read`.
  Neither gives any contract content. Impact results carry IDs, counts, rule keys and fixed texts.
  They carry JSON Pointers only where the caller also holds `contract:read`, which a Policy Manager
  never does.

**Audit query.** Two permissions control the audit trail:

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

**Grant ceiling.** An admin may grant and revoke roles only inside their own subtree, at their own
level and below, and never their own admin role. Only a Global admin grants Global roles and Org
admin. The check uses the granter's effective roles at the target folder, block flags included.

- Granting to yourself is refused (`self-grant-forbidden`), also through a group you belong to.
- Adding any member to a group counts as granting every role the group holds, so the actor must be
  within the ceiling for each of them.
- At least one local user must hold Global admin by a direct grant (`last-global-admin`).
- Authorization writes serialize on one advisory lock.

## Rule sets and the publish gate

Policy Managers author versioned, declarative rule sets, and those rule sets gate publishing. No
contract is published while it fails its ODCS schema, an **enforced mandatory** rule or an
attached **error-severity** rule. A mandatory version in warning mode, and warning or info
findings, are reported but never block. This table shows how the pieces fit, and which section
specifies each:

| Piece | Meaning | Where |
|-------|------------|-------|
| Rule sets | A draft plus immutable numbered versions of CEL rules over JSONPath targets, authored at any folder level | [Rule sets](#rule-sets) |
| Mandatory and enforcement | A flag on the set applies it to the folder and everything below. Each version warns for `DC_MANDATORY_WARN_DAYS` (default 14) and then blocks, or blocks at once through `enforce-now`. Any holder of `ruleset:mandate` may move the date either way with `enforce-at`. No level below can override it, and only a Global admin or Global Policy Manager can pause a platform set | [Mandatory rule sets and enforcement](#mandatory-rule-sets-and-enforcement) |
| Runs and reports | One report shape for save, publish and on-demand validation. Every finding names its rule, rule-set version, folder and JSON Pointer, and never quotes the document | [Validation runs and reports](#validation-runs-and-reports) |
| The platform rule set | `odcs-structural`, platform scope, enforced from version 1 | [The platform rule set](#the-platform-rule-set-odcs-structural) |
| On-demand validation | Upload a document to a folder, optionally with extra rule sets to try; nothing is stored | [On-demand validation](#on-demand-validation) |
| The publish gate and pins | Publish runs validation with the caller's own bearer token. A version records the run and the rule-set versions it passed | [Versions and lifecycle](#versions-and-lifecycle): "The publish gate" |
| Attachments | A contract owner attaches extra published sets to one contract. A change during a publish is 409 `rules-changed` | [Versions and lifecycle](#versions-and-lifecycle): "Attached rule sets" |
| Validation on save | Six routes that produce drafts embed the advisory report, and a stored draft can be checked on demand | [Versions and lifecycle](#versions-and-lifecycle): "Validation on save" |

**The platform rule set (`odcs-structural`).** Besides the official ODCS JSON Schema, every run
applies the platform's own structural rules as the rule set `odcs-structural`. It has `platform`
scope (no folder), is mandatory and is enforced from version 1 for every folder. As a result, every report
lists it, and every published version pins it. The API cannot edit it: no folder holds a
permission for it, so every authoring route by ID answers the uniform 404. A change ships as a new
platform version in a migration (see
[The platform rule set](#the-platform-rule-set-odcs-structural)).

**Refused when the check cannot run.** A rule that errors, times out, exceeds its memory or budget,
or cannot be resolved has its own outcome. That outcome blocks wherever a failure would block.
When the validation service cannot answer, publishing answers 503 `validation-unavailable`. A
draft save still succeeds and reports `validation` as `{"status": "unavailable"}`. Publishing
never passes without a verdict.

## Semantic checks and rule impact

Publishing also catches breaking changes and semantic inconsistencies, not only structural errors.
Policy Managers can see a rule's impact before and after it enforces. Nothing here adds an
override: no field, header, setting or role skips the compatibility gate or lowers a mandatory set.
This table shows how the pieces fit, and which section specifies each:

| Piece | Meaning | Where |
|-------|------------|-------|
| Breaking-change classifier | `dc_odcs.diff` (`classifier_version` `odcs-compat-1`) compares two ODCS documents by element name, so reordering is no change. It classifies each change as breaking, warning or info. Descriptions and other free text never enter a change | [Validation runs and reports](#validation-runs-and-reports): "Compatibility and the native findings" |
| The compatibility gate | Every run against the previous published version carries a `compatibility` section. A breaking change without a declared major above the stable major floor is the native blocking finding `semver-breaking-change`, so publish answers 422 `contract-validation-failed`. An unusable baseline is refused in publish mode (`compatibility-unavailable`) | [Validation runs and reports](#validation-runs-and-reports): "Compatibility and the native findings" |
| Baseline under the lock | Contracts sends the baseline, the floor and the link facts scoped to the caller with every run. It checks the baseline again under the publish lock: 409 `baseline-changed` | [Versions and lifecycle](#versions-and-lifecycle): "Publish compatibility" |
| Reference facts and `cel-2` | Before rules run, elements, servers, contract links, people and teams are resolved into the three-state `refs` binding. `cel-2` rules also read `previous` and `changes`. Published `cel-1` versions behave as before | [Validation runs and reports](#validation-runs-and-reports): "Reference facts" |
| Seeded semantic sets | `odcs-consistency` and `odcs-references`: platform scope, mandatory, in the warning period of `DC_MANDATORY_WARN_DAYS` after migration 0006. Set the variable on `validation-migrate` too. A Global Policy Manager can enforce them early | [Mandatory rule sets and enforcement](#mandatory-rule-sets-and-enforcement) |
| Publication status | `odcs-publication`: platform scope, mandatory, with the same warning period as the semantic sets. Version 1 (migration 0009) holds the warning `published-status-active`. Version 2 (migration 0010) adds the error `released-status-active`. Once version 2 is enforced, it refuses a released version (no prerelease part) whose ODCS `status` is not `active`. A prerelease (Preview) publish keeps the warning. Draft saves and validations show neither | [Mandatory rule sets and enforcement](#mandatory-rule-sets-and-enforcement); "The `ctx.operation` binding" |
| Stored report and changelog | `GET .../versions/{ref}/validation-report` returns the report a version was published with. `GET .../contracts/{contract_id}/diff?from=&to=` classifies the changes between any two readable versions or drafts on the fly | [Versions and lifecycle](#versions-and-lifecycle): "Stored validation reports", "Changelog between two versions" |
| Rule impact | `POST /api/v1/contracts/governance/rule-set-dry-runs` answers whether a rule-set version, published or draft, would block the published contracts in scope. `GET /api/v1/contracts/governance/drift?folder_id=` lists the published contracts that fail the rules in force. Both are paged, carry no content and change no state | [Versions and lifecycle](#versions-and-lifecycle): "Rule impact: dry-runs and compliance drift" |
| Breaking-change notices | A card pinned to a version that the new publish breaks also gets `contract.version.breaking_published`, which lists the breaking changes for each pinned version | [Subscriber cards](#subscriber-cards): "Breaking-change notices" |

The journeys `tests/e2e/test_phase6_semantic_journey.py` and
`tests/e2e/test_phase6_rule_impact_journey.py` walk each piece through the gateway.

## Audit trail and the API surface

The platform answers "who changed, read or was refused what, and when", and makes the whole API
discoverable at the gateway. Each part is specified here:

- **Reading the trail:** the notes on `GET /api/v1/audit/events` and
  `GET /api/v1/audit/events/{event_id}` under [Route rules](#route-rules), the audit query
  paragraph in [Roles and inheritance](#roles-and-inheritance), and
  [Audit visibility](#audit-visibility) (visibility, ordering, refusal when scope is unknown).
- **Change events:** one for each business write. A publish that the gate refuses is recorded as
  `contract.version.publish_refused` ("The publish gate" in
  [Versions and lifecycle](#versions-and-lifecycle)).
- **API documentation:** `GET /api/v1/openapi.json` and `/api/v1/docs/` ([Route rules](#route-rules))
  and [OpenAPI documents](#openapi-documents), which explains how each service document is
  generated, merged and checked.
- **Every principal type** can call every operation its grants allow. The types are the JWT of a
  local or Entra user, an Entra service principal, a personal access token (read-only ones on reads) and a
  service-account key. Permissions limited to interactive sessions refuse a personal access token,
  a key or a service principal with 403 `interactive-session-required`.
  `tests/e2e/test_phase7_principal_matrix.py` proves this area by area.

**Denials in the trail.** Identity's access check records denials: category `denial`,
`aggregate_type` `authz`, action `check.denied`, and `before` and `after` null.

- Every permission check whose outcome is not ALLOW is exactly one denial event. The outcomes are:
  - `not_found`: a 404 because the target is not visible;
  - `forbidden`: a 403;
  - `gate_refused`: an inactive, stale or unregistered principal;
  - `interactive_required`: the refusal of a permission limited to interactive sessions.

  Probe checks inside a handler also count. Examples are validation's batch folder facts, the
  source checks of contracts, subscription reads, and the card `folder:read` check of a caller who is not
  a linked member. As a result, one request can record more than one denial. A linked card member without a
  folder role is answered by membership, without the `folder:read` check. As a result, a member's successful
  read of a card, notice or subscription records no denial. A member's refused card write still
  makes the check and records one `folder:read` `not_found` denial.
- A route can derive a refusal from the permissions that its decision returned. That refusal is
  recorded too: before it answers the uniform 404, the service asks the access check for the
  deciding permission at the same folder (`dc_auth.deps.recorded_refusal`). As a result, the row names that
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
  lock, where no identity call is made. As a result, that 404 has no denial row.
- `detail` holds exactly `permission`, `outcome`, `service` (the service that asked) and `route`.
  The route is the route template, for example `/api/v1/contracts/contracts/{contract_id}/drafts`,
  never a raw URL or query string. `aggregate_id` is the target folder ID: `root` for a root
  permission, `none` without a target. `scope_path` is that folder's chain. As a result, the auditors of the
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

**Access events.** Every 200 that returns contract content records one access event:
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

`GET /api/v1/audit/events` answers "who changed, read or was refused what, and when". Its
parameters and errors are under [Route rules](#route-rules). This section explains what a caller
sees.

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
  at ROOT, that is a Global admin and a Global reader. The first kind has an empty `scope_path`, for
  example a personal access token or a probe of an unknown folder. The second has `scope_path`
  `[root]`: users, credentials, sessions, Entra registrations and bootstrap. An Org admin never
  sees them.
- **Block flags cut audit visibility too.** A Global reader does not see the events of a blocked
  Organization or Team, unless it also holds a grant inside it. A Global admin is never cut.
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

## Rule sets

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
are in `dc_rules.checks.FIXTURE_CODES`: a missing pass or fail fixture, too many or too large
fixtures, or a fixture that does not give the declared result. One other problem among them makes the
whole refusal `rule-invalid`: a compile error, a size or scale limit, an empty set or a duplicate
key. In both cases the report is the `check` member of the response, and no version row is
written.

**Draft saves never fail on rule problems.** A draft with a syntax error saves (200) and returns
`check.ok` false. Only a body of the wrong shape is 422, such as unknown fields or a missing `key`.
When the sandbox is saturated, the save still lands and `check` is `{"status": "unavailable"}`.

**Publishing again changes nothing.** When the draft's canonical content hash equals the newest
version's, the draft is not published again. The same version comes back with 200, with no row and
no event. As a result, publishing twice in a row, or retrying after a lost response, is safe. A draft that
changed between the check and the lock makes the publish 412, never a publish of unchecked rules.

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
reports for the folder. As a result, a block-inheritance flag, which cuts access grants only, never stops a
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

**Pausing a platform rule set.** `PUT /folders/{root_folder_id}/platform-rule-sets/{id}/paused`
with `{"paused": true}` makes a platform set **warn only**. A Global admin or Global Policy Manager
may call it, and the folder in the path must be the ROOT folder.

- The set still runs on every save, validation and publish, and its findings still appear. Each
  finding is `mode: "warn"`, `paused: true`, `blocking: false` and `enforce_at: null`, because a
  paused set has no effective date. As a result, it never blocks publishing.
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

**Seeded semantic platform sets start in their warning period.** Migration
`0006_seed_semantic_rule_sets` seeds `odcs-consistency` and `odcs-references` (`cel-2`, mandatory,
platform scope). Their `enforce_at` is the migration time plus `DC_MANDATORY_WARN_DAYS`. As a result, a
contract that breaks one of their rules gets a `warn` finding that does not block, until the
warning period ends. Platform sets hold no folder. As a result, a Global Policy Manager or Global admin
enforces one early with
`POST /api/v1/validation/folders/{root_folder_id}/platform-rule-sets/{rule_set_id}/versions/{n}/enforce-now`,
where the folder in the path must be the ROOT folder. The migration stamps the date. As a result, if you set
`DC_MANDATORY_WARN_DAYS` for the validation service, set it on `validation-migrate` too.

**A released version needs `status: active`.** Migration `0009_seed_publication_rule_set` seeds
`odcs-publication`: `cel-2`, mandatory, platform scope, with the same warning period and
`DC_MANDATORY_WARN_DAYS` rule as the semantic sets.

- **Version 1** has one rule, `published-status-active`, with severity `warning`. It fires only in a
  publish run whose document has an ODCS `status` other than the string `active`: `draft`,
  `proposed`, `deprecated`, absent, or any other type.
- **Version 2** comes from migration `0010_publication_rule_set_v2`. It gets published the way every
  new version of a mandatory set is: `publish_counter` 2, the draft becomes the new content,
  `enforce_at = now() + DC_MANDATORY_WARN_DAYS`, and one `ruleset.version_published` event. It adds
  the rule `released-status-active`, with severity `error`. This rule fails a publish run of a
  released version, that is a SemVer without a prerelease part, whose `status` is not `active`.
  `published-status-active` stays a warning and judges only prerelease publishes, so a Preview may
  keep `draft` or `proposed`.

Both rules read the document's own ODCS `version`. Contracts gates the exact stored bytes and
checks their hash again under the lock. It then publishes the SemVer those bytes declare, or
refuses the publish (`invalid-version`). Only a string shaped like a SemVer prerelease, such as
`1.2.0-rc.1`, counts as a Preview. A missing version, a version that is not a string or any other
version is judged as a release. As a result, the rule refuses when it cannot tell.

The platform never rewrites the author's `status`. The publish run is the only moment to check,
because promote never validates again and a published document is immutable. Until version 2's
`enforce_at`, version 2 is a `warn` entry next to version 1 that does not block. After
`enforce-now` or a past `enforce-at`, version 2 is enforced and version 1 drops out. The error then
blocks (`publishable: false`). A pause at ROOT turns version 2 back into a `warn` entry that does
not block. The messages are fixed text and never quote the document.

**What applies.** For each mandatory set, the enforced version is the newest one whose `enforce_at`
has passed, and it can block. Every newer version whose `enforce_at` is still ahead is reported
too, each as its own `warn` entry that does not block. When no version is enforced yet, that means
every version. As a result, a rollout never skips an intermediate version, and governance never drops while
a new version warns. Once a newer version is enforced, older ones drop out. A deprecated version
stays in while it remains the enforced one or inside its warning window.
`GET /folders/{id}/available-rule-sets` shows `mandatory` and the resolved
`[{version_no, mode, enforce_at}]` entries at that folder.

**Clearing the flag is the audited break-glass, and setting it again never lowers governance.**

- Clearing the flag takes effect at once. It records which version was enforced at that moment
  (`cleared_enforced_version_no`) and sets `enforce_at` to null on every version, in one audited
  write. The `ruleset.mandatory_cleared` event names that version and the versions that were still
  warning.
- Setting the flag again restores that version as enforced at once. Only the versions newer than it
  get a new warning period, and `ruleset.mandatory_set` carries `restored_version_no`. If nothing
  was enforced when the flag was cleared, the set behaves like a set flagged for the first time.
- Setting a flag that is already set changes nothing. As a result, clear then set is the only way to a new
  warning period, and it never weakens what was enforced.

## Validation runs and reports

**The internal run route.** The contracts service asks validation to check one document through
`POST /internal/v1/validation/folders/{folder_id}/runs`. The route exists on the Compose network
only: OpenAPI never lists it, and the gateway does not route it.

- The caller forwards the **end user's own bearer token**. Validation checks `contract:validate` at
  `{folder_id}` itself, through identity's access check.
- The method is POST, so the decision is fresh and never served from the cache, in save mode as
  well as in publish mode.
- The folder's ancestry and context come from the folder facts of the access check, never from the
  body. As a result, a caller cannot weaken governance by sending its own list of ancestors.
- Validation is a pure function of the request. It parses the document bytes again itself and never
  calls the contracts service.
- The service reads the body only after the policy has passed. The body cap is about 2.8 MB: two
  documents, base64 encoded, plus the envelope.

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
- Two optional members request a compatibility check (see "Compatibility and the native findings"):
  - `baseline` is the published version before this one:
    `{"version_id": "...", "semver": "1.0.0", "media_type": "application/yaml", "document_b64": "..."}`.
    `semver` is optional and limited to plain version characters, at most `MAX_VERSION_CHARS`
    characters (255, in `dc_odcs`, shared with contracts). Contracts sends `null` for a longer
    version, and validation derives it from the baseline document. As a result, a long published version
    never refuses a run.
  - `stable_major_floor` is an integer: the highest stable major published so far, or `null`
    while only prereleases exist.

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

**The `ctx.operation` binding.** A `cel-2` rule reads why the run happens as `ctx.operation`. The
value is `"publish"` for the publish gate. A draft save, the draft check route and the public
`POST /folders/{folder_id}/validate` bind `"save"`. The value is the run's mode on the server, never a value
from the caller.

- The batch dry-run and the drift evaluations bind `"publish"`, because they judge stored published
  versions as the gate would.
- A `cel-2` fixture binds its own `ctx.operation`, or `"save"`.
- The rule-set scale probe binds `"publish"`.
- A `cel-1` rule never sees the key, so published `cel-1` versions behave exactly as before.

Guard the key in a rule: `!has(ctx.operation) || ctx.operation != 'publish' || (...)`.

**The report.** Every mode uses one shape. The [API guide](../user/api-guide.md#validation-reports)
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
- a **native** finding (see "Compatibility and the native findings").

Everything else never blocks: warnings, info findings, and any finding of a version in `warn` mode.
An evaluation error follows the same rule as a failure. An error in a rule that would block, blocks,
because a check that cannot run is refused. The same error in a `warn` version is reported and does
not block. Every other rule of the set is still evaluated and counted. `publishable` is
`structural.valid and blocking_count == 0`, so ODCS schema violations make a run unpublishable in
every mode. `blocking_count` and `publishable` are computed before the findings cap.

**Compatibility and the native findings.** Every report carries a `compatibility` section. Only a
report stored before the compatibility check existed lacks it, and such a report still loads. With
a `baseline` in the run request, validation compares the document with it, using the
`dc_odcs.diff` classifier off the event loop. The section lists the changes:

```json
{"compatibility": {
  "status": "compared", "baseline": {"version_id": "...", "semver": "1.0.0"},
  "classifier_version": "odcs-compat-1", "declared_version": "1.1.0",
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
- `before` and `after` are set only for a small allow-list of structural attributes: `logicalType`,
  `physicalType`, `required`, `unique`, `primaryKey`, `primaryKeyPosition`, the length, range and
  size bounds, `enum` and a server's `type`. Strings are cut at 200 characters. Both are `null` for
  everything else, so descriptions, examples, quality SQL and other free text never enter a
  report.
- `declared_version` and `baseline.semver` are shown only when they are plain version characters,
  at most 255 (`MAX_VERSION_CHARS`).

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
under a minor bump does show the native finding in save mode, still with `blocking` true, so an
editor sees what publish will do. Save mode stores nothing. `cel-2` rules in the run read the parsed
baseline as `previous`, and the full classified change list as `changes`, not the list cut at 200.
Without a usable baseline, `previous` is null and `changes` is `[]`. The publish run stored in
`validation_run.report` carries the section like any report.

**Reference facts.** Before any rule runs, validation resolves what the document references into
the `cel-2` `refs` binding. The binding has five maps with string keys: `elements`, `servers`,
`contracts`, `principals` and `teams`. Each key is the reference as written, so two links to the
same contract that differ in text, such as pins of two versions, are two keys.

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

**Attachment resolution.** An explicit attachment must name a rule set that has a published version
and that the platform, the folder or one of its ancestors holds.

- `"latest"` is the newest version that is not deprecated. When every version is deprecated, `"latest"` is
  the newest version, flagged `deprecated_version: true` in its pin.
- An exact version resolves even when deprecated.
- An attached set that is already mandatory at the folder resolves once, as `mandatory`.
- An attachment that cannot be resolved is **never skipped**: an unknown ID, no published version,
  a set held in a sibling branch or below, or a missing exact version. It becomes one blocking
  `error` finding with `error_code` `unresolvable_rule_set` and `rule_key` `*`, and the run is not
  publishable. The answer is the same for an unknown set and a set the caller may not see.

**Order and caps.**

- Rules are evaluated in a fixed order: holder depth (platform first, then ROOT down to the
  folder), rule-set name (ignoring case), then rule key. Each rule runs on its own in the sandbox.
- Findings are ordered by depth, name, rule-set ID, rule key and location, with unresolvable
  attachments first. As a result, the same input gives the same bytes.
- A report lists at most `DC_MAX_FINDINGS` findings (default 200). `findings_total` and
  `findings_truncated` say when findings were cut.
- A rule whose condition references `contract` is capped at `max_matches_with_contract` = 100
  matches; more is `too_many_matches`. Any other rule is capped at `max_matches` = 10,000.
- A saturated sandbox answers 503 `validation-unavailable` with `Retry-After: 1`. A run is never a
  pass.
- A document larger than `DC_MAX_DOCUMENT_BYTES` (default 1048576, measured after base64 decoding)
  is 413 `payload-too-large`.
- The internal run body is capped at twice the base64 size of `DC_MAX_DOCUMENT_BYTES` (document and
  baseline), plus 64 KiB of envelope and room for 200 maximal `ref_facts` entries. As a result, the cap never
  refuses a request that contracts builds.

**Validation's problems never quote the document.** A rejection from the ODCS ingest keeps its
status, slug, title and JSON Pointer. Validation replaces its detail with a fixed text for each
slug, because the library's own detail can echo the submitted value, such as the declared
`apiVersion`:

| Slug | Fixed detail |
|------|--------------|
| `unsupported-odcs-version` | The document's apiVersion is not a supported ODCS version. |
| `malformed-document` | The document is not valid YAML or JSON. |
| `unsupported-media-type` | Use application/yaml or application/json. |
| `payload-too-large` | The document exceeds the size limit. |
| `validation-error` | The document fails the ODCS acceptance check. |

Reports and stored runs hold locations, the authors' static messages and the texts in these tables,
never a document value.

## The platform rule set `odcs-structural`

Every validation report covers the official ODCS JSON Schema plus the platform's structural rules.
The rules ship as the rule set `odcs-structural`. Validation's migration 0005 creates it with the
system actor `system:validation-seed` and its `ruleset.version_published` outbox event.

- Its scope is `platform` (no folder), the set is mandatory, and version 1 is enforced from the moment it
  exists. As a result, every run reports its findings with `rule_set.scope: "platform"`, `folder_id: null`,
  `source: "mandatory"` and `mode: "enforce"`, and pins `odcs-structural` v1. Nobody sets anything
  up.
- `GET /folders/{folder_id}/available-rule-sets` lists it first (depth 0) for any folder the caller
  can read.
- No folder holds a permission for it. As a result, every authoring route by ID answers the uniform 404:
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
  the body. As a result, a caller without the permission never makes the service buffer anything. A Consumer,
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

**Comparing with a previous document (`application/vnd.dc.validate-pair+json`).** The same route
also accepts a JSON envelope with both documents as text. As a result, an author can see the compatibility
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
- With no publish history, the floor comes from the previous document: its major version, or no floor
  when that document is a prerelease.
- A previous document that does not parse is `unavailable` and advisory.
- A plain YAML or JSON upload works as before and reports `compatibility.status` `no-baseline`.
- The route deliberately offers no multipart form. A form would need `python-multipart`, which the
  platform does not ship.

**Ad-hoc rule sets (`rule_set`).** The query parameter `rule_set` adds published rule sets to try,
on top of the folder's mandatory ones. `?rule_set=<id>` adds the newest version, and
`?rule_set=<id>@<version number>` exactly that version, even when deprecated. The parameter can
repeat, up to `DC_MAX_ADHOC_RULE_SETS` (default 10).

- A set resolves with the same visibility and version rules as an explicit attachment: the
  platform's, or the folder's own and its ancestors', with a published version.
- Its findings carry `source` `adhoc`. Its failures of error severity block as if it were attached
  (`publishable` false), and the `pins` list it.
- A set that is already mandatory for the folder resolves once, as `mandatory`.
- A value that is not `<uuid>` or `<uuid>@<n>` (n from 1 to 2147483647), or more values than the
  cap, is 422 `validation-error`. The pointer is like `/query/rule_set/0`, with no echo of the
  value.
- A set that cannot be resolved is **never skipped**. The whole request is 422
  `rule-set-not-attachable` before any rule runs. The detail is "Rule set `<value>` is not a
  published rule set visible at this folder." The detail is the same for an unknown ID, a set of another
  branch, a set without a published version and a missing version. As a result, the answer reveals nothing
  about other branches. A stored attachment on a contract differs: validation reports it as a blocking
  `unresolvable_rule_set` finding.

## Entra and machine identities

Four kinds of principal reach the API. Each has a stable ID that is never an email address or a
user principal name (UPN):

| Kind | Principal ID | How it authenticates |
|------|--------------|----------------------|
| Local user | `local:<uuid>` | Access JWT from identity's local login, or a personal access token |
| Entra user | `entra:<tid>:<oid>` | Entra v2 access token for the API app registration, or a personal access token |
| Entra service principal | `entra:<tid>:<oid>` | Entra v2 app token (client credentials) |
| Service account | `sa:<uuid>` | A service-account key (`Authorization: Bearer dcp_...`) |

**Entra issuer entry.** An Entra tenant is one `DC_AUTH_ISSUERS` entry with `kind: entra` and a
`tenant_id` (a lowercase GUID). A second tenant is a second entry.

- `namespace` is configurable, and `entra` is the convention. The principal ID always starts with
  `entra:`. The namespaces `entra` and `sa` are reserved, so no generic OIDC issuer may mint them.
- Only v2 access tokens are accepted. The required claims are `exp, iss, aud, iat, nbf, sub, oid,
  tid, ver`. Entra tokens carry `uti`, not `jti`.
- A token that fails any check is the generic 401: an ID token without `scp`, a wrong audience, the
  wrong tenant or an expired token.
- The principal type (`user` or `service_principal`) comes from `idtyp` and `scp`. It never comes
  from a `roles` or `groups` claim, which grants nothing.

**Admission.** Registration is admission, not access. An Entra principal is admitted when someone
registered it directly (`POST /entra/users`, `POST /entra/service-principals`), or when the principal is a
transitive member of a registered Entra group (`POST /entra/groups`) of its tenant.

- An Entra principal that is not admitted gets 403 `principal-not-registered` on every public route
  of every service. Both internal access-check routes answer it (`/internal/v1/authz/check`,
  `/internal/v1/authz/accessible-folders`), and so does `RemoteAuthorizer`. The answer is never a 401 and
  never a 404. Only the generic 401 for a bad token and the 503 for a directory outage differ.
- Identity writes no record for a refused principal.
- Registration grants no role. Access comes only from grants to the user, to the registered Entra
  group (`principal_type: entra_group`, the group GUID), to the service principal, or to a local
  group the principal belongs to.
- After admission, identity writes records just in time. Every admitted Entra user gets an
  `entra_users` row (`entra_user.created`). A service principal admitted only through a group gets a
  registration row, owned by the owner of the oldest admitting group. Such a row never admits by
  itself. It lets the principal be named in a grant, or deactivated.

**Graph membership.** Group membership always comes from Microsoft Graph, with one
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

**Personal access tokens.** Send `Authorization: Bearer dcp_...` to any service.

- A signed-in person creates a token with `POST /pats`. Its `expires_at` is mandatory and at most
  `DC_CREDENTIAL_MAX_TTL_DAYS` away (365 by default). The token is shown once and stored as a hash.
- It acts as its owner, with the owner's current access. Identity resolves it on every request,
  with no cache. As a result, a token can neither outlive nor exceed its owner.
- A `read_only` token holds only the read permissions (`dc_auth.roles.READ_PERMISSIONS`), so every
  write is refused.
- `last_used_at` is recorded in memory and flushed in batches.

**Service-account keys.** A service account (`sa:<uuid>`) is owned by ROOT or an Organization. It
holds at most two active keys, so a key can be rotated without downtime: create key 2, move the
pipeline, revoke key 1. A third key is 409 `credential-limit-reached`. The account holds only what
is granted to its `sa:` ID, directly or through a local group. A revoked key stops on its next
request.

**Permissions limited to interactive sessions.** Only a person signed in with a JWT, a local or
Entra user, may manage credentials, memberships, registrations or deactivations. These callers are
refused, whatever roles they hold: a personal access token, a service-account key, and the app
token of an Entra service principal (a JWT, but a machine credential). In
[Route rules](#route-rules), "interactive sign-in only: a PAT or key gets 403" covers the service
principal too.

- The permissions are `pat:manage`, `pat:revoke-any`, `user:create`, `user:deactivate`,
  `grant:manage`, `group:manage`, `entra:manage`, `service-account:create`,
  `service-account:manage`, `service-account:manage-keys` and `service-account:deactivate`.
- `password:rotate` is allowed only for a local principal signed in with an interactive JWT.
- The refusal is 403 `interactive-session-required`. Identity raises it only where the caller could
  otherwise have acted, so an invisible target still gets the 404 of an unknown target.

**Deactivation.** `POST .../deactivate` exists for local users, Entra users, Entra service
principals and service accounts. It runs in one transaction:

- The account turns inactive.
- Every refresh token, personal access token and key it owns is revoked.
- One event records it, with a `revoked` object that lists the ID of every revoked row in full.

The identity gate refuses an inactive principal on every request. As a result, its access token stops on the
next request, without waiting for the directory. Grants and memberships stay in place and do
nothing.

Reactivation restores the account, but never a secret. Revoked tokens and keys stay revoked. The
`sessions_valid_after` cutoff keeps refusing every access token and refresh token issued at or
before the reactivation. As a result, a reactivated Entra user or service principal must present a token
issued after the reactivation. The cutoff only ever narrows access.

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

**The publish gate.** `POST .../drafts/{draft_id}/publish` runs the stored bytes through the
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
`validation-unavailable`**. As a result, does one that answers for different bytes. `Retry-After` is copied
when sent. Publish never passes without a verdict, and the real gate is installed even when
`DC_VALIDATION_URL` is wrong. The settings are:

- `DC_VALIDATION_URL`: default `http://validation:8000`, the Compose network, never the gateway;
- `DC_VALIDATION_PUBLISH_TIMEOUT_S`: 12;
- `DC_VALIDATION_SAVE_TIMEOUT_S`: 3.

**What a version records.** A published version records what validation checked it against, in the
same transaction as the publish: `validation_run_id`, `engine_version`, `schema_sha` and
`pinned_rule_sets`.

- `pinned_rule_sets` is a JSON array of
  `{rule_set_id, name, folder_id, scope, version, source (mandatory|explicit), mode (enforce|warn), dsl_version}`.
  A pin taken while its platform set was paused adds `"paused": true`; otherwise the key is absent.
- The array is ordered like the report: holder depth, rule-set name, rule-set ID, enforce before
  warn, version number.
- Every evaluated version of a mandatory rule set is its own entry. As a result, a version still in its
  warning window is pinned with `mode: warn`.
- A database trigger keeps these four fields immutable after the publish.
  `contract.version_published` carries `validation_run_id` and `pinned_rule_sets` in its `after`.

Consumers see the same four fields in `GET .../versions` and `GET .../versions/{ref}/metadata`
(`contract:read-published`). As a result, a consumer can tell exactly which rule-set versions a version was
validated against. All four are `null` for a version published before the publish gate recorded
them, because nothing filled them in afterwards.

**Validation on save.** Six routes create or save a draft and embed the advisory report in save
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
- A run in save mode is never stored, and a report is never cached. As a result, every save asks validation
  again.

`POST .../contracts/{contract_id}/drafts/{draft_id}/validate` (`contract:read`) validates a stored
draft on demand without changing it. It answers 200 with `draft_id`, `content_sha256`,
`engine_version`, `schema_sha`, `pins` and `report`. A published or unknown draft is 404. An outage
is 503 `validation-unavailable`, because the caller asked for the report explicitly. A Policy
Manager holds `contract:validate` but not `contract:read`. As a result, they can check only their own uploads
through `POST /api/v1/validation/folders/{folder_id}/validate`, never a stored draft.

**Attached rule sets.** A contract owner raises the bar above the mandatory governance by attaching
extra published rule sets to one contract (`PUT .../contracts/{id}/rule-sets/{rule_set_id}`). The
set can come from the contract's folder, any ancestor, ROOT or the platform.

- Validation decides visibility. Before any lock is taken, contracts forwards the caller's own
  bearer token to `GET /api/v1/validation/folders/{folder}/available-rule-sets/{id}`. As a result, a set from
  a sibling branch is exactly as unattachable as an unknown one (422 `rule-set-not-attachable`).
- `version` is `latest`, resolved at every publish to the newest version that is not deprecated, or
  an exact version number that is not deprecated.
- The rows belong to contracts (`contract_ruleset_attachment`), with a snapshot of the name and no
  foreign key to validation. Every attach, change of pin and detach takes the contract lock, bumps
  `attachments_revision` and writes one audit event.
- A rule set that already applies to the folder as mandatory is reported as
  `status: "mandatory"` and never becomes a row. As a result, a contract owner cannot detach or pin away a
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

**Publish compatibility.** A publish compares the draft with the baseline: the highest published
version of the contract by SemVer precedence. Preview, Latest and deprecated versions count;
unpublished versions and drafts never do. Contracts sends validation the bytes of that version,
together with the `stable_major_floor`: the highest major among published versions that are not
prereleases.

- A breaking change needs a declared major above the floor. No override exists: no request field,
  header or role publishes a breaking change without it (422 `contract-validation-failed`, with the
  report finding `semver-breaking-change`).
- A first publish has no baseline and no floor.
- Runs in save mode, a draft save and `POST .../drafts/{draft_id}/validate`, send the same baseline
  and floor. As a result, the report of a saved draft already says which version the publish needs.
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
  already fetched, so no identity call happens under a lock. It does so after it has locked the
  linked contracts and their version rows. A fact that got worse since the first read is the same
  **409 `baseline-changed`**, for example a linked version unpublished or a linked contract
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

**Stored validation reports.** `GET .../versions/{ref}/validation-report` returns the report a
version was published with, to anyone who can fetch that version.

- The route requires `contract:read-published` at the contract's folder. It resolves `ref` with the
  same visibility rules as the fetch. As a result, a Consumer reads the report of a published version, and an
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

**Changelog between two versions.** `GET /contracts/{contract_id}/diff?from=&to=` classifies every
change from `from` to `to`. It uses the same classifier as publish (`dc_odcs.diff`, with
`classifier_version` in the answer) and the same change shape as the `compatibility` section of a
stored report. The diff is computed on the fly and never stored.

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

**Rule impact: dry-runs and compliance drift.** Contracts runs both reports as paged, synchronous
evaluations:

1. It lists the next keyset page of contracts in scope: not deleted, with a Latest version, ordered
   by contract ID.
2. It sends their stored Latest documents to validation's internal batch route, with the caller's
   own bearer token.
3. It answers the page with `next_cursor` (opaque, `null` on the last page) and `total_in_scope`,
   the number of candidates for the whole walk, computed with the same filter.

Walking every `next_cursor` visits each contract exactly once. No snapshot spans pages, and nothing
is stored.

- **Page limits.** A page holds at most `DC_IMPACT_PAGE_SIZE` contracts (default 25),
  `DC_IMPACT_PAGE_MAX_FOLDERS` distinct folders (default 20) and `DC_IMPACT_PAGE_MAX_BYTES` of
  stored documents (default 4 MiB), and always at least one contract. Contracts refuses at startup
  any value above validation's default batch caps (`VALIDATION_BATCH_CAPS` in contracts' settings;
  a repository test pins them to validation's defaults). Contracts cannot read validation's
  settings. As a result, when you lower `DC_MAX_BATCH_ITEMS`, `DC_MAX_BATCH_FOLDERS` or `DC_MAX_BATCH_BYTES`
  on validation, lower the matching `DC_IMPACT_PAGE_*` on contracts too. Otherwise every impact page
  is a 422 there and a 503 here.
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
- **Accepted residual risk.** The verdict for one contract of a rule the caller wrote is still one
  bit of information about a document they may not read. That risk is accepted, and every call is
  audited.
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
  validation's `Retry-After`. These are 503 `validation-unavailable` too: an unreachable or slow
  validation service (`DC_VALIDATION_IMPACT_TIMEOUT_S`, default 30 seconds), an unreadable answer,
  or an answer for other contracts than were sent. An identity outage is 503
  `service-unavailable`.

**Conditional requests.**

- Draft routes use a strong ETag `"r<revision>"`. `PUT`, `DELETE` and `publish` need `If-Match` with
  it, with strong comparison, where `*` matches. Without the header, the answer is 428
  `precondition-required`, before the body is read. A stale or weak tag is 412
  `precondition-failed`.
- Version routes use the strong ETag `"<sha256 of the stored bytes>"`, with a `-json` or `-yaml`
  suffix for a converted rendering. `If-None-Match` uses weak comparison (a list of tags, or `*`),
  and a match is 304 with no body.
- Every version fetch and every 304 carries `ETag`, `Vary: Accept` and
  `Cache-Control: private, no-cache`. A deprecated version's 200, 304 and metadata also carry the
  deprecation headers. A 304 never reveals what authorization or visibility would hide, because the
  conditional check runs after both.
- Through the gateway, 304, 412 and 428 pass unchanged; the gateway renders only 413, 429 and 5xx
  again. The CORS configuration lets a browser send `If-Match` and `If-None-Match` and read `ETag`,
  `Deprecation` and `Sunset`.

**Deprecation headers.** A deprecated version carries two headers:

- `Deprecation: @<unix seconds>` (RFC 9745), the moment of the first deprecation;
- `Sunset: <HTTP-date>` (RFC 8594), 23:59:59 GMT on the sunset date.

The sunset date must be today or later in UTC (422 `invalid-sunset-date`). The file is never edited
and stays fetchable after the sunset date.

**Write routes address a version by SemVer only.** `latest` is an alias for reads only, on the
fetch and metadata routes. Promote, unpublish, republish and deprecate answer 404 for it, and for
any `ref` that is not strict SemVer. The current Latest cannot be unpublished (409
`latest-version-protected`): promote another version first. Republishing an unpublished version
makes it a Preview or an older version, never the Latest.

**Visibility.** Drafts need `contract:read`. Unpublished versions need `contract:publish`. Published
versions need `contract:read-published`, which a Consumer holds. A caller who may read only
published versions gets the 404 of an unknown contract for a contract that has no Latest. As a result, a
contract with drafts only cannot be discovered. Every denial of a contract the caller cannot see is
the same 404 body (see [Deny semantics](#deny-semantics)).

**Soft delete and references.** See [Soft delete](#soft-delete) and
[Contract references (delete guard)](#contract-references-delete-guard). A contract that a
published version of another contract links to cannot be deleted (409 `contract-referenced`).

## Where contracts live

A contract can be created in, and lives in, a folder of any kind: ROOT, Organization, Project or
Team. An archived subtree stays read-only (409 `folder-archived`). `contract:create` is checked at
the target folder like any other permission. As a result, whoever holds the role at that folder or above it
holds the permission, and nothing is added to the role matrix.

**ODCS ID scope.** An ODCS ID is unique inside its scope. Contracts at an Organization, its
Projects and its Teams share that Organization's scope. Contracts directly at ROOT share one ROOT
scope. The same ID may exist in the ROOT scope and in an Organization, or in two Organizations. A
duplicate inside one scope is 409 `duplicate-contract-id`. `organization_id` in the contract
metadata, and in the `contract.created` event, is the Organization ID for any contract at or below
an Organization, and null for a contract directly at ROOT.

**Visibility.** Visibility and permissions follow normal downward inheritance only: a grant at a
folder covers that folder and the folders below it. No rule makes a contract visible to the folders
below it. As a result, a contract at an Organization is invisible (404, no list row) to a principal whose
grants sit only at a Project or Team below it.

## Soft delete

`DELETE /api/v1/contracts/contracts/{contract_id}` marks the contract deleted (`deleted_at` and
`deleted_by`). No contract or version row is removed or rewritten.

- A deleted contract is hidden from everyone. Every route scoped to the contract answers the 404 of
  an unknown contract, byte-identical to an ID that never existed: metadata, document, drafts,
  versions, version metadata and every lifecycle write. The contract appears on no list or search
  result.
- Its ODCS ID stays taken in its Organization, or in the ROOT scope for a contract directly at ROOT.
  As a result, a create with that ID is 409 `duplicate-contract-id`.
- A deleted contract is never the source of a create-from-version (404).
- Deleting a deleted contract is 404.

An Organization admin or a Global admin restores it with
`POST .../contracts/{contract_id}/restore`, and everything is visible again as before. Everyone
else gets the 404 of an unknown contract from restore, editors and Team and Project admins
included. As a result, a deleted contract's existence is never revealed to them.

## Contract references (delete guard)

A contract cannot be deleted while a published version of another contract links to it. ODCS has
no native link from one contract to another. The platform recognizes two forms of link instead. It looks for them in the
`relationships[].to` field (a string or a list of strings) and the `authoritativeDefinitions[].url`
field, at any depth of the document:

- the platform URL of the target: a value that contains `/api/v1/contracts/contracts/<uuid>`,
  optionally followed by `/versions/...`;
- a file reference named after the target's ODCS ID: `<odcs-id>.yaml#...` or `<odcs-id>.yml#...`.
  The name is the last path segment before `#`, without the suffix. A URL prefix is allowed. The ID
  may use letters, digits, `.`, `_`, `-` and `:`, so URN-style IDs work.

**Resolution.** A platform URL names its target by UUID, in every Organization. A file name resolves
to the contract with that ODCS ID in the referrer's own Organization, or in the ROOT scope for a
referrer directly at ROOT, when one exists. ODCS IDs are unique per scope and stay taken after a
delete. Otherwise the file name names every contract with that ODCS ID in any Organization. As a result, an
ambiguous link blocks, rather than leave a dangling reference. Links are stored as text when a
version is published, and resolved when a delete asks. As a result, a contract created after its referrer was
published is still protected.

**What blocks.** Only a *published* version of another contract that is not deleted. Drafts,
unpublished versions, soft-deleted referrers and a contract that links to itself never block. As a result, a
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

**Bringing links back.** Unpublished versions and deleted referrers do not block. As a result, their links
must not come back into force after a target was deleted. Two operations are refused with 409
`contract-referenced`, `deleted_target_count` and a `reasons` entry with the same count:

- republishing an unpublished version whose stored links resolve to a soft-deleted contract, by the
  resolution rule;
- restoring a contract whose published versions have such links.

A deleted contract is never named. Restore the target first (an Organization or Global admin can),
or publish a new version without the link. Both checks run under the referrer's contract lock and
take `FOR KEY SHARE` on every live target. As a result, a concurrent delete of a target is either seen or
refused. A refusal changes nothing and records no event.

**The second blocker.** A card with an active pin on any version of the contract also blocks the
delete. The answer is 409 `contract-pinned`, with a `reasons` entry that names every pinning card (see
[Blocked lifecycle operations](#blocked-lifecycle-operations)). When the contract is both
referenced and pinned, the type stays `contract-referenced`. The top-level `referrers` and
`hidden_referrer_count` stay, and `reasons` lists the reference reason first and the pin reason
second. A blocked delete records no event and notifies no card, because the 409 already names the
cards to the owner. Ended pins never block.

### Blocked lifecycle operations

An unpublish or a delete that cannot go ahead answers one 409 that lists every reason.

- The body keeps the usual problem members and adds `reasons`. This array has a fixed order:
  `latest-version-protected`, `contract-referenced`, then the pin reason (`version-pinned` for an
  unpublish).
- The problem `type` is the slug of the first reason. As a result, a client that knows the single slugs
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
409. Once a publisher removes the pins, with a reason, the same unpublish succeeds.

## Subscriber cards

A subscriber card records what a consuming team depends on. The contracts service enforces every
rule in this section itself, whatever sits in front of it.

- **Ownership.** A card belongs to one folder of any kind: Root, Organization, Project or Team. A
  card at Root has no Organization, so `organization_id` is null in the card index (migration 0018).
  `POST .../folders/{folder_id}/cards` needs `card:create` at that folder. Consumers and Team,
  Project, Organization and Global admins hold it. Team editors and readers do not (403). Names are
  unique per folder among cards that are not archived. They are compared with `lower()` and no
  Unicode normalization (409 `card-name-taken`). An archived card's name can be reused.
- **Visibility.** Anyone who can read the owning folder reads the card. Everyone else gets the same
  404 as for an unknown ID, in status, title, detail and type. The card's creator and the folder's
  admins, who hold `card:manage` there, are its managers. A creator who lost access to the folder is
  no longer a manager.
- **Contacts.** `contacts` is a typed list of at most 20 `{name?, kind, value}`, where `kind` is
  `email`, `url` or `text`. A card may have more than one contact of each kind. Values are stored and returned
  exactly as submitted, with no case folding and no trimming. A rejected contact is 422
  `validation-error` that names the pointer, and the problem body never echoes the value.
- **Outage rule.** The route gate `card:read` works at the principal level, so it asks identity
  before the card is loaded. With identity fully down, every card route answers 503
  `service-unavailable` for every card ID, known or unknown, with identical bodies. When only the
  folder decision fails after the card was loaded, the service answers the uniform 404, never 503
  and never an allow. As a result, an outage cannot reveal which IDs exist. The same holds for the membership
  lookup of a caller whom the folder decision did not allow. Only a caller who already sees the card
  gets 503 for a later identity failure: a folder reader, or a manager who links a member.
- **Members.** A manager links local groups, Entra groups and service accounts with
  `POST .../cards/{card_id}/members`. Identity decides who is linkable, with the grant rules:
  confinement to the Organization, an active account, and Graph confirmation of an Entra group.
  - Some principals read the card even with no role at its folder. They are a principal in a
    linked local group, a transitive member of a linked Entra group, and a linked service account. The folder's
    card list stays closed to them.
  - Members are not managers. They cannot edit, archive or change the members of the card (403
    `forbidden`). As a result, a pipeline key cannot rewire its card.
  - The card lists its members ordered by `member_type`, then `member_id`.
  - Membership changes are audited (`card.member_added`, `card.member_removed`), never for a change
    that changes nothing.
  - Members act through subscribe, move and unsubscribe only.
- **Subscriptions and the parts switched off.** A card pins concrete published versions with
  `POST .../cards/{card_id}/subscriptions`.
  - A card may hold more than one active pin, including pins on different versions of one contract. Pinning a
    version it already pins is a 200 that changes nothing.
  - A pin needs the acting principal's own `contract:read-published` at the contract's folder. As a result, a
    member who cannot read a contract cannot pin it, and the answer is the 404 of an unknown
    contract.
  - Subscribing takes the contract lock that every lifecycle write takes first. As a result, a subscribe
    never races an unpublish or delete.
  - Some extension points exist and are switched off. A subscription's `mode` is `pinned` only, and
    `contract.subscription_policy` is `open` only. CHECK constraints enforce both, and a policy
    other than `open` would answer 403 `forbidden`.
  - "A card grants access to what it pins" is the code constant
    `dc_contracts.subscriptions.CARD_GRANTS_ACCESS`. Its value is `False`, no setting changes it, and no code
    path reads it as a grant. Before anyone turns it on, the contract policy must move off `open`.
- **History and access.** Ending a pin never deletes it. Ended rows keep who started the pin and
  when, which version, and who ended it, when and why (`moved`, `unsubscribed`, `card_archived`).
  The database refuses deletes and every change except ending a row once.
  - Archiving a card ends all its active pins with `card_archived`, in the same unit. The single
    `card.archived` event lists the ID of every ended subscription.
  - A pin records dependency, not access. If the principal who pinned a version later loses read
    access, the pin stays on the card, and that principal's new pins are refused.
  - No fetch is scoped to a card. Members fetch versions only through the version routes, with
    their own access, and no route under `/cards` returns a version or a document.
- **Card notices.** Lifecycle events are recorded on the cards that depend on them. Six event types
  exist, each with its audience:

  | Event type | Audience |
  |------------|----------|
  | `contract.version.published` | every card with an active pin on any version of the contract |
  | `contract.latest.changed` | every card with an active pin on any version of the contract |
  | `contract.version.deprecated` | cards with an active pin on that version |
  | `card.subscription.removed` | the one card whose pin an owner removed. The `card.subscription_removed` event carries it, with the owner's `reason` and `removed_by` in the payload |
  | `contract.version.sunset_approaching` | see "Sunset-approaching notices" |
  | `contract.version.unpublish_blocked` | see [Blocked lifecycle operations](#blocked-lifecycle-operations) |

  - A card with more than one pin on one contract is notified once per event. An archived card is never
    notified.
  - The operation's own audit event carries the audience as `notify_card_ids`: sorted card IDs,
    computed under the contract lock in the same transaction. As a result, a rolled-back operation leaves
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
- **Breaking-change notices.** A publish also records `contract.version.breaking_published`, besides
  `contract.version.published`. It goes to every card whose active pin is on a version
  that has at least one breaking change against the new one.
  - The `contract.version_published` event carries `notify_pins` (`[{card_id, version_id}]`,
    identifiers only, read under the publish locks).
  - The notice consumer compares each distinct pinned version with the new one, outside the publish
    path. It handles at most 25 distinct pinned versions per event, newest first, and
    `truncated_pins` counts the rest. As a result, a breaking publish is never delayed or failed by it.
  - Each card gets one notice (dedupe key `event:<event id>:breaking`). It has one section per
    affected pinned version, in SemVer precedence order: `semver`, `breaking_count`,
    `changes_total`, up to 50 `changes` and a `diff_url`. A change has `code`, a `path` keyed by
    name, `attribute`, and `before` and `after` only for the classifier's allow-list of values. The
    `from` and `to` of `diff_url` are query-encoded, so the `+` of build metadata survives. The
    payload also carries `classifier_version`.
  - It never carries descriptions, examples, quality, queries or custom properties.
  - Email lists at most 50 sanitized lines in all, then `and N more, see <diff URL>`. Webhooks
    carry the payload unchanged.
- **Sunset-approaching notices.** A scheduled job inside the service warns the cards pinned to a
  deprecated version as its sunset nears. Sunset dates are UTC calendar dates.
  - With `d = sunset_date - today` (UTC), a scan picks the smallest configured lead `L` (in days)
    with `d <= L`; the boundary is inclusive. When no lead qualifies, or the sunset has passed,
    nothing is recorded.
  - Each active pin of a card that is not archived gets one `contract.version.sunset_approaching`
    notice per lead (dedupe key `sunset:<subscription_id>:<lead>:<sunset_date>`). As a result, a pin held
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
  - No contract operation needs protection here. As a result, the scheduler records notices directly through
    the same code as the consumer, and writes no outbox event.

## Webhook channel

A card can be told about lifecycle events by webhook. This section covers the channel settings.
[Webhook delivery](#webhook-delivery) covers what a receiver sees.

- **URL rules.** `webhook_url` is accepted only when every one of these holds:
  - It uses `https` (`DC_WEBHOOK_REQUIRE_HTTPS`, default true; a development stack may set it to
    false).
  - It has a host and carries no user information.
  - It has at most 2048 characters, with no whitespace or control characters.
  - Every address its host resolves to is globally routable. As a result, loopback, private, link-local and
    cloud-metadata addresses are refused, and so are the IPv6 forms that carry them (IPv4-mapped,
    6to4, NAT64, Teredo).

  A hostname listed in `DC_WEBHOOK_ALLOWED_PRIVATE_HOSTS` may resolve to private addresses. The
  list is JSON, empty by default and compared in lower case. Use it for a local receiver in
  development. Any failure is 422 `invalid-webhook-url`, and the body never repeats the URL. The
  sender never follows redirects.
- **The secret.** The first time a manager turns on the channel, the service generates a `whsec_`
  secret: base64 of 32 random bytes. It stores the secret encrypted with Fernet, with the key from
  the `webhook_secret_key` Docker secret, and returns it once in that `PATCH` answer. No later
  read, log line or audit event carries it. Audit events carry only `webhook_host` and the
  generation number. Without the key, a webhook cannot be turned on (503 `service-unavailable`),
  and nothing is stored. Turning the channel off keeps the secret. Changing the URL checks the URL
  again and keeps the secret.
- **Rotation and the overlap window.** `POST .../cards/{card_id}/webhook-secret` issues the next
  secret and returns it once, with its `generation` and `previous_valid_until`. The previous secret
  stays stored, encrypted, until `now + DC_WEBHOOK_SECRET_OVERLAP_S` (default 86400 seconds). As a result, a
  receiver can switch without dropping events. Only one previous secret is kept. A card whose URL
  was set but never turned on gets generation 1 and no previous secret. Only managers can rotate,
  and rotation needs an interactive sign-in, like the first secret.
- **Interactive sign-in.** Issuing the first secret is credential management. As a result, the `PATCH` that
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
  - The request is sent outside any transaction, and the result is recorded in another one. As a result, no
    row lock is held across the HTTP call, and a crashed worker's rows come back after the lease.
  - `DC_WEBHOOK_TIMEOUT_S` (default 10) bounds one request, and redirects are not followed.
  - `DC_NOTIFY_WORKER_ENABLED=false` keeps the loop off.
- **Outcome.** A 2xx answer marks the delivery `delivered`. Anything else is a failed attempt.
  - The delivery row, and `GET /cards/{card_id}/notices`, records `attempts`, `last_attempt_at`,
    `last_status` (the HTTP status when there was one) and `last_error`.
  - `last_error` is always a code from a fixed list: `http-<status>`, `timeout`, `connect-error`,
    `tls-error`, `invalid-url`, `ssrf-blocked`, `dns-error`, `no-key`, `internal-error`,
    `channel-disabled` or `card-archived`, never a response body, a URL or a secret.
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
    certificate check use the same hostname (the httpx `sni_hostname` request extension). As a result, a DNS
    answer that changes between the check and the connect cannot redirect the request, and the
    receiver's certificate is still checked against its own name.
  - A hostname in `DC_WEBHOOK_ALLOWED_PRIVATE_HOSTS` skips the address check and connects by name.
    Leave the list empty in production.
  - `contracts/tests/unit/test_webhook_pinning.py` proves the pinning: a certificate for another
    name, or an IP connection without `sni_hostname`, is refused. As a result, no window for DNS rebinding
    remains for hosts outside the allow-list.
  - Redirects are never followed.
- **Retry policy.** A failed attempt is any answer other than 2xx, including 410, or a timeout, a
  connection error or a TLS error. The worker retries it after the wait from `DC_NOTIFY_RETRY_SCHEDULE_S`.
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

- **One message per notice.** The same worker sends an `email` delivery, with the same lease, retry
  schedule (`DC_NOTIFY_RETRY_SCHEDULE_S`, `DC_NOTIFY_MAX_ATTEMPTS`) and final `failed` state as a
  webhook delivery.
  - The worker posts `{to, subject, text}` to `DC_MAIL_URL` + `/internal/v1/mail/send`, with
    `Authorization: Bearer <mail_api_key>`.
  - `to` is every contact of kind `email` on the card at send time. The recipients see each other's
    addresses, because they are contacts of the same card.
  - `DC_MAIL_TIMEOUT_S` (default 10) bounds one call. The mail service never retries.
- **Configuration.** `DC_MAIL_URL` is the base URL of the mail service on the backend network.
  `mail_api_key` is the key of the `contracts-notifier` service account. The service reads it only
  from the Docker secret file of that name. It has no default, and the service never logs it, stores it on a
  notice or delivery, or put in an error code. Without either value, a delivery fails with
  `mail-not-configured` and is retried. As a result, fixing the configuration delivers the backlog.
- **Content.**
  - The subject is a fixed template for each notice type. It holds the contract's ODCS ID (control
    characters removed, at most 80 characters), the SemVer and the event. An example is
    `[Contractum] <odcs id> 2.3.0 deprecated (sunset 2027-01-12)`.
  - The body is plain text: card name, contract ID, ODCS ID, version, the event's fields, the notice
    ID and the event time. It carries no document content, no members and nothing about other cards.
  - Every message is checked against the mail service's own request model before sending. As a result, no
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

## Known exception

A JSON body with broken syntax, on a route with a Pydantic body, returns 422 before authentication
is evaluated. Routes without a Pydantic body authenticate first.

## Route rules

This section is a reference. The [HTTP API reference](../user/reference/http-api.md) is generated
from the code and lists every route, its permission and whether it needs a token. The entries here
add the rules that the generated summaries do not carry: status codes, limits, headers, rules for
interactive sessions and read-only tokens, existence hiding and audit events. A route whose only
rule is its permission is not listed.

Each entry has the same order: the permission (or "Public") first, then the rules. The permission
named first must match the generated reference, and the code decides when they differ.

### Sign-in

- `POST /api/v1/identity/auth/login`
  - Local login (bootstrap secret or password).
  - Public.
  - 403 `sign-in-method-disabled` (before the password is looked at, counting no failure) while a Global admin has turned local sign-in off.
  - With `X-Token-Delivery: cookie` the refresh token arrives as an HttpOnly cookie, see [Browser session cookie](#browser-session-cookie).
- `POST /api/v1/identity/auth/refresh`
  - Rotates the opaque refresh token (from the body or, for a browser, the cookie).
  - Public.
  - 401 `invalid-credentials` for an unknown, expired or reused token, one whose session is older than the session length (`session_max_s`) and when no token is sent.
  - 403 `sign-in-method-disabled` while local sign-in is off.
- `GET /api/v1/identity/auth/policy`
  - Public, with `Cache-Control: no-store`, and holds no secret.
  - Answers `{methods: {local, microsoft}, password_rules: {min_length, require_upper, require_lower, require_digit, require_symbol}}`.
  - `methods` lists the sign-in methods that are on. A stored setting can switch a method off, but
    never on without its capability. The break-glass `DC_SIGNIN_LOCAL_FORCE_ENABLED` forces local
    sign-in on.
  - `password_rules` are the rules a *new* password must meet.
  - The sign-in, rotate-password and change-password screens read it.
- `POST /api/v1/identity/auth/logout`
  - Revokes the refresh token (from the body or the cookie).
  - Public.
  - Always 204.
- `POST /api/v1/identity/auth/password`
  - `password:rotate`.
  - The only call a bootstrap session may make.

### Folders

- `POST /api/v1/identity/folders`
  - `folder:create` on the parent (Organization, Project or Team by depth).
  - `display_name` follows the name rule (see [Names](#names)).
- `GET /api/v1/identity/folders`
  - `folder:list` (principal-level).
  - `?path=acme/payments/ingest` resolves a slug path.
- `GET /api/v1/identity/folders/{folder_id}`
  - `folder:read`.
  - Folders are addressed by UUID.
- `PATCH /api/v1/identity/folders/{folder_id}`
  - `folder:update`.
  - Only `display_name` changes (name rule, see [Names](#names)), slugs are immutable.
- `POST /api/v1/identity/folders/{folder_id}/archive`
  - `folder:archive`.
  - Subtree becomes read-only.
- `POST /api/v1/identity/folders/{folder_id}/unarchive`
  - `folder:unarchive` (Global admin only).
- `DELETE /api/v1/identity/folders/{folder_id}`
  - `folder:delete` (Global admin only, write: a read-only PAT gets 403; a Team admin who can read the folder gets 403, a caller who cannot read it the uniform 404).
  - Deletes a folder when nothing live is inside it, 204 without a body (see "Folder deletion" in [Roles and inheritance](#roles-and-inheritance) in [Roles and inheritance](#roles-and-inheritance)).
  - 422 `validation-error` for ROOT (no remote call is made).
  - 409 `folder-archived` when a folder above the target is archived. An archived target folder
    can still be deleted.
  - 409 `folder-not-empty` with `blockers` `[{kind, count}]` while anything live is inside.
  - 503 `service-unavailable` when contracts or validation cannot answer, nothing deleted.
  - The folder's role grants are removed in the same transaction.
  - Audit `folder.deleted` (the allow-listed folder snapshot plus `slug_path`, `ancestors`, `removed_grants` and `purged`, `after` null).
- `GET /api/v1/identity/folders/{folder_id}/deletion-check`
  - `folder:delete`, the same permission, denials and ROOT 422 as DELETE.
  - 200 `{folder_id, deletable, blockers, purges}`: `blockers` is exactly what DELETE would refuse with, `purges` lists the leftovers that would be permanently removed with the folder (`[{kind, count}]`).
  - 503 `service-unavailable` like DELETE.
  - Writes nothing, no audit event.
- `PUT /api/v1/identity/folders/{folder_id}/block-inheritance`
  - `folder:set-block`, evaluated on the parent folder.
  - Audit `folder.block_set` / `folder.block_cleared`.
  - The body is the full folder, or only `{id, block_inheritance}` when the caller cannot read the folder.
- `GET /api/v1/identity/folders/{folder_id}/effective-access`
  - `folder:read`.
  - The caller's roles and permissions at the folder, `inheritance_blocked`, and `inheritance_blocked_at` (the cutting folder's id, null unless the caller can read that folder).

### Your account and sessions

- `GET /api/v1/identity/me`
  - `me:read`: a principal-level permission that every authenticated principal holds (JWT, PAT and
    key) unless restricted. A restricted bootstrap token is 403 `password-rotation-required`.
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
  - `me:read`.
  - Optional `?folder_id=<uuid>`, one folder; repeats are not supported.
  - With a folder, the access check first checks `folder:read` there. An unknown folder and a folder
    the caller cannot read are the same recorded 404 `not-found`, never a 403.
  - Answers `IdentityMeCapabilitiesOut`:
    - `roles` held at the folder;
    - `permissions`: the folder-evaluated ones the access check would allow. A read-only PAT lists no
      write, and a PAT, key or service principal lists no permission limited to interactive
      sessions;
    - `inheritance_blocked`;
    - `grantable_roles`: the roles the caller could grant there, by the same ceiling and level rules
      as the grant write. The list stays empty unless `grant:manage` survives the narrowing.
  - Without `folder_id`, it answers `folder_id` null, the ROOT roles and the same permissions as
    `global_permissions` of `/me`.
- `PATCH /api/v1/identity/me`
  - `me:update`: a principal-level write, for interactive sign-in only. A PAT or key gets 403
    `interactive-session-required`, a read-only token is refused, and a restricted bootstrap token
    is 403 `password-rotation-required`.
  - Body `{display_name}` only; `extra` fields are 422. The name has 1 to 200 characters under the
    name rule (see [Names](#names)): trimmed, no emoji, control, format or bidirectional characters.
    A bad name is 422 `validation-error` at `/body/display_name`, naming the code point, never
    echoing the value.
  - Local accounts only. An Entra principal or a service account gets 409
    `display-name-managed-externally`, with no write and no event.
  - Answers `IdentityProfileOut` (`principal_id`, `display_name`, `username`, `updated_at`, `email`).
  - One `user.display_name_changed` event per effective change, with before and after from the
    allow-listed user fields, ROOT scope.
  - The current name again is a 200 no-op with no event. The access token's `name` claim keeps the old name until the next refresh (at most the access-token lifetime, about 15 minutes).
  - Nothing on the server or in the UI reads it, the UI reads `/me`.
- `PUT /api/v1/identity/me/email`
  - `me:update`, a principal-level write with the same gate as `PATCH /me`: interactive sign-in only, so a PAT or key gets 403 `interactive-session-required` and a restricted bootstrap token 403 `password-rotation-required`. It asks for no password. The body is `{email}` only: a plain address (at most 254 characters, ASCII, no display name, none of `<>()[],;:"\`) or `null` to clear it. The field is required, and `extra` fields are 422 `validation-error` with the value never echoed. Only local accounts may use it: an Entra principal or a service account gets 409 `email-managed-externally` with no write and no event. Only the caller's own row changes. The address is where the test email of the mail settings goes. The answer is `IdentityProfileOut`. Each effective change writes one `user.updated` event (ROOT scope). Its snapshot carries only the derived `email_set` flag, never the address. The same address again is a 200 no-op with no event.
- `GET /api/v1/identity/me/sessions`
  - `me:read`.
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
  - An Entra or service-account principal gets an empty list. The raw User-Agent is never stored. Not audited.
- `DELETE /api/v1/identity/me/sessions/{session_id}`
  - `me:update`: a principal-level write, for interactive sign-in only. A PAT or key gets 403
    `interactive-session-required`.
  - Signs out one of the caller's sessions, by a family ID from the list. Answers 204 and writes one
    `session.revoked` event: `aggregate_type` `session`, before `{status: active, user_id}`, after
    `{status: revoked, user_id, reason: user_revoked}`, ROOT scope.
  - A session that already ended is 204 with no event.
  - An unknown id, another user's session and an Entra or service-account caller are the same 404 `not-found`. Takes effect at the next refresh: an access token already issued stays valid until it expires (`DC_ACCESS_TOKEN_TTL_S`, 15 minutes by default).
- `POST /api/v1/identity/me/sessions/revoke-others`
  - `me:update`, for interactive sign-in only.
  - Signs out every live session except the one making the request. Answers 200
    `IdentitySessionsRevokedOut` `{revoked}` and writes one `user.sessions_revoked` event:
    `aggregate_type` `user`, before `{active_sessions}`, after
    `{active_sessions, reason: others_revoked, revoked_session_ids}`.
  - Nothing to revoke is 200 `{revoked: 0}` with no event, and so is an Entra principal. A local sign-in whose session cannot be identified (its row predates session tracking) is 409 `current-session-unknown` and nothing changes. Takes effect at the next refresh: an access token already issued stays valid until it expires (`DC_ACCESS_TOKEN_TTL_S`, 15 minutes by default).
- `POST /api/v1/identity/principals/names`
  - `principal:read-names` (principal-level, held by every authenticated non-restricted principal: JWT, PAT and key; a restricted bootstrap token is 403 `password-rotation-required`). Body `IdentityPrincipalNamesIn` `{ids: [string]}`, 1..100 ids of at most 200 characters. Answers 200 `IdentityPrincipalNamesOut` `{items: [{id, display_name}]}` for the ids it knows (a local user, a service account, a just-in-time Entra user or a registered Entra user or service principal), sorted by id.
  - An unknown, malformed or other-namespace id is absent, never an error. Only the display name is returned. 422 `validation-error` for an empty list, more than 100 ids or an over-long id. Reads are not audited.

### Users

- `POST /api/v1/identity/users`
  - `user:create` (evaluated at ROOT).
  - Audit `user.created`.
  - `display_name` follows the name rule (see [Names](#names)).
- `PATCH /api/v1/identity/users/{user_id}`
  - `user:update` (root-evaluated, Global admin only, interactive sign-in only: a PAT or key gets 403 `interactive-session-required`; an Org admin, a Team editor or a user with no grant gets 403). Body `{display_name}` only, validated like `PATCH /me` (the name rule, see [Names](#names); 422 `validation-error`). Answers `IdentityUserOut`. Only local users are addressable: an unknown id and an Entra user's id are 404 `not-found` (an Entra user's name comes from Microsoft). An inactive user may be renamed. One `user.display_name_changed` event per effective change (`updated_by` is the admin).
  - The current name again is a 200 no-op with no event.
- `POST /api/v1/identity/users/{user_id}/deactivate`
  - `user:deactivate` (root-evaluated, Global admin only, interactive sign-in only: a PAT or key gets 403 `interactive-session-required`).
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
  - `user:read` (root-evaluated, Global admin only). The same `IdentitySessionListOut` as `/me/sessions` for a local user (none is ever current). An unknown id or an Entra user's id is 404 `not-found`. Not audited.
- `DELETE /api/v1/identity/users/{user_id}/sessions/{session_id}`
  - `user:deactivate` (Global admin only, interactive sign-in only: a PAT or key gets 403 `interactive-session-required`; the session half of deactivation). 204 and one `session.revoked` event with reason `admin_revoked` (the admin is the actor).
  - An ended session is 204 with no event.
  - An unknown user or session is 404 `not-found`. Takes effect at the next refresh: an access token already issued stays valid until it expires (`DC_ACCESS_TOKEN_TTL_S`, 15 minutes by default).
- `POST /api/v1/identity/users/{user_id}/sessions/revoke-all`
  - `user:deactivate` (Global admin only, interactive sign-in only). Signs out every live session of a local user: 200 `{revoked}` and one `user.sessions_revoked` event (reason `admin_revoked_all`).
  - None live is 200 `{revoked: 0}` with no event.
  - An unknown user is 404. Takes effect at the next refresh: an access token already issued stays valid until it expires (`DC_ACCESS_TOKEN_TTL_S`, 15 minutes by default).
- `POST /api/v1/identity/users/{user_id}/reactivate`
  - `user:deactivate` (root-evaluated, Global admin only, interactive sign-in only).
  - Restores the account and its grants, and writes one `user.reactivated` event.
  - Every revoked refresh token and PAT stays revoked.
  - Every access JWT and refresh token issued at or before the reactivation is refused with 401
    (`users.sessions_valid_after`). The cutoff has whole-second `iat` precision, so repeat a sign-in
    made within the reactivation's own second a second later.
  - The user signs in again and creates new PATs. An unknown user is 404.
  - An already active user is 200 with no event.

### Grants and groups

- `POST /api/v1/identity/folders/{folder_id}/grants`
  - `grant:manage`.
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
  - An out-of-scope service account is 422 `principal-scope-mismatch` for a caller who can read it, otherwise 404.
- `POST /api/v1/identity/groups`
  - `group:create` on the owner (ROOT or an Organization).
  - Audit `group.created`.
  - `name` follows the name rule (see [Names](#names)).
- `PATCH /api/v1/identity/groups/{group_id}`
  - `group:manage`.
  - Audit `group.renamed`.
  - `name` follows the name rule (see [Names](#names)).
- `POST /api/v1/identity/groups/{group_id}/members`
  - `group:manage`, plus the grant ceiling for every role the group holds.
  - Audit `group.member_added`. Body: exactly one of `username` or `principal_id` (`local:<uuid>` of an active user, `entra:<tid>:<oid>` of an active Entra user record, or `sa:<uuid>` of an active service account; anything else 422 `unknown-principal`). `member_type` is `user` or `service_account`. An Organization-owned service account joins only groups owned by that Organization (422 `principal-scope-mismatch`, or 404 for a caller who cannot read the account).
  - A ROOT-owned account may join any group.
- `GET /api/v1/identity/folders/{folder_id}/grantable-groups`
  - `grant:manage`.
  - Groups that may be granted at the folder: the ROOT-owned groups and the folder's Organization's groups, names included (accepted exposure; see [Deny semantics](#deny-semantics)).

### Entra registrations

- `POST /api/v1/identity/entra/groups`
  - `entra:manage` on the owner (ROOT or an Organization).
  - Body `owner_folder_id`, `object_id` and an optional `tenant_id`, required when more than one
    Entra tenant is configured.
  - The directory confirms the GUID in that tenant first. Unknown is 422 `unknown-principal`, and an
    outage is 503.
  - Registration grants nothing.
  - Audit `entra_registration.created`.
- `GET /api/v1/identity/entra/groups`
  - `entra:list` (principal-level).
  - Trimmed to owners where the caller holds `entra:read`.
  - Keyset-paginated in id order.
- `GET /api/v1/identity/entra/groups/{registration_id}/members`
  - `entra:read` on the owner (the gate of the group detail, never weaker). The group's members LIVE from Microsoft Graph (`transitiveMembers`: nested groups are expanded and listed too).
  - Contractum never stores Entra membership.
  - Answers 200 `{items, truncated, total}` with at most 200 items. Each item is
    `{object_id, display_name, secondary, kind, account_enabled, registered, principal_id, record_id}`:
    - `kind` is `user`, `group`, `service_principal` or `other`.
    - `secondary` is the UPN or email, the mail of a group, or the application ID.
    - `account_enabled` is null for a group.
    - `registered` says that a Contractum record for the Entra user or service principal exists.
    - `principal_id` (`entra:<tid>:<oid>`) and `record_id` (the ID of that record, for the link)
      need the right to open the record: `user:read` at ROOT, or `entra:read` at the
      service principal's owner. Otherwise both are null and `registered` is false.
  - `truncated` says there were more than 200, `total` is Graph's count when known. 404 for an unknown or unreadable registration (also a service-principal or user id) and for a group Entra no longer knows.
  - 503 when the directory is unreachable, throttled, refuses the call or Entra is not configured. Cached for 30 seconds, a failure never.
  - Reads are not audited, member names are never logged.
- `DELETE /api/v1/identity/entra/groups/{registration_id}`
  - `entra:manage` on the owner, plus the grant ceiling for every role granted to the group.
  - Ends admission through the group and removes every grant made to its GUID in the same transaction.
  - Audit `entra_registration.deleted` (removed grant count, at most 20 ids).
- `POST /api/v1/identity/entra/users`
  - `user:create` (evaluated at ROOT, Global admin only).
  - Body `object_id`, optional `tenant_id`. The directory confirms the user first.
  - The user's record is created or reused at once, so direct grants can precede the first sign-in.
  - A second registration is 409.
  - Audit `entra_registration.created`.
- `GET /api/v1/identity/entra/users`
  - `user:read` (evaluated at ROOT).
  - Keyset-paginated in id order.
  - `registered_directly` shows whether an active registration exists.
- `POST /api/v1/identity/entra/users/{entra_user_id}/deactivate`
  - `user:deactivate` (evaluated at ROOT, Global admin only, interactive sign-in only: a PAT gets 403 `interactive-session-required`).
  - The Entra user gets 401 on the next request without waiting for the directory and every PAT it owns is revoked. One `entra_user.deactivated` event carries a `revoked` object `{refresh_tokens, refresh_token_ids, credentials, credential_ids}` with the complete PAT row-id list (row ids only; `refresh_tokens` is 0). Reactivation does not restore any PAT. An unknown user is 404.
  - An already inactive user is 200 with no event.
- `POST /api/v1/identity/entra/users/{entra_user_id}/reactivate`
  - `user:deactivate` (ROOT, Global admin, interactive only).
  - One `entra_user.reactivated` event. A reactivated Entra user must present a token issued after the reactivation: a token issued at or before it stays 401 (`sessions_valid_after`). An already active user is 200 with no event.
- `GET /api/v1/identity/entra/directory/search`
  - Searches the Entra directory for the register dialogs.
  - Query `kind` (`user`, `group` or `service_principal`), `q`, and the optional `tenant_id` and
    `owner_folder_id`. `q` has 2 to 100 characters. Quotes, backslashes and control characters are
    stripped. A pasted object ID is an exact lookup, and a service principal also matches its
    application ID.
  - The gate is never weaker than registration. `user` needs `entra:manage` at ROOT plus
    `user:create` (Global admin only).
  - `group` and `service_principal` need `entra:manage` on `owner_folder_id` (ROOT or an Organization, a Project or Team is 422 `owner-not-allowed`, a missing owner 422). Interactive sign-in only (a PAT gets 403 `interactive-session-required`). 200 `{items, truncated}` with at most 20 items `{object_id, tenant_id, display_name, secondary, kind, already_registered}` (`already_registered` is what the matching register call would answer 409 for).
  - 422 for a `q` with fewer than 2 searchable characters.
  - 503 when the directory is unreachable, throttled, refuses the call or Entra is not configured. Reads are not audited.
  - The query is never logged or echoed.
- `POST /api/v1/identity/entra/service-principals`
  - `entra:manage` on the owner (ROOT or an Organization).
  - Body `owner_folder_id`, `object_id`, optional `tenant_id`.
  - Graph-confirmed. A just-in-time row of the same owner becomes a direct registration (audit `entra_registration.updated`), of another owner or already direct is 409.
  - Otherwise audit `entra_registration.created`. Registration grants nothing.
- `GET /api/v1/identity/entra/service-principals`
  - `entra:list` (principal-level).
  - Trimmed to owners where the caller holds `entra:read`.
  - Keyset-paginated.
  - Each row shows `directly_registered`.
- `POST /api/v1/identity/entra/service-principals/{registration_id}/deactivate`
  - `entra:manage` on the owner (interactive sign-in only: a PAT gets 403 `interactive-session-required`).
  - Acts on the registration row, directly registered or just-in-time, of kind `service_principal` (a group row or unknown id is 404). The principal gets 401 on the next request although a registered group still admits it. One `entra_registration.deactivated` event whose `revoked` object `{refresh_tokens, refresh_token_ids, credentials, credential_ids}` is empty (a service principal owns no credentials). An already inactive row is 200 with no event.
- `POST /api/v1/identity/entra/service-principals/{registration_id}/reactivate`
  - `entra:manage` on the owner (interactive only).
  - One `entra_registration.reactivated` event. A reactivated service principal must present an app token issued after the reactivation: a token issued at or before it stays 401 (`sessions_valid_after`). An already active row is 200 with no event.

### Personal access tokens

- `POST /api/v1/identity/pats`
  - `pat:manage` (principal-level).
  - Body `name`, a required `expires_at` with a time zone, and an optional `read_only` (default
    false). `expires_at` must be ahead and at most `DC_CREDENTIAL_MAX_TTL_DAYS` (default 365) away.
  - Only a signed-in person (local or Entra user) may create one.
  - A PAT, a service principal or an API key gets 403. The 201 response carries the `dcp_` token once and never again.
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
  - `name` follows the name rule (see [Names](#names)).
- `GET /api/v1/identity/pats`
  - `pat:list` (principal-level).
  - The caller's own PATs only, keyset-paginated in id order (an empty page when there are none). Each item shows `status` (`active`, `expired` or `revoked`) and `last_used_at`, never the token or its secret. `last_used_at` is recorded in memory and flushed in batches, so it can lag by up to the flush interval (`DC_CREDENTIAL_USAGE_FLUSH_S`, default 60 s). The page also carries `active_count` (the caller's live PATs) and `max_active` (the effective limit), so a screen knows the cap without loading every page.
- `DELETE /api/v1/identity/pats/{credential_id}`
  - `pat:manage` (principal-level).
  - Revokes one of the caller's own PATs, effective on the next request.
  - Another owner's or an unknown id is 404, an already revoked one is 204 with no new event.
  - Audit `credential.revoked`.
- `GET /api/v1/identity/admin/pats`
  - `pat:read-all` (root-evaluated, Global admin only; a denial is 403, also for an Org admin).
  - Every user's PATs, keyset-paginated in id order, optional `owner` (a `local:` or `entra:` principal id) and `status` (`active`, `expired`, `revoked`) filters. Each item shows `owner_principal_id`, `name`, `read_only`, `expires_at`, `created_at`, `revoked_at`, `last_used_at` and `status`, and never a token, secret, public id or hash. A read, so a Global admin's PAT may list too.
- `DELETE /api/v1/identity/admin/pats/{credential_id}`
  - `pat:revoke-any` (root-evaluated, Global admin only, interactive sign-in only: a PAT or key gets 403 `interactive-session-required`).
  - Revokes any user's PAT, effective on the next request.
  - An unknown id is 404, an already revoked one is 204 with no new event.
  - Audit `credential.revoked` with the admin as actor.

### Platform settings

- `GET /api/v1/identity/settings`
  - `settings:read`, a ROOT permission: only a Global admin. Every other caller is 403, a Global
    reader and an Org admin included.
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
  - `settings:write` (ROOT permission, Global admin only, interactive sign-in only: a PAT or key gets 403 `interactive-session-required`). Body is the section's full overrides object (an omitted field resets to its default; unknown fields are 422 with a JSON Pointer). `If-Match` with the section ETag is required (428 without, 412 when stale). Unknown section 404 `settings-section-not-found`.
  - 422 `validation-error` or `owner-not-allowed` for a tenant that is not configured or an owner that is not ROOT or a non-archived Organization. One audited `settings.updated` event per effective change (`before` and `after` are `{"<section>": {<stored overrides>}}`, ROOT scope).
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
  - A deployment with no notifier key cannot read the list and allows no webhook host. The seed route is internal and not in the public path table. Saving `security` runs the sign-in lockout rules: both methods off is 422 `signin-lockout-risk`.
  - These changes are 409 `signin-lockout-risk`, with no event:
    - switching off the method the acting admin is signed in with;
    - turning local off without a configured Entra issuer and an active Entra Global admin;
    - turning Microsoft off without an active local Global admin.
- `PUT /api/v1/identity/settings/mail`
  - `settings:write` (ROOT permission, Global admin only, interactive sign-in only: a PAT or key gets 403 `interactive-session-required`). The router sits before `/settings/{section}`, so the generic route never sees this path. Body `{values, secrets?, current_password?, step_up_grant?}`. `values` is the mail section: `provider` is `smtp`, `graph` or `null`, with the matching `smtp` or `graph` object. `secrets` holds the write-only `smtp_password` and `graph_client_secret`, at most 256 UTF-8 bytes each. A longer or empty one is 422 with a fixed message and the value is never echoed. `current_password` is the acting local admin's own password and `step_up_grant` the single-use grant of an Entra admin's fresh Microsoft sign-in. `If-Match` with the mail ETag `"mail-r<revision>"` is required (428 without, 412 when stale). The checks run in a fixed order under the settings lock. First `If-Match`. Then what the mail service reports about itself. When it cannot be asked the save is 503 `service-unavailable`, so a save never goes ahead blind. While Helm manages mail the save is 409 `settings-managed-by-helm`. Mailpit evaluation still accepts a save. Then the values. Then the secret rules. Then, for SMTP, a changed host or port is checked with the rules of `dc_core.mail`. These are `smtp_port_allowed`, `smtp_host_allowed`, a fresh `getaddrinfo` and `denied_address` on every answer. An IP literal is judged by its own address. The allow-lists come from the mail service's About, and the lookup is bound to 5 seconds. A refusal is 422 `validation-error` at `/body/values/smtp/port` ("This port is not allowed.") or `/body/values/smtp/host` ("This host could not be used."), the same text for every cause and never the host or an address. An unchanged host or port is not checked again, and a Graph save is not resolved. A change of provider, SMTP host, port, encryption or user name, or of Graph tenant, client id or mailbox, needs that provider's secret in the same request. The same holds for a provider with no stored secret. Without it the save is 422 `mail-secret-required` with the pointer of the missing slot. A stored secret is never kept for a new destination. A secret for the other provider is 422 too. Then the key that seals the secret: 503 `secret-store-unavailable` when the key is missing or the mail service cannot open it. Last the step-up. A destination change or any entered secret needs a confirmation. A local admin sends their own password. A missing one is 403 `step-up-required`. A wrong one is 403 `step-up-invalid` and counts on the same sign-in lockout as a login. A locked account is 429 `too-many-attempts` before any hashing. An Entra admin sends `step_up_grant`: none is 403 `step-up-required`, and a grant that is unknown, used, expired, of another principal or not a grant is 403 `step-up-invalid`. The grant is spent by one atomic update inside the save's own transaction, so a refused or rolled-back save leaves it usable. An account with neither path gets 403 `step-up-unavailable`. None of these is a 401, so the UI keeps its session. A change to the Graph secret expiry date alone needs neither a secret nor a password. Saving one provider removes the other provider's sealed secret and keeps its non-secret fields. The same values again is a 200 with no write and no event, while entering a secret again always bumps its generation. One effective save writes one `settings.updated` event (audit target `mail`, ROOT scope). `before` and `after` hold the non-secret values and, per secret, `{set, generation}`. `after.mail_secret_changes` names each changed secret as `set`, `replaced` or `cleared`, never a value, hash or fragment. The answer is the mail section as `IdentitySettingsSectionOut` (values and write-only state) with the new `ETag`. The generic `PUT /settings/{section}` and the settings import cannot change where mail goes.
- `POST /api/v1/identity/settings/mail/step-up/start` and `POST /api/v1/identity/settings/mail/step-up`: `settings:write`, the same gate as the save, for an Entra admin only (a local admin gets 403 `step-up-unavailable`, a PAT or key 403 `interactive-session-required`). `start` answers `{nonce, expires_at}`: a `secrets.token_urlsafe(32)` nonce valid 5 minutes, bound to the principal and the purpose `mail-settings`, at most five open per admin. The second call takes `{id_token}` (at most 8192 characters, a longer one is 422) and checks it before it answers `{grant, expires_at}` (valid 10 minutes, single use). The check allows `RS256` only and takes the key from the Entra issuer entry through the verifier's async key cache. It requires the entry's `iss`, an `aud` from `DC_MAIL_STEP_UP_AUDIENCES` (the chart renders it from `ui.entra.clientId`) or the entry's audiences, and the claims `exp`, `iat`, `nonce`, `oid` and `tid`. Then `tid` and `oid` must equal the caller's. A token with `scp` is an access token and is refused. The nonce is spent in its own transaction by the first verified token that names it, so a later refusal cannot be retried with it. `auth_time` is mandatory: missing is 403 `step-up-unavailable`, older than `DC_MAIL_STEP_UP_MAX_AUTH_AGE_S` (300, 60 to 900) or later than the clock is 403 `step-up-invalid`. Every other failure is 403 `step-up-invalid`, never 401; only a Microsoft key outage is 503 `service-unavailable`. Table `mail_step_up` stores only SHA-256 digests; no token reaches a log, an event or an error body. The request field `step_up_grant` of the save carries the grant.
- `DELETE /api/v1/identity/settings/mail`
  - `settings:write` (same gate as the save), `If-Match` required. Returns mail to the Helm default: clears the stored values and both sealed secrets. It needs no confirmation, works under Helm management and when the mail service cannot be asked. Writes one `settings.updated` event that lists each removed secret as `cleared`.
  - Resetting a section that holds nothing is a 200 with no write and no event. Answers the mail section and its `ETag`.
- `GET /internal/v1/settings/mail`
  - `mail:send` (the mail service's own permission). The active provider's destination and its sealed secret envelope (`{v, kid, ct}`), never a plaintext secret, with the ETag `"mail-r<revision>"`.
  - A matching `If-None-Match` is 304. It reads the database directly, so a save is seen by the next pull on any identity replica. Not routed by the gateway.
- `POST /api/v1/identity/settings/mail/test`
  - `settings:write`, the same gate as the save: only a Global admin, with an interactive sign-in.
    A PAT or key gets 403 `interactive-session-required`.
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
  - `mail:report-status` (a ROOT write held by the `notifier` role and the Global admin, not interactive-only), internal and never routed by the gateway. The body is `MailStatusIn{outcome}` with a `MailOutcome` value (an unknown value or an extra field is 422), and the answer is 204. It writes `last_send_outcome` and the database time to `mail_status`, at most once per outcome change, or once a minute for the same outcome, in one identity process. It records status, not a change, so it writes no audit event.
- `GET /api/v1/identity/settings/public`
  - `settings:read-public`, a principal-level read: any signed-in principal that is not restricted.
  - Answers the active announcement banner (`null` outside its window), and the Entra default tenant
    and owner that fill in the Register dialogs.
  - It also answers the effective `default_odcs_api_version`, `require_lifecycle_reason`,
    `credential_max_ttl_days` and `password_rules`. Each is the stored value, or else the owning
    service's environment default as last reported, or else the built-in one.
  - `Cache-Control: private, max-age=30`.
- `GET /api/v1/identity/settings/export`
  - `settings:read`. A versioned download `contractum-settings-<UTC date>.json`: `{format: "contractum-settings", format_version: 1, exported_at, sections}` with the stored overrides of every section only (no secret, no view-only data; the `mail` section is values only).
- `POST /api/v1/identity/settings/import`
  - `settings:write`. Body is an export file (capped at 256 KiB, parsed with the depth-capped loader; 413 over the cap). `?dry_run=true` (the default) answers the field-level diff `{dry_run, changes[{section, field, before, after}], etag}` and writes nothing.
  - `dry_run=false` needs `If-Match` with the combined ETag: 428 without it, 412 when stale. It runs
    in one transaction and writes one `settings.imported` event (`aggregate_id` `import`).
  - An unknown format, version, section or field is 422 `settings-import-invalid` with a JSON
    Pointer. A section missing from the file stays unchanged.
  - A `mail` section cannot say where mail goes. The import is 422 `settings-import-invalid` at the
    field's pointer, also on a dry run, when a field differs from the saved setup. The fields are the provider,
    the SMTP host, port, encryption and user name, and the Graph tenant, client ID and mailbox. An example
    pointer is `/sections/mail/smtp/host`.
  - Of the mail setup, import can change only the expiry date of the Graph client secret, and an
    import never touches a secret.
  - A `security` section runs the same lockout rules as the PUT, with the importing admin as the
    actor, also on a dry run. Both methods off is 422 `settings-import-invalid`; the other lockout
    cases are 409 `signin-lockout-risk`.
- `GET /api/v1/identity/settings/entra/overview`
  - `settings:read`. View only.
  - Answers the configured Entra tenants (issuer, audiences), and whether the Graph client and its
    secret file are configured, never the content.
  - It also answers the client secret expiry
    `{status: known|unknown|not-configured, expires_at, days_left, reason}`, read from Graph
    (`endDateTime` only). The value is cached for 10 minutes, or 60 seconds after a failure.
  - Never returns a secret or a credential hint.
- `POST /api/v1/identity/settings/entra/test`
  - `settings:write` (interactive). Requests a Graph token and one Graph call.
  - Answers `{result, tenant_id, checked_at}` with `result` one of `ok`, `not-configured`, `token-refused`, `graph-forbidden`, `graph-throttled`, `graph-unreachable`, `graph-error`. At most 6 per minute per principal (429 `too-many-attempts` with `Retry-After`). Not audited (it changes no state).
- `GET /api/v1/identity/settings/about`
  - `settings:read`.
  - Answers the version, commit, build time, database state and migration head of identity,
    contracts, validation, audit and mail.
  - Identity asks the other services in parallel, with the caller's own bearer token and 3 seconds
    each. A failure reads `status: "unreachable"`.
- `POST /api/v1/identity/settings/notifications/preview`
  - `settings:read` (Global admin only).
  - Body `{event_type, subject?, body?}`. `event_type` is one of the seven notice types or
    `generic`. An omitted `subject` or `body` previews the default.
  - Renders the template with the shared safe renderer over a fixed sample, and answers
    `{subject, body}`. The sample has the ODCS ID `orders`, the SemVer `1.2.0` and the card
    "Analytics team". It adds a sunset 30 days ahead, two detail lines and, for the breaking type, a
    two-line breaking block.
  - An invalid template is 422 `validation-error` with the pointer `/subject` or `/body`.
  - 422 for an unknown `event_type` or extra field. Not audited (it changes no state).
- `POST /api/v1/contracts/settings/test-email`
  - `settings:write`, a ROOT permission for the Global admin only, with an interactive sign-in. A PAT
    or key gets 403 `interactive-session-required`, and any other caller 403.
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
    `aggregate_type` `platform_settings`, `aggregate_id` `notifications`, and an empty scope, so only
    ROOT sees it. Its `after` is `{recipient_domain, outcome, error_code}`.
  - The full address is never stored, logged or audited.

### Service accounts

- `POST /api/v1/identity/service-accounts`
  - `service-account:create` on the owner (ROOT or an Organization; Global admin or the Organization's admin; interactive sign-in only: a PAT or key gets 403 `interactive-session-required`).
  - Body `owner_folder_id`, `name` (1 to 100 characters). The principal id is `sa:<uuid>` (`principal_id` in the response). A Project or Team owner is 422 `owner-not-allowed`, another Organization is 404, the same name (case-insensitive) twice under one owner is 409 `conflict`.
  - Audit `service_account.created`.
  - `name` follows the name rule (see [Names](#names)).
- `GET /api/v1/identity/service-accounts`
  - `service-account:list` (principal-level).
  - Trimmed to owners where the caller holds `service-account:read`.
  - Keyset-paginated in id order, optional `owner_folder_id` filter.
  - An empty page when the caller can read none.
- `GET /api/v1/identity/service-accounts/{service_account_id}`
  - `service-account:read` on the owner.
  - An unknown id and an unreadable one are the same 404.
- `PATCH /api/v1/identity/service-accounts/{service_account_id}`
  - `service-account:manage` on the owner (interactive sign-in only).
  - Body `name` only.
  - Audit `service_account.renamed` (no event when unchanged).
  - `name` follows the name rule (see [Names](#names)).
- `POST /api/v1/identity/service-accounts/{service_account_id}/keys`
  - `service-account:manage-keys` on the owner (interactive sign-in only).
  - Body `name` and a required `expires_at` with a time zone. It must be ahead and at most
    `DC_CREDENTIAL_MAX_TTL_DAYS` away (422 `expiry-out-of-range`).
  - An account holds at most two active (unrevoked, unexpired) keys, also under concurrent requests.
    A third is 409 `credential-limit-reached`.
  - When the effective `max_active_tokens` is below two, an account at that limit gets 409 `token-limit-reached` (`limit`, `active_count`) instead.
  - A deactivated account is 409 `conflict`. The 201 response carries the `dcp_` token once.
  - Audit `credential.created` (no token, secret, hash or public id). The key is accepted as `Authorization: Bearer dcp_...` on every service as principal `sa:<uuid>` and holds only what grants to that id (directly or through a local group) allow.
  - `name` follows the name rule (see [Names](#names)).
- `GET /api/v1/identity/service-accounts/{service_account_id}/keys`
  - `service-account:read` on the owner.
  - Answers both keys with `status` (`active`, `expired`, `revoked`), `expiring_soon` and the
    batched `last_used_at`. So an owner sees which key a pipeline still uses before revoking the
    other.
  - `expiring_soon` means active and expiring within `DC_CREDENTIAL_EXPIRY_WARNING_DAYS` (default
    14). `last_used_at` can lag by `DC_CREDENTIAL_USAGE_FLUSH_S`.
  - Never the token, public id, secret or hash.
- `DELETE /api/v1/identity/service-accounts/{service_account_id}/keys/{key_id}`
  - `service-account:manage-keys` on the owner (interactive sign-in only).
  - Revokes one key, effective on its next request.
  - A key of another account or an unknown id is 404, an already revoked one is 204 with no new event.
  - Audit `credential.revoked`.
- `POST /api/v1/identity/service-accounts/{service_account_id}/deactivate`
  - `service-account:deactivate` on the owner: a Global admin, or the Org admin of an account owned
    by an Organization. Interactive sign-in only: a PAT or key gets 403
    `interactive-session-required`. An unreadable or unknown account is 404.
  - One transaction turns the account inactive and revokes every key it owns, so each key gets 401
    on the next request.
  - The one `service_account.deactivated` event carries a `revoked` object
    `{refresh_tokens, refresh_token_ids, credentials, credential_ids}`. It lists every revoked key
    row ID in ID order. `refresh_tokens` is 0, and it never holds a public ID, secret or hash.
  - An already inactive account is 200 with no event.
  - Creating a key on an inactive account is 409.
- `POST /api/v1/identity/service-accounts/{service_account_id}/reactivate`
  - `service-account:deactivate` on the owner (interactive only).
  - One `service_account.reactivated` event. Revoked keys stay revoked: new keys must be created after reactivation. An already active account is 200 with no event.

### Contracts

- `POST /api/v1/contracts/folders/{folder_id}/contracts`
  - `contract:create` at the target folder: any kind (ROOT, Organization, Project or Team), not
    archived.
  - The document's top-level `name` follows the name rule (see [Names](#names)), 422 `validation-error` at `/name`.
- `POST /api/v1/contracts/folders/{folder_id}/contracts/from-template`
  - `contract:create`.
  - JSON body `template_id`, `template_version`, `odcs_id` (1 to 255 characters), `overrides`.
  - The document's top-level `name` follows the name rule (see [Names](#names)).
- `POST /api/v1/contracts/folders/{folder_id}/contracts/starter`
  - `contract:create`.
  - JSON body `odcs_id` (1 to 255 characters, `dc_odcs.MAX_ODCS_ID_LENGTH`), `name`, optional `notation` (`odcs`).
  - A server-generated ODCS starter (`apiVersion` v3.2.0, version `0.1.0`, status `draft`).
  - `name` follows the name rule (see [Names](#names)).
- `POST /api/v1/contracts/folders/{folder_id}/contracts/from-version`
  - `contract:create` at the target folder: any kind (ROOT, Organization, Project or Team), not
    archived.
  - JSON body `source_contract_id`, exactly one of `source_version` (SemVer) or `source_draft_id`, and `odcs_id`.
  - The source needs `contract:read-published` (published versions), `contract:publish` (unpublished versions) or `contract:read` (drafts) at its folder, else the unknown-contract 404. Content is copied with only the top-level `id` replaced, never linked.
  - The origin (`origin.contract_id`, `origin.version_id`) is recorded.
  - One access event on the source contract, scoped to the source folder.
  - `odcs_id` is 1 to 255 characters.
  - The copied document's top-level `name` follows the name rule (see [Names](#names)).
- `GET /api/v1/contracts/contracts`
  - `contract:list` (principal-level).
  - List / search, keyset-paginated.
  - Three scopes decide the rows: `contract:read-metadata`, `contract:read` and
    `contract:read-published`.
  - A caller who holds only `contract:read-published`, such as a Consumer, sees a contract only once
    it has a Latest. Every field, and every `q`, `name`, `status`, `domain` and `tags` match, then
    comes from the Latest, never from a newer draft.
  - 503 `service-unavailable` when identity cannot answer a scope (never an unfiltered page).
  - The `odcs_id` filter is at most 255 characters.
- `GET /api/v1/contracts/contracts/{contract_id}`
  - `contract:view` (held by every role that can see contracts, so a denied view is always 404).
  - Metadata as JSON, content fields redacted for a `contract:read-metadata` holder without `contract:read`.
  - A caller who holds only `contract:read-published` gets the Latest with content visible, and the unknown-contract 404 for a contract that has no Latest.
  - `latest_version` (`version_id`, `semver`) is null before the first publish.
  - `version` and the content fields describe the head row. Once a Latest exists, the head row is
    the Latest for every caller; before that, the newest draft. Read newer drafts through the
    drafts routes.
- `DELETE /api/v1/contracts/contracts/{contract_id}`
  - `contract:delete` (visible via `contract:read`: a Team reader gets 403, a Consumer, a Policy Manager and anyone who cannot read the contract the unknown-contract 404; editors and admins hold it).
  - Soft delete, 204 without a body (see [Soft delete](#soft-delete) below).
  - An already deleted contract is the unknown-contract 404.
  - A contract with drafts only can be deleted.
  - 409 `folder-archived` in an archived subtree.
  - 409 `contract-referenced` while another contract's published version links to it (see [Contract references (delete guard)](#contract-references-delete-guard)).
  - 409 `contract-pinned` while any card has an active pin on any of its versions (`reasons` array naming every pinning card; no notice and no event).
  - Audit `contract.deleted` (metadata only).
- `POST /api/v1/contracts/contracts/{contract_id}/restore`
  - `contract:restore` (held by Organization admins and Global admins only, and its own visibility: an editor, Team admin, Project admin, anyone else and an unknown id get the same unknown-contract 404).
  - Restores a soft-deleted contract (see [Soft delete](#soft-delete) below).
  - 200 with the contract metadata.
  - Restoring a contract that is not deleted is a 200 no-op without an event.
  - 409 `folder-archived` in an archived subtree.
  - 409 `contract-referenced` when a published version of the contract links to a soft-deleted contract (`deleted_target_count`, never named; restore the target first).
  - Audit `contract.restored` (metadata only).
- `GET /api/v1/contracts/contracts/{contract_id}/document`
  - `contract:read`.
  - Original bytes by default, `Accept` converts.

### Drafts

- `GET /api/v1/contracts/contracts/{contract_id}/drafts`
  - `contract:read`.
  - The contract's drafts with declared version, revision and ETag.
  - Drafts are never shown to `contract:read-published`-only callers.
- `GET /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}`
  - `contract:read`.
  - Draft metadata, `ETag` header.
  - Never shown to `contract:read-published`-only callers.
- `GET /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/document`
  - `contract:read`.
  - The exact draft bytes (`Accept` converts, with a `-json`/`-yaml` ETag), `Cache-Control: private, no-cache`.
  - Never shown to `contract:read-published`-only callers.
- `POST /api/v1/contracts/contracts/{contract_id}/drafts`
  - `contract:update`.
  - JSON body `from_version` (a semver of a published or unpublished version) or `from_draft_id` (a draft of the contract), exactly one, plus `bump` (`major`, `minor` default, `patch`, `none`).
  - 201 with the draft (revision 1, `base_version_id` the source id), the structural report and the advisory `validation` report, `Location` the new draft, `ETag` `"r1"`.
  - The copy keeps the source bytes and media type, with only the top-level `version` token
    changed. `none` copies the bytes verbatim. A source `version` that is not valid SemVer is copied
    unchanged.
  - 409 `draft-limit-reached` at `DC_MAX_DRAFTS_PER_CONTRACT` (default 25).
  - Audit `contract.draft_created`.
- `PUT /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}`
  - `contract:update`.
  - Body is the raw document.
  - `If-Match` with the draft's strong ETag (`"r<revision>"`) is required (428 without, 412 when stale or weak, `*` matches), the document id must stay the contract's ODCS id.
  - The response carries the structural report and the advisory `validation` report (see "Validation on save").
  - Audit `contract.draft_updated`.
- `DELETE /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}`
  - `contract:update`.
  - Discards a draft.
  - `If-Match` with the draft's strong ETag is required (428 without, 412 when stale or weak).
  - 204 without a body.
  - 409 `draft-already-published` for a published id and 409 `last-draft-protected` for the only row of a never-published contract.
  - Audit `contract.draft_deleted`.
- `POST /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/validate`
  - `contract:read` (a Policy Manager without a contract role gets the same 404 or 403 as for any unreadable draft).
  - Validates the stored bytes and the contract's attachments in save mode without changing the draft or storing a run, see "Validation on save".
  - 200 `draft_id`, `content_sha256`, `engine_version`, `schema_sha`, `pins`, `report`.
  - 404 for a published or unknown draft.
  - 503 `validation-unavailable` when validation cannot answer.
- `POST /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/publish`
  - `contract:publish`.
  - `If-Match` with the draft's strong ETag is required (428 without, 412 when stale).
  - The stored bytes first go through the publish gate (validation; see "The publish gate" in
    [Versions and lifecycle](#versions-and-lifecycle)). A refusal is 422
    `contract-validation-failed` with the report and `run_id`, audited as
    `contract.version.publish_refused`. When validation cannot answer, the answer is 503
    `validation-unavailable`.
  - The draft is published in place and the first publish becomes the Latest.
  - 201 body `version_id` (the draft id), `contract_id`, `semver` (the document's own `version`), `status` (`latest`), `lifecycle` (`published`), `content_sha256`, `etag` (`"<content_sha256>"`), `fetch_url`.
  - `Location` is `fetch_url`.
  - The version records `validation_run_id`, `pinned_rule_sets`, `engine_version` and `schema_sha` and the audit event `contract.version_published` carries `validation_run_id` and `pinned_rule_sets`.

### Attached rule sets

- `GET /api/v1/contracts/contracts/{contract_id}/rule-sets`
  - `contract:read-metadata` at the contract's folder (a Policy Manager reads it without content access; a caller who cannot read the contract and an unknown or deleted contract get the same 404).
  - The rule sets attached to the contract, `{items, attachments_revision}`, each item `{rule_set_id, rule_set_name, version ("latest" or a number), attached_by, attached_at}`, ordered by lower-cased name then id.
  - A contract without attachments is `{"items": [], "attachments_revision": 0}` (see "Attached rule sets").
- `PUT /api/v1/contracts/contracts/{contract_id}/rule-sets/{rule_set_id}`
  - `contract:update` (403 for a reader, 404 for a caller who cannot read the contract, 409 `folder-archived`).
  - Optional body `{"version": "latest" | n}` (default `latest`).
  - The rule set must be a published rule set visible at the contract's folder, with a version that
    is not deprecated. Otherwise the answer is 422 `rule-set-not-attachable`. The answer is the same
    for an unknown set, another branch's set, a set never published and a deprecated choice.
  - 422 `validation-error` when a new attachment would exceed `DC_MAX_ATTACHMENTS` (default 50, the same limit validation applies to a run) attached rule sets.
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
  - `contract:update` (403, 404 and 409 as above).
  - Answers 204.
  - 404 when the rule set is not attached (a mandatory set is never an attachment, so it cannot be detached).
  - Audit `contract.ruleset_detached`.

### Versions

- `GET /api/v1/contracts/contracts/{contract_id}/versions`
  - `contract:read-published` (a Consumer holds it).
  - Every visible version as `items`, highest SemVer precedence first (`2.0.0` > `2.0.0-rc.10` > `2.0.0-rc.2` > `1.2.0`), unpaginated and without a count.
  - Each item has `version_id`, `contract_id`, `semver`, `status`, `lifecycle`, `deprecated`,
    `deprecated_at`, `sunset_date`, `content_sha256`, `etag`, `size_bytes`, `media_type`,
    `odcs_api_version`, `published_at`, `published_by` and `fetch_url`.
  - `status` is derived: `latest`, `preview` or `older`. `lifecycle` is `published`, or
    `unpublished` only for holders of `contract:publish`.
  - `validation_run_id`, `pinned_rule_sets`, `engine_version` and `schema_sha` say what the version
    was checked against. They are null for a version published before the publish gate recorded
    them.
  - Drafts are never listed.
  - An empty `items` list is returned only to `contract:read` holders, a caller with only `contract:read-published` gets the unknown-contract 404 when the contract has no Latest.
- `GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}/metadata`
  - `contract:read-published`.
  - The same fields as one list item (the four validation fields included), `ref` as on the fetch route.
  - A draft, an unknown ref and a contract without a Latest (for a published-only caller) are the same 404.
- `GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}`
  - `contract:read-published`.
  - `ref` is the `latest` alias or a strict SemVer 2.0.0 string.
  - Serves published rows (and, for `contract:publish` holders only, unpublished ones).
  - A draft, an unknown ref, an unreadable contract and, for a caller without `contract:read`, a contract with no Latest are the same 404.
  - The stored bytes byte-for-byte with the stored `Content-Type` by default, `Accept` for the other format returns a converted rendering.
  - Strong `ETag` `"<content_sha256>"` (`-json`/`-yaml` suffix for conversions), `Vary: Accept`, `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-cache`.
  - `If-None-Match` uses weak comparison (a list of tags, or `*`). A match with the
    representation's ETag answers 304 with no body and the same `ETag`, `Vary` and `Cache-Control`.
  - The check runs after authorization, visibility and the `Accept` decision, so an unacceptable
    `Accept` stays 406.
  - Each representation has its own strong validator (`"<sha>"` original, `"<sha>-json"`, `"<sha>-yaml"`), so the original's tag never revalidates a conversion.
  - Build metadata in `ref` is ignored (`1.0.0+x` is `1.0.0`) and a ref that is not `latest` or strict SemVer is the unknown 404.
- `GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}/validation-report`
  - `contract:read-published`, with the same policy and visibility as the version fetch. A Consumer
    reads the report of a published version it can fetch. A Policy Manager without a contract role,
    and an editor of another team, get the 404 of an unknown contract.
  - `ref` is `latest` or strict SemVer.
  - 200 `contract_id`, `version_id`, `semver`, `run_id`, `content_sha256`, `engine_version`, `dsl_version`, `schema_sha`, `validated_at`, `pins`, `report` (the stored publish report with `compatibility` and `ref_facts`, see [Validation runs and reports](#validation-runs-and-reports)).
  - 404 `validation-report-not-recorded` for a version published before the publish gate recorded runs.
  - Strong `ETag` `"run-<run_id>"` and `Cache-Control: private, no-cache`.
  - A matching `If-None-Match` is 304 only after authorization and visibility.
  - 503 `validation-unavailable` when validation cannot answer (never an empty report).
  - See "Stored validation reports".
- `GET /api/v1/contracts/contracts/{contract_id}/diff`
  - `contract:read-published`.
  - A ref is strict SemVer, `latest`, or a draft id for a caller holding `contract:read` at the folder.
  - Each ref follows the version visibility rules. These all get the same 404: a Consumer that names
    an unpublished version or a draft, an unknown draft ID, and a Policy Manager without a contract
    role.
  - JSON only, computed on the fly with the breaking-change classifier and never stored.
  - Answers 200 with these members:
    - `from` and `to`: `ref`, `kind` (`version` or `draft`), `version_id`, `semver` and
      `content_sha256`;
    - `classifier_version`;
    - `required_bump`: `major`, `minor`, `patch` or `none`, from the change classes;
    - `counts`, `changes` (the change shape of the report) and `changes_total`;
    - `truncated`: more than 10,000 changes;
    - `next_cursor`.
  - `from` newer than `to` is compared in that order.
  - `limit` 1..1000 (default 500) and an opaque `cursor` (422 otherwise).
  - Strong `ETag` from both content hashes and the classifier version, `Cache-Control: private, no-cache`, 304 only after authorization and visibility.
  - See "Changelog between two versions".
- `POST /api/v1/contracts/contracts/{contract_id}/versions/{ref}/promote`
  - `contract:publish` (visible via `contract:read`: a Consumer or Policy Manager gets the unknown-contract 404, a Team reader 403, an archived folder 409 `folder-archived`).
  - Write routes address a version by strict SemVer only, the `latest` alias is read-only (404).
  - Promotes a published Preview or older version to the Latest, and clears the promoted version's
    deprecation. The previous Latest becomes `preview` or `older` by SemVer, so exactly one Latest
    exists at all times.
  - 200 with the version's metadata (`status` `latest`).
  - Promoting the current Latest is a 200 no-op without an event.
  - 409 `version-not-published` for an unpublished version.
  - The contract row is locked first.
  - Audit `contract.version_promoted` (before/after name the old and new Latest id and SemVer, never document content).
- `POST /api/v1/contracts/contracts/{contract_id}/versions/{ref}/unpublish`
  - `contract:publish`, with the same visibility and denial rules as promote. A Team reader gets
    403, a Consumer and a Policy Manager the 404 of an unknown contract, and an archived folder 409
    `folder-archived`. `ref` must be a SemVer.
  - Hides a published version from every caller without `contract:publish` (list, metadata and fetch answer the unknown-contract 404) while the row and its bytes stay.
  - Owners still list and fetch it with `lifecycle` `unpublished`.
  - 200 with the metadata.
  - Already unpublished is a 200 no-op without an event.
  - 409 `latest-version-protected` for the current Latest (promote another version first; the database also rejects it).
  - 409 `version-pinned` while any card actively pins the version. The `reasons` array names every
    pinning card. The cards are notified through a `contract.version_unpublish_blocked` event,
    throttled per card and version (see [Blocked lifecycle operations](#blocked-lifecycle-operations)).
  - A number is never reused (a draft declaring it gets 409 `semver-conflict`).
  - The body is an optional `{"reason"}`: 1 to 500 characters, trimmed, and extra fields are 422.
  - The reason is **required** while the Global admin setting "require a reason" is on. Without it,
    the answer is 422 `lifecycle-reason-required`, before any lock is taken.
  - Audit `contract.version_unpublished` (`after.reason` when given).
  - A refused unpublish with pinning cards records one `contract.version_unpublish_blocked` event (`version_id`, `semver`, `notify_card_ids`).
- `POST /api/v1/contracts/contracts/{contract_id}/versions/{ref}/republish`
  - `contract:publish`, with the same visibility and denial rules as promote. A Team reader gets
    403, a Consumer and a Policy Manager the 404 of an unknown contract, and an archived folder 409
    `folder-archived`. `ref` must be a SemVer.
  - Restores an unpublished version with the same bytes and ETag as a Preview or an older version by SemVer, never automatically the Latest.
  - 200 with the metadata.
  - Republishing a published version is a 200 no-op without an event.
  - 409 `contract-referenced` when the version links to a soft-deleted contract (`deleted_target_count`, never named).
  - Audit `contract.version_republished`.
- `POST /api/v1/contracts/contracts/{contract_id}/versions/{ref}/deprecate`
  - `contract:publish` (same visibility and denial rules as promote).
  - JSON body `{"sunset_date": "YYYY-MM-DD", "reason"?}`. Unknown fields are 422.
  - `reason` has 1 to 500 characters and is trimmed. The service requires it while the Global admin setting
    "require a reason" is on: 422 `lifecycle-reason-required` before any lock is taken. The event
    records it, and the deprecated notice carries it as `{reason}`.
  - The date must be today or later in UTC (422 `invalid-sunset-date`).
  - Flags a published version as deprecated (the "Deprecated" status is this `deprecated` flag plus `sunset_date`, orthogonal to latest, preview and older).
  - The current Latest may be deprecated.
  - List and metadata show `deprecated` true, `deprecated_at` and `sunset_date`, and every fetch of the version (200 and 304) and its metadata carry `Deprecation: @<unix seconds of deprecated_at>` (RFC 9745) and `Sunset: <HTTP-date at 23:59:59 GMT of the sunset date>` (RFC 8594).
  - The file is never edited and stays fetchable before and after the sunset date.
  - The same date again is a 200 no-op without an event, a different date changes only `sunset_date` (one event, `deprecated_at` kept).
  - Promoting a deprecated version clears the deprecation.
  - 409 `version-not-published` for an unpublished version.
  - Audit `contract.version_deprecated` (`after.reason` when given).

### Rule impact

- `POST /api/v1/contracts/governance/rule-set-dry-runs`
  - `ruleset:dry-run` (Policy Manager, Global admin) at the rule set's folder. Contracts learns the
    folder from validation's `GET /api/v1/validation/rule-sets/{rule_set_id}`, with the caller's
    token. An unknown ID, a rule set the caller cannot read and a platform set get the same 404, and
    no contract is queried before the check.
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
  - JSON Pointers only for contracts in the caller's `contract:read` scope (otherwise `pointers_withheld: true`).
  - Every answered call writes one counts-only audit event `governance.rule_set_dry_run`.
  - See "Rule impact".
- `GET /api/v1/contracts/governance/drift`
  - `governance:drift-read` (Policy Manager, Org admin, Global admin) at `folder_id`.
  - A missing or malformed `folder_id` is 422 before any authorisation call, a folder the caller cannot see 404, a folder reader without the permission 403. Pages through the published contracts under the folder inside the caller's `governance:drift-read` scope and evaluates each Latest against the current mandatory resolution of its own folder: 200 `{folder_id, items: [{contract_id, name, odcs_id, folder_id, latest_semver, status: drifted\|at_risk\|unparseable, counts, failing_rules, pinned_rule_sets, current_versions: [{rule_set_id, name, version_no, mode}]}], summary {drifted, at_risk, compliant, unparseable, hidden}, next_cursor, total_in_scope}`.
  - Compliant contracts are counted, not listed. JSON Pointers only for contracts in the caller's `contract:read` scope (otherwise `pointers_withheld: true`). Purely informational: no state change and no notice, but every answered call writes one counts-only audit event `governance.drift_read`.
  - See "Rule impact".

### Subscribers of a contract

- `GET /api/v1/contracts/contracts/{contract_id}/subscribers`
  - `contract:read` at the contract's folder (Team reader and up, Org and Global reader, editors, admins).
  - A Consumer, a Policy Manager, a caller who cannot read the contract and an unknown or deleted contract all get the same unknown-contract 404.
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
  - A card of another organization shows only its pins on this contract (SC3): never its members, delivery channels, webhook URL or its subscriptions to other contracts.
  - A contract with no active pins is `{"contract_id": ..., "versions": [], "next_cursor": null}`.
- `POST /api/v1/contracts/contracts/{contract_id}/subscriptions/{subscription_id}/remove`
  - `contract:publish` at the contract's folder; no new permission. A Team reader gets 403. A
    Consumer, a Policy Manager and a caller who cannot read the contract get the 404 of an unknown
    contract. An archived folder is 409 `folder-archived`.
  - JSON body `{"reason": "..."}` is required (stripped, 1..500 characters, control characters other than newline refused, unknown fields 422).
  - A subscription of another contract or an unknown id is the unknown 404.
  - Ends the pin with `end_reason` `removed_by_admin`, `end_note` the reason and `ended_by` the
    caller. Answers 200 with the ended pin, the same body as unsubscribe.
  - Writes one `card.subscription_removed` event on the card, scoped to the contract's folder path.
    Its `after` carries `card_id`, `contract_id`, the subscription `id`, `version_id`, `semver` and
    `reason`.
  - The request writes no notice, the card is told once through that event as a `card.subscription.removed` notice carrying the reason and `removed_by`.
  - Removing an already ended pin is a 200 no-op without an event or notice and leaves its end reason and note unchanged.
  - The contract row is locked first.

### Templates

- `POST /api/v1/contracts/folders/{folder_id}/templates`
  - `template:create`.
  - Body is the raw document.
  - Audit `template.created`.
- `GET /api/v1/contracts/templates`
  - `template:list` (principal-level).
  - Optional `folder_id`, keyset-paginated.
- `GET /api/v1/contracts/templates/{template_id}`
  - `template:read-published`.
  - Draft fields null and `draft_redacted` true without `template:read`.
  - Then `name`, `updated_by` and `updated_at` come from the latest published version.
- `GET /api/v1/contracts/templates/{template_id}/document`
  - `template:read`.
  - The draft bytes.
- `PUT /api/v1/contracts/templates/{template_id}/draft`
  - `template:update`.
  - Replaces the draft, last-write-wins.
  - Audit `template.draft_updated`.
  - An optional `name` query parameter follows the name rule (see [Names](#names)).
- `GET /api/v1/contracts/templates/{template_id}/versions/{version_no}/document`
  - `template:read-published`.
  - The published bytes.
- `GET /api/v1/contracts/folders/{folder_id}/available-templates`
  - `contract:create`.
  - Published, non-deprecated templates held at the folder or an ancestor.
- `GET /api/v1/contracts/folders/{folder_id}/available-templates/{template_id}/versions/{version_no}/document`
  - `contract:create`.
  - The published bytes of an available version.

### Subscriber card routes

- `POST /api/v1/contracts/folders/{folder_id}/cards`
  - `card:create` at the folder, held by Consumers and by Team, Project, Organization and Global
    admins. A Team editor or reader of the folder gets 403, and a caller who cannot read the folder
    404.
  - JSON body `name` (1..200), `description` (1..2000), optional `contacts` and `email_enabled`.
  - 201 with the card and `Location` `/api/v1/contracts/cards/{id}`.
  - The card belongs to the folder (any folder kind).
  - 409 `card-name-taken` for a second active card with the same name (case-insensitive) in the folder.
  - 409 `folder-archived`.
  - Audit `card.created` (the snapshot never carries a webhook URL).
  - `name` follows the name rule (see [Names](#names)).
- `GET /api/v1/contracts/cards/{card_id}`
  - `card:read` (principal-level) and then the handler: anyone who can read the owning folder gets the card.
  - Every other caller and an unknown id get the same unknown-card 404.
  - See [Subscriber cards](#subscriber-cards) for the outage rule.
  - `webhook_url` is the full stored URL only for a manager: the creator or a holder of
    `card:manage`. Every other reader and member sees the scheme and host, for example
    `https://hooks.example.test`, because provider URLs can carry tokens in the path or query.
  - `webhook_secret_configured` says whether a signing secret exists and the secret itself is never in a read.
- `GET /api/v1/contracts/folders/{folder_id}/cards`
  - `folder:read` at the folder (a caller who cannot read it gets 404).
  - The folder's cards in id order (uuidv7, so creation order), keyset-paginated with `limit` (1..100, default 50) and `cursor`, no total.
  - Archived cards are hidden unless `include_archived=true`.
  - An empty folder is `{"items": [], "next_cursor": null}`.
- `GET /api/v1/contracts/cards`
  - `card:read` (principal-level, any authenticated caller).
  - Every card the caller could open by id, across folders: folders in `accessible_folders(folder:read)` plus cards the caller is a linked member of.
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
  - `card:write` (principal-level), then the manager rule. The card's creator, or a holder of
    `card:manage` at its folder (Team, Project, Organization and Global admins), edits `name`,
    `description`, `contacts`, `email_enabled`, `webhook_url` and `webhook_enabled`.
  - A folder reader who is neither gets 403 `forbidden`: readable, but not permitted. A caller who
    cannot read the card gets the 404 of an unknown card, and so does a creator who lost access to
    the folder.
  - Only the fields present change and an explicit null is 422.
  - A request that changes nothing is a 200 no-op without an event.
  - 409 `card-archived`, 409 `card-name-taken`, 409 `folder-archived`.
  - A read-only PAT is refused with 403.
  - The webhook fields follow [Webhook channel](#webhook-channel):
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
  - The call that turns on the webhook for the first time answers with `webhook_secret`: a `whsec_`
    value, shown once, encrypted at rest with Fernet. Every other answer has `webhook_secret` null.
  - Issuing that first secret needs an interactive sign-in. A PAT or a key gets 403
    `interactive-session-required`, and nothing changes. Every other edit works with a manager's
    read-write PAT, including turning a webhook that already has a secret off and on again.
  - Audit `card.updated` (before and after allow-listed fields, plus `webhook_host` and `webhook_secret_generation` when a URL is set; never the URL, the secret or its encrypted form).
  - A `name`, when sent, follows the name rule (see [Names](#names)).
- `POST /api/v1/contracts/cards/{card_id}/archive`
  - `card:write` and the same manager rule and denials as PATCH.
  - Archives the card. The card is never deleted, and its name becomes reusable.
  - 200 with the card.
  - Archiving an archived card is a 200 no-op without an event.
  - 409 `folder-archived`.
  - Audit `card.archived`.
- `POST /api/v1/contracts/cards/{card_id}/webhook-secret`
  - `card:manage-secret` (principal-level, interactive sign-in only). A PAT or a service-account key
    gets 403 `interactive-session-required` before the card is looked up, so the refusal is the same
    for every card ID. A read-only PAT gets 403 `forbidden`.
  - Then the manager rule of PATCH: a signed-in member who is not a manager gets 403 `forbidden`, a caller who cannot read the card the unknown-card 404.
  - No request body.
  - Rotates the signing secret. Answers 200 `{webhook_secret, generation, previous_valid_until}`,
    where `webhook_secret` is the new `whsec_` value, shown once.
  - The previous secret stays valid until `previous_valid_until`: now plus
    `DC_WEBHOOK_SECRET_OVERLAP_S` (default 86400). Only one previous secret is kept, so a second
    rotation inside the window ends the oldest.
  - 409 `webhook-not-configured` for a card with no webhook URL, 409 `card-archived`, 409 `folder-archived`.
  - 503 `service-unavailable` when identity cannot answer or the deployment has no `webhook_secret_key`.
  - Audit `card.webhook_secret_rotated` (the generation before and after, never a secret).
- `POST /api/v1/contracts/cards/{card_id}/members`
  - `card:write` and the manager rule of `PATCH`. A linked member who is not the creator or a folder
    admin gets 403 `forbidden`. A caller who cannot read the card gets the 404 of an unknown card.
  - JSON body `member_type` (`local_group`, `entra_group` or `service_account`) and `member_id` (1..200 characters), unknown fields 422.
  - Identity's `members/check` decides eligibility. Each of these is 422 `invalid-member`, with no
    hint which one:
    - a group or account owned outside the card's Organization;
    - an unknown, inactive or malformed ID;
    - an Entra group that Graph does not know.
  - 201 with `{member_type, member_id, added_by, added_at}`, 200 when the member was already linked (no change, no event).
  - 409 `card-archived`, 409 `folder-archived`.
  - 503 when identity cannot answer (nothing is written).
  - Audit `card.member_added`.
- `DELETE /api/v1/contracts/cards/{card_id}/members/{member_type}/{member_id}`
  - `card:write` and the same manager rule and denials as POST members (a linked member who is not a manager gets 403 `forbidden`, a caller who cannot read the card 404).
  - `member_type` is `local_group`, `entra_group` or `service_account` (422 `validation-error` otherwise).
  - 204 without a body, also when the member was not linked (a no-op without an event).
  - The unlinked principal loses member access at once.
  - 409 `card-archived`, 409 `folder-archived`.
  - Audit `card.member_removed`.
- `POST /api/v1/contracts/cards/{card_id}/subscriptions`
  - `card:write` and the capability rule. A card manager or a linked member subscribes. A folder
    reader who is neither gets 403 `forbidden`, and a caller who cannot read the card gets the 404
    of an unknown card.
  - JSON body `contract_id`, `version` (a concrete SemVer, never `latest`) and optional `mode` (`pinned` only), unknown fields 422.
  - The acting principal must itself hold `contract:read-published` at the contract's folder, otherwise the same 404 as an unknown contract, so the card adds no authority.
  - Latest, older and Preview versions may be pinned.
  - 201 with `{id, card_id, contract_id, version_id, semver, mode, pinned_by, pinned_at, ended_by, ended_at, end_reason, end_note, replaced_by_id}` and `Location` `/api/v1/contracts/cards/{card_id}/subscriptions/{id}`.
  - Pinning a version the card already actively pins is a 200 no-op (no row, no event).
  - 404 for `latest`, a non-SemVer reference or an unknown version.
  - 409 `version-deprecated` for a deprecated version; existing pins stay.
  - 409 `version-not-published` for an unpublished version, to a caller who may see unpublished
    versions. Everyone else gets 404.
  - 409 `card-archived`, and 409 `folder-archived` (managers only).
  - 503 when identity cannot answer for a caller who already sees the card.
  - Audit `card.subscribed` (before null, after the pin and its SemVer).
- `POST /api/v1/contracts/cards/{card_id}/subscriptions/{subscription_id}/move`
  - `card:write` and the same capability rule and denials as subscribe.
  - JSON body `{version}` (a concrete SemVer, unknown fields such as `contract_id` are 422).
  - The target obeys the subscribe rules (the acting principal's own read access, not deprecated, published).
  - Ends the old pin with `end_reason` `moved` and `replaced_by_id` set, and starts the new one, in
    one step. Answers 200 with the pin that is now active, and writes one `card.subscription_moved`
    event (before: the old pin, after: the new one).
  - Moving to the pinned version is a 200 no-op without an event.
  - Moving to a version the card already pins ends the old pin as `moved` with `replaced_by_id` set to the existing pin and adds no row.
  - 409 `subscription-ended` for an ended pin, 409 `version-deprecated`, 409 `card-archived`.
  - A pin of another card is the unknown 404.
- `POST /api/v1/contracts/cards/{card_id}/subscriptions/{subscription_id}/unsubscribe`
  - `card:write` and the same capability rule and denials as subscribe.
  - Optional JSON body `{note}` (1..500 characters, no control characters).
  - Ends the pin with `end_reason` `unsubscribed` and keeps the note, never deleting the row: 200 with the ended pin and one `card.unsubscribed` event.
  - Unsubscribing an ended pin is a 200 no-op without an event.
  - 409 `card-archived`.
  - A pin of another card or an unreadable card is the unknown 404.
- `GET /api/v1/contracts/cards/{card_id}/subscriptions`
  - `card:read` and the card visibility rule (the unknown-card 404 for everyone else).
  - The complete pin record, active and ended, newest first (uuidv7 id order).
  - `state` `active`, `ended` or `all` (default), `limit` (1..100, default 50) and a keyset `cursor`, no total.
  - A card without pins is `{"items": [], "next_cursor": null}`. This is the full-record path: the card read embeds at most 500 rows and sets `subscriptions_truncated`, so clients page this route for the complete history.
- `GET /api/v1/contracts/cards/{card_id}/notices`
  - `card:read` and the card visibility rule (the unknown-card 404 for everyone else, identical bodies).
  - The card's recorded notices, newest first (uuidv7 id order), each `{id, event_type, contract_id, version_id, occurred_at, created_at, payload, deliveries}` with deliveries ordered by channel as `{channel, status, attempts, last_attempt_at, last_status, delivered_at, last_error}`.
  - `limit` (1..100, default 50) and a keyset `cursor`, no total, and no `since` filter, read position or acknowledgement.
  - A card without notices is `{"items": [], "next_cursor": null}`.
  - 422 for an invalid limit or cursor.

### Rule-set routes

- `POST /api/v1/validation/folders/{folder_id}/rule-sets`
  - `ruleset:create` at the folder (a Policy Manager at the folder or an ancestor; a Team editor or reader gets 403 or 404, a Policy Manager of a sibling Organization 404).
  - JSON body `{name, description}`.
  - 201 with the rule set, `Location` `/api/v1/validation/rule-sets/{id}` and `ETag` `"r0"`.
  - The folder, its kind and ancestry come from identity's folder facts, never from the body.
  - 409 `rule-set-name-taken`, 409 `folder-archived`.
  - Audit `ruleset.created`.
  - `name` follows the name rule (see [Names](#names)).
- `GET /api/v1/validation/rule-sets/{rule_set_id}`
  - `ruleset:read` (drafts: authors only; an unknown id and a rule set the caller cannot read are the same 404).
  - The draft rules and `ETag` `"r<draft_revision>"`.
  - No check is run.
- `PUT /api/v1/validation/rule-sets/{rule_set_id}/draft`
  - `ruleset:update`.
  - The body is the whole draft as JSON or YAML: `{description, rules}`, with `Content-Type`
    `application/json` or `application/yaml`.
  - Unknown fields are 422 `validation-error` with JSON Pointers, and a bad document is 422
    `malformed-document`. A wrong type is 415, and a body above `DC_MAX_DRAFT_BYTES` (default
    2000000) is 413 `payload-too-large`.
  - `If-Match` is required (428 without, 412 stale).
  - 200 with the draft, the new `ETag` and the advisory `check` report, or `check` `{"status": "unavailable"}` when the sandbox is busy.
  - The save never fails because of rule problems.
  - 409 `folder-archived`.
  - Audit `ruleset.draft_updated` (rule keys and content hash only).
- `PUT /api/v1/validation/rule-sets/{rule_set_id}/draft/rules/{rule_key}`
  - `ruleset:update`.
  - Creates or replaces one rule of the draft under the draft's `If-Match` and `ETag` (the same as `PUT .../draft`: 428 without, 412 stale).
  - The body is one rule as JSON or YAML. `key` is optional, and the path key wins.
  - These are 422 `validation-error`: a different body key, a path key that is not lowercase
    letters, digits and hyphens starting with a letter, and unknown fields.
  - An existing key is replaced in place, a new key is appended.
  - 200 with the draft, the new `ETag` and the advisory `check`.
  - An identical rule is a 200 no-op without an event.
  - 413 `payload-too-large` above twice `DC_MAX_FIXTURE_BYTES` times `DC_MAX_FIXTURES_PER_KIND` plus 64 KiB.
  - 409 `folder-archived`.
  - Audit `ruleset.draft_updated`.
- `DELETE /api/v1/validation/rule-sets/{rule_set_id}/draft/rules/{rule_key}`
  - `ruleset:update`.
  - Removes one rule from the draft under `If-Match` (428 without, 412 stale).
  - 200 with the draft, the new `ETag` and the advisory `check`.
  - A key that is not in the draft is 404 `not-found`.
  - 409 `folder-archived`.
  - Audit `ruleset.draft_updated`.
- `POST /api/v1/validation/rule-sets/{rule_set_id}/draft/check`
  - `ruleset:read`.
  - Runs the full check on the stored draft: read only, no write and no event.
  - 200 with the draft and the `check` report.
  - 503 `validation-unavailable` when the sandbox is saturated (`Retry-After: 1`) or cannot start.
- `POST /api/v1/validation/rule-sets/{rule_set_id}/publish`
  - `ruleset:publish`.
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
  - `ruleset:read`.
  - A published version with its rules and fixtures (`version_no` 1..2147483647).
  - An unknown version is the same 404.
- `GET /api/v1/validation/folders/{folder_id}/rule-sets`
  - `ruleset:read` at the folder (authors only: a Team editor or reader gets 403 or 404).
  - `{"items": [...]}` with the rule sets held at that folder, not its ancestors, each with `publish_counter` and `draft_revision`, ordered by lower-cased name and then id.
  - A folder without rule sets is `{"items": []}`.
- `GET /api/v1/validation/rule-sets/{rule_set_id}/versions`
  - `ruleset:read`.
  - The published versions newest first as `{version_no, content_sha256, rule_keys, deprecated_at, published_at, published_by}` (no rules).
  - A rule set that was never published is `{"items": []}` and its `versions/1` is 404.
- `POST /api/v1/validation/rule-sets/{rule_set_id}/versions/{version_no}/deprecate`
  - `ruleset:deprecate`.
  - No body.
  - Stamps `deprecated_at` and `deprecated_by` on that version: 200 with the version.
  - An already deprecated version is a 200 no-op without an event.
  - A deprecated version stays readable, and keeps resolving wherever a pin names it.
  - 404 for an unknown version.
  - 409 `folder-archived`.
  - Audit `ruleset.version_deprecated`.
- `DELETE /api/v1/validation/rule-sets/{rule_set_id}`
  - `ruleset:update`.
  - Deletes a rule set that has no published version: 204 without a body.
  - 409 `rule-set-published` for a set with any published version: a contract version may pin
    it, so the set stays forever.
  - 409 `folder-archived`.
  - Audit `ruleset.deleted` (before is the allow-listed snapshot).
- `PUT /api/v1/validation/rule-sets/{rule_set_id}/mandatory`
  - `ruleset:mandate` at the rule set's folder (a Policy Manager or Global admin at that folder or above; a lower level or a sibling Organization gets 403 or 404).
  - JSON body `{"mandatory": true\|false}` (unknown fields 422).
  - 200 with the rule set (`mandatory`, `mandatory_set_at`, `mandatory_set_by`).
  - Setting stamps `enforce_at` from the database clock (see [Mandatory rule sets and enforcement](#mandatory-rule-sets-and-enforcement) below), 422 `rule-set-not-published` when the set has no published version.
  - Repeating the current state is a 200 no-op without an event and moves no date.
  - 409 `folder-archived`.
  - Audit `ruleset.mandatory_set` (version, `enforce_at` per version, `restored_version_no`) or `ruleset.mandatory_cleared` (the version that was enforced, the versions still warning).
- `POST /api/v1/validation/rule-sets/{rule_set_id}/versions/{version_no}/enforce-now`
  - `ruleset:mandate`.
  - No body.
  - Sets that version's `enforce_at` to the database's now so it blocks at once: 200 with the version.
  - A version that is already enforced is a 200 no-op without an event.
  - 409 `rule-set-not-mandatory` for a version with no `enforce_at` (its set is not mandatory).
  - 404 for an unknown version.
  - 409 `folder-archived`.
  - Audit `ruleset.enforced_early` (before and after, with the previous `enforce_at`).
- `POST /api/v1/validation/folders/{folder_id}/platform-rule-sets/{rule_set_id}/versions/{version_no}/enforce-now`
  - `ruleset:mandate` **at the folder in the path, which must be the ROOT folder** (a Global Policy Manager or Global admin).
  - No body.
  - The same audited write as `enforce-now`, for the seeded platform rule sets
    (`odcs-consistency`, `odcs-references`, `odcs-publication`). They hold no folder, so the route
    scoped to a folder cannot reach them.
  - Answers 200 with the version. An already enforced version is a 200 that changes nothing and
    writes no event.
  - 404 for any other folder, a rule set that is not a platform set or an unknown version (one response).
  - 409 `rule-set-not-mandatory`.
  - Audit `ruleset.enforced_early`.
- `PUT /api/v1/validation/rule-sets/{rule_set_id}/versions/{version_no}/enforce-at`
  - `ruleset:mandate` at the rule set's folder.
  - Body `{"enforce_at": "<timestamp with a timezone>"}` (a naive timestamp or an unknown field is 422).
  - Moves that version's `enforce_at` to any date. A future date makes it warn until then, and
    postponing an enforced version is allowed. Now or a past date enforces it at once. A past date
    is stored as the database's now, never earlier.
  - 200 with the version.
  - The same effective date again, or a past date for an already enforced version, is a 200 no-op without an event.
  - 409 `rule-set-not-mandatory` for a version with no `enforce_at`.
  - 404 for an unknown version or a platform set id.
  - 409 `folder-archived`.
  - Audit `ruleset.enforcement_rescheduled` (before and after, with `previous_enforce_at`, `previous_mode`, `mode` and `paused`). `enforce-now` above keeps working unchanged.
- `PUT /api/v1/validation/folders/{folder_id}/platform-rule-sets/{rule_set_id}/versions/{version_no}/enforce-at`
  - `ruleset:mandate` **at the folder in the path, which must be the ROOT folder** (a Global Policy Manager or Global admin).
  - The same body, rules and audited write as the folder-scoped `enforce-at`, for the platform rule
    sets (`odcs-structural`, `odcs-consistency`, `odcs-references`, `odcs-publication`).
  - Answers 200 with the version. A repeat is a 200 that changes nothing.
  - 404 for any other folder, a rule set that is not a platform set or an unknown version (one response).
  - 422 for a naive timestamp.
  - 409 `rule-set-not-mandatory`.
  - Audit `ruleset.enforcement_rescheduled`.
- `PUT /api/v1/validation/folders/{folder_id}/platform-rule-sets/{rule_set_id}/paused`
  - `ruleset:mandate` **at the folder in the path, which must be the ROOT folder** (a Global Policy Manager or Global admin).
  - Body `{"paused": true\|false}` (an unknown field is 422).
  - Pauses or resumes a platform rule set (see "Pausing a platform rule set"): 200 with the rule set (`paused_at`, `paused_by`, null when not paused).
  - Repeating the current state is a 200 no-op without an event.
  - 404 for any other folder, a rule set that is not a platform set or an unknown id (one response).
  - 409 `rule-set-not-mandatory`.
  - Audit `ruleset.paused` or `ruleset.resumed`.
- `GET /api/v1/validation/folders/{folder_id}/available-rule-sets`
  - `ruleset:read-published`, checked at this folder. Every role that can read the folder holds
    it, such as the Team editor, Team reader, Consumer, Policy Manager and the admins. A caller with no grant
    gets 404.
  - Answers `{"items": [...]}` with the published rule sets that apply here: those the folder or any
    ancestor holds, plus platform sets. Each item is
    `{id, scope, folder_id, folder_kind, name, description, latest_version, latest_active_version, versions, mandatory, paused, paused_at, resolved}`:
    - `versions` lists every published version, newest first, as
      `{version_no, content_sha256, rule_keys, deprecated_at, enforce_at, published_at, published_by}`.
    - `mandatory` is the rule set's flag.
    - `resolved` is, for a mandatory set, the entries that apply at this folder, as
      `[{version_no, mode, enforce_at, paused}]`, or `[]` for a set that is not mandatory. This shows
      the effective rules before any contract is validated.
    - `paused` is true for every entry of a paused platform set, whose mode is then `warn`.
    - `latest_active_version` is null when every version is deprecated.
  - Ordered by holder depth (platform, ROOT, then down to the folder itself), then lowercase name,
    then ID.
  - A set without a published version never appears, and no draft field is ever returned.
  - `[]` when nothing applies.
- `GET /api/v1/validation/folders/{folder_id}/available-rule-sets/{rule_set_id}`
  - `ruleset:read-published` at this folder.
  - One entry of the list above.
  - A set held in a sibling branch or below this folder, one with no published version and an unknown id are the same 404.
- `GET /api/v1/validation/folders/{folder_id}/available-rule-sets/{rule_set_id}/versions/{version_no}`
  - `ruleset:read-published` at this folder.
  - The published version with its rules, fixtures and messages (the same body as `GET .../rule-sets/{id}/versions/{n}`).
  - A deprecated version stays readable.
  - Any set or version that is not available here is the same 404.

### Audit

- `GET /api/v1/audit/events`
  - `audit:list` (principal-level; a PAT, a read-only PAT and a service-account key may query).
  - Rows are trimmed to `accessible_folders(audit:query)` (see [Audit visibility](#audit-visibility)).
  - Optional filters, combined with AND:
    - `aggregate_type`, `aggregate_id` and `actor_id` (for example `sa:<uuid>`);
    - `service`;
    - `action`: exact, or a dotted prefix when it ends with a dot, such as `contract.version.`;
    - `category`: `change`, `access` or `denial`;
    - `from` and `to`: the half-open window `[from, to)` on `occurred_at`, RFC 3339 with an
      offset.
  - `limit` 1..200 (default 50) and `cursor` (the opaque `next_cursor` of the previous page). 200 `AuditEventPageOut` `{items: [AuditEventOut], next_cursor}`, newest first by `(occurred_at, id)`.
  - `next_cursor` is non-null exactly when more rows exist.
  - No total. A caller who can see nothing gets `{"items": [], "next_cursor": null}`, never a 403.
  - These are 422 `validation-error`:
    - a malformed or non-canonical cursor;
    - a time without an offset, or `from` after `to`;
    - a NUL character, or more than 256 characters, in a text filter;
    - a `limit` outside 1 to 200, or an unknown `category`.
  - `from` equal to `to` is an empty page. 503 `service-unavailable` when identity cannot answer the scope (never an unfiltered page).
- `GET /api/v1/audit/events/{event_id}`
  - `audit:list`.
  - One `AuditEventOut` when the event is in the caller's `audit:query` scope.
  - An unknown event and an invisible one are the same 404 `not-found` (the visibility predicate and the id are one SQL statement).
  - 503 as above.

### Service versions and API docs

- `GET /api/v1/{identity,contracts,validation,audit}/version`
  - Public, no token.
  - Answers `ServiceVersionOut` `{service, version, commit, built_at}`: the platform version, the git
    commit and the build time. They come from the `VERSION`, `GIT_SHA` and `BUILD_TIME` image build
    arguments (`DC_VERSION`, `DC_GIT_SHA`, `DC_BUILD_TIME`), or `"dev"` for a local build or an empty
    value.
  - Never a package version. The Release workflow builds every image of one release with the same
    `VERSION` (`X.Y.Z` or `X.Y.Z-rc.N`), the 12-character commit and the commit time.
  - The OpenAPI `info.version` of each service is the same `DC_VERSION`.
  - The merged document's stays `v1`, so the committed snapshot does not change per release. `Cache-Control: public, max-age=60`. Added by `create_app(version_route=True)`.
  - Mail is not routed and has none. The UI's "Versions" dialog reads all four plus the next route, and marks a component whose version differs from the UI build.
- `GET /api/v1/docs/version`
  - Public, no token.
  - Answers the api-docs container's own build identity: the same
    `{service: "api-docs", version, commit, built_at}` shape and environment variables, with
    `Cache-Control: public, max-age=60`.
  - The existing `PathPrefix(/api/v1/docs/)` rule routes it. The merged document does not list it;
    api-docs serves it directly.
  - The UI types it locally.
- `GET /api/v1/openapi.json`
  - Public, no token. The merged OpenAPI 3.1 document of every service's public API (see [OpenAPI documents](#openapi-documents)).
  - 503 problem+json until the first merge succeeds and while a merge collision exists, never a partial document.
- `GET /api/v1/docs/`
  - Public, no token. Swagger UI over the merged document (the dropdown also lists each service's own document).
  - `/api/v1/docs` without the slash answers 308 to `/api/v1/docs/`.
  - **Try it out** sends the bearer token the caller enters in the authorization dialog (JWT,
    PAT or service-account key) to the real routes.
  - The page calls no external validator.

### Routes outside the public prefix

None of these is routed by the gateway or listed in the OpenAPI documents.

- `/healthz`, `/readyz`
  - Liveness and readiness, for each service. Not routed publicly.
- `/.well-known/jwks.json`
  - Identity's JWKS endpoint.
- `POST /internal/v1/mail/send`
  - The mail service: `mail:send` (held by the `notifier` role and a Global admin), internal, backend network only, never routed by the gateway. JSON body `{to, subject, text}` (`dc_core.mail.MailSendIn`: 1..20 addresses, a subject without control characters, plain text, nothing else; unknown fields 422).
  - Answers 200 `{accepted, refused, deferred}`. A partial refusal is still 200. `deferred` is the
    part of `refused` that was a temporary SMTP 4xx refusal.
  - An invalid message is 422, and the offending value is never echoed. A caller that may not send
    gets 401, 403 or 404.
  - 503 `mail-delivery-failed` with a `code` member from the closed outcome set when the message was
    not delivered, never server text. 503 `mail-config-unavailable` when the stored mail setup
    cannot be read.
  - Only the contracts delivery worker calls it (see [Email delivery](#email-delivery)).
- `GET /internal/v1/contracts/folders/{folder_id}/usage`
  - Folder usage for a folder delete. Identity calls it with the caller's forwarded bearer token.
  - `folder:delete` at the folder (Global admin only). Counts only. Internal, never in OpenAPI and
    never routed by the gateway.
  - Answers `{folder_id, contracts, templates, subscriber_cards, deleted_contracts, archived_subscriber_cards}`:
    - the first three block a delete: contracts that are not soft-deleted, in any lifecycle state,
      drafts included; every template; cards that are not archived;
    - the last two are leftovers that a delete purges.
- `POST /internal/v1/contracts/folders/{folder_id}/purge`
  - Permanent removal of a folder's leftovers. Identity calls it after every blocker is zero.
  - `folder:delete`, with the forwarded bearer token. 409 `folder-not-empty` (with `blockers`) if a
    blocker came back.
  - Removes the soft-deleted contracts, with their versions, references, rule-set attachments and
    ended pins. Removes the archived cards, with their members, notices, webhook secret and ended
    pins. Clears the origin link of copies made from a purged contract.
  - Idempotent.
  - Answers the removed counts.
  - Audit `folder.purged` (counts only). Immutable rows are deleted under a transaction-local delete bypass (migration 0017) that the triggers honour only for soft-deleted contracts and ended pins of archived cards or deleted contracts.
- `GET /internal/v1/validation/folders/{folder_id}/usage`
  - The same for validation: `{folder_id, rule_sets, unused_rule_sets}`.
  - `rule_sets` counts folder rule sets that are in use (mandatory) and block a delete, `unused_rule_sets` the others.
- `POST /internal/v1/validation/folders/{folder_id}/purge`
  - Permanent removal of the folder's unused rule sets and all their published versions (a transaction-local delete bypass, migration 0008, honoured only for non-mandatory folder sets).
  - 409 `folder-not-empty` while a mandatory set is left.
  - Answers `{folder_id, rule_sets, rule_set_versions}`.
  - Audit `folder.purged` (counts only).
- `POST /internal/v1/validation/folders/{folder_id}/runs`
  - The validation run: `contract:validate` checked by validation with the caller's forwarded bearer, internal, never in OpenAPI and never routed by the gateway.
  - See [Validation runs and reports](#validation-runs-and-reports).
- `GET /internal/v1/validation/runs/{run_id}?contract_id=`
  - The stored publish run, for the report fetch of contracts. Validation authorizes it itself with
    the caller's forwarded bearer token:
    - `contract:read-published` at the run's stored folder;
    - the stored contract ID must equal `contract_id`;
    - only publishable runs.
  - Everything else (unknown id, another contract, a refused publish attempt, a caller without the permission) is the same 404 `not-found`.
  - Internal, never in OpenAPI and never routed by the gateway.
- `POST /internal/v1/validation/rule-sets/{rule_set_id}/dry-run`
  - Rule-set dry-run page, called by contracts with the caller's forwarded bearer: `ruleset:dry-run` at the rule set's folder (an unknown id and a platform set are the same 404).
  - A `"draft"` version also needs `ruleset:read` there (404 otherwise).
  - An unknown version number is 404.
  - JSON body `{version: n \| "draft", scope_folder_id, items: [{contract_id, folder_id, media_type, document_b64}]}`.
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
  - The batch pool is `DC_BATCH_SLOTS`. When unset, the pool is half of `DC_MAX_CONCURRENT_RUNS`, capped
    at `DC_EVAL_WORKERS - 1`, and at least 1. The service refuses to start when the pool could hold
    every worker or every run slot, so a worker is always left for save and publish runs.
  - A page stops before its next document when its wall-clock budget `DC_BATCH_PAGE_BUDGET_S` is
    spent (25 seconds, below the 30-second impact timeout of contracts), or when its caller has
    disconnected. The answer is 503 `validation-unavailable` with `Retry-After: 1`.
  - Nothing is stored or audited. Internal, never in OpenAPI and never routed by the gateway.
- `POST /internal/v1/validation/folders/{folder_id}/drift`
  - Compliance drift page, called by contracts with the caller's forwarded bearer: `governance:drift-read` at the path folder (Policy Manager, Org admin, Global admin). JSON body `{items: [...]}` (the dry-run item shape).
  - Every item folder must lie under the path folder and pass an access check of
    `governance:drift-read`. Otherwise the answer is 404.
  - Each document is checked against the current mandatory resolution of its own folder: the "What
    applies" rule at the database clock, with no attachments and no compatibility check.
  - Answers 200 `{folder_id, items, totals}`:
    - each item is
      `{contract_id, folder_id, status, counts, failing_rules, current_versions: [{rule_set_id, name, version_no, mode}]}`;
    - `totals` is `{drifted, at_risk, compliant, unparseable}`. `drifted` means a blocking finding
      under an enforced version, `at_risk` only findings of error severity from versions in `warn`
      mode, and `compliant` neither.
  - The same caps, 413, 503 and value-free results as the dry-run.
  - Nothing is stored, audited or notified. Internal, never in OpenAPI and never routed by the gateway.
- `/internal/v1/...`
  - Service-to-service routes, never routed by the gateway:
    - `/internal/v1/authz/check` and `/internal/v1/authz/accessible-folders`;
    - `/internal/v1/authz/grantees`: the groups and identities a forwarded caller answers to;
    - `/internal/v1/authz/members/check`: may a group or service account be linked at a folder;
    - `/internal/v1/authz/principal`: resolves a forwarded `dcp_` token, never cached;
    - `/internal/v1/authz/principals/resolve`: up to 100 user names and 100 group names, each
      answered `found`, `not_found` or `unverifiable` and nothing else. Over the caps the answer is 422, and
      over the budget per principal 429 `too-many-requests`;
    - `/internal/v1/events`: `audit:read`, Global admin only, kept for polling on the Compose network.
      The public `GET /api/v1/audit/events` is the supported way to read events;
    - `/internal/v1/settings/runtime?sections=a,b`: identity only, `settings:read-runtime`. The
      stored overrides of the runtime sections that other services read; any other section is 422;
    - `GET /internal/v1/about`: every service, `settings:read`. Version, commit, build time,
      database state and migration head, answered to the forwarded caller.
