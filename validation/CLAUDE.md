# validation (package `dc_validation`, workspace member `dc-validation`)

Reusable, versioned validation rules and the checks that gate publishing. Policy Managers author
declarative rule sets (an editable draft plus immutable numbered versions) and make them mandatory
down the hierarchy; the service runs every rule out of process in a bounded sandbox and answers the
publish gate, on-demand validation and the rule-set check. The app is fail-closed: it never answers
"valid" without a verdict.

## What this module owns

- The validation service process, its database `validation` (role `validation`) and version table
  `alembic_version_validation`, and its outbox.
- Rule sets and their versions (`rule_set`, `rule_set_version`), the mandatory flag and
  `enforce_at` per version, the immutable validation runs (`validation_run`) and the platform rule
  set `odcs-structural` (plus the semantic and publication platform sets).
- The rule sandbox (`sandbox.py`): worker subprocesses that evaluate rules, with a per-rule
  deadline, a per-run budget, a memory limit and bounded concurrency.
- The validation run pipeline and the one report shape (`runs.py`, `report.py`), behind the same
  platform rules as every other service.

## What it must never import

Services import only the `dc_*` libraries (`dc_core`, `dc_auth`, `dc_odcs`, `dc_rules`). This
module must not import `dc_identity`, `dc_contracts`, `dc_audit` or `dc_mail` (import-linter
contract "Services are independent of each other"). It asks identity for decisions through
`RemoteAuthorizer` and receives contracts over HTTP; a run is a pure function of the request
bytes, so validation never calls contracts. The `dc_*` libraries never import services.

**The web process never imports the engine.** `dc_validation` may import `dc_rules.model`,
`dc_rules.ports`, `dc_rules.protocol` and `dc_rules.checks`, but never
`dc_rules.cel_engine`, `dc_rules.targets`, `dc_rules.evaluator` or `dc_rules.worker`. Only the
worker subprocess (`python -m dc_rules.worker`, started by `sandbox.py`) loads the CEL engine,
because evaluation cannot be cancelled and its memory is unbounded. The import-linter contract
"The validation web process never loads the rule engine" enforces it (`uv run lint-imports`), and
a subprocess test (`tests/unit/test_sandbox.py`) checks that the app's `sys.modules` never holds
the engine.

## Key files and entry points

### App and settings

- `src/dc_validation/main.py`: `create_validation_app`
  (`uvicorn --factory dc_validation.main:create_validation_app`; `http_client=` is a test hook).
