# shared (libraries `dc-core`, `dc-auth`, `dc-odcs`, `dc-rules`)

The platform libraries every service builds on. Each is its own uv workspace member under
`shared/` with its own `pyproject.toml`, `src/` and `tests/`.

## What this module owns

- `dc-core` (`dc_core`): service factory and middleware, route policies, problem details, unit of
  work and audit check, outbox relay, event envelope and transport boundary, Alembic helpers,
  settings, logging, HTTP client factory, shared pytest plugin, the capped raw-body reader
  (`body.py`), the strong `If-Match` evaluation (`conditional.py`), the platform settings models
  (`platform_settings.py`), the name rule (`names.py`), the mail wire contract (`mail.py`) and the
  mail secret envelope (`secret_box.py`).
- `dc-auth` (`dc_auth`): issuer registry, async JWKS cache, token verification into a typed
  `Principal`, the `Authorizer` protocol and its remote client, the `require()` route policy, the
  in-process fake issuer for tests, the Entra issuer kind (`IssuerConfig.kind`, `tenant_id`), opaque
  `dcp_` token resolution (`opaque.py`), `roles.py` (the role, permission and grant-ceiling tables
  as frozen data, with `access`, `interactive_only` and `READ_PERMISSIONS`), `oracle.py` (the
  brute-force access reference used to prove identity's SQL evaluator) and `about.py`.
- `dc-odcs` (`dc_odcs`): strict ODCS parsing, the `apiVersion`/`kind`/`id` gate, vendored ODCS
  JSON Schemas (v3.1.0 and v3.2.0, with a manifest recording their source), the structural
  report, the breaking-change classifier `dc_odcs.diff`, `element_refs`, `refs`, `pointer` and
  `terms`.
- `dc-rules` (`dc_rules`): the declarative rule engine core, pure and with no I/O (see the
  dc-rules section below).

## What it must never import

- The `dc_*` libraries never import a service (`dc_identity`, `dc_contracts`, `dc_validation`,
  `dc_audit`, `dc_mail`); `uv run lint-imports` enforces it ("Shared libraries never import
  services").
- `dc_rules` imports no other `dc_*` package at all (import-linter contract "dc_rules is pure").
- `dc_auth` may import `dc_core`. `dc_core` imports no other `dc_*` library: this is a convention
  that no import-linter contract checks, so keep it in review.
- Services import only these libraries.

## Key files and entry points

### dc-core

- `app.py` (`create_app`, `EncodedPathGuard`, `read_session`), `policy.py` (`PolicyRouter`,
  `public`, `assert_all_routes_have_policy`), `problems.py` (`ProblemError`,
  `install_problem_handlers`), `uow.py` (`UnitOfWork`, `AuditColumnsMixin`, `OutboxMixin`),
  `relay.py`, `settings.py`, `db.py` (engine, metadata and session factory), `actor.py` (`Actor`,
  built from the verified principal only, and `system_actor`), `http.py` (`make_client`, the only
  place an httpx client is built).
- `migrations.py` (`migration_cli`, `run_alembic`, `run_env`): `run_env` is the body of every
  service's `migrations/env.py`.
- `openapi.py` (`build_openapi`, `PROBLEM_SCHEMA`, `BEARER_SCHEME`): the one OpenAPI
  post-processor `create_app` installs for every service. It sets tags, the policy-derived
  `bearerAuth` or `security: []`, the common problem statuses, and every 4xx/5xx as
  `application/problem+json` with the shared `Problem` schema. `PROBLEM_SCHEMA` must stay
  byte-identical across services: changing it changes every service document and the gateway
  merge. Checked by `tests/repo/test_openapi_completeness.py`.
- `security_headers.py` (`SecurityHeadersMiddleware`, outermost in `create_app`): `nosniff` and a
  default `Cache-Control: no-store` on every response. A handler's own value wins, and the
  service's own `openapi.json` is exempt.
- `body.py` (`read_body_capped`): refuses early on `Content-Length`, aborts the stream past the cap,
  answers 413 `payload-too-large`. Call it only after the policy dependency passed.
- `conditional.py` (`require_if_match`, `if_match_ok`, `parse_etag_list`): strong comparison, 428
  without the header, 412 on a stale or weak tag, `*` matches an existing resource; problems never
  echo the header. Contracts and validation both use `body.py` and `conditional.py`.
- `nul_guard.py`: `NulGuardRoute` (the default route class of `PolicyRouter`) refuses a NUL or a
  lone UTF-16 surrogate (U+D800 to U+DFFF) in query parameters and parsed JSON bodies with a 422
  before authentication. Helpers: `find_unstorable` (pointer and detail), `find_nul` (pointer
  only), `nul_problem(..., detail=)` and `NoNulStr` for raw-body routes and hand-validated DTOs.
  The names keep `nul` but every helper covers both cases.
- `events.py`: the envelope (`build_envelope`, with an optional flat `detail` added only when the
  outbox row has a non-null `detail`, which only identity's denial rows set), `subject_for(...,
  prefix=)` (`SUBJECT_PREFIXES` = `audit`, `access`), `ACCESS_STREAM` (`ACCESS`, subjects
  `access.>`, created by the audit service) and `build_access_envelope` (category `access`,
  `before`/`after` None, a UUIDv7 `event_id` that is also the `Nats-Msg-Id`).
- `access.py`: `AccessLog`, the best-effort side channel for access events.
  - `record()` is sync, O(1) and never raises. The queue is a bounded drop-oldest deque (default
    10 000) flushed in batches of 100 at least every second.
  - Each publish is bounded by a timeout, with backoff after a failure. Every loss is counted by
    reason (`queue_full`, `publish_failed`, `invalid`, `shutdown`) and warned on the first and
    every 1000th drop.
  - `access_log_hook(settings)` runs it only when `nats_url` is set (otherwise
    `app.state.access_log` is None and producers do nothing) and flushes for 2 s on shutdown.
- `platform_settings.py`: the one place that knows the settings sections.
  - Pydantic section models with `extra="forbid"` and every field optional: `EntraSettings`,
    `Banner`, `PlatformSettings` (with `audit_retention_days`, `0` or 90 to 36500),
    `NotificationsSettings`, `GovernanceSettings` and `SecuritySettings`. Every bound lives in the
    model; checks that need identity data (supported ODCS versions, the lockout rules) stay in
    identity.
  - `SECTIONS` holds every section; `RUNTIME_SECTIONS` (`platform`, `notifications`,
    `governance`) are the ones other services read. `SecuritySettings` is identity-only and never
    in `RUNTIME_SECTIONS`: sign-in switches, credential ceiling, `max_active_tokens` (1 to 1000),
    session and idle limits (idle at most the session length), lockout thresholds, a password
    length floor of 12 and four character rules, all strict booleans.
  - `GovernanceSettings`: `mandatory_warn_days` (0 to 365), `default_odcs_api_version`
    (`^v\d+\.\d+\.\d+$`), `require_lifecycle_reason`.
  - `NotificationsSettings`: `email_templates`, `sender`, `retry_schedule_s`, `max_attempts`,
    `sunset_lead_days`, `webhook_allowed_hosts`.
  - The default email texts (`DEFAULT_EMAIL_SUBJECTS`, `DEFAULT_EMAIL_BODY`) and the safe template
    functions `validate_template` and `render_template`. One tokenizer accepts `{{`, `}}` and
    allow-listed `{name}` only (`SUBJECT_PLACEHOLDERS`, `BODY_PLACEHOLDERS`): no `str.format`, no
    attribute or index access.
  - `check_host_pattern` and `webhook_host_allowed`: the webhook host list is mandatory, an empty
    list allows nothing, and it only narrows the other webhook checks. Also
    `check_email_address` and `notifications_defaults`.
  - The versioned export (`EXPORT_FORMAT` `contractum-settings`, `build_export`, `parse_export`
    raising `SettingsImportError` with a JSON pointer) and `normalise_section`.
  - `RuntimeSettingsClient` (30 s cache, last good value on failure, `None` only when a section was
    never read, `invalidate()`). On `None` the caller uses its Helm or env default; a setting that
    narrows a security control must fail closed instead.
- `names.py`: the one rule for user-entered names (`NameRule` Pydantic marker, `check_name`,
  `first_disallowed`, `code_point`, `NAME_RULE_HINT`). Letters, marks, numbers, space and
  `- _ . , ( ) & ' / : # + @` only; the 422 names the first offending character as `U+XXXX`.
- `mail.py`: the mail service wire contract (`MailSendIn`, `MailSendOut`, `MAIL_SEND_PATH`, the
  caps, `MailOutcome`) and the pure address and port checks identity and mail share.
- `netguard.py`: the IPv6-to-embedded-IPv4 unfolding both destination guards (mail servers,
  webhook targets) share. What counts as forbidden stays each guard's own policy.
- `secret_box.py`: the RSA-OAEP envelope for mail secrets. Identity seals with the public key, only
  the mail service opens with the private key, and the OAEP label binds the ciphertext to its slot,
  key id and destination.
- `logging.py`: structured JSON logs with secret scrubbing (see the shared-mechanisms skill).
- `testing.py`: the shared pytest plugin (see Tests).

### dc-auth

- `deps.py`: `authenticate`, `require`, `unit_of_work`, `auth_lifespan` and `recorded_refusal`. The
  last one is the uniform 404 for a refusal derived from `Decision.permissions`, raised after an
  authorization check of the decisive permission has recorded the denial; it is 503 when that
  check cannot answer.
- `verify.py` (including the Entra mapper), `issuers.py`, `jwks.py`, `opaque.py`, `principal.py`.
- `authorizer.py`: the `Authorizer` protocol, the `GranteeAuthorizer` and `AncestorAuthorizer`
  sub-protocols, `Decision.permissions`, and `FolderScope` with `excluded_subtrees` and `covers()`.
  `AncestorAuthorizer.accessible_folders_with_ancestors` answers the scope plus the ancestor ids of
  every folder in it, from the folder tree only (never from grants, so a block flag cannot hide
  ROOT or an Organization), never a folder the scope covers.
- `authz_wire.py`: wire models, `MEMBER_TYPES`, `passthrough_problem` and `PrincipalResolveOut`;
  also `CheckContext(service, route)`, `UNKNOWN_CONTEXT` and `check_context(request)` (the app's
  `service` and the matched route template, never a raw URL). `AuthzCheckIn.service` and `.route`
  are lenient: an invalid value becomes None and is recorded as `unknown`, never a 422.
- `remote.py`: `RemoteAuthorizer(..., context=...)` sends `service` and `route` in every check body
  and forwards the caller's `X-Request-ID` on every post, so identity's denial row carries the
  caller's service, route template and request id. `RemoteAuthorizer.resolve_principals` asks
  identity's `POST /internal/v1/authz/principals/resolve` for tri-state user and group existence;
  an identity problem is `unverifiable`, never a false `not_found`.
  `accessible_folders_with_ancestors` sends `include_ancestors` to `accessible-folders`, and
  `lookup_principals` asks `POST /internal/v1/authz/principals/lookup` for the typed id
  (`PrincipalRef`) of each owner name, found only, in chunks of 100. `known_principals` asks
  `POST /internal/v1/authz/principals/known` which typed ids name a live user or group. All three
  raise `AuthorizerUnavailable` on any identity problem, so an owner is never stored from a guess.
- `roles.py`: the authorization model as frozen data. Examples of permission groups:
  - `audit:list` (principal-level read, the route gate of the public audit query; any
    non-restricted principal, PATs and keys included) and `audit:query` (folder-evaluated read,
    never a route gate: the audit scope, held by Global admin, Global reader, Org admin, Project
    admin and Team admin).
  - `ruleset:dry-run` (Policy Manager, Global admin) and `governance:drift-read` (Policy Manager,
    Org admin, Global admin).
  - `settings:read` and `settings:write` (ROOT, Global admin only, write interactive only) and the
    principal-level `settings:read-public` and `settings:read-runtime`.
- `about.py`: the internal `GET /internal/v1/about` router factory
  (`about_router(service, session_factory=, version_table=, setting_defaults=)`, gated by
  `settings:read`) that all five services include.
- `oracle.py` (`scope_ancestors` and `ancestors_outside` included), `testing.py` (`FakeIssuer`,
  `FakePrincipalDirectory` with `lookup_principals` and `known_principals`, and
  `OracleAuthorizer`, an `AncestorAuthorizer` answered by the oracle over an in-memory tree).

### dc-odcs

- `__init__.py` (the public surface), `gate.py`, `loader.py`, `validate.py`, `extract.py`,
  `errors.py`, `schemas/`.
- `diff/` (`model.py`, `normalise.py`, `walk.py`, `table.py`, `bounds.py`, `bindings.py`): the one
  breaking-change classifier, pure stdlib. It normalises keyed collections, walks both documents and
  classifies through the rule table. `bindings.py` (`binding_changes`) adds the glossary binding
  rows: a rebinding or a pin moved to another major is breaking, a removed binding a warning, an
  added one info. Public names: `compare`, `required_bump`, `Change`, `DiffResult`, `BumpVerdict`,
  `CLASSIFIER_VERSION` = `odcs-compat-2`. At most `MAX_DIFF_CHANGES` (10,000) changes;
  `before`/`after` values only for `value_allowed` attributes (a binding row carries only
  `"<term id>/<major>"`). The golden corpus and the
  rule-table completeness gate are in `tests/unit`; the datacontract-cli oracle is opt-in and
  never in the lock.
- Two opt-in datacontract-cli oracles live in `tests/oracle` (`-m oracle`, a throwaway
  `uv run --no-project --with datacontract-cli==<version>` environment): `run_oracle.py` checks
  the breaking-change classifier, and `run_lint_oracle.py` lints the bound fixtures
  (`tests/fixtures/bound-v3.1.0.json`, `bound-v3.2.0.yaml`) with 1.2.11. Run the lint proof with
  `uv run pytest -m oracle shared/dc-odcs/tests/oracle/test_lint_oracle.py`. The fixtures are
  built from `tests/golden/picker_columns.json`, the column the field picker writes per ODCS
  version. The UI keeps a byte-identical copy (`tests/repo/test_picker_golden_sync.py`).
- `element_refs.py` (`reference_inputs`, `resolve_internal`): the elements and servers a document
  references, resolved against the document itself, tri-state.
- `refs.py` (`extract_contract_refs`): `distinct="target"` for the reference index and
  `distinct="raw"` for link facts, so each link string gets a fact. Past `max_refs` (default
  `MAX_REFS` = 1000) it raises `TooManyLinks` (`errors.py`) and never returns a shortened list;
  `parse_contract` turns that into 422 `too-many-links` (`too_many_links`). `MAX_VERSION_CHARS`
  = 255 (the `semver` library's own limit) is the one cap on version text that contracts and
  validation exchange: a baseline's `semver` and a link's pinned version. Both services import
  it, never a literal.
- `pointer.py` (`string_at(document, pointer)`): the one RFC 6901 string lookup that contracts'
  `link_facts` and validation's `facts` share; it never raises.
- `gate.py` holds `MAX_ODCS_ID_LENGTH` (255), exported from the package root.
- `terms.py`: the glossary name helpers and the binding extractor, pure stdlib, imported as
  `dc_odcs.terms`. `normalise_name` is the one key for term names, synonyms and column names (NFKC, linear split,
  casefold, trivial plural; input cap `MAX_NAME_INPUT_CHARS` = 512, key cap `MAX_NAME_KEY_CHARS`,
  `ValueError("name too long")` past either). `name_initial` is the A-Z strip letter or `#`.
  `BUILTIN_ABBREVIATIONS` is the frozen built-in list, and `abbreviation_variants(key,
  abbreviations)` expands both ways, at most `MAX_VARIANTS` (32), from the mapping the caller
  passes only. The binding extractor: `parse_term_binding_url` (the glossary URL path on any
  host, major only), `iter_properties` (every schema property, nested `properties` and `items`,
  iterative) and `extract_term_bindings` (raises `TooManyLinks` past `MAX_TERM_BINDINGS` = 1000).
  `tests/golden/term_bindings.json` pins it against the contract link rules. The term-fact wire
  constants shared by contracts and validation: `term_fact_key(term_id, major)` (the canonical
  `"<lowercase uuid>/<major>"`), `TERM_FACT_KEY_PATTERN`, `TERM_FACT_STATES` and
  `TERM_WIRE_MAX_BYTES` (2 MiB, the most `term_facts` and `term_keys` contracts sends in one run
  request). The matching helpers of the mandatory-binding switch: `match_key` (`normalise_name`
  cut to `MAX_MATCH_KEY_CHARS` = 256, the cut of contracts' stored term keys), `column_match_keys`
  (one `ColumnMatchKey(pointer, key, qualified)` per named property; a name in
  `RESERVED_COLUMN_KEYS` (`id`, `name`, `status`, `code`) yields only the key of
  `"<owner> <name>"`, the owner being the nearest named parent property or schema object, keyed
  on its own first so its last word is singular: `orders` gives `order id`) and
  `is_opted_out` (the `customProperties` entry `OPT_OUT_PROPERTY` = `glossaryBinding` with
  `OPT_OUT_VALUE` = `intentionallyUnbound`).

### dc-rules

- `model.py` (`RuleDef`, `RuleSetContent`, canonical JSON and content hash), `ports.py` (the
  `ExpressionEngine` and `Targeter` ports, `BoundCondition`, `Limits`, `ErrorCode`),
  `cel_engine.py` (the CEL adapter over `cel-expr-python`, with the `cel-1` and `cel-2` surfaces;
  `bind` converts the job-wide bindings once per rule and leaves every error to the per-node
  path), `targets.py` (the strict RFC 9535 JSONPath adapter), `evaluator.py` (`evaluate_rule`),
  `normalize.py` (`normalize_document`), `functions.py` (the `dc.*` helpers such as
  `dc.type_coherent`).
- `checks.py`: the rule-set check (`static_problems`, `check_units`, `assemble_check`,
  `FIXTURE_CODES`; the worker answers its units). `check_units` takes an injected `changes_for`, so
  fixture `changes` come from the caller's classifier and `dc_rules` imports no other `dc_*`
  package.
- `protocol.py` (`LimitsWire`, `EvalUnit`, `CheckUnit`, `EvaluateJob`, `CheckJob`, `UnitResult`,
  the start, done and end markers): the JSON-line wire between the sandbox and the worker.
- `worker.py` (`serve`, `main`, the compile cache and the `RLIMIT_AS` limit): the subprocess main
  loop, run as `python -m dc_rules.worker`.
- `cel-2` binds `previous`, `changes` and `refs` on top of cel-1's `this`, `contract` and `ctx`.
  `refs` holds `elements`, `servers`, `contracts`, `principals`, `teams` and `terms`
  (`checks.EMPTY_REFS` when the caller has none; `probe_bindings` carries 100 entries of each,
  so the scale probe exercises a rule over `refs.terms`). It also adds the `dc.*` functions and
  the cel-2-only `ctx.operation` (`save` or `publish`; the worker strips it for cel-1). A stored cel-1 version always compiles in the cel-1 environment, so its
  semantics never change.
- Only the validation worker imports the engine modules (`cel_engine`, `targets`, `evaluator`).
  The validation web process uses `model`, `ports`, `protocol` and `checks` and loads no engine.

## Tests

- Unit (no Docker): `uv run pytest -m unit shared`
- Integration (needs Docker): `uv run pytest -m integration shared`
- `shared/dc-core/tests/unit/test_route_policies.py` proves the walker fails on an undeclared
  route (a deliberately unguarded fixture app).
- The shared pytest plugin `dc_core.testing` also holds `release_library_caches()`. The root
  `conftest.py` runs it after every test, so FastAPI's and SQLAlchemy's process-wide caches let go
  of the test's apps, engines and dialects and the session's heap stays flat.
  `contracts/tests/integration/test_session_heap.py` fails when a closed stack leaves one alive.
- Whole repo gate: `bash scripts/ci.sh`.

## Platform rules that apply here

- Parsing depth cap: `dc_odcs.loader.MAX_NESTING_DEPTH` (128 nested mappings and sequences, a
  module constant) is enforced inside `load_yaml` and `load_json`. `load_yaml` aborts the event
  stream at the first over-deep collection, because PyYAML's scanner is super-linear in flow
  nesting; `load_json` runs a linear, string-aware bracket pre-scan. Over-deep input raises
  `NestingTooDeepError` (a `ValueError`, fixed detail), which every caller maps to 422
  `malformed-document`. Any new code that parses user YAML or JSON must go through these loaders,
  never `yaml.load` or `json.loads` directly.
- A change to a public contract here is a change to every service: update the callers and run the
  whole suite (`bash scripts/ci.sh`).
- The route-policy mechanism (`require()` or `public()` on a `PolicyRouter`, walker test with an
  allow-list, `min_routes` and `known_permissions`) lives here; services only use it. Every
  permission string must be a key of `dc_auth.roles.PERMISSIONS`.
- One `uow.audit()` per business write with allow-listed `__audit_fields__` is enforced by the
  check in `dc_core.uow`.
- Problems are RFC 9457 with `urn:dc:problem:<slug>` types listed in
  `docs/user/api-guide.md` ("Problem details").
- Migrations belong to services; the shared helpers only provide the common table shapes
  (`audit_columns`, `outbox_table`) and the CLI.

## Skills

- `.claude/skills/shared-mechanisms/SKILL.md`: the public contracts of dc-core, dc-auth (roles,
  oracle, scopes) and dc-odcs and how to change them.
- `.claude/skills/rules-engine/SKILL.md`: rule fields, bindings, the `cel-1` and `cel-2` surfaces,
  authoring guards, error codes and the dc-rules import boundary.
- Repo-level skills (for example run-stack, add-route, add-migration, security-first and
  keep-docs-current) live in the root `.claude/skills/`.
