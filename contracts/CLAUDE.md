# contracts (package `dc_contracts`, workspace member `dc-contracts`)

Stores ODCS data contracts inside folders of any kind (ROOT, Organization, Project, Team) and
serves them back, byte for byte.

## What this module owns

### Contracts, templates and lists

- Contract creation (`POST /api/v1/contracts/folders/{folder_id}/contracts`), metadata, the
  document endpoint, list and `q` search (keyset pagination, no totals).
- Any-level placement: create routes check only `require_writable_folder` (an archived subtree is
  409), with no folder-kind gate.
  - The ODCS id scope is `repo.odcs_scope_id`: the Organization id for a contract at or below an
    Organization, the ROOT folder id for a contract directly at ROOT. It is stored in
    `contract.organization_id`, whose unique constraint is the rule.
  - The API exposes `organization_id` null for a ROOT contract (`public_organization_id`).
- Templates (`/api/v1/contracts/folders/{folder_id}/templates`, `/templates/...`): an editable draft
  plus immutable numbered published versions that can be deprecated; availability to the folders
  below (`available-templates`) and create-from-template (`.../contracts/from-template`).
- List order: `GET /api/v1/contracts/contracts` takes `sort=id` (default) or `sort=name` (the
  Folders tree's per-folder query).
  - The name key is `left(lower(coalesce(nullif(name,''), odcs_id)), 128)` then the id
    (`search.py` `name_sort_key`). The `n:`-prefixed cursor (`encode_name_cursor`,
    `decode_name_cursor`) carries that key, so the next page takes the key from the cursor only and
    never looks the row up. It is strict (one position, one cursor), and a cursor of the other sort
    is 422.
  - The list row's `version.deprecated` (required) is true when the head version is deprecated; it
    is also returned to metadata-only callers.
  - The per-folder tree statement is backed by `ix_contract_folder_id` (`folder_id`, `id`;
    migration 0019). Without it the plan is a sequential scan; `test_tree_query_plan.py` pins the
    index.
- Metadata-only reads for Policy Managers (`contract:read-metadata`, content fields redacted) and
  lists trimmed to the folders the caller can see (empty page, never 403).
- Soft delete and restore of a contract, and the reference guard that refuses a delete while another
  contract's published version links to it.
- Database `contracts` (role `contracts`), version table `alembic_version_contracts`.

### Business glossary

- The `dc_contracts.glossary` package and the second router, `api/glossary.py`
  (`PolicyRouter(prefix="/api/v1/glossary", tags=["glossary"])`, registered in `main.py`; the
  walker test declares the prefix in `extra_prefixes`).
- Routes: propose `POST /folders/{folder_id}/terms` (`glossary:propose` at the path folder), approve
  `POST /proposals/{version_id}/approve` (`glossary:approve` at `proposal_folder`, interactive
  only), and the single reads `GET /terms/{term_id}` and `GET /terms/{term_id}/versions/{ref}`
  (`glossary:list`, then `visibility.is_term_visible`; a hidden term raises
  `recorded_refusal(request, visibility.decisive_permission(term), term.folder_id)`).
- Change proposals `POST /terms/{term_id}/proposals` and the no-write
  `POST /terms/{term_id}/change-check` (both `glossary:propose` at `term_folder`). The proposal
  route also proposes a rejected or withdrawn never-approved term again (`propose_again`, same
  term id, a new-term version 1.0, event `proposed`); the change check answers 409
  `term-not-approved` for it.
- Decisions: reject `POST /proposals/{version_id}/reject` (`glossary:approve` at
  `proposal_folder`, interactive only, body `{reason}` 1-1000 characters), withdraw
  `POST /proposals/{version_id}/withdraw` (`glossary:propose` at `proposal_folder`, proposer only,
  else 403 `proposal-not-yours`) and deprecate `POST /terms/{term_id}/deprecate`
  (`glossary:deprecate` at `term_folder`, optional `replaced_by_term_id`). There is no delete
  route.
- `glossary/compat.py`: the term's own change classifier, apart from `dc_odcs.diff`. `RULES` maps
  every content column of `GlossaryTermVersion` to `minor` or `breaking` (a completeness test in
  `tests/unit/test_glossary_compat.py` fails on a column without a rule); `classify(base,
  proposed)` answers the change, fixed reason codes, `lowered` (lower level or PII yes to no) and
  the changed field names, or raises `NoChange`.
- `glossary/service.py`: `propose_term`, `propose_change` and `plan_change` (lock the term, 409
  `term-deprecated`, `term-has-pending-proposal` or `term-not-approved`, classify against the
  current approved version, provisional number), `approve_proposal` (lock the term with
  `locked_term`, re-read the version, 409 `term-proposal-decided`, then 403 `self-approval-refused`
  unless `glossary:approve-own` is in `Decision.permissions`, which flags `self_approved`, then
  403 `classification-downgrade-refused` for a lowered proposal without
  `glossary:approve-downgrade`, then `chosen_change`: never below `computed_change`, else 422
  `change-type-too-low`; the final number follows the current approved version, which becomes
  superseded), the review date (`review_date`, 12 months by default), `resolve_version_ref` and
  `stable_url`.
  - Every decision starts with `locked_proposal` (term lock, version re-read, 409
    `term-proposal-decided`). `reject_proposal` applies the four-eyes rule (403
    `self-approval-refused` without `glossary:approve-own`) but not the downgrade rule, and stores
    the reason in `decision_reason` only (never in the event). `withdraw_proposal` records no
    decider. A never-approved term follows its proposal to `rejected` or `withdrawn`; an approved
    term stays approved and its pending slot is free.
  - `deprecate_term` locks the term and the successor in id order; a deprecated term is a no-op
    with no event; not approved is 409 `term-not-approved`, a pending proposal 409
    `term-has-pending-proposal`; the successor must be another approved term the caller sees
    (`is_term_visible` with scopes read before the lock), else one 422 at
    `/body/replaced_by_term_id`. A deprecated term keeps resolving and no longer reserves its name.
  - The owner is checked by `check_owner`: the caller itself, or a typed id
    `RemoteAuthorizer.known_principals` confirms; else 422 at `/body/owner`, 503 on an outage.
  - Related terms (`related_term_ids`, at most 20, no repeats): propose, change and propose again
    call `check_related_terms` before any lock (after `precheck_change` for a change). Each must
    be another approved term the proposer sees; unknown, hidden, unapproved and self are one 422
    at `/body/related_term_ids` (`RELATED_TERM_REFUSED`), and the scopes are read for every
    non-empty list. The change check skips it, like the owner check.
  - Every route that answers a `GlossaryTermOut` goes through `api/glossary._term_answer`:
    `related` holds the head version's related terms the caller sees
    (`visible_related_terms`, hidden ones left out; identity is asked only when there are any)
    and `pending_proposal` summarises the `proposal` it was given, which only read-scope callers
    (and the proposer's own answer) get. `_Scopes` asks identity at most once per request.
  - Ids of other terms never leave unfiltered: `_version_out` takes the visible set
    (`_visible_terms`) for `related_term_ids`, and the history trims `replaced_by_term_id`.
    Because a caller cannot send a hidden id back, `service.keep_hidden_related` re-adds the
    head's hidden related ids in `propose_change` (under the term lock) and the change check.
- `glossary/matcher.py`: one folder chain (the folder, every folder above and every folder below)
  holds one approved term per normalised name or synonym (`glossary_term_key` kinds `name` and
  `synonym`, never `abbreviation`); siblings may reuse a name and a deprecated term reserves
  nothing. `chain_conflicts` reads the whole chain whatever the caller sees; `lock_name_keys` takes
  one `pg_advisory_xact_lock` per key in sorted order.
  - `approve_proposal` locks the keys and raises `NameTakenError` after the review date and
    before the write; the approve route rolls the unit back, then loads the approver's scopes and
    raises `service.name_taken(first_visible(...))`: 409 `term-name-taken`, named (with
    `conflicting_term`) only for a visible term, else the fixed generic detail. Never call
    identity under the term lock.
  - Propose, change and propose again call `refuse_visible_name_conflict` before any lock
    (change and propose again after `precheck_change`, so the state 409s answer first): only a
    conflict the proposer sees is refused there.
  - `similar_terms` backs `GET /similar?name=&folder_id=&exclude_term_id=` (`glossary:list`, then
    `check(glossary:read-approved, folder_id)`: an unknown or unreadable folder is the 404): up
    to 5 visible approved or proposed terms in the chain by trigram `similarity` at 0.5
    (transaction-local), exact first, with `reason` (`same_name`, `synonym_of`, `similar_to`) and
    `blocking` (exact approved match).
- `glossary/term_matches.py` backs `POST /term-matches` (`glossary:list`, then
  `check(glossary:read-approved, folder_id)`: an unknown or unreadable folder is the 404), the
  draft editor's hints. A read: no unit of work, no event, no count.
  - `column_matches`: a column matches when `keys.term_key(column)` equals a `glossary_term_key`
    row of any kind (exact, never trigram, because a later publish rule enforces the same match).
    Approved or proposed terms under `visible_terms_clause`, only in the folder and its ancestors
    (never below, never a sibling). At most `MAX_TERMS_PER_COLUMN` (5) per column with `more`;
    approved first, then name, synonym, abbreviation. Caps: `MAX_MATCH_COLUMNS` (1000) names of
    `MAX_MATCH_COLUMN_CHARS` (512), more is 422.
  - `resolve_binding_specs`: per distinct `(term_id, major)` (at most `MAX_TERM_BINDINGS`), the
    newest approved or superseded minor (the `/versions/{major}` resolution), or a never-approved
    term's proposal when `can_read_proposals`. A visible term outside the chain is
    `outside_chain` (name only). Unknown, hidden and never-approved majors are the same
    `not_available`; keep them identical, or the answer becomes an existence oracle.
- `glossary/visibility.py`: `load_term_scopes` asks `accessible_folders_with_ancestors` for
  `glossary:read-approved` and `accessible_folders` for `glossary:read`. Approved and deprecated
  terms are visible in the read-approved scope and in its ancestors; other states only in the read
  scope.
- List and search `GET /terms` (`glossary:list`, then `glossary/search.py` `search_terms`): rows
  trimmed in SQL by `visibility.visible_terms_clause` (an empty scope runs no query), filters
  `q`, `letter`, `state`, `classification`, `pii`, `folder_id`, `owner_type` + `owner_id`, and
  `letters` from the same clause. No total or count.
  - `q` of 3+ characters: `normalise_name(q)` against `glossary_term_key` with `<%` under a
    transaction-local word-similarity threshold of 0.4, or the head version's `meaning_tsv`
    (`websearch_to_tsquery('english', q)`); 1-2 characters: escaped name prefix.
  - Strict cursors: `n:` (name key, id) without `q`, `r:` (rank bucket, name key, id) with it.
  - `glossary/keys.py` `rebuild_term_keys` writes the key rows (name, synonyms, built-in plus
    the term's own Organization's abbreviation spellings, passed in by the caller) of the head
    version inside `propose_term`, `propose_again` and `approve_proposal`;
    `rebuild_organization_keys` rewrites one Organization's abbreviation rows after a list change.
  - `glossary_term_key.approved_since` (migration 0025, backfilled with the migration time for
    approved terms): under an approved head, a name or synonym key keeps the date an earlier
    approved version gave it and a new key gets `now()`; a proposal head and abbreviation rows
    keep null. Keys are cut to `dc_odcs.MAX_MATCH_KEY_CHARS` (`MAX_KEY_CHARS`).
- `/terms/{term_id}/versions/{major}` is written into published contracts: never change what it
  resolves to (the newest approved or superseded minor of that major).
- `glossary/history.py` feeds the term page's tabs:
  - `term_versions` backs `GET /terms/{term_id}/versions` (`glossary:list`, then the term
    visibility rule): approved and superseded versions newest first (UUIDv7 id order), plus
    proposed, rejected and withdrawn ones with `decision_reason` only when `can_read_proposals`.
  - `term_history` backs `GET /terms/{term_id}/history` (`glossary:list`, then
    `recorded_refusal(request, "glossary:read", term.folder_id)` unless `can_read_proposals`). It
    reads contracts' own `outbox` rows (`aggregate_type` `glossary_term`, `aggregate_id` the term
    id, plus `glossary_import` rows whose `after` lists the id under `IMPORT_TERM_IDS_KEY`, which
    the import must use for its event) and projects `after` through `HISTORY_FIELDS`, dropping
    any other key and any value of an unexpected type. The outbox keeps rows after publishing,
    which is what makes this possible; never prune it without moving the history elsewhere.
  - Migration 0021 adds the partial indexes `ix_outbox_glossary_term_history` and
    `ix_outbox_glossary_import_term_ids`. The aggregate types and the JSON key are SQL constants
    (`_inline`), never bound parameters, so a generic plan still picks those indexes
    (`tests/integration/test_migration_0021.py` explains both plans).
  - Both lists use strict keyset cursors (`v:<version id>`, `h:<outbox id>`) and carry no total.
- `glossary/queue.py` feeds the review queue and the review page:
  - `review_queue` backs `GET /review-queue` and `queue_summary` backs `GET /review-queue/summary`
    (both `glossary:list`). `load_approve_scopes` asks `accessible_folders` for
    `glossary:approve` and, when that is not empty, `glossary:approve-own`. `queue_clause` keeps
    pending versions whose term folder the approve scope covers; the caller's own only inside the
    approve-own scope. Downgrades stay in the list, flagged. No scope means no query.
  - Oldest first by `(proposed_at, id)` with the strict `p:<microseconds>:<uuid>` cursor. The
    summary is `SELECT count(*) FROM (SELECT 1 ... LIMIT PILL_CAP)` (100): the only count the
    glossary answers. Never add a total anywhere else.
  - `proposal_detail` and `capabilities` back `GET /proposals/{version_id}` (`glossary:list`,
    then one `check(glossary:read, term folder)`, whose refusal identity records; an unknown id
    is the same 404). `can_approve`, `can_reject` and `approve_blocked_reason` (`own`,
    `downgrade`) come from that decision's `permissions`, mirroring `approve_proposal` and
    `reject_proposal`. They are hints; the decision routes re-check.
- `glossary/personal.py` feeds the caller's own lists:
  - `overdue_terms` backs `GET /overdue` (`glossary:list`): approved terms with `review_by`
    before today (UTC) whose approved version's owner is one of the caller's grantees
    (`GranteeAuthorizer.grantees`) or whose folder the caller's `glossary:approve` scope covers,
    also trimmed by `visible_terms_clause`. Most overdue first, strict `o:<date>:<uuid>` cursor.
  - `confirm_review` (in `service.py`) backs `POST /terms/{term_id}/confirm` (`glossary:write`,
    a principal-level write, so a read-only PAT is refused). The route checks visibility (recorded
    404), then 409 `term-not-approved`, then authority: the owner match, else a fresh
    `check(glossary:approve, term folder)`, else 403 `forbidden`; identity is asked before the
    term lock. It writes `review_by`, `last_confirmed_at`/`_by`, no version, and one
    `glossary_term.review_confirmed` event. No archived-folder check (no content changes).
  - `my_proposals` backs `GET /my-proposals` and `proposal_notices` backs `GET /notices` (both
    `glossary:list`; `proposed_by` equals the caller in SQL). Notices are decisions by someone
    else in the last `NOTICE_DAYS` (30) days that the caller has not dismissed; strict `m:` and
    `d:` cursors. `dismiss_notice` backs `POST /notices/{version_id}/dismiss` (`glossary:write`):
    404 unless the caller proposed the version and someone decided it, then an
    `ON CONFLICT DO NOTHING` insert into `glossary_notice_dismissal` without an event. In-app only:
    nothing here sends mail.
  - Migration 0022 adds `ix_glossary_term_overdue` and `ix_glossary_term_version_proposed_by`
    for these lists (`tests/integration/test_migration_0022.py`).
- `glossary/importer.py` backs `POST /folders/{folder_id}/imports?dry_run=` (`glossary:curate` at
  the path folder; dry run by default):
  - `media_type_of` (415 unless `text/csv` or `application/json`), then `read_body_capped` with
    `DC_GLOSSARY_IMPORT_MAX_BYTES` (1048576), then `parse_import` off the event loop: strict
    UTF-8 (BOM allowed, NUL refused), stdlib `csv` with `FIELD_SIZE_LIMIT` or
    `dc_odcs.loader.load_json` (never `json.loads`), a strict header, at most
    `DC_GLOSSARY_IMPORT_MAX_ROWS` (500, else 413) and a strict `ImportRow` per row with the
    proposal limits (`glossary/fields.py`, shared with `api/glossary.py`).
  - Row problems are `RowError(row, field, problem)` with the fixed texts of the module; never put
    a submitted value (or an unknown header's text) in a problem. 422 `import-unreadable` is for
    a file that cannot be read at all.
  - `plan_import` writes nothing: owners in one `RemoteAuthorizer.lookup_principals` call
    (unknown and ambiguous alike; 503 on an outage), related terms by id or by name among the
    approved terms of the chain (one visible match), visible chain conflicts as row errors (hidden
    ones are left to the approval) and `similar_terms` hits as warnings.
  - `apply_import` (only for a plan without errors, else 422 `import-invalid` with `row_errors`)
    calls `service.insert_proposed_term` per row with the import id and records one
    `glossary_import.completed` event (aggregate `glossary_import`): `folder_id`, `count`, at most
    200 ids under `history.IMPORT_TERM_IDS_KEY`, `content_sha256`. `uow.audit` is once per unit, so
    never add a per-term event here.
- `glossary/abbreviations.py` backs the abbreviation lists (D-19: a term expands with its own
  Organization's list plus `dc_odcs.terms.BUILTIN_ABBREVIATIONS` only):
  - `list_abbreviations` backs `GET /abbreviations` (`glossary:list`): the built-in rows (a SQL
    `VALUES` list) plus the rows of the Organizations in `readable_organizations_clause` (read or
    read-approved scope, or an ancestor of it; an Organization's chain is ROOT and itself, and ROOT
    never blocks). Strict `b:<abbr>:<uuid>` cursor (nil uuid for a built-in row), `C` collation.
  - `add_abbreviation` and `remove_abbreviation` back `POST` and `DELETE
    /organizations/{organization_id}/abbreviations[/{abbreviation_id}]` (`glossary:curate` at the
    path folder, then `kind == "organization"` else the 404, then 409 `folder-archived`). 409
    `abbreviation-exists` for a built-in or listed short form. One event each
    (`glossary_abbreviation.added` / `.removed`, scope the Organization's chain).
  - Lock order of a list change: `lock_organization_list` (transaction advisory lock on the list,
    then `FOR SHARE` on the Organization's terms in id order), then the write, then
    `keys.rebuild_organization_keys` (one read of the name and synonym keys, one delete and one
    batched insert of the abbreviation rows). `insert_proposed_term` takes the list lock shared
    (`share_organization_list`) before reading the list; approvals and propose-again read it
    under the term lock. Never read the list for a key rebuild outside one of those locks.
    `test_glossary_abbreviations.py` races both cases.
- Auto-detection (migration 0026, tables `glossary_candidate`, `glossary_candidate_key`,
  `glossary_candidate_evidence`, `glossary_candidate_upload`, `glossary_detect_scan`,
  `glossary_detect_partition`):
  - `glossary/detector.py`: `CandidateDetector` (`app.state.candidate_detector`, started by
    `detector_hook` only when `DC_GLOSSARY_DETECT_ENABLED`) runs a pass every
    `DC_GLOSSARY_DETECT_INTERVAL_S` under the session advisory lock `dc-glossary-detect`: prune the
    evidence of contracts without a Latest, scan at most `DC_GLOSSARY_DETECT_BATCH_VERSIONS` Latest
    versions whose id differs from the `glossary_detect_scan` watermark, then cluster each dirty
    partition (`contract.organization_id`) on at most `DC_GLOSSARY_DETECT_MAX_KEYS` keys with
    the merged abbreviation list (read under `share_organization_list`), leaving out keys (or
    abbreviation spellings) of approved terms of the Organization or ROOT (`is_approved`); a
    cluster with two or more sources is filed. Adding or removing an abbreviation marks the
    Organization dirty.
    `extract_columns` reads only a property's `name`, `logicalType`, `physicalType` and
    `description` (cut at 1000), never `examples` or a value. No audit event (derived rows).
    Evidence and upload keys are `dc_odcs.match_key` (cut at 256 like term keys, so they fit the
    btree index). Each version is written in its own savepoint: an error of the document itself
    (`_caused_by_document`) logs `glossary_detect_version_skipped` (ids and error class), drops
    that contract's old evidence and moves its watermark; any other error fails the pass.
  - `glossary/clustering.py` (pure, no database): `canonical_key` (abbreviations expanded,
    `CANONICAL_PHRASES` folded, idempotent), `GENERIC_KEYS`, `cluster(observations,
    abbreviations)`: blocking by type family and shared non-generic word (`TOKEN_BLOCK_CAP`, on at
    most `MAX_BLOCK_WORDS` words of a key), at most `MAX_COMPARED_PAIRS` distinct pairs per call
    (`on_budget`; the detector logs `glossary_detect_pair_budget` and still marks the partition clean),
    `rapidfuzz` (`rapidfuzz==3.14.7`, no extras) `fuzz.token_sort_ratio` with `score_cutoff`
    (`NAME_THRESHOLD` 90, `GREY_THRESHOLD` 80, descriptions by `token_set_ratio` at
    `DESCRIPTION_THRESHOLD` 70), short single words by equality only, union-find, the chaining
    guard `MAX_CLUSTER_KEYS` (25), sorted output. Never call `process.cdist` or `cpdist`
    (numpy). `tests/unit/test_candidate_clustering_precision.py` pins precision >= 0.90 and
    recall >= 0.70 on `tests/unit/fixtures/candidate_clusters.json`; retune only against it.
  - `glossary/candidates.py`: `type_family`, `mark_dirty`, `assign_clusters` (an owned key files
    the cluster under the lowest-id owner whatever its state, following `merged_into_id`; never
    merges two candidates), `load_candidate_scopes` (`contract:read-published` and
    `glossary:curate`, 503 on doubt), `visible_evidence_clause`, `list_candidates` (strict `g:`
    cursor, no count) and `get_candidate` (unknown and hidden are both `None`).
  - `api/glossary_candidates.py`: `GET /candidates` and `GET /candidates/{candidate_id}`
    (`glossary:list`, trimmed to visible evidence; label, type and evidence from visible rows
    only; the one 404; the detail's `can_act` from the curate scope at the partition folder).
  - `glossary/upload_io.py`: the strict UTF-8 decode (NUL refused), `csv_rows` with the one
    process-wide `CSV_FIELD_SIZE_LIMIT`, `load_json_document`, `media_type_of`, `RowError` and
    `sort_errors`, shared by the term import and the candidate upload.
  - `glossary/uploads.py` backs `POST /folders/{folder_id}/candidate-sources?dry_run=`
    (`glossary:curate` at the path folder, dry run by default): `parse_candidate_source` (pure,
    off the event loop) reads a `contractum-catalog` v1 file, a JSON array or CSV through
    `extra="forbid"` models; after NFKC a table, column or type cell starting with `= + - @`, a
    tab or a carriage return, or holding a control character, is a row error; caps
    `DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_BYTES` (1048576), `DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_ROWS`
    (5000) and `MAX_TABLES` (1000), 413 above them. `apply_candidate_source` stores table,
    column, key, type family and physical type only (nullability and comments dropped), replaces
    older upload evidence of the same (folder, table), marks the partition dirty and records one
    `glossary_candidate_source.uploaded` event (ids, counts, content hash); the route wakes the
    detector after the commit.
  - `glossary/candidate_actions.py` backs `PATCH /candidates/{candidate_id}` and
    `POST .../merge`, `.../dismiss`, `.../promote` (`glossary:curate` at the partition through
    the `candidate_partition` resolver, which answers the one 404 for an unknown or hidden
    candidate before the policy). Each locks the candidate row and refuses one that is not open
    (409 `candidate-closed`); merge locks both in id order, then the keys (422
    `candidate-merge-refused`); dismiss keeps its reason in the row only; promote runs
    `check_promote_target` (partition or below, curate there, else 422
    `candidate-target-refused`) and the propose checks before the lock, then
    `service.insert_proposed_term` only, never the approval path. One event each
    (`glossary_candidate.updated`, `.merged`, `.dismissed`, `.promoted`), never a meaning text or
    a reason.
- Tables (migration 0020): `glossary_term`, `glossary_term_version` (content immutable by trigger),
  `glossary_term_key`, `glossary_abbreviation`, `glossary_notice_dismissal`. Actions are the
  constants in `glossary/events.py`; events never carry the meaning, examples, synonyms, allowed
  values or reasons.

### Drafts, versions and the publish gate

- Drafts with revisions (`If-Match`/ETag), publishing a draft in place as an immutable version, the
  version lifecycle (Latest, Preview, older, unpublish, republish, promote, deprecate with sunset)
  and consumer fetch by `latest` or SemVer with conditional requests (`ETag`, 304,
  `Deprecation`/`Sunset`).
- The `contract` and `contract_version` tables: the raw submitted bytes are the source of truth;
  the parsed view and search fields are derived. Published rows are immutable by database trigger.
- Publishing goes through the validation service (`ValidationPublishGate`). A version records
  `validation_run_id`, `pinned_rule_sets`, `engine_version` and `schema_sha` in the publish
  transaction, frozen afterwards by the guard trigger. Migration 0014 names them in
  `publish_mutable`; a new pin column needs a new migration that adds it there.
- The lock order of `versions.publish_draft`:
  1. `If-Match`.
  2. The gate, with the `GateContext` and the attachments read just before it, before any lock.
  3. The contract lock, then the draft lock.
  4. The revision and content hash re-check (412).
  5. The `attachments_revision` check (409 `rules-changed`).
  6. The SemVer checks.
  7. The baseline re-check (409 `baseline-changed`): `compat.baseline_key` must equal the baseline
     id and stable major floor the gate was given.
  8. `index_references`.
  9. The link-facts re-check (`link_facts.recheck_link_facts`): target version rows are locked
     `FOR KEY SHARE` and the facts recomputed with the pre-gate scopes. A fact that got worse is
     also 409 `baseline-changed`; a better one is accepted.
  10. (g4) The term-facts re-check (`glossary.facts.recheck_term_facts`): the bound
      `glossary_term` rows are locked `FOR SHARE` in id order (approve and deprecate hold them
      `FOR UPDATE`; two publishes share the lock) and the facts recomputed. Any `(state, version)`
      difference is 409 `glossary-changed`.
  11. (g5) `glossary.usage.index_term_bindings`: one `contract_term_binding` row per binding.
  12. The write.
- The gate is fail-closed: an outage, timeout, 5xx or a different hash is 503
  `validation-unavailable`, and a verdict that is not publishable is 422
  `contract-validation-failed`. Nothing publishes without a verdict.
- Glossary term facts (BIND-02, `glossary/facts.py`): `resolve_term_facts(session, document,
  chain_ids)` answers every distinct `(term, major)` of the document in one statement, in the
  contract folder's chain only (`chain_of(facts.ancestor_ids, facts.id)`), with no caller and no
  identity call: `approved`, `superseded`, `deprecated`, `proposed` or `not_found` (a term outside
  the chain is `not_found` like an unknown id). Facts carry ids, the version and the spec fields,
  never meaning, examples or synonyms. Every run sends them as `term_facts` keyed by
  `dc_odcs.term_fact_key`, measured by `within_budget` against `dc_odcs.TERM_WIRE_MAX_BYTES` on
  the payload's own encoding. Save and draft validate are advisory (a failure or an over-budget
  set sends none); publish (`draft_term_resolver` on the `GateContext`, resolved in
  `versions._resolve_terms`) is strict: a failure is 503 `glossary-unavailable`, over budget 422
  `glossary-facts-too-large`, both before any lock.
- Matching keys (MAND-01 to MAND-03, `glossary/facts.py` `resolve_term_keys`): one statement
  answers the document's own column keys (`dc_odcs.column_match_keys`) that equal a `name` or
  `synonym` key of an approved term in the chain, as `{key: {"since": iso}}` with the earliest
  `approved_since`. Never an abbreviation, a proposed or deprecated term or a term outside the
  chain. `draft_term_resolver` returns them as `TermFacts.keys`; every run sends them as
  `term_keys` (`GateContext.term_keys`) inside the same budget as `term_facts` (`within_budget`
  counts both and refuses more than `MAX_TERM_BINDINGS` keys). Validation turns them into the
  glossary switch findings. The publish event's `after` carries `glossary_optouts`, the count of
  properties marked intentionally not bound (`dc_odcs.is_opted_out`).
- Where used (`glossary/usage.py`, table `contract_term_binding`, migration 0023): one row per
  binding of each published version (contract, version, folder, `ancestor_ids` GIN,
  Organization, term id and major, `resolved_version`, pointers, column name, `backfilled`),
  written at (g5), never updated, deleted only by the folder purge. Migration 0023 backfilled the
  versions published before it (`system:contracts-migration-0023`).
- Bound meaning reads (`api/term_usage.py`, two routers: `glossary_router` on
  `/api/v1/glossary`, `contracts_router` on `/api/v1/contracts`). None of them counts; every list
  is a keyset page by contract id with the caller's scope in the WHERE clause.
  - `GET /terms/{term_id}/usage` (`glossary:list`, then the term visibility rule, then the
    `contract:read-published` scope): `usage.where_used_page`, the newest binding version and at
    most `MAX_OLDER_VERSIONS` (20) older ones per contract, `more_versions` from a window rank,
    never a count.
  - `GET /proposals/{version_id}/impact` (`glossary:list`, then `check(glossary:read, term
    folder)`, 409 `term-proposal-decided` when not pending): `glossary/impact_preview.py`
    `impact_page`, `IMPACT_PAGE_SIZE` (25) candidates per page; bound columns at the current major
    for a breaking proposal, new `dc_odcs.column_match_keys` matches of the added name and synonym
    keys otherwise. The session is closed before the stored documents are matched in a thread.
  - `GET /contracts/{contract_id}/versions/{ref}/meanings` (`contract:read-published`,
    `api/versions.visible_version`): `usage.version_meanings`, recorded versions from the index
    (or resolved now, `recorded: false`), text fields only for readable terms; records an access
    event.
  - `GET /contracts/{contract_id}/glossary-updates` (`contract:update`) and `GET /glossary-updates`
    (`contract:list`, trimmed to the `contract:update` scope): `usage.glossary_updates_for_contract`
    and `glossary_updates_page`, deprecated terms and terms whose current major is above the pin,
    for the Latest (else the newest published) version. Owners pull; nothing is pushed.
- Rule-set attachments (`attachments.py`, `api/attachments.py`):
  `GET|PUT|DELETE /contracts/{contract_id}/rule-sets[/{rule_set_id}]`.
  - Visibility is decided by validation with the caller's own bearer
    (`ValidationClient.available_rule_set`) before any lock (422 `rule-set-not-attachable`, 503 on
    an outage).
  - Every attach, re-pin and detach takes the contract lock, bumps
    `contract.attachments_revision` and records `contract.ruleset_attached` or
    `contract.ruleset_detached`. A mandatory set is a 200 `mandatory` no-op, never a row.
  - Publish sends the attachments and the revision and answers 409 `rules-changed` when it changed
    before the lock.
  - Table `contract_ruleset_attachment` (migration 0015); `locks.lock_contract` (re-exported by
    `versions`).
- Lifecycle guards: `versions.unpublish_version` and `versions.delete_contract` collect every
  blocker (latest, referenced, pinned) and raise one `LifecycleBlocked` 409 with a `reasons` array.
  Pinned cards are named across organizations. A refused unpublish rolls its unit back and then
  records `contract.version_unpublish_blocked` (never inside the locked unit), which the notice
  consumer throttles per card and version (`DC_BLOCKED_NOTICE_COOLDOWN_S`).

### Subscriber cards and pins

- Subscriber cards (`/api/v1/contracts/folders/{folder_id}/cards`, `/cards/{card_id}`): a card is
  owned by a folder of any kind (Root, Organization, Project or Team; `organization_id` is null for
  a Root card). It is created by a Consumer or an admin above, edited and archived by its creator or
  the folder's admins (`card:manage`), and unknown to everyone who cannot read the folder (uniform
  404, also during identity failures). Table `subscriber_card` (migration 0009; 0018 made
  `organization_id` nullable).
- All-cards list (`GET /api/v1/contracts/cards`, `card_index.py`): `card:read` gate, rows trimmed in
  SQL to `accessible_folders(folder:read)` plus the caller's grantees in `card_member` (the
  card-read rule), so the totals (`total_cards`, `total_folders`) count only visible cards.
  - Filters: `folder_id` + `subtree`, `q`, `include_archived`, `has_active_subscriptions`.
  - At most `PIN_PREVIEW_LIMIT` active pins per card, and the contract name only inside the
    caller's contract list scopes.
  - 503 on an identity outage, never an unfiltered page.
- Card members (`/cards/{card_id}/members`): a manager links local groups, directory groups and
  service accounts after identity's `members/check` agrees (422 `invalid-member`). Members read the
  card (`card_has_member`, via `GranteeAuthorizer.grantees`) but are never managers (403 on writes).
  Table `card_member` (migration 0010).
- Subscriptions (`/cards/{card_id}/subscriptions`, `.../move`, `.../unsubscribe`): a card manager or
  linked member pins concrete published versions with the acting principal's own read access.
  - A pin records a dependency, never access, and there is no card-scoped fetch.
  - Table `card_subscription` (migration 0011): rows are history, never deleted, and ended only
    once, by trigger. Archiving a card ends its pins.
  - Two switches stay off: `subscriptions.CARD_GRANTS_ACCESS` (a pin never grants access) and
    `contract.subscription_policy` (only `open`).
- Owner side (`GET /contracts/{contract_id}/subscribers`,
  `POST /contracts/{contract_id}/subscriptions/{subscription_id}/remove`, both on
  `api/versions.py`):
  - `contract:read` holders page through the cards with active pins per version: name,
    description, contacts, pin time, pinner and the pin's subscription id only, never members,
    channels or other pins.
  - Any `contract:publish` holder removes a pin with a required reason, and the removal event
    carries the card's `card.subscription.removed` notice.

### Notices and delivery

- Card notices (`GET /cards/{card_id}/notices`): lifecycle events (deprecation, publish, Latest
  change) carry `notify_card_ids` in their audit event; `notices.handle_payload` records one
  `card_notice` per card and event with per-channel `card_notice_delivery` rows, exactly once.
  Tables `card_notice` and `card_notice_delivery` (migration 0012).
- Breaking notices: a publish also records `contract.version.breaking_published` (migration 0016)
  for cards pinned to a version it breaks. The publish event carries a `notify_pins` snapshot, the
  consumer computes the diffs, and the dedupe key is `event:<id>:breaking`. Handlers return a list
  of `NoticePlan`s, each with its own dedupe key.
- Breaking term notices (IMPC-03, migration 0024): `glossary_term.version_approved` has the
  handler `notices._term_breaking_approved`, which acts only on `after.version.change_type ==
  "breaking"` (a malformed field is `InvalidNoticeEvent`). One statement (`_TERM_AUDIENCE`) reads
  the active pins of non-archived cards on published versions whose `contract_term_binding` rows
  have the term and `term_major = major - 1`. `plan_term_notices` (pure) builds one
  `glossary.term.breaking_approved` digest per card: `term_id`, `old_major`, `new_major`, at most
  `MAX_TERM_NOTICE_CONTRACTS` (20) contracts by id with their SemVers, `more`; `contract_id` is the
  first one. It returns a `BatchedPlan`, which `handle_payload` writes with `materialise_rows`
  (parallel arrays through `unnest`, `MATERIALISE_BATCH` = 500 cards per statement, the same dedupe
  and delivery CTE), dedupe key `event:<id>:term-breaking`. Never put the term name or meaning in
  the payload. Tests: `tests/unit/test_term_breaking_notice.py`,
  `tests/integration/test_term_breaking_notices.py`, `test_migration_0024.py`.
- Webhook channel configuration (`webhooks.py`): `PATCH /cards/{card_id}` sets `webhook_url` and
  `webhook_enabled`.
  - The URL must be https, without userinfo, and resolve to globally routable addresses only unless
    allow-listed. An IPv6 form that carries an IPv4 address is also judged by the IPv4 address
    through `dc_core.netguard.embedded_ipv4`, the unfolding the mail guard shares.
  - Enabling creates a `whsec_` secret, Fernet-encrypted in `card_webhook_secret` (migration
    0013) and returned once. The key is the secret file `/run/secrets/webhook_secret_key` (a key of
    the contracts Kubernetes Secret, `dc-contracts` by default).
  - `POST /cards/{card_id}/webhook-secret` rotates the secret with an overlap window. Both need an
    interactive sign-in (`card:manage-secret`).
  - Only managers see the full URL on a read. The audit action is `card.webhook_secret_rotated`; a
    card update carries `webhook_host` and `webhook_secret_generation`, never the URL or a secret.
- Webhook delivery (`webhooks.py` signer half, `delivery.py`): `CardNotifier` is the in-service
  worker (`app.state.card_notifier`, started by `notifier_hook` only when
  `DC_NOTIFY_WORKER_ENABLED`).
  - One replica delivers (session advisory lock `dc-card-notifier`). Due `card_notice_delivery`
    rows are claimed with `FOR UPDATE SKIP LOCKED` and leased, sent outside any transaction as a
    Standard Webhooks request (`webhook-id` `msg_<delivery id>`, one `v1` signature per valid
    secret), and the result is recorded in a second short transaction.
  - Failures retry on `DC_NOTIFY_RETRY_SCHEDULE_S` with jitter up to `DC_NOTIFY_MAX_ATTEMPTS`,
    then `failed`. The worker never writes a card's channel flag, and `last_error` is a code from
    a fixed list. Lifecycle writes never call it.
  - Every attempt resolves the host again (`check_resolved_host`). A non-global address (multicast
    included) is `ssrf-blocked` and an unresolvable host `dns-error`; neither opens a connection.
    The request is pinned to the validated address with `Host` and the TLS SNI kept on the
    hostname (`pinned_request_parts`). Allow-listed hosts connect by name.
- Email delivery (`mailer.py`): the worker's `email` branch renders the subject and plain text and
  POSTs one `dc_core.mail.MailSendIn` to `DC_MAIL_URL` + `/internal/v1/mail/send` for every email
  contact read at send time.
  - Rendering: `render_email(notice, card, templates)` uses the defaults or the stored override,
    rendered by `dc_core.platform_settings.render_template` (plain `{placeholder}` substitution of
    sanitised, bounded values, never `str.format`). The rendered subject is sanitised again.
    `tests/unit/test_email_golden.py` pins the defaults byte for byte. The breaking term notice
    fills `{affected_contracts}` (`mailer._affected_block`, payload fields only, at most 20 lines)
    and `{term_url}` (`/glossary/terms/<term id>`, only for a valid UUID); both are empty for
    every other type.
  - The bearer is the notifier service account's key, read from the secret file
    `/run/secrets/mail_api_key` (a key of the contracts Kubernetes Secret).
  - Email uses the same lease, retry schedule and terminal state as webhooks; every failure code
    is a failed attempt that is retried the same way. Contracts never speaks SMTP. The mail service
    retries only a rotated credential (once) and, for Graph, a 429, a connection that never
    started and one 401 (see `mail/CLAUDE.md`); everything else is retried here.
  - `last_error` codes: `mail-not-configured`; `mail-<code>` (the closed `code` of a 503
    `mail-delivery-failed` answer, such as `mail-credentials-rejected`; only a value in
    `dc_core.mail.MAIL_FAILURE_CODES` is accepted); `mail-config-unavailable` (a 503
    `mail-config-unavailable` answer); `mail-http-<status>` (every other status, and a 503 whose
    body is not one of those two problems or carries an unknown code); `mail-timeout`;
    `mail-connect-error`; `mail-bad-response`; `mail-invalid-message`;
    `mail-recipients-refused[:n]` (a partial permanent refusal is `delivered`);
    `mail-recipients-deferred` (a 4xx refusal, retried); `no-recipients`; `channel-disabled`;
    `card-archived` (the card was archived after the notice); `webhook-host-not-allowed`;
    `settings-unavailable`; `internal-error` (an exception in the send step, counted as a failed
    attempt).
- Sunset notices (`scheduler.py`): `SunsetScheduler` (`app.state.sunset_scheduler`, started by
  `scheduler_hook` only when `DC_SUNSET_SCHEDULER_ENABLED`) scans every `DC_SUNSET_SCAN_INTERVAL_S`
  under the session advisory lock `dc-card-sunset`. It records one
  `contract.version.sunset_approaching` notice per active pin per lead in `DC_SUNSET_LEAD_DAYS`
  through `notices.notify_card` (dedupe key `sunset:<subscription_id>:<lead>:<sunset_date>`; UTC
  dates; `pick_lead` is the smallest lead with `days_left <= lead`). No outbox event.

### Runtime settings

- Notification settings (`runtime_settings.py`: `effective_notifications`,
  `worker_notifications`, `settings_client_hook`): the Global admin's stored `notifications`
  section (read from identity, a section of `dc_core.platform_settings`) is merged over the
  `ContractsSettings` env values through `app.state.settings_client` (a `RuntimeSettingsClient`,
  30 s cache, last good value).
  - Stored values: email templates, retry schedule, max attempts, sunset leads, allowed webhook
    hosts.
  - The delivery worker and the sunset scheduler read it once per pass or scan with the notifier
    key (`mail_api_key`) as bearer (`CardNotifier.settings_client`,
    `SunsetScheduler.settings_client`). The card PATCH reads it with the caller's bearer. With no
    `mail_api_key` the worker makes no read and uses the env values, so it allows no webhook host.
- The webhook host list `webhook_allowed_hosts` is mandatory: an empty list allows nothing.
  - PATCH with a host that is not listed is 422 `webhook-host-not-allowed` (after the URL shape
    check, before DNS; the detail points at Settings > Notifications). An IP-literal URL is
    `invalid-webhook-url`. A delivery to an unlisted host ends terminal `failed` with the same code
    and no request.
  - When the list was never read, or the one-time seed is not confirmed yet, PATCH is 503
    `settings-unavailable` and the delivery is deferred 60 s with `last_error`
    `settings-unavailable`, no attempt used.
  - A webhook URL edit invalidates the settings client first, so a host the admin just added is
    accepted at once.
  - The list never admits a private address. `DC_WEBHOOK_ALLOWED_PRIVATE_HOSTS` is an operator env
    setting (Helm values; the compose test stack sets it for its webhook sink), never a stored
    setting.
- Webhook host seed (`webhook_host_seed.py`: `WebhookHostSeed.done`, `configured_hosts`,
  `run_seed`, `webhook_host_seed_hook` after `settings_client_hook`,
  `DC_WEBHOOK_HOST_SEED_ENABLED`): at start-up the distinct normalised hosts of non-archived cards
  with a `webhook_url` are posted to identity's internal `/internal/v1/settings/webhook-hosts/seed`
  with the notifier key. It retries with backoff up to 300 s and logs `webhook_host_seed_done` or
  `webhook_host_seed_skipped`; with no key or with seeding off it is done at once.
- Test email (`api/settings.py`): `POST /api/v1/contracts/settings/test-email` (`settings:write`,
  interactive). It allows 5 per 10 min per principal and 30 per hour per process
  (`app.state.test_email_limiter`), calls the mail service with the caller's own bearer, and writes
  one `settings.test_email_sent` outbox event with the recipient domain only. The outcome mapping
  is `_outcome` (for example `mail-smtp-not-configured` is `not-configured` and
  `mail-recipient-refused` is `refused`).
- Contracts' About reports the notifications defaults (`setting_defaults`).
- Governance settings: `runtime_settings.effective_governance` reads the stored `governance`
  section over the `ContractsSettings` fields `default_odcs_api_version` and
  `require_lifecycle_reason` (`DC_DEFAULT_ODCS_API_VERSION`, `DC_REQUIRE_LIFECYCLE_REASON`) with the
  caller's bearer. A stored version this deployment does not support falls back to the env one.
  - The starter route builds its document with the effective apiVersion.
  - Deprecate (`reason?` in the body) and unpublish (optional body `{reason}`) take a 1 to 500
    character reason. With the requirement on, a missing reason is 422
    `lifecycle-reason-required` before any lock is taken (`api/versions._require_reason`).
  - The reason goes into the event's `after` and the deprecated notice payload (`{reason}`).

### Folder usage and purge

- `folder_purge.py` and `api/folder_usage.py`: identity calls
  `GET /internal/v1/contracts/folders/{folder_id}/usage` and `POST .../purge` with the caller's
  forwarded bearer (`folder:delete`, Global admin only; internal, never in OpenAPI).
- Usage is counts only: live contracts, templates, live cards and glossary terms that are
  proposed, approved or deprecated (`glossary_terms`) block a folder delete; soft-deleted
  contracts, archived cards, terms that were only ever rejected or withdrawn
  (`glossary_terms_withdrawn`) and an Organization folder's abbreviation list
  (`glossary_abbreviations`, kept while a term of the Organization is left below) are leftovers.
- The purge deletes `contract_term_binding` rows with the contract's references, before the
  versions.
- The purge also deletes the folder's glossary candidate data (`_purge_candidates`): evidence
  in the folder or below it, its candidate uploads and, for a partition folder, the partition's
  keys, candidates and partition row; other touched partitions are marked dirty. Candidate
  data never blocks and is no usage key, so identity needs no change.
- The purge removes the leftovers and their history in one transaction under the
  transaction-local `dc.folder_purge` setting that migrations 0017 and 0020 teach the version, pin
  and glossary delete triggers (honoured only for soft-deleted contracts, for ended pins of
  archived cards or deleted contracts, and for terms with no approved or superseded version). For
  terms it deletes dismissals, keys, versions, then the term. It refuses with 409 while a blocker
  is left and writes one counts-only `folder.purged` event with `glossary_terms_withdrawn` and
  `glossary_abbreviations`. Lock order: contract rows, card rows, the Organization list's advisory
  lock (`abbreviations.hold_organization_list`), then term rows, the order a list change uses.
- Identity checks every usage and purge key strictly and answers 503 when one is missing, so a
  new key ships with the identity change in the same release.

## What it must never import

Services import only the `dc_*` libraries (`dc_core`, `dc_auth`, `dc_odcs`). This module must not
import `dc_identity`, `dc_validation`, `dc_audit` or `dc_mail` (import-linter contract "Services
are independent of each other"). It has no use for `dc_rules`: validation's report is passed
through as JSON. Folder facts and permission decisions arrive over HTTP through
`RemoteAuthorizer`. The `dc_*` libraries never import services. Inside the module,
`dc_contracts.glossary` never imports `versions`, `drafts`, `lifecycle`, `cards` or
`subscriptions` (contract "The glossary package stays apart from the contract lifecycle"). `uv run
lint-imports` enforces it.

## Key files and entry points

- `src/dc_contracts/main.py`: `create_contracts_app`
  (`uvicorn --factory dc_contracts.main:create_contracts_app`).
- `src/dc_contracts/api/contracts.py`: the contract routes (create, create-from-template, list,
  metadata, document), response models, and the `contract_folder` target resolver (an unknown
  contract gets the same 404 as an unreadable one).
- `src/dc_contracts/api/templates.py` and `templates.py`: template routes and domain service
  (draft, publish, deprecate, availability, `build_from_template`).
- `src/dc_contracts/api/glossary.py` and `glossary/`: the glossary routes, service, visibility rule,
  models and audit action names (see Business glossary).
- `src/dc_contracts/ingest.py` (capped body read, parse and structural report off the event loop),
  `repo.py`, `search.py` (`scope_clause`), `convert.py` (YAML/JSON conversion on `Accept`),
  `models.py`, `settings.py` (`DC_MAX_DOCUMENT_BYTES`, default 1048576;
  `DC_GLOSSARY_IMPORT_MAX_BYTES`, default 1048576; `DC_GLOSSARY_IMPORT_MAX_ROWS`, default 500;
  `DC_GLOSSARY_DETECT_ENABLED`, default true; `DC_GLOSSARY_DETECT_INTERVAL_S`, default 900;
  `DC_GLOSSARY_DETECT_BATCH_VERSIONS`, default 100; `DC_GLOSSARY_DETECT_MAX_KEYS`, default
  20000; `DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_BYTES`, default 1048576;
  `DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_ROWS`, default 5000).
- `src/dc_contracts/drafts.py` (draft save under `If-Match`), `versions.py` (publish, create draft,
  promote, unpublish, republish, deprecate, delete and restore, lock order, `PublishGate`),
  `lifecycle.py` (SemVer rules, derived status), `notation.py` (`get_adapter`, in-place
  `copy_with`), `http_cache.py` (ETags, `If-Match`/`If-None-Match`, deprecation headers),
  `references.py` (reference index and delete guard).
- `src/dc_contracts/api/drafts.py` and `api/versions.py`: draft, publish, version fetch and
  lifecycle routes.
- `src/dc_contracts/validation_client.py`: `GateContext`, `GateResult`, `ValidationClient` (the
  internal run call with the caller's own bearer, status mapping), `ValidationPublishGate`,
  `FailClosedGate` and `validation_hook` (installs the real gate on `app.state.publish_gate`
  unconditionally; `DC_VALIDATION_URL`, `DC_VALIDATION_PUBLISH_TIMEOUT_S`).
  - Blocking findings are 422 `contract-validation-failed` (report and `run_id` in the body). An
    unreachable, slow, failing or disagreeing validation service is 503 `validation-unavailable`.
    Never import `dc_validation` or `dc_rules` here.
  - `save_mode_embed` puts `validation` into the six draft-producing responses. It runs after the
    commit, or after the transaction of an identical, no-op save is rolled back so its draft lock
    is released; it reads attachments in a fresh short session, never raises, and answers
    `{"status": "unavailable"}` on any doubt.
  - `validate_draft` backs `POST .../drafts/{draft_id}/validate` (`contract:read`, 503 on an
    outage, nothing stored).
- `src/dc_contracts/compat.py`: `select_baseline` (the highest-precedence published version by
  `lifecycle.compare_semver`; the floor is the highest stable major), `baseline_and_floor` (id,
  bytes) and `baseline_key` (cheap, under the lock). Every run (publish, save, draft validate) sends
  `baseline`, `stable_major_floor` and `ref_facts`; there is no override for a breaking change.
- `src/dc_contracts/link_facts.py`: `resolve_link_facts` and `draft_link_resolver`, caller-scoped
  link states (`published`, `unpublished_or_draft_only`, `not_found`; a contract the caller cannot
  read is `not_found` like a missing one), at most 200 links, read in the unlocked block next to the
  baseline.
  - An identity outage while reading the scopes sends no facts for save and draft validate
    (advisory) but is 503 `service-unavailable` for publish (`draft_link_resolver(...,
    strict=True)` in `api/drafts.py`). Never let publish run on `unverifiable` links.
  - A pinned version above `dc_odcs.MAX_VERSION_CHARS` is reported as no pin
    (`pinned_version_of`), and `compat.baseline_payload` sends a longer baseline `semver` as
    `null`. Validation's caps are the same constant, so no published version can make a later run
    a 422.
- Report fetch and changelog, on `api/versions.py` and `diffs.py`:
  - `GET .../versions/{ref}/validation-report`: the version-fetch policy and visibility, then
    `ValidationClient.get_run` with the caller's bearer (validation re-authorises the run read).
    404 `validation-report-not-recorded` for a version without a run; ETag `"run-<id>"`.
  - `GET .../contracts/{contract_id}/diff` (`diffs.py`): refs are SemVer, `latest` or a draft id
    for `contract:read` holders; computed in a thread, offset cursor, never stored.
- Rule impact: `impact.py` and `api/governance.py`.
  - `impact.py` builds keyset pages of non-deleted contracts with a Latest whose `ancestor_ids`
    contain the scope folders, filtered by the caller's route-permission scope and cut by
    `DC_IMPACT_PAGE_SIZE`, `_MAX_FOLDERS` and `_MAX_BYTES` within validation's batch caps. Names
    appear only inside the `contract:read-metadata` scope; other contracts are counted as `hidden`.
  - `POST /governance/rule-set-dry-runs`: `ruleset:dry-run` at the rule set's folder, taken from
    `ValidationClient.rule_set_folder`. The 4 KiB body is read inside the target resolver, after
    authentication.
  - `GET /governance/drift?folder_id=`: `governance:drift-read` at the query folder.
  - No state change and no notice, but one counts-only audit event per answered page
    (`governance.rule_set_dry_run` on the rule set, `governance.drift_read` on the folder).
  - JSON Pointers only for contracts in the caller's `contract:read` scope
    (`impact.visible_rules`); otherwise they are emptied with `pointers_withheld: true`. Residual
    risk: the per-contract verdict still answers one yes-or-no question per author-controlled rule,
    which is why every call is audited.
  - Settings: `DC_IMPACT_REQUEST_MAX_BYTES` (4096), `DC_IMPACT_PAGE_SIZE` (25),
    `DC_IMPACT_PAGE_MAX_FOLDERS` (20), `DC_IMPACT_PAGE_MAX_BYTES` (4 MiB) and
    `DC_VALIDATION_IMPACT_TIMEOUT_S` (30). Each page setting is refused at start-up above
    `settings.VALIDATION_BATCH_CAPS`, a copy of validation's default `DC_MAX_BATCH_*` pinned by
    `tests/repo/test_batch_caps_coupling.py`. Lower a validation cap only together with the
    matching contracts setting.
- `src/dc_contracts/cards.py` and `api/cards.py`: the subscriber card service (`card_capability`)
  and routes.
  - For `need` `read` and `subscribe`, `card_capability` asks membership first and answers a linked
    member whom `accessible_folders(folder:read)` excludes without the `folder:read` check, so a
    successful member read records no false denial.
  - `_managed_card` makes that check for a member's refused write, so the refusal is recorded.
  - Residual: a member covered only by a global scope with excluded subtrees still gets the folder
    check, and a denial when it fails.
- `src/dc_contracts/subscriptions.py` (subscribe, move, unsubscribe under the contract lock) and
  `pins.py` (leaf pin queries; never imports `versions`).
- `src/dc_contracts/notices.py` (audience queries, `handle_payload`, `materialise`, `list_notices`;
  never imports `versions`, which imports it).
- `src/dc_contracts/notice_consumer.py`: the durable JetStream consumer `contracts-notices` on
  stream AUDIT, filter `audit.contracts.>`. It feeds `notices.handle_payload` and never touches the
  stream; its broker permissions are pinned in `infra/nats/nats.conf.tmpl`.
- `src/dc_contracts/scheduler.py` (`pick_lead`, `SunsetScheduler`, `scheduler_hook`).
- `src/dc_contracts/access_events.py` (`record_content_read`, `ACCESS_SUBJECT`, `DETAIL_KEYS`).
- `src/dc_contracts/mailer.py` (`EMAIL_SUBJECTS`, `render_email`, `send_email`, `EmailOutcome`).
- `src/dc_contracts/runtime_settings.py`, `webhook_host_seed.py` and `api/settings.py` (see
  Runtime settings).
- `src/dc_contracts/delivery.py` (`CardNotifier`, `retry_delay`, `notifier_hook`; webhook sending
  goes through `dc_core.http.make_client`).
- `src/dc_contracts/migrate.py` and `migrations/`.

## Tests

- Unit (no Docker): `uv run pytest -m unit contracts`
- Integration (needs Docker): `uv run pytest -m integration contracts`
- Route policy walker: `contracts/tests/unit/test_route_policies.py`.
- Glossary: `contracts/tests/integration/test_glossary_tracer.py` (propose, approve, ancestor
  visibility, four eyes, events), `test_glossary_change.py` (change proposals, numbering, the change
  check, one pending proposal, downgrade authority), `test_glossary_lifecycle.py` (reject, withdraw,
  propose again, deprecate, no delete), `test_glossary_uniqueness.py` (one name per chain, the
  naming rule, concurrent approvals), `test_glossary_similar.py` (near-duplicates),
  `test_glossary_term_matches.py` (column matches and binding specs against the access rules),
  `test_glossary_search.py` (matching, filters, letters, cursors),
  `test_glossary_versions_history.py` (who sees which versions, the allow-listed history),
  `test_glossary_queue.py` (who sees which proposals, the capped count, the review page hints),
  `test_glossary_review_by.py` (the overdue list, who may confirm), `test_glossary_my_proposals.py`
  (my proposals, notices, dismissal), `test_glossary_import.py` (dry run, row errors, owners by
  name, all or nothing, one event, refusals), `test_candidate_uploads.py` (candidate sources:
  store, replace, dirty mark, event, refusals), `test_candidate_actions.py` (fix, merge, dismiss,
  promote, authority and 404 parity), `test_glossary_abbreviations.py` (lists read inside
  their Organization, curation, search keys, list changes racing term writes),
  `test_glossary_visibility_property.py` (list and single reads equal the access oracle),
  `test_term_facts.py` (term fact states, one statement, the chain, two publishers alike),
  `test_publish_term_recheck.py` (the publish re-check race, 503, 422, the where-used rows),
  `test_migration_0023.py` (the where-used table and its backfill), `test_term_where_used.py`
  (Where used against the access oracle), `test_term_impact_preview.py` (the impact preview),
  `test_glossary_updates.py` (owner updates), `test_term_meanings.py` (meanings), `test_term_keys.py`
  (approval dates and matching keys), `test_migration_0025.py` (the key approval date backfill),
  `contracts/tests/unit/test_glossary_dto.py`, `test_glossary_term_matches.py`,
  `test_glossary_compat.py`, `test_glossary_cursor.py`, `test_glossary_history.py`,
  `test_glossary_queue.py`, `test_glossary_import_parse.py` and
  `test_candidate_upload_parse.py`; through the gateway, `bash scripts/e2e.sh
  tests/e2e/test_gateway.py -k glossary` and the journey
  `tests/e2e/test_phase20_glossary_journey.py` (every glossary operation as non-admin personas and
  the Global admin, the folder guard and the audit trail).
- Notification settings: `contracts/tests/unit/test_runtime_settings.py`,
  `contracts/tests/unit/test_email_golden.py` and the integration module
  `contracts/tests/integration/test_settings_runtime.py`.
- Semantic-check and rule-impact journeys: `bash scripts/e2e.sh
  tests/e2e/test_phase6_semantic_journey.py tests/e2e/test_phase6_rule_impact_journey.py`.
- Engineer journey and audit trail: `bash scripts/e2e.sh tests/e2e/test_phase7_engineer_journey.py`
  (create from a template, a refused publish recorded as `contract.version.publish_refused`, fix,
  publish, other-team and service-account reads recorded as access events, a refused write
  recorded as a denial; local and Entra authors).
- Whole repo gate: `bash scripts/ci.sh`.

## Platform rules that apply here

- Every route is declared with `require(...)` or `public()` on a `PolicyRouter` and listed in the
  walker test. The create route reads the body only after the policy dependency authorised the
  caller (no Pydantic body parameter, so unauthenticated callers never make the service parse).
- One `uow.audit(...)` per business write, in the same transaction as the write. The action
  names are the string literals at the call sites, the single source:
  `grep -rn "uow.audit(" contracts/src/dc_contracts`. A new write adds its own call. Action names
  are dotted, and each segment becomes a NATS subject token (see
  `audit/.claude/skills/audit-events/SKILL.md`).
  - The event carries metadata, the content hash and the size only, never document content
    (`__audit_fields__` allow-list).
  - Publish, promote, deprecate and `contract.version_unpublish_blocked` events also carry a
    `notify_card_ids` key (card ids only), read under the lifecycle locks. The publish event also
    carries `notify_pins` (`[{card_id, version_id}]`, for breaking notices). The notice consumer
    turns them into notices later, so no lifecycle write ever calls a channel.
- Refused publishes: `contract.version.publish_refused` is recorded by `api/drafts.py`
  `_record_refused_publish` only for the gate's 422 `contract-validation-failed`, after the refused
  unit is rolled back, in its own transaction, with the contract's `ancestor_ids` as scope.
  - Its `after` is `{draft_id, semver (declared version, at most 256 chars), run_id, blocking}`.
    `blocking` is at most 50 `{rule_key, code}` pairs of blocking findings (`code` is
    `error_code`, else `outcome`; `odcs-json-schema`/`structural` first for a schema failure);
    never a message, pointer or document value.
  - A recording failure is logged (ids and error class) and swallowed: it never changes the 422.
    The notice consumer ignores the event.
- Access events: every 200 that returns contract document content calls
  `access_events.record_content_read` just before it returns.
  - Covered routes: `GET .../contracts/{contract_id}/versions/{ref}` (Latest, SemVer, older,
    Preview, converted renderings; `ref` is `latest` or the resolved SemVer, never the raw input),
    `GET .../contracts/{contract_id}/document` (`ref` `head`) and
    `GET .../contracts/{contract_id}/drafts/{draft_id}/document` (`ref` `draft`).
  - The 201 of `POST .../folders/{folder_id}/contracts/from-version` records the **source**
    contract (its SemVer as `ref` with `version_id`, or `ref` `draft` with `draft_id`), with
    `scope_path` the source folder's ancestors from `_check_source`'s decision.
  - `GET .../contracts/{contract_id}/versions/{ref}/meanings` records like the version fetch
    (`media_type` `application/json`): it returns what the document's bindings mean.
  - One best-effort event on `access.contracts.contract.read` (stream ACCESS): aggregate the
    contract, action `read`, category `access`, `before`/`after` null, scope the folder's
    `ancestor_ids`, the caller as actor, the correlation id, and `detail` only from `DETAIL_KEYS`
    (`contract_id`, `version_id` or `draft_id`, `semver`, `ref`, `media_type`; strings at most 512
    characters), never content.
  - No event for a 304, any 4xx/5xx, or the metadata, versions list, search, diff,
    validation-report, draft-metadata and template-document routes.
  - The helper never awaits and never raises; a failure is logged as `access_event_not_recorded`
    with the error class. `dc_core.access.access_log_hook` installs `app.state.access_log` only
    when `DC_NATS_URL` is set; otherwise it is None and the helper does nothing. Loss during a
    broker outage is accepted; blocking a read is not.
  - The contracts NATS user may publish `access.contracts.>` and no other `access.` subject.
- Denials: contracts records none itself.
  - Every `require()` check and every in-handler probe check (the source-contract check of
    create-from-version, the card `folder:read` check, subscription read checks) goes to identity
    through `RemoteAuthorizer`, which sends `service` `contracts`, the matched route template and
    the caller's `X-Request-ID`. Identity writes the denial row before it answers, and an
    unrecordable denial reaches contracts as 503 (`AuthorizerUnavailable`).
  - A refused write such as a Consumer's `POST .../contracts/{contract_id}/drafts` is therefore a
    404 to the caller and one `not_found` denial at the contract's folder.
  - A 404 a handler derives from `Decision.permissions` is raised as
    `await dc_auth.deps.recorded_refusal(request, <decisive permission>)`, which asks identity for
    that permission first so the denial is recorded; never `raise _not_found()` for such a branch.
    Examples: a published-only reader on a contract without a Latest; an unpublished version by
    fetch, diff or create-from-version source; a draft id in a diff; a never-published template;
    the metadata of a draft-only contract.
  - The one exception is the pin of an unpublished version (`subscriptions.py`), refused under the
    contract lock where no identity call is made.
- No override of the compatibility gate: a breaking change publishes only with a declared major
  above the stable major floor (validation's native `semver-breaking-change` finding). Never add a
  field, header, setting or role around it.
- Errors are RFC 9457 problems with `urn:dc:problem:<slug>` types listed in
  `docs/user/api-guide.md` ("Problem details").
  - `odcs-id-mismatch` (draft save and publish, `drafts.odcs_id_mismatch`) names the contract's id
    and the document's id in `detail` and in the `expected_odcs_id` / `found_odcs_id` members
    (neither is secret).
  - Structural unknown-property errors (`dc_odcs.validate`) carry the offending property keys
    (keys only, at most 5, 64 characters each, control characters removed) in
    `StructuralError.unexpected`.
- Own migrations and version table; never touch another service's database.

## Skills

- `.claude/skills/contract-ingest/SKILL.md`: the dc_odcs pipeline, templates, create-from-template
  and redaction.
- `.claude/skills/contract-lifecycle/SKILL.md`: drafts, publish, Latest, promote, unpublish,
  deprecate, consumer fetch, lock order and the delete guard.
- `.claude/skills/subscriber-cards/SKILL.md`: cards, members, pins, the owner view, lifecycle
  guards, notices, webhook and email delivery, secrets and the sunset scheduler.
- The mail service (`mail/CLAUDE.md`, `mail/.claude/skills/mail-service/SKILL.md`) owns SMTP and
  Graph; this module only calls it.
- Repo-level skills (for example run-stack, add-route, add-migration, security-first and
  keep-docs-current) live in the root `.claude/skills/`.