- `src/dc_validation/settings.py`: `ValidationSettings` (`DC_` prefix, one field per variable).
  - Sandbox: `DC_EVAL_WORKERS` (2), `DC_MAX_CONCURRENT_RUNS` (4), `DC_QUEUE_WAIT_S` (2),
    `DC_RULE_TIMEOUT_MS` (500), `DC_RUN_BUDGET_S` (5), `DC_CHECK_BUDGET_S` (15),
    `DC_WORKER_MEMORY_BYTES` (1 GiB; pinned in the Helm chart, `templates/services.yaml`, and in
    `compose.yaml` for the test stack), `DC_WORKER_MAX_JOBS` (200), `DC_WORKER_READY_TIMEOUT_S` (5).
  - Batch pool: `DC_BATCH_SLOTS`. Unset, it is half of `DC_MAX_CONCURRENT_RUNS` capped at
    `DC_EVAL_WORKERS - 1`, at least 1. It is refused at start-up when it is not below
    `DC_EVAL_WORKERS` (with more than one worker) or `DC_MAX_CONCURRENT_RUNS`, so a worker is
    always left for runs; with a single worker (a development setting) the worker is shared.
  - `DC_BATCH_PAGE_BUDGET_S` (25): a page stops before its next document once the budget is spent
    or the caller disconnected (503). Keep it below contracts' `DC_VALIDATION_IMPACT_TIMEOUT_S`.
  - Page caps: `DC_MAX_BATCH_ITEMS` (25), `DC_MAX_BATCH_BYTES` (4 MiB decoded),
    `DC_MAX_BATCH_FOLDERS` (20).
  - Reference facts: `DC_MAX_REFS_PER_KIND` (200 references resolved per kind, the rest
    `unverifiable`), `DC_PRINCIPAL_CACHE_TTL_S` (45; identity's definite answers per caller).
  - Governance: `DC_MANDATORY_WARN_DAYS` (14; `0` enforces at once; negative is refused at
    start-up). `validation-migrate` reads it too, because migrations 0006, 0009, 0010 and 0011
    stamp the seeded sets' `enforce_at` with it, so set it on both or on neither.
  - Sizes: `DC_MAX_DRAFT_BYTES`, `DC_MAX_DOCUMENT_BYTES`, `DC_MAX_FINDINGS`, `DC_MAX_ATTACHMENTS`,
    `DC_MAX_ADHOC_RULE_SETS`. Rule limits are the `dc_rules.ports.Limits` fields under the same
    names (`max_expression_bytes`, `max_target_chars`, `max_rules_per_set`, `max_compiled_bytes`,
    `max_matches`, `max_matches_with_contract`, `max_fixtures_per_kind`, `max_fixture_bytes`);
    `ValidationSettings.limits()` builds them.
- `src/dc_validation/runtime_settings.py` (`effective_warn_days`, `settings_client_hook`): the
  grace period at runtime. It reads the stored `governance.mandatory_warn_days` with the caller's
  bearer (30 s cache, last good value, else `DC_MANDATORY_WARN_DAYS`) at the two runtime call
  sites: `PUT /rule-sets/{id}/mandatory` and publishing a version of a mandatory set
  (`publish_rule_set(..., warn_days=)`). Migrations 0006, 0009, 0010 and 0011 keep reading the env
  value. About reports the env default.
- `src/dc_validation/models.py` (`RuleSet`, `RuleSetVersion`, `ValidationRun`, `GlossaryPolicy`,
  outbox model), `migrate.py`, `migrations/` (0001 baseline, 0002 rule sets, 0003 mandatory, 0004
  validation runs, 0005 platform seed, 0006 semantic platform sets, 0007 pause, 0008 folder purge guard, 0009
  publication platform set, 0010 publication set version 2, 0011 glossary platform set, 0012
  glossary binding switch `glossary_policy`).

### Sandbox and report

- `src/dc_validation/sandbox.py`: `Sandbox`, `sandbox_hook` (the lifespan hook), `SandboxBusy`
  (503 `validation-unavailable`, `Retry-After: 1`) and `SandboxUnavailable`.
  - Workers spawn lazily, speak JSON lines (`dc_rules.protocol`), are recycled after
    `worker_max_jobs` jobs and run under `RLIMIT_AS` (`worker_memory_bytes`, Linux).
  - The parent kills a worker that burns `rule_timeout_ms` of user CPU time without answering
    (read from `/proc/<pid>/stat`), marks that unit `timeout` and resends the rest. A worker that is
    only starved or stalled is waited for up to a hard wall cap of 8 x the timeout; without `/proc`
    the deadline is wall-clock.
  - A worker that fails before it starts any unit is retried once on a fresh worker instead of
    blaming rule 1. The wait for a worker shares the `queue_wait_s` budget with the run slot (503
    on expiry).
  - A spent `run_budget_s` marks every unevaluated unit `run_budget_exceeded`: a rule is never
    skipped.
- `src/dc_validation/report.py`: the report model and builder. Every text in it is a rule author's
  static message or a fixed text per error code or structural keyword, never a document value.
  The optional `glossary` section and `ref_facts.terms` are None in reports stored before Phase 22.
  Changing the report shape means changing `docs/user/api-guide.md` ("Validation reports") and
  `docs/dev/api-design-decisions.md` ("Validation runs and reports"); contracts passes the report
  through as JSON.

### Rule-set authoring

- `src/dc_validation/api/rulesets.py`: the authoring routes under `/api/v1/validation` and their
  DTOs (`RuleSetOut`, `RuleSetDraftOut`, `RuleSetVersionOut`).
  - The draft PUT has no Pydantic body parameter: it reads `max_draft_bytes` after the policy
    passed and parses JSON or YAML with the dc_odcs strict loaders. The per-rule
    `PUT|DELETE .../draft/rules/{rule_key}` lets the path key win.
  - Publish takes no unit of work; it calls `publish_rule_set` with the app's session factory and
    sandbox. Author lists, deprecate and delete are here too.
  - `GET /folders/{folder_id}/available-rule-sets...`: `ruleset:read-published` is checked at the
    caller's own folder, and the result is limited to sets held by that folder's `ancestor_ids` or
    the platform scope. Never compute descendants; drafts never appear.
- `src/dc_validation/rulesets.py`: the rule-set authoring service.
  - `create_rule_set` and `save_draft` run inside the caller's `UnitOfWork`. Every draft write
    (whole draft or one rule) goes through `_store_draft`.
  - `publish_rule_set` checks the draft in the sandbox with no session or lock held, then locks the
    row and publishes only if the draft is still the checked content (If-Match plus content hash,
    412 otherwise).
  - Tables `rule_set` (folder or platform `scope`) and `rule_set_version` (migration 0002; content
    columns immutable by trigger, no delete).
  - Audit actions `ruleset.created`, `ruleset.draft_updated`, `ruleset.version_published`,
    `ruleset.version_deprecated` and `ruleset.deleted` carry rule keys and content hashes only.
  - `rulesets.fixture_changes` is the injected `changes_for`
    (`dc_odcs.diff.compare(...).as_binding()`).
- `src/dc_validation/resolution.py`: the pure mandatory resolution with an injected clock
  (`resolve_mandatory`, `restamp_on_set`, `enforced_version_no`); it never reads the clock or the
  database.
  - `rulesets.py` adds `db_now`, `load_mandatory`, `set_mandatory` and `enforce_now` around it
    (migration 0003: `rule_set.mandatory*`, `rule_set_version.enforce_at`). Mode is computed from
    the database clock. `enforce_at` moves either way through `enforce-at` (`enforce-now` only
    earlier); clear records the enforced version and set restores it.
  - `set_paused` pauses or resumes a platform set: an overlay in resolution with the same versions,
    all non-blocking `warn`, `paused: true`, and `enforce_at` untouched.
  - `reschedule_enforcement` moves a version's date to any timestamp (a past date becomes the
    database now).
  - Audit actions `ruleset.mandatory_set`, `ruleset.mandatory_cleared`, `ruleset.enforced_early`,
    `ruleset.paused`, `ruleset.resumed` and `ruleset.enforcement_rescheduled`.

### Validation runs

- `src/dc_validation/runs.py`, `ingest.py`, `api/runs.py`: the validation run.
  - `POST /internal/v1/validation/folders/{folder_id}/runs` (internal, never in OpenAPI) takes the
    caller's forwarded bearer, checks `contract:validate` itself and reads the capped body after
    the policy.
  - `execute_run` re-parses the bytes (`ingest.parse_document`; problem details are fixed per slug,
    never the `dc_odcs` text) and resolves mandatory sets (`resolve_mandatory`) and attachments
    (`resolve_explicit`; unresolvable ones become blocking findings). It evaluates with no session
    open, builds the report and stores publish runs in `validation_run`. It never calls contracts.
  - `runs.rule_ctx(facts, operation)` builds the rule `ctx`: `folder_kind`, `folder_path`,
    `organization_id` and **`operation`** (`save` or `publish`). The operation is always the run's
    server-side mode, never a caller value (the public validate route is always `save`). Only
    cel-2 units see `ctx.operation`; the worker strips it for cel-1.
  - cel-2 support: `_units` stamps each `EvalUnit.dsl_version` from the resolved version, so a
    published cel-1 version still compiles in the cel-1 environment and a cel-2 one in cel-2 within
    one run. `Sandbox.evaluate(..., previous=, changes=, refs=)` puts those bindings on the job only
    when a unit is cel-2; they come from the baseline and the reference facts below. New drafts
    always publish as cel-2.
- The public `router` in `api/runs.py`: `POST /api/v1/validation/folders/{folder_id}/validate`
  takes a raw YAML or JSON body (no Pydantic body parameter; `read_body_capped` at
  `max_document_bytes` after the policy), runs `execute_run` in save mode (nothing stored) and
  answers `ValidationOnDemandOut`. `?rule_set=<id>[@<n>]` (`parse_adhoc`, at most
  `max_adhoc_rule_sets`) become `adhoc=` attachments. An ad-hoc set that does not resolve is 422
  `rule-set-not-attachable`, raised inside `execute_run` before any sandbox work
  (`runs.not_attachable` is reused by the attach route).
- Stored-run read: `GET /internal/v1/validation/runs/{run_id}?contract_id=` (internal) serves
  `runs.read_publishable_run` to the contracts report fetch. The target resolver `runs.run_folder`
  returns the run's stored folder, where `contract:read-published` is checked with the caller's
  forwarded token. Another contract id, a non-publishable run or an unknown id is the uniform 404,
  so a run id is never an IDOR. Validation cannot tell which publishable runs became versions: a
  passed run whose publish contracts refused at the lock stays readable by id (contracts only ever
  follows `version.validation_run_id`).
- Compatibility (`compat.py`): the run request takes an optional `baseline`
  (`ValidationBaselineIn`) and `stable_major_floor`.
  - The baseline's display-only `semver` is optional and capped at `dc_odcs.MAX_VERSION_CHARS`, the
    same value contracts uses, never a smaller literal: a cap below what contracts publishes would
    be a permanent 503 for that contract.
  - `execute_run` parses the baseline like the document and diffs it with `dc_odcs.diff.compare`
    in a thread. `compat.build_compatibility` returns the report's `compatibility` section plus the
    **native** findings (`source: "native"`, blocking, no rule set): `semver-breaking-change` (a
    breaking change without a major bump above the floor) and, in publish mode only,
    `compatibility-unavailable` (an unusable baseline: fail closed). Nothing can disable them.
  - The on-demand route also takes `application/vnd.dc.validate-pair+json` (floor derived from the
    previous document). `previous` and `changes` of cel-2 rules come from the same diff.
- Reference facts (`facts.py`): `facts.build_refs` assembles the cel-2 `refs` binding once per run.
  It uses `dc_odcs.element_refs` for elements and servers, the request's `ref_facts` for contract
  links, and `authorizer.resolve_principals` plus a per-process `PrincipalCache` for people and
  teams. The routes pass `request.app.state.authorizer_factory(request)`, so identity sees the
  caller's token. Values are tri-state with a `max_refs_per_kind` cap, `unverifiable` never fails
  a rule, and the stored report gets counts only (`report.ref_facts`).
- Matching keys (MAND-01): `ValidationRunIn.term_keys` (`ValidationTermKeyIn{since}`, keys of 1
  to `dc_odcs.MAX_MATCH_KEY_CHARS` characters, at most `MAX_TERM_BINDINGS`) ride in the same
  `_TERM_SLACK` budget as `term_facts`; see "Glossary binding switch".
- Glossary term facts (BIND-02): `ValidationRunIn.term_facts` (`ValidationTermFactIn`, keys
  `dc_odcs.TERM_FACT_KEY_PATTERN`, at most `MAX_TERM_BINDINGS`; field caps restate contracts'
  `glossary/fields.py`) is carried by `RunRequest` to `facts.term_facts`, which keys `refs.terms`
  by every binding URL as written (any host) and marks a binding without a fact `unverifiable`.
  `run_body_cap` adds `_TERM_SLACK` (`TERM_WIRE_MAX_BYTES` + 64 KiB), pinned by
  `tests/repo/test_term_wire_caps_coupling.py`. The report's `glossary` section
  (`facts.glossary_section`: pointer, term id, major, version, state per binding) and
  `ref_facts.terms` counts carry ids, versions and states only. Batch dry runs send no term facts.

### Glossary binding switch

- `api/glossary_policy.py`: `GET|PUT|DELETE /api/v1/validation/folders/{folder_id}/glossary-policy`
  (read `glossary:read-approved`, write `glossary:mandate`, so Data Steward, Policy Manager and
  Global admin). Writes refuse an archived folder (409 `folder-archived`), take a transaction
  advisory lock per folder and record one `glossary_policy.set` or `glossary_policy.cleared`
  event. A level weaker than the ancestors' effective one is 409 `glossary-policy-weaker`.
  Turning a level on stamps its `enforce_at = now + effective_warn_days`; strengthening keeps
  `matching_enforce_at`; the same mode again is a no-op; `DELETE` without a row is a 204 with no
  event.
- Table `glossary_policy` (`models.GlossaryPolicy`, migration 0012): `folder_id` PK, `mode`
  (`matching|every`), `matching_enforce_at`, `every_enforce_at` (set only for `every`),
  `grace_days`, `revision`, audit columns.
- `glossary_policy.py`: the pure `resolve_glossary_policy(rows, now)` (injected clock): per level
  the earliest `enforce_at` of the chain decides and its row gives `grace_days`; a lower folder
  only adds a level.
- `glossary.py`: `load_policy_rows` (the folder and its PDP ancestors, loaded in `execute_run`'s
  read-only session) and `glossary_findings`, the native findings `glossary-binding-suggested`
  (warning, no switch), `-required` (blocks once a level asking for it is enforced and, for a
  match, `since + grace_days` has passed), `-proposed` (a proposed binding under an enforced
  switch) and `-optout` (info, the `glossaryBinding: intentionallyUnbound` marker). Matches come
  only from `ValidationRunIn.term_keys` (contracts' approved name and synonym keys of the chain
  with their `since`, `dc_odcs.column_match_keys` on both sides). Non-blocking native findings
  are listed after the rule findings (`report.native_finding`, `build_report`).
- The folder purge deletes the folder's row with no usage or purge key. The switch is
  independent of the `odcs-glossary` set's ROOT pause and reschedule.

### Rule impact (batch)

- `batch.py` and `api/impact.py`: two internal routes contracts calls, one page of documents at a
  time, with the caller's forwarded bearer.
  - `POST /internal/v1/validation/rule-sets/{rule_set_id}/dry-run` (`ruleset:dry-run` at the rule
    set's folder) evaluates one version as if enforced. A draft also needs `ruleset:read`; the
    refusal goes through `dc_auth.deps.recorded_refusal`, so the missing `ruleset:read` is a
    recorded denial.
  - `POST /internal/v1/validation/folders/{folder_id}/drift` (`governance:drift-read`) evaluates
    each document against its own folder's current mandatory resolution (`drifted`, `at_risk`,
    `compliant`).
  - Every distinct item folder gets an authorization check with the route's permission and must
    lie in the scope subtree (else the uniform 404). Caps are checked before anything else.
  - A page holds `Sandbox.batch_slot()`, takes a run slot only per document, and checks its
    `PageClock` (budget and disconnect) before each document.
  - Results are value-free (rule keys, fixed texts, at most 20 pointers per rule; contracts
    forwards pointers only to `contract:read` holders). Nothing is stored, audited or notified
    here; contracts audits each page.
  - Batch binds `ctx.operation = 'publish'` (`rule_ctx(facts, "publish")`): it judges stored
    published versions as the gate would.

### Platform rule sets

- `src/dc_validation/seed.py` and `migrations/versions/0005_seed_platform_rule_set.py`: the
  platform rule set `odcs-structural` v1 (four guarded CEL rules with fixtures), fixed ids, actor
  `system:validation-seed`.
  - The migration inserts it idempotently (`seed_statements()`, `ON CONFLICT DO NOTHING`),
    mandatory with `enforce_at = now()`, plus one outbox event. The downgrade lifts the version
    delete trigger for itself only.
  - Never edit `ODCS_STRUCTURAL_V1` (a unit test pins its hash): a change is a new constant and a
    new migration.
  - Integration tests start without the seed (`drop_platform_seed` in
    `tests/integration/conftest.py`); pass `make_stack(platform_seed=True)` to keep it.
- Semantic platform sets: `seed.ODCS_CONSISTENCY_V1` and `ODCS_REFERENCES_V1` (cel-2, mandatory,
  platform scope), inserted by migration `0006_seed_semantic_rule_sets` with
  `enforce_at = now() + DC_MANDATORY_WARN_DAYS`, so they start in warn grace. The value is read
  from `ValidationSettings` at migration time, so set it on `validation-migrate` too. Never edit
  the constants (hashes pinned in `test_seed_rules.py`). The server-reference rule checks the
  `customProperties` `server` convention that `facts.py` resolves.
- ROOT schedule routes under `/folders/{folder_id}/platform-rule-sets/{rule_set_id}`, where
  `folder_id` must be ROOT (`ruleset:mandate` at ROOT; any other folder or a non-platform set is
  the uniform 404): `POST .../versions/{n}/enforce-now` (the audited `enforce_now`),
  `PUT .../versions/{n}/enforce-at` (`reschedule_enforcement`) and `PUT .../paused`
  (`set_paused`). They are the only way to change a platform set's schedule.
- Publication platform set `odcs-publication` (cel-2, mandatory, platform scope, rolled out with
  `enforce_at = now() + DC_MANDATORY_WARN_DAYS`, so set that on `validation-migrate` too). ROOT
  pause and reschedule apply as for the other platform sets, and the messages are static text.
  - Version 1, `seed.ODCS_PUBLICATION_V1` (migration `0009_seed_publication_rule_set`): one
    **warning** rule, `published-status-active`. It fires only when `ctx.operation == 'publish'`
    and the document's ODCS `status` is not the string `active`. A draft save, on-demand validation
    and the draft validate route never show it.
  - Version 2, `seed.ODCS_PUBLICATION_V2` (migration `0010_publication_rule_set_v2`), rolled out
    like any new version of a mandatory set: `publish_counter` 2, the draft becomes the V2 content,
    one `ruleset.version_published` event, and the set description is updated too. It adds the
    **error** rule `released-status-active`: at publish, a released version (no prerelease part)
    needs ODCS `status: active`, a missing status included. `published-status-active` stays a
    warning and judges only prerelease (Preview) publishes.
  - Both rules read the document's own ODCS `version`, which is the SemVer contracts publishes
    (contracts gates the exact stored bytes and re-checks their hash under the lock), so no `ctx`
    field is needed. Only a string shaped like a SemVer prerelease (`^[0-9]+[.][0-9]+[.][0-9]+-`)
    counts as a Preview; anything else is judged as a release (fail closed).
  - A warning-severity finding never blocks, in warn grace and after `enforce_at` alike. In grace,
    v1 and v2 both report (non-blocking `warn`); once v2 is enforced, v1 drops out and the error
    blocks.
  - Never edit the constants (hashes pinned in `test_seed_rules.py`).
- Glossary platform set `odcs-glossary`, `seed.ODCS_GLOSSARY_V1` (migration
  `0011_seed_glossary_rule_set`; cel-2, mandatory, platform scope, `enforce_at = now() +
  DC_MANDATORY_WARN_DAYS`). Its rules read `refs.terms` for every node with
  `authoritativeDefinitions` where `dc_odcs.terms.iter_properties` reads bindings. Four checks, each
  shipped twice with one condition: for columns (`$.schema[*]..properties[?@.authoritativeDefinitions]`)
  and, with the key suffix `-items`, for array `items` at any depth
  (`$.schema[*]..[?@.items.authoritativeDefinitions].items`):
  - `term-binding-resolves` (error): a `not_found` fact.
  - `bound-column-conforms` (error): for an `approved`, `superseded` or `deprecated` fact, the
    column's `logicalType`, `logicalTypeOptions.format`, `unit` custom property and allowed values
    (3.2 `enum`, else the first 3.1 `invalidValues` quality entry) equal the fact, and its
    classification is not weaker (public < internal < confidential < restricted). A key the fact
    leaves empty is not compared; a key the column leaves out while the fact sets it differs.
  - `term-binding-current` (warning): `superseded` or `deprecated`. `term-binding-proposed`
    (warning): `proposed`.
  - `unverifiable` never fails. ROOT pause and reschedule apply as for the other platform sets and
    are independent of the per-folder glossary switch. Never edit a released constant (hash pinned
    in `test_seed_rules.py`); `tests/integration/test_glossary_rule_set.py` proves warn, enforce,
    pause, the warnings and an `items` binding.

### Folder usage and purge

- `folder_purge.py` and `api/folder_usage.py`: identity calls
  `GET /internal/v1/validation/folders/{folder_id}/usage` (counts only: mandatory folder rule sets
  are in use and block a folder delete, the others are unused) and `POST .../purge`, with the
  caller's forwarded bearer (`folder:delete`, Global admin only; internal).
- The purge removes the unused sets and all their versions under the transaction-local
  `dc.folder_purge` setting that migration 0008 teaches the version delete trigger (honoured only
  for non-mandatory folder sets). It answers 409 while a mandatory set is left and writes one
  counts-only `folder.purged` event. `validation_run` rows stay.

## Tests

- Unit (no Docker): `uv run pytest -m unit validation` (the report, resolution, sandbox with a fake
  worker, seed rules and ad-hoc parameter tests).
- Integration (needs Docker): `uv run pytest -m integration validation`
- Hostile rules: `validation/tests/integration/test_hostile_rules.py` (hostile published versions
  bounded and failing closed through the real routes, an exhausted run budget never skips a rule),
  `shared/dc-rules/tests/unit/test_hostile_engine.py` (engine level) and, on the Linux stack,
  `bash scripts/e2e.sh tests/e2e/test_phase5_hostile_rules.py` (a memory bomb is refused with
  `memory_exceeded`, never `timeout`).
- Rule-set journey through the gateway: `bash scripts/e2e.sh tests/e2e/test_phase5_rules_journey.py`
  (a mandatory set that is enforced blocks a publish until the contract is fixed, an attached
  error rule blocks too, and on-demand validation works for a reader).
- Semantic-check and rule-impact journeys through the gateway: `bash scripts/e2e.sh
  tests/e2e/test_phase6_semantic_journey.py tests/e2e/test_phase6_rule_impact_journey.py` (a
  breaking change refused with `semver-breaking-change` until a major bump, the seeded semantic
  sets warning in grace, a dry-run and a drift report).
- Classifier and corpus: `shared/dc-odcs/tests/unit` (the golden corpus and the rule-table
  completeness gate); the datacontract-cli oracle is opt-in and never part of the gate.
- Route policy walker: `validation/tests/unit/test_route_policies.py` (an exact `EXPECTED` table of
  method, path and permission; `min_routes` is its size).
- Glossary switch: `validation/tests/unit/test_glossary_policy_resolution.py`,
  `test_glossary_findings.py` and `validation/tests/integration/test_glossary_policy.py` (routes,
  access, audit, warn then block, purge).
- Integration stack: `make_stack()` in `validation/tests/integration/conftest.py` runs identity and
  validation in one process (modules need `pytest.mark.asyncio(loop_scope="session")`).
- Whole repo gate: `bash scripts/ci.sh`.

## Platform rules that apply here

- Every route is declared with `require(...)` or `public()` on a `PolicyRouter` and listed in the
  walker test. Authorization goes through identity's decision API (`remote_authorizer_factory`);
  failure to get a decision answers 503, never allow.
- One `uow.audit(...)` per business write with allow-listed `__audit_fields__`.
- Errors are RFC 9457 problems with `urn:dc:problem:<slug>` types listed in
  `docs/user/api-guide.md` ("Problem details").
- Own migrations and version table; never touch another service's database.
- Rules are declarative data only; no user-supplied code is ever executed (project constraint).

## Skills

- `.claude/skills/validation-service/SKILL.md`: how to add rule-set routes, change the report, add
  a limit and evolve the platform rule sets.
- `shared/.claude/skills/rules-engine/SKILL.md`: rule fields, bindings and the `cel-1` and `cel-2`
  surfaces.
- Repo-level skills (for example run-stack, add-route, add-migration, security-first and
  keep-docs-current) live in the root `.claude/skills/`.
