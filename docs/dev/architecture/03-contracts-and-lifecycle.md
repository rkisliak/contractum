# 03. Contracts and their lifecycle

This page explains how the `contracts` service stores data contracts, moves them through their
lifecycle and tells consuming teams about changes. Read it before you change ingest, publishing,
fetching, templates, the business glossary or subscriber cards.

The service stores ODCS documents in folders of any kind and keeps every version exactly as the
author sent it. A contract moves from editable **drafts** to immutable **published versions**. One
version is the **Latest**; higher ones are **Previews**; lower ones are **older**. A draft can be
published only after the `validation` service says that it passes every mandatory rule. Consumers
fetch a version by `latest` or by SemVer. **Subscriber cards** record which versions a consuming
team depends on, and the service warns those teams by webhook or email when the versions change.

![Publish flow in nine numbered steps: the policy and If-Match check, unlocked reads, the validation run with the caller's token, the locks, the re-checks, the write with the rule pins, the version and outbox row in one transaction, the 201 answer, then the relay to NATS, audit and the notice consumer; the refusals of steps 3 and 5 publish nothing](../../images/diagrams/03-contracts-and-lifecycle-5.png)

Every route on this page starts with the service prefix `/api/v1/contracts`, except the business
glossary, which has its own prefix. For example, a contract is at
`/api/v1/contracts/contracts/{contract_id}`. The tables on this page leave out the prefix.

Related pages:

- [01 System overview](01-system-overview.md);
- [02 Identity and access](02-identity-and-access.md): permissions and folder scopes;
- [04 Validation and rules](04-validation-and-rules.md): the publish gate and the diff rules;
- [05 Audit and events](05-audit-and-events.md): outbox, NATS and access events;
- [06 Platform and operations](06-platform-and-operations.md).

## What is a contract?

A **data contract** is a YAML or JSON document in the
[Open Data Contract Standard (ODCS)](https://bitol-io.github.io/open-data-contract-standard/).
It describes a dataset: its schema (tables and columns), its owner, its quality expectations and
its servers. The service accepts ODCS `apiVersion` **`v3.1.0`** and **`v3.2.0`**. Each document
must also have `kind: DataContract` and a string `id`.

In the database, a contract has two tables:

| Table | One row per | Main columns |
|---|---|---|
| `contract` | contract | `folder_id`, `ancestor_ids`, `organization_id` (copied from identity's folder facts, never from the client), `odcs_id`, `latest_version_id`, `version_counter`, `deleted_at`, `attachments_revision` |
| `contract_version` | draft or version | `state` (`draft`, `published`, `unpublished`), `raw_document` (bytes), `media_type`, `content_sha256`, `size_bytes`, `document` (JSONB), search fields, `semver` and its parts, `is_latest`, deprecation fields, and the validation pins |

### Why does the service store the exact bytes?

The service stores the document **byte for byte**. Consumers get exactly what the author wrote,
and the ETag stays stable for the life of a version:

- `raw_document` holds exactly the bytes the author sent. YAML comments, key order, quoting and
  line endings all stay. `content_sha256` is the SHA-256 of those bytes.
- `document` is a **JSONB** copy of the parsed document. The service derives it from the bytes
  and uses it for search, references, diffs and validation.
- The document endpoints return the raw bytes by default. Only when the client asks for the
  other format with `Accept` (YAML ↔ JSON) does the service convert them. A conversion is not
  byte-faithful and gets its own ETag (`"<sha>-json"` or `"<sha>-yaml"`).
- The service never writes its own metadata into the document.
- The glossary picker in the draft editor never asks the server to rewrite a document either.
  Inserting a term's column or linking a column to a term is one text edit made in the browser
  (`ui/src/features/glossary/picker/columnEdit.ts`). The edit adds text at one place, leaves every
  other byte as it was, and is refused with a reason when it cannot be made safely, for example in
  a flow-style YAML list.

### Why does the lifecycle state live outside the document?

ODCS has its own `status` field (`proposed`, `draft`, `active`, `deprecated`, `retired`). That
field belongs to the author and does not map one-to-one to the platform's lifecycle. The
lifecycle (draft, published, unpublished, Latest, deprecated, sunset date) is stored in
**columns next to the document**. The stored bytes never change when a version is promoted,
unpublished or deprecated. Consumers can rely on the bytes and the ETag staying the
same.

*Where in the code:* `contracts/src/dc_contracts/models.py` (`Contract`, `ContractVersion`).

## How does a document get in?

Every route that accepts document content uses the same pipeline. That covers upload, draft save,
the template routes, the starter and copies. The pure part lives in the shared library `dc-odcs`
(`dc_odcs.gate.parse_contract`). The service runs it in a worker thread (`asyncio.to_thread`), and
parsing never blocks the event loop.

![Flowchart: the ten ingest steps from authentication to storage, with the 413, 415 and 422 refusals they can give](../../images/diagrams/03-contracts-and-lifecycle-1.png)

Step by step:

1. **Check access first.** The route's policy runs before any byte of the body
   is read. An anonymous client cannot make the service buffer or parse anything.
2. **Capped body read** (`dc_core.body.read_body_capped`). A `Content-Length` above
   `DC_MAX_DOCUMENT_BYTES` (default 1 MiB) is refused at once. A streamed body is cut off as
   soon as it passes the cap. Either way the answer is **413 `payload-too-large`**.
3. **Media type.** Only `application/yaml`, `application/x-yaml`, `text/yaml` and
   `application/json` are accepted (**415 `unsupported-media-type`**). Parameters such as
   `; charset=` are dropped and the type is lower-cased. Ingest normalizes nothing else.
4. **Empty body, size and encoding.** An empty body or bytes that are not valid UTF-8 are
   **422 `malformed-document`**. A leading byte-order mark is skipped for parsing only. The
   stored bytes and the hash keep it.
5. **Strict parse.** JSON uses a strict loader. YAML uses `StrictCLoader`, a safe libyaml loader
   with YAML 1.1 surprises turned off:
   - `yes`, `on`, `0755` and `12:30` stay strings;
   - duplicate keys, merge keys (`<<`), anchors and aliases are refused, so an "alias bomb" is
     never expanded;
   - nesting deeper than 128 levels is refused before the parse.
   Any parse error is **422 `malformed-document`**, with the line and column when known.
6. **Mapping root.** The document must be an object, not a list or a scalar.
7. **JSON-native walk.** The service walks the whole tree without recursion. It refuses anything
   PostgreSQL JSONB cannot store faithfully:
   - **NUL characters** (`U+0000`) in keys or values;
   - lone UTF-16 surrogates;
   - infinite or NaN numbers;
   - non-string keys;
   - any non-JSON type.
   The problem carries a JSON Pointer to the bad node.
8. **The `apiVersion` / `kind` / `id` gate, then the link cap.**
   - `apiVersion` must be a supported version (**422 `unsupported-odcs-version`**).
   - `kind` must be `DataContract`, and `id` must be a non-empty string of at most 255
     characters (**422 `validation-error`**).
   - The document may hold at most 1000 contract links, counted as written
     (**422 `too-many-links`**). The link extractor never returns a shortened list, so a link
     past the cap cannot slip past the reference index or the delete guard.
   Only steps 2 to 8 can block a create or a save.
9. **Structural report (advisory).** `dc_odcs.validate.validate_structure` checks the document
   against the **vendored** ODCS JSON Schema for its *own* `apiVersion`. The schemas are
   `shared/dc-odcs/src/dc_odcs/schemas/odcs-json-schema-v3.1.0.json` and `-v3.2.0.json`. The
   service never fetches a moving "latest" URL. The report goes into the response as
   `structural_validation`. Schema errors **do not** block a save. They do block a *publish*,
   because the validation service runs the same schema check (see
   [How does a publish work?](#how-does-a-publish-work)).
10. **Store.** The raw bytes, the media type, the hash, the size, the JSONB document and the
    search fields go into `contract_version`. The search fields are `name`, `domain`, `status`,
    `tags`, the description text and the ODCS `version`. One metadata-only audit event is
    recorded (`contract.created`, `contract.draft_updated`, and so on). Its ids, ODCS id, version,
    media type, hash and size are listed in the model's `__audit_fields__` allow-list. The
    document itself is never in an event, because `customProperties` may hold secrets or personal
    data.

After a save commits, the six routes that create or change a draft also add an advisory
**`validation`** field. It holds a save-mode report from the validation service. When validation
is slow or down, the field is just `{"status": "unavailable"}`, and the save still succeeds
(see [04](04-validation-and-rules.md)).

*Where in the code:* `shared/dc-odcs/src/dc_odcs/gate.py`, `loader.py`, `validate.py`;
`contracts/src/dc_contracts/ingest.py`, `convert.py`.

## How does a version move through its lifecycle?

All drafts and versions are rows of the single table `contract_version`. A row has one of three
stored **states**:

| Stored state | Meaning |
|---|---|
| `draft` | Editable. Each save bumps a `revision` number, and the ETag is `"r<revision>"`. |
| `published` | Immutable. Visible to everyone who may read published versions. |
| `unpublished` | Hidden from consumers but kept. Only owners (`contract:publish`) still see it, so they can republish it. |

The labels consumers see are **derived** from those states, not stored
(`lifecycle.derive_status`):

| Derived status | Rule |
|---|---|
| **Latest** | The one published version that `contract.latest_version_id` points to. |
| **Preview** | A published version with a *higher* SemVer than the Latest. These are the "upcoming" versions. |
| **older** | A published version with a *lower* SemVer than the Latest. |
| **Deprecated** | A separate flag (`deprecated_at` plus `sunset_date`). Any published version can carry it, including the Latest. |

In the diagram, the paths are short forms of the routes under `/contracts/{contract_id}/`. `ID` is
a draft id and `REF` is a SemVer string.

![State diagram: a draft becomes Latest on the first publish and Preview on later ones; promote moves the Latest and shifts the others between Preview and Older; unpublish and republish move a Preview or older version out and back; the Deprecated flag is not a state](../../images/diagrams/03-contracts-and-lifecycle-2.png)

The rules, one by one:

1. **A new contract starts as a draft.** All four create routes make the first row as a
   `draft`:
   - upload: `POST /folders/{folder_id}/contracts`;
   - `/from-template`;
   - `/starter`, a small server-made skeleton;
   - `/from-version`, a copy of another contract with a new `id`.
   Contracts live in folders of any kind (Root, Organization, Project or Team). An archived
   subtree is read-only (409). ODCS ids are unique per Organization scope, with one scope for
   contracts directly at Root.
2. **Parallel drafts.** `POST /contracts/{id}/drafts` starts another draft from a version
   (`from_version`) or a draft (`from_draft_id`). It can bump the declared version on the way
   (`bump`: `major`, `minor`, `patch` or `none`). The copy keeps the source's bytes; only the
   top-level `version` token is edited in place (`OdcsAdapter.copy_with`), so comments survive.
   A contract may have up to `DC_MAX_DRAFTS_PER_CONTRACT` drafts at the same time (default 25;
   above that, 409 `draft-limit-reached`).
3. **Saving needs `If-Match`.** `PUT .../drafts/{draft_id}` needs the draft's current ETag
   (`"r<revision>"`). Without it the answer is 428. A stale ETag gets 412, and two editors cannot
   silently overwrite each other.
4. **Publishing turns the draft into the version in place.** The same row keeps the same id.
   Its state becomes `published`, and it gets its SemVer columns (see
   [How does a publish work?](#how-does-a-publish-work)).
5. **SemVer rules** (`lifecycle.validate_publish`).
   - The document's `version` must be a quoted SemVer 2.0.0 **string**, such as `"1.2.0"`.
     Otherwise the answer is 422 `invalid-version`.
   - It must be **strictly greater** than every published *and* unpublished version. Otherwise
     the answer is 409 `semver-conflict`.
   - Build metadata (`+build`) is ignored, and a number is never reused, even after an unpublish.
6. **First publish wins.** Two drafts may declare the same version. The first one to publish
   takes the number. The second gets 409 `semver-conflict` and must bump. The same draft
   published twice at once is safe too: the second call finds a row that is no longer a draft
   (409 `draft-already-published`).
7. **One Latest.** The **first** publish of a contract becomes its Latest automatically. Every
   later publish is above all existing versions and becomes a **Preview** until someone
   **promotes** it. The database enforces "exactly one Latest" in two ways. A partial unique
   index allows only one row with `is_latest = true` per contract. A deferred constraint trigger
   checks that `contract.latest_version_id` and the flag agree.
8. **Promote** (`POST .../versions/{ref}/promote`) moves the Latest to any published version,
   higher or lower. A higher one turns the old Latest into an older version; a lower one turns it
   into a Preview. Promote first clears the old flag, then sets the new one, and it also clears a
   deprecation on the target. Promoting the current Latest changes nothing.
9. **Unpublish** (`POST .../versions/{ref}/unpublish`) hides a version from consumers. The service
   refuses it with 409 when the version is the current Latest (`latest-version-protected`) or when a
   subscriber card pins it (`version-pinned`). A refusal lists **every** blocker in a `reasons`
   array and names the pinning cards.
10. **Republish** (`POST .../versions/{ref}/republish`) brings an unpublished version back with
    the same bytes and the same SemVer. It never becomes Latest automatically.
11. **Deprecate** (`POST .../versions/{ref}/deprecate` with a `sunset_date` of today or later)
    flags a published version. The version stays fetchable. Every fetch then carries the
    `Deprecation` (RFC 9745) and `Sunset` (RFC 8594) headers. Unpublish and deprecate take an
    optional `reason`. When the governance setting that requires a reason is on, a missing reason
    is 422 `lifecycle-reason-required`.
12. **Immutability is the database's job.** The trigger `trg_contract_version_guard` lets a
    published row change only the lifecycle columns on its allow-list. Those are the Latest flag
    and the unpublish and deprecation fields. `trg_contract_version_no_delete` refuses every delete
    of a version row. The one exception is a folder purge, and then only for versions of a contract
    that is already soft-deleted. The application checks are a second line of defense, not the only
    one.
13. **Write routes name a version by SemVer only.** The alias `latest` is read-only, because
    under concurrency it could point at a different row by the time the write runs.

### What protects a contract from deletion?

- **Delete** (`DELETE /contracts/{contract_id}`, permission `contract:delete`) is a **soft
  delete**. Only `deleted_at` and `deleted_by` are set. Every version row and the ODCS id stay.
  The contract disappears from every read.
- **Restore** (`POST /contracts/{contract_id}/restore`, permission `contract:restore`) clears the
  two fields again.
- **Reference guard on delete.** A published version of another contract may *link* to this one.
  ODCS documents can refer to other contracts, and these links are indexed in
  `contract_reference` at publish time. While such a link exists, the delete is refused with 409
  `contract-referenced`. Linking contracts that the caller cannot see are counted
  (`hidden_referrer_count`), never named.
- **Pin guard on delete.** A card that pins any version also blocks the delete
  (409 `contract-pinned`). When both apply, the `reasons` array lists both.
- **Guards in the other direction.** Republishing a version, or restoring a contract, is refused
  with 409 `contract-referenced` if a stored link of it now points at a soft-deleted contract. The
  answer gives only a `deleted_target_count`.

### Why do concurrent writes keep the invariants?

Every lifecycle write takes its locks in the same order, so concurrent writes cannot deadlock or
break the invariants:

1. the `contract` row (`FOR NO KEY UPDATE`; `FOR UPDATE` for delete and restore);
2. the version or draft rows;
3. any linked contracts (`FOR KEY SHARE`, sorted by id);
4. at publish, the bound glossary terms (`FOR SHARE`, sorted by id).

Glossary writers (approve, deprecate) lock only term rows and never a contract row, so a publish
and a glossary write cannot deadlock.

Subscribing a card takes the same contract lock, so a pin and an unpublish never both succeed.

*Where in the code:* `contracts/src/dc_contracts/versions.py`, `lifecycle.py`, `locks.py`,
`references.py`, `drafts.py`, `notation.py`; migration `migrations/versions/0005_contract_version_lifecycle.py`.

## How does a publish work?

`POST /contracts/{contract_id}/drafts/{draft_id}/publish` needs the permission `contract:publish`
and an `If-Match` header with the draft's ETag. The numbers below match the picture at the top of
the page.

1. **Policy and If-Match.** The caller must hold `contract:publish` on the contract's folder,
   and the folder must not be archived. A missing `If-Match` is **428**. A stale one is
   **412 `precondition-failed`**. This cheap check runs before any slow work.
2. **Unlocked reads.** Without taking any lock, the service reads:
   - the draft's bytes;
   - the contract's rule-set attachments and their `attachments_revision`;
   - the **baseline**: the highest published version, which is what the breaking-change check
     compares against;
   - the **stable major floor**: the highest major among the published non-prerelease versions;
   - the **link facts**: for each contract the document links to, whether the caller sees it as
     `published`, `unpublished_or_draft_only` or `not_found`.
   The service then ends this read transaction, so no database connection waits while the next
   step makes its network call.
3. **The validation gate** (`ValidationPublishGate`). The service first re-runs the ingest gate
   locally. Then it posts the exact stored bytes to validation's internal route
   `POST /internal/v1/validation/folders/{folder_id}/runs` in **publish mode**. The call uses
   the **caller's own bearer token**, so validation checks the caller's permissions itself.
   The call times out after `DC_VALIDATION_PUBLISH_TIMEOUT_S` (default 12 s). Validation runs
   four checks (see [04](04-validation-and-rules.md)):
   - the ODCS JSON Schema check;
   - every mandatory rule set that applies to the folder;
   - the attached rule sets;
   - the breaking-change and SemVer check against the baseline.

   The gate then has two outcomes:
   - Not publishable → **422 `contract-validation-failed`**. The body carries the full report and
     the `run_id`. The service also records one `contract.version.publish_refused` audit event.
     It holds only rule keys and codes, never document values.
   - Down, slow, 5xx, an unexpected 4xx, or an answer for different bytes (hash mismatch) →
     **503 `validation-unavailable`**. No verdict means no publish. When no gate is installed at
     all, the fallback `FailClosedGate` refuses as well.
   - Before the call, the service resolves the bound glossary terms in the contract's folder chain
     (see [04](04-validation-and-rules.md)). A failing lookup is **503 `glossary-unavailable`**,
     and facts over the wire budget are **422 `glossary-facts-too-large`**. Nothing is locked yet.
4. **Locks.** Now the service locks the contract row, and then the draft row.
5. **Re-checks under the lock.** Each check answers with its own status:
   - The `If-Match` and the content hash must still match what was gated. An edit during the gate
     is **412**.
   - The `attachments_revision` must be unchanged. Someone attached or detached a rule set →
     **409 `rules-changed`**.
   - The document `id` must still be the contract's ODCS id → otherwise **422 `odcs-id-mismatch`**.
   - SemVer rules → **422 `invalid-version`** or **409 `semver-conflict`**.
   - The baseline and the floor must be unchanged. Someone else published, unpublished or
     republished meanwhile → **409 `baseline-changed`**.
   - **Link-facts re-check.** The linked contracts are locked (`FOR KEY SHARE`) and recorded in
     `contract_reference`. The link facts are then recomputed from the database. A fact that got
     *worse* since the gate is also **409 `baseline-changed`**, for example a linked version that
     was unpublished or a linked contract that was deleted. A fact that got better is accepted.
   - **Glossary re-check.** The bound `glossary_term` rows are locked `FOR SHARE`, sorted by id.
     Approve and deprecate hold the term row `FOR UPDATE` while they change it, so the publish
     waits for them, while two publishes binding the same term share the lock. The term facts are
     then recomputed. Any change in a binding's state or version since the gate is
     **409 `glossary-changed`**, because the stored report and the where-used index must name the
     same versions.
   - **Where-used index.** One `contract_term_binding` row per binding records the version it
     resolved to (migration 0023 backfilled the versions published before it).
   Every 409 here means "retry". The retry validates against the new state.
6. **Write.**
   - The draft row becomes `published`, with its SemVer columns, `published_at` and
     `published_by`.
   - It also stores the **rule pins**: `validation_run_id`, `pinned_rule_sets` (the exact
     versions of every rule set used), `engine_version` and `schema_sha`. The guard trigger
     freezes them with the rest of the row. You can always tell which rules a version passed:
     `GET .../versions/{ref}/validation-report` returns that stored report.
   - The first publish also sets the Latest pointer.
7. **One audit event, in the same transaction.** `contract.version_published` goes into the
   service's **outbox** table in the same transaction as the row change. The outbox is the table
   where each service writes its audit events. The event carries metadata only, plus `pinned_rule_sets` and two lists used for notices:
   - `notify_card_ids`: every card with an active pin on the contract;
   - `notify_pins`: which version each card pins.
   The outbox relay later publishes it to NATS on
   `audit.contracts.contract.contract.version_published`, and the audit service stores it (see
   [05](05-audit-and-events.md)).
8. **Response 201.** The body has `version_id`, `semver`, `status` (`latest` or `preview`),
   `content_sha256`, `etag` and `fetch_url`. The `Location` header points at
   `/api/v1/contracts/contracts/{id}/versions/{semver}`.
9. **Notices, later and outside the publish.** The contracts notice consumer reads the event back
   from NATS and records card notices. One says that a new version was published. When the new
   version breaks a pinned one, a second says that a breaking version was published. The publish
   itself never calls a webhook or the mail service (see
   [How do consuming teams learn about changes?](#how-do-consuming-teams-learn-about-changes)).

![Sequence: the publish reads the draft without locks, asks validation in publish mode with the caller's token, then locks, re-checks, writes the version and its outbox event in one transaction, and the relay sends the event to NATS](../../images/diagrams/03-contracts-and-lifecycle-3.png)

*Where in the code:* `contracts/src/dc_contracts/api/drafts.py` (`publish_contract_draft`),
`versions.py` (`publish_draft`), `validation_client.py`, `compat.py`, `link_facts.py`,
`attachments.py`.

## How do consumers fetch a version?

Consumers fetch versions with a bearer token: a user token, a personal access token (PAT) or a
service-account key. Reading published versions needs `contract:read-published` on the
contract's folder.

| Route (after `/api/v1/contracts`) | Permission | Returns |
|---|---|---|
| `GET /contracts?q=...` | `contract:list` | Contracts the caller can see, keyset-paged, no totals. Out-of-scope rows are left out: an empty page, never a 403. |
| `GET /contracts/{contract_id}` | `contract:view` | Contract metadata and its head row: the Latest, or the newest draft before the first publish. |
| `GET /contracts/{contract_id}/versions` | `contract:read-published` | Every visible version, highest SemVer first, each with its derived `status`. |
| `GET /contracts/{contract_id}/versions/latest` | `contract:read-published` | The Latest's exact bytes. |
| `GET /contracts/{contract_id}/versions/{semver}` | `contract:read-published` | A specific version: an older one or a Preview. |
| `GET /contracts/{contract_id}/versions/{ref}/metadata` | `contract:read-published` | The metadata of one version (`latest` or SemVer). |
| `GET /contracts/{contract_id}/versions/{ref}/validation-report` | `contract:read-published` | The report the version was published with (ETag `"run-<id>"`). |
| `GET /contracts/{contract_id}/diff?from=&to=` | `contract:read-published` | The classified changes between two refs (see [How are two versions compared?](#how-are-two-versions-compared)). |
| `GET /contracts/{contract_id}/document` | `contract:read` | The head row's document (team members). |
| `GET /contracts/{contract_id}/drafts/{draft_id}/document` | `contract:read` | A draft's document (team members). |

How a fetch works:

1. **Policy first.** The caller's permission is checked against the contract's folder. An
   unknown contract and a contract you may not see give the **same 404**, so ids do not leak.
2. **Resolve the ref.**
   - `latest` is resolved in one SQL statement through `contract.latest_version_id`, so a
     concurrent promote cannot tear the read.
   - Anything else must be a strict SemVer string.
   - Every reader sees published rows. Unpublished rows are visible only to holders of
     `contract:publish`. A draft is never returned by a version route.
3. **Pick the format.** By default the response is the stored bytes in their stored media type.
   An `Accept` for the other format returns a conversion. An `Accept` the service cannot meet is
   406.
4. **ETag and 304.** The ETag is the SHA-256 of the bytes (`"<sha256>"`). Send it back in
   `If-None-Match` and an unchanged version answers **304** with no body. The 304 still carries
   the `ETag`, `Vary: Accept`, `Cache-Control: private, no-cache` and, for a deprecated version,
   the `Deprecation` and `Sunset` headers. The ETag check runs *after* the authorization and
   visibility checks, so a 304 never reveals anything a 404 would hide.
5. **Access event.** Every **200** that returns document content records one access event; a 304
   records none. The service publishes the event best effort on NATS subject
   `access.contracts.contract.read` (stream `ACCESS`). Its detail holds only `contract_id`,
   `version_id` or `draft_id`, `semver`, `ref` (`latest`, the resolved SemVer, `head` or `draft`)
   and `media_type`, never content. It never slows down or breaks the read. Copying another
   contract with `/from-version` also records an access event on the *source* contract.

*Where in the code:* `contracts/src/dc_contracts/api/versions.py` (`get_contract_version`,
`_fetch_headers`), `http_cache.py`, `access_events.py`, `search.py`.

## What is a template?

A **template** is a reusable starting document that an Organization, a Project or the Root folder
offers to the teams below it.

- A template has **one editable draft** (last write wins) and **numbered, immutable published
  versions** (`template_version`, protected by a database trigger). Publishing locks the template
  row, so version numbers never have gaps. Publishing the same draft twice returns the version
  the first call created.
- Routes: create `POST /folders/{folder_id}/templates`, list `GET /templates`, read
  `GET /templates/{template_id}`, edit `PUT /templates/{template_id}/draft`, publish
  `POST /templates/{template_id}/publish`, list versions `GET /templates/{template_id}/versions`,
  deprecate `POST /templates/{template_id}/versions/{version_no}/deprecate`.
- **Availability.** `GET /folders/{folder_id}/available-templates` lists the templates published
  in that folder's ancestors. The list is keyed on the target folder's ancestor ids from
  `identity`, not on the caller's own grants. A block-inheritance flag cannot hide an Organization
  template.
- **Create from template.** `POST /folders/{folder_id}/contracts/from-template` builds a new
  draft from a published template version, with a new ODCS id and optional overrides. Only here
  does the service write a new serialization of the document (as JSON, without YAML comments).
  `apiVersion`, `kind` and `id` cannot be overridden (`template-override-not-allowed`). A
  deprecated version is refused (`template-version-deprecated`). The result passes the same
  ingest gate and size cap.

*Where in the code:* `contracts/src/dc_contracts/templates.py`, `api/templates.py`.

## What is a business glossary term?

A **glossary term** is an agreed business word, such as "Customer ID", with its meaning and the
technical spec a contract column should follow. The `contracts` service holds the glossary under
its second prefix, `/api/v1/glossary` (the routes below start with it, not with
`/api/v1/contracts`).

![State diagram in two parts. A term starts proposed, becomes approved as version 1.0 or ends rejected or withdrawn, can be proposed again from those two, and an approved term can only be deprecated. A version starts proposed and ends approved, rejected or withdrawn; an approved version becomes superseded when a newer one is approved](../../images/diagrams/03-contracts-and-lifecycle-7.png)

- **Tables.** `glossary_term` is the mutable head: folder, state, review date and two pointers,
  the approved head (`current_version_id`) and the newest version of any state
  (`latest_version_id`). `glossary_term_version` holds the content; a database trigger refuses any
  change to it after insert, and approved rows are never deleted.
- **States.** A term starts `proposed`. Approval makes it `approved`. Later it can be `deprecated`,
  and a never-approved proposal can be `rejected` or `withdrawn`. A version is `proposed`,
  `approved`, `superseded`, `rejected` or `withdrawn`.
- **Versions.** The first approved version is always 1.0. `/terms/{term_id}/versions/{major}`
  returns the newest approved minor of that major, and `{major}.{minor}` returns exactly that
  version. Contracts keep this address, so it never changes.

An approval runs the four-eyes checks before it writes anything, and writes the version and its
audit event in one transaction:

![Flowchart: an editor, admin or approver proposes a term or a change, which waits in the review queue. An approver of the folder or above, or a Global admin, approves. A token or key, an own proposal or a lower classification gets 403 unless the rules allow it; a name already taken in the folder chain gets 409. Otherwise one transaction approves the version, supersedes the older one and writes the outbox row that the relay sends through NATS to audit, and the stable address returns the new version](../../images/diagrams/03-contracts-and-lifecycle-8.png)

- **Four eyes.** `POST /folders/{folder_id}/terms` proposes and
  `POST /proposals/{version_id}/approve` approves. The approver is a Data Steward of the folder or
  above, or a Global admin; only the Global admin may approve its own proposal, and that approval
  is flagged. `glossary:approve` is interactive-only: a personal access token or a service account
  key gets 403 `interactive-session-required`. The approval locks the term row first, so two
  approvers take turns.
- **Review queue.** `GET /review-queue` lists the pending proposals the caller may decide, oldest
  first, in keyset pages with no total. An approver never sees their own proposals, except the
  Global admin, whose own are flagged. `GET /review-queue/summary` counts the same rows and stops
  at 100, for the count beside the menu entry.
- **Changes.** An approved term changes only through `POST /terms/{term_id}/proposals`, a new
  version that needs approval. `glossary/compat.py` classifies it against the current approved
  version from one rule table: technical and governance fields are breaking, meaning and ownership
  fields are minor. A term holds one pending proposal (checked under the term lock, with a partial
  unique index behind it). The approver may raise the change type, never lower it, and the final
  number follows the current approved version. A lower classification is flagged and needs
  `glossary:approve-downgrade`, which only the Global admin holds.
  `POST /terms/{term_id}/change-check` answers the same verdict without writing.
- **Decisions.** A pending proposal ends once: approved, rejected or withdrawn.
  `POST /proposals/{version_id}/reject` takes a reason and has the same approvers and four-eyes
  rule as approve; the reason stays on the version and out of the event. Only the proposer
  withdraws (`POST /proposals/{version_id}/withdraw`). Each decision locks the term row and reads the proposal
  again, so a second decision gets 409 `term-proposal-decided`. A rejected or withdrawn term that
  was never approved is proposed again on the same id through `POST /terms/{term_id}/proposals`.
- **Deprecation.** `POST /terms/{term_id}/deprecate` ends an approved term for good, optionally
  naming an approved successor the caller can see. The term keeps answering at its address and
  no longer reserves its name. Nothing deletes a term.
- **One name per chain.** A folder chain is a folder with the folders above and below it. It
  never holds two approved terms with the same normalised name or synonym; sibling folders may
  reuse one. At approval, `glossary/matcher.py` compares the `name` and `synonym` key rows of the
  approved terms in the whole chain. One advisory lock per key makes two approvals of one name
  take turns. The 409 `term-name-taken` names the other term only when the approver may see it.
  Proposals are checked against the terms the proposer sees. `GET /similar` lists up to five
  visible near-duplicates by `pg_trgm` similarity for the form and the review page.
- **Folder scope.** The folder decides who sees a term and whose stewards approve it. A term at
  ROOT is company-wide; a term in an Organization, Project or Team is local. `folder_id`, `ancestor_ids` and
  `organization_id` come from identity's folder facts.
- **Ancestor visibility.** `GET /terms/{term_id}` and the version read show an approved term to
  callers whose scope covers its folder, and to callers in any folder below it. The folders above a
  scope come from identity's folder tree (`accessible_folders_with_ancestors`), never from grants.
  A block-inheritance flag cannot hide a company-wide term. Proposals are visible only where
  the caller may read them. Anything hidden is the uniform 404.
- **Search.** `GET /terms` applies the same rule in SQL and answers keyset pages with no total.
  Each term has key rows in `glossary_term_key`: its name, its synonyms and their abbreviation
  spellings, rebuilt whenever the term is proposed or approved. The spellings come from the
  built-in list and the term's own Organization's list (`abbreviations.py`). A change to that list
  rewrites the abbreviation rows of the Organization's terms in the same transaction, under a lock
  that new proposals and approvals of those terms respect. A query of three or more characters
  is compared with those keys by `pg_trgm` word similarity, and with the meaning by English text
  search. A shorter query matches the start of a name.
- **Abbreviations.** Each Organization has its own list of short forms on top of the built-in
  list. `GET /abbreviations` shows the lists of the Organizations whose terms the caller reads.
  `POST /organizations/{organization_id}/abbreviations` and the matching `DELETE` need
  `glossary:curate` at that Organization.
- **Review dates.** Approval sets `review_by` to the date the approver picks, or 12 months ahead.
  An overdue term stays usable. `GET /overdue` lists overdue terms for their owners and for the
  approvers of their folders. `POST /terms/{term_id}/confirm` moves the date without a new version.
  `GET /my-proposals` and `GET /notices` show proposers their own proposals and the decisions on them.
- **Import.** `POST /folders/{folder_id}/imports` reads a CSV or JSON file of terms
  (`glossary/importer.py`). A call only checks the file unless it sends `dry_run=false`. Every row problem comes back
  as `{row, field, problem}` with a fixed text that never repeats the submitted value. A clean file
  becomes proposals in one transaction with one `glossary_import.completed` event. Any error means
  nothing is written. Owner names resolve through identity's found-only principal lookup.
  `DC_GLOSSARY_IMPORT_MAX_BYTES` and `DC_GLOSSARY_IMPORT_MAX_ROWS` cap the file.
- **History.** `GET /terms/{term_id}/history` reads the service's own outbox rows for the term and
  the imports that created it, not the audit service (`glossary/history.py`). Each row passes an
  allow-list of fields, so the History tab shows who changed the term and when to anyone with
  `glossary:read`, without `audit:query`.
- **Folder delete.** A proposed, approved or deprecated term blocks the delete of its folder
  (`glossary_terms` in the folder usage). Rejected and withdrawn terms that were never approved,
  and an Organization's abbreviation list, are leftovers that the purge removes. See
  [Folder deletion](../api-design-decisions.md#folder-deletion).

Each write records one outbox event (`glossary_term.proposed`, `glossary_term.version_proposed`,
`glossary_term.version_approved`, `glossary_term.version_rejected`,
`glossary_term.proposal_withdrawn`, `glossary_term.deprecated`, `glossary_term.review_confirmed`,
`glossary_import.completed`, `glossary_abbreviation.added`, `glossary_abbreviation.removed`)
without the meaning, examples, synonyms, allowed values or a rejection reason.

*Where in the code:* `contracts/src/dc_contracts/glossary/` (`service.py`, `compat.py`,
`visibility.py`, `search.py`, `keys.py`, `abbreviations.py`, `matcher.py`, `queue.py`,
`personal.py`, `history.py`, `importer.py`, `models.py`, `events.py`) and
`api/glossary.py`.

### How does a column get its meaning?

A column gets its meaning from a **binding**: an `authoritativeDefinitions` entry of the column
whose URL is a term's version address, `/api/v1/glossary/terms/<term id>/versions/<major>`. The
binding pins a major version, so a minor change of the term reaches the column and a breaking change
does not.

![Flowchart: in the browser, the glossary panel writes a column or a binding into the editor buffer, and the editor hints ask POST /api/v1/glossary/term-matches with the column names and bindings. Save sends the buffer as it is to the contracts gate, which counts the bindings apart from contract links and refuses more than 1000 with 422 too-many-links, then stores the author's bytes. At publish, contracts resolves every binding to its term version and sends the term facts to validation](../../images/diagrams/03-contracts-and-lifecycle-9.png)

- **Written in the browser.** The draft editor's glossary panel inserts a term's column, or binds
  the column under the cursor, as one text edit (`ui/src/features/glossary/picker/columnEdit.ts`).
  Only the new text is added; the rest of the buffer keeps its bytes. The server never rewrites a
  document: it stores what the author saves.
- **Counted at the gate.** The ingest gate counts bindings apart from contract links. More than
  1000 (`MAX_TERM_BINDINGS`) is **422 `too-many-links`**. A glossary URL is never a contract link:
  it reaches neither the reference index nor the delete guard.
- **Hints while typing.** `POST /api/v1/glossary/term-matches` answers two questions for the editor.
  For each column name, it lists the approved or proposed terms whose name, synonym or abbreviation
  key equals the name's key, at most five per column. For each binding, it returns the pinned
  version's spec, `outside_chain` (the term's name only) or `not_available`. An unknown term, a
  hidden term and a major that was never approved all answer `not_available`. It reads only terms
  the caller may see in the contract's folder and the folders above it, after a `glossary:list`
  and folder read check, and it writes nothing. The editor turns the answer into warnings that
  never block (`ui/src/features/glossary/picker/glossaryHints.ts`).
- **Resolved at publish.** Save and publish send the term facts of every binding to validation,
  and the publish re-checks them under the term locks (see
  [How does a publish work?](#how-does-a-publish-work) and
  [04 Validation and rules](04-validation-and-rules.md)).

*Where in the code:* `contracts/src/dc_contracts/glossary/term_matches.py`,
`shared/dc-odcs/src/dc_odcs/terms.py` (the binding rule) and `ui/src/features/glossary/picker/`.

### Who sees where a term is used?

The where-used index (`contract_term_binding`, written at publish) feeds four read routes. Each
one trims rows in SQL to what the caller may read, pages by contract id and never counts, so no
answer reveals the number of hidden contracts.

- **Where used.** A term's usage page lists the live contracts in the caller's
  `contract:read-published` scope whose published versions bind it. Each contract shows its
  newest binding version with the bound columns and at most 20 older binding versions. A term the
  caller may not read is the same 404 as an unknown one.
- **Impact preview.** Before a decision, an approver pages through the Latest contracts in the
  term's folder and below, 25 per page. A breaking proposal lists the columns bound to the current
  major. A proposal that adds a name or synonym lists the unbound columns whose matching key
  would newly match, with the binding switch's rule for reserved names. A worker thread matches
  the stored documents. The session is closed first.
- **Glossary updates.** Owners have no push channel. An editor pulls the terms bound by a
  contract's Latest version that moved to a newer major or were deprecated, for one contract or
  for every contract in its `contract:update` scope (the Home page).
- **Meanings.** One call returns every binding of a published version with the term version
  recorded at publish and the term's state today. The name and meaning appear only for terms the
  caller may read. The call is recorded like a document read.

*Where in the code:* `contracts/src/dc_contracts/glossary/usage.py`,
`contracts/src/dc_contracts/glossary/impact_preview.py` and
`contracts/src/dc_contracts/api/term_usage.py`.

### How are glossary candidates found?

Auto-detection turns column names that published contracts share into glossary candidates. A
candidate is only a suggestion: it never becomes a term or binds a column on its own.

![Flowchart: the CandidateDetector task wakes every DC_GLOSSARY_DETECT_INTERVAL_S. Only the replica that holds the advisory lock dc-glossary-detect works; another replica waits. A pass prunes the evidence of contracts without a Latest, scans at most BATCH_VERSIONS Latest versions whose id differs from the watermark, reads only each column's name, types and description, and stores the evidence per Organization. It then clusters each dirty partition on at most MAX_KEYS keys, with abbreviations, a generic-name stoplist, type families and fuzzy name scores, skips the keys of approved terms, and files clusters with two or more sources as candidates. The list route shows only evidence in folders where the caller may read published contracts](../../images/diagrams/03-contracts-and-lifecycle-10.png)

- **One replica.** `CandidateDetector` is an asyncio task of the contracts service. It runs a
  pass every `DC_GLOSSARY_DETECT_INTERVAL_S` (900 s) under the session advisory lock
  `dc-glossary-detect`. `DC_GLOSSARY_DETECT_ENABLED=false` leaves a loop that only
  prunes the evidence of contracts without a Latest.
- **Incremental.** The watermark table `glossary_detect_scan` holds the Latest version scanned per
  contract. A pass reads only Latest versions whose id differs from it, at most
  `DC_GLOSSARY_DETECT_BATCH_VERSIONS` (100), so an unchanged contract is never read again. A
  contract that loses its Latest loses its evidence.
- **One bad document.** The detector writes each version on its own. A version it cannot store is
  skipped and logged with its ids, and the pass goes on with the others. A database outage or a
  deadlock fails the pass, and the next pass tries again.
- **Names only.** The detector keeps four fields of each property: the name, `logicalType`,
  `physicalType` and the description, cut at 1000 characters. It never reads examples or any other
  value. Columns are extracted off the event loop. The key a name is compared by is cut at 256
  characters, like a term key.
- **Partitions.** Evidence belongs to the contract's Organization, or to ROOT for a contract at
  ROOT. A changed partition is marked dirty and grouped again on its first
  `DC_GLOSSARY_DETECT_MAX_KEYS` (20000) distinct keys in key order.
- **Clustering.** Each dirty partition is clustered with its own abbreviation list: the built-in
  list plus the Organization's list, read under the list's shared lock. Another Organization's
  list never applies. The steps:
  1. A canonical key replaces each short form by its word and folds five fixed phrases
     ("email address" to "email", "phone number" to "phone"). `cust_email_addr`,
     `customerEmail` and `customer_email` meet on `customer email`.
  2. Keys that equal a key of an approved term of the Organization or of ROOT, directly or through
     an abbreviation spelling, are left out. A proposed term's key does not count.
  3. Only columns of the same type family are compared, so `status` as text and as a number
     stay apart. The `unknown` family joins equal canonical keys only.
  4. Two names are compared only when they share a word that is not generic. Their score is
     `rapidfuzz` `token_sort_ratio` on the canonical keys: 90 or more joins them. A score from 80
     to 89 joins them only when both descriptions score 70 or more with `token_set_ratio`. A
     one-word key of four characters or fewer joins only an equal key. A key is compared through
     at most eight of its words, and one partition takes at most 1,000,000 compared pairs. At
     that limit the detector logs `glossary_detect_pair_budget`, makes no further fuzzy links and
     marks the partition done until it changes. This bounds its memory and run time.
  5. A cluster of more than 25 keys is split back into groups of equal canonical keys. A cluster
     made only of generic names (`id`, `name`, `status`, `type`, `code`, `value`, `created at`
     and the rest of `GENERIC_KEYS`) is dropped, while `customer id` stays.
- **Measured precision.** The thresholds were tuned once on a labelled fixture of 192 columns
  (34 gold clusters, 55 generic or noise columns, 14 homonym traps such as interest rate and
  conversion rate). Pairwise precision is 1.000 and recall 0.912; a unit test fails below 0.90
  precision or 0.70 recall.
- **Candidates.** A cluster with evidence from at least two sources (a contract, or an uploaded
  folder and table) becomes a candidate. `glossary_candidate_key` gives each key one owner, so
  later evidence joins the existing candidate whatever its state: a dismissed candidate stays
  dismissed and takes its new look-alike keys. The detector never merges two candidates and writes
  no audit event: its rows are derived data. Adding or removing an Organization abbreviation marks
  the partition for clustering again.
- **Visibility.** A caller sees a candidate only through evidence in folders where it may read
  published contracts. The label, the type and the evidence come from those rows only, lists have
  no counts, and a hidden candidate answers 404 like an unknown one.

*Where in the code:* `contracts/src/dc_contracts/glossary/detector.py`,
`contracts/src/dc_contracts/glossary/clustering.py`,
`contracts/src/dc_contracts/glossary/candidates.py` and
`contracts/src/dc_contracts/api/glossary_candidates.py`.

## How do consuming teams learn about changes?

![Card notices in seven numbered steps: a lifecycle write commits an outbox event, the relay publishes it to NATS, the notice consumer writes card notices and deliveries, and the delivery worker sends a signed webhook to an allowed host or asks the mail service, which sends by SMTP or Microsoft Graph; the sunset scheduler writes notices directly](../../images/diagrams/03-contracts-and-lifecycle-6.png)

A **subscriber card** describes one consuming team or application. It records which contract
versions that team depends on and how to reach it.

### What is a card, and who can see it?

- **A card belongs to one folder of any kind** (Root, Organization, Project or Team). Create one with
  `POST /folders/{folder_id}/cards` (`card:create`). A card has a `name`, a `description`,
  `contacts` (kinds `email`, `url`, `text`) and two channel switches, `email_enabled` and
  `webhook_enabled`. Its creator and the folder's admins manage it (`PATCH /cards/{card_id}`,
  `POST /cards/{card_id}/archive`).
- **Cards are invisible to outsiders.** Anyone who cannot read the card's folder gets the same
  404 for an existing card as for a missing one, even during an `identity` outage. Nobody can
  probe which card ids exist.
- **Members.** A manager can link local groups, Entra groups and service accounts
  (`POST /cards/{card_id}/members`), after `identity` confirms they exist (422 `invalid-member`).
  Members can read the card and manage its pins, but cannot manage the card itself (403).

### What does a pin record?

- **Subscribe** (`POST /cards/{card_id}/subscriptions` with `contract_id` and `version`) pins
  one concrete **published** version.
  - The acting person or service must already be allowed to read that version
    (`contract:read-published`).
  - A pin records a **dependency, not access**. It never grants anyone the right to fetch the
    contract.
- **Move** (`.../subscriptions/{subscription_id}/move`) switches a pin to another version.
  **Unsubscribe** (`.../unsubscribe`) ends it.
- Pin rows are history. They are never deleted, only ended once, with a reason: `moved`,
  `unsubscribed`, `removed_by_admin` or `card_archived`. The one exception is deleting a folder:
  its purge removes ended pins of the soft-deleted contracts and archived cards that go with it
  (see "Folder deletion" under [Roles and inheritance](../api-design-decisions.md#roles-and-inheritance)).
- Pins are written under the same contract lock as the lifecycle writes.

### What do contract owners see of their subscribers?

- `GET /contracts/{contract_id}/subscribers` (`contract:read`) shows contract owners who depends
  on each version. For each active pin it gives only the card's name, description, contacts, pin
  time and pinner. It never shows members, channels, webhook URLs or the card's pins on other
  contracts.
- An owner with `contract:publish` can remove a pin with a reason
  (`POST /contracts/{contract_id}/subscriptions/{subscription_id}/remove`). The card is told.

### Why can a pinned version not be unpublished?

Removing a version that a team depends on would break that team without warning. A pinned version
cannot be unpublished (409 `version-pinned`), and a contract with pins cannot be deleted (409
`contract-pinned`). The refusal names every pinning card, across organizations, so
the owner knows whom to talk to. A refused unpublish is still recorded as
`contract.version_unpublish_blocked`, so the pinning cards get a notice. These notices are
throttled to one per card and version per `DC_BLOCKED_NOTICE_COOLDOWN_S` (default one day).

### How does a notice travel from an event to a webhook or an email?

The numbers match the picture above.

1. **A lifecycle write commits** one audit event in the contracts **outbox**, in the same
   transaction as the change. The event lists the cards to tell (`notify_card_ids`), read under
   the contract lock. Nothing is sent yet, and nothing is written to a notice table inside the
   lifecycle write. These events lead to notices:

   | Action | Notice type |
   |---|---|
   | `contract.version_published` | `contract.version.published`, plus `contract.version.breaking_published` |
   | `contract.version_promoted` | `contract.latest.changed` |
   | `contract.version_deprecated` | `contract.version.deprecated` |
   | `contract.version_unpublish_blocked` | `contract.version.unpublish_blocked` |
   | `card.subscription_removed` | `card.subscription.removed` |
   | `glossary_term.version_approved` (breaking only) | `glossary.term.breaking_approved` |

2. **The outbox relay** publishes the event to NATS JetStream, stream `AUDIT`, on a subject under
   `audit.contracts.>`.
3. **The notice consumer** (`notice_consumer.py`) is the durable pull consumer
   `contracts-notices` on stream `AUDIT`, filter `audit.contracts.>`. Every contracts replica
   runs it, and they share the work. The NATS permissions in `infra/nats/nats.conf.tmpl` let
   contracts create exactly this consumer and nothing else. The consumer hands each event to
   `notices.handle_payload`.
4. **Materialize.** `handle_payload` writes **one `card_notice` per card and event**. A unique
   dedupe key such as `event:<event_id>` keeps a redelivered event from creating a second notice.
   It also writes one pending `card_notice_delivery` row per channel the card has enabled.
   - For a publish, the consumer also compares each pinned version with the new one, using the
     same diff classifier as validation. Cards whose pinned version the new one breaks get a
     separate `contract.version.breaking_published` notice. It lists at most 50 changes per
     pinned version and a diff URL.
   - For a breaking glossary term approval, the approval itself writes only its one
     `glossary_term.version_approved` event. The consumer finds the audience with one statement
     over the where-used index (`contract_term_binding`): active pins on published versions bound
     to the term's previous major. Each card gets one `glossary.term.breaking_approved` digest of
     its own contracts (at most 20 by id, then `more`), dedupe key `event:<event_id>:term-breaking`.
     `materialise_rows` writes the digests through `unnest` in statements of 500 cards, in the
     consumer's one transaction. A minor approval notifies nobody.
   - Payloads carry identifiers, SemVer and change codes only. Document text, contacts and
     members are refused by a forbidden-key list.
   - Cards can read their notices at `GET /cards/{card_id}/notices`.
5. **The delivery worker** (`CardNotifier`, `delivery.py`) runs in one replica at a time; it holds
   the advisory lock `dc-card-notifier`.
   - Every `DC_NOTIFY_POLL_INTERVAL_S` it claims due deliveries with `FOR UPDATE SKIP LOCKED` and
     leases them (`DC_NOTIFY_LEASE_S`, 120 s).
   - It sends each one **outside any transaction**, then records the result in a second short
     transaction.
   - Failures retry on `DC_NOTIFY_RETRY_SCHEDULE_S` (default 1 min, 5 min, 30 min, 2 h, 6 h,
     12 h, with jitter) up to `DC_NOTIFY_MAX_ATTEMPTS` (7), then the delivery is `failed`. A
     failure never switches off the card's channel. A Global admin can override the retry values
     as platform settings; the environment values are the defaults.
6. **Webhook channel.** The worker sends a signed POST in the
   [Standard Webhooks](https://www.standardwebhooks.com/) format:
   - headers `webhook-id: msg_<delivery id>`, `webhook-timestamp` and `webhook-signature`;
   - one `v1` HMAC signature per valid secret, so receivers keep working during a secret
     rotation.
   The secret (`whsec_...`) is shown **once**, when the webhook is enabled or the secret is
   rotated with `POST /cards/{card_id}/webhook-secret`. Both need an interactive sign-in; PATs and
   service account keys are refused. In the database, the secret is Fernet-encrypted with the
   `webhook_secret_key` secret.
7. **Email channel.** The worker renders a plain-text email. It POSTs it to the **mail
   service** at `DC_MAIL_URL` + `/internal/v1/mail/send`, authenticated with the notifier service
   account's key (the `mail_api_key` secret). The recipients are the card's email
   contacts, read at send time. The mail service sends over SMTP or Microsoft Graph, as the
   [outgoing mail setup](../../admin/outgoing-mail.md) says, and never retries; the contracts
   worker owns the retries. In the Compose stack, the SMTP server is Mailpit.

![Sequence: a deprecate commits a version change and an outbox event; the relay publishes it to NATS, the notice consumer writes notices and deliveries, and the delivery worker sends a signed webhook to an allowed host and an email through the mail service](../../images/diagrams/03-contracts-and-lifecycle-4.png)

### How are teams warned before a sunset?

`SunsetScheduler` (`scheduler.py`) warns pinned cards before a deprecated version's sunset.

- Every `DC_SUNSET_SCAN_INTERVAL_S` (default one hour), one replica runs a scan; it holds the
  advisory lock `dc-card-sunset`.
- The scan writes a `contract.version.sunset_approaching` notice per active pin and lead time.
  The lead times are `DC_SUNSET_LEAD_DAYS`, by default 30 and 7 days, and dates are UTC.
- A missed scan sends only the closest lead time, not every earlier one.
- The notice goes straight into `card_notice`, with no outbox event, and is delivered by the
  same worker.

### Why is a webhook URL safe to call?

A webhook URL is chosen by a user, so the service treats it as untrusted. The risk is
server-side request forgery (SSRF): using the service to reach internal hosts.

- **The host must be on the webhook host allow-list.** The list is a platform setting, and an empty
  list allows no host (`webhook-host-not-allowed`). At start-up, `contracts` seeds it once with the
  hosts of the existing webhook channels.
- **On save** (`PATCH /cards/{card_id}`): the URL must be `https`, must have no user info, and
  its host must resolve only to **globally routable** addresses. Private, loopback, link-local
  and multicast addresses are refused. An IPv6 address that carries an IPv4 address (IPv4-mapped,
  6to4, NAT64, Teredo) is also judged by the IPv4 address inside it.
- **On every attempt** the worker resolves the host again (`check_resolved_host`), because DNS
  answers can change. A bad address is recorded as `ssrf-blocked`, and a name that does not
  resolve as `dns-error`. In both cases no connection is opened.
- The request connects to the **validated IP address**, with the `Host` header and TLS SNI still
  set to the hostname (`pinned_request_parts`). A second DNS lookup cannot redirect it.
  Redirects are not followed.
- `last_error` holds only a code from a fixed list, never a response body, URL or secret.
- The Compose stack lets the private `webhook-sink` host through
  (`DC_WEBHOOK_ALLOWED_PRIVATE_HOSTS`) and allows plain HTTP (`DC_WEBHOOK_REQUIRE_HTTPS=false`).
  The defaults allow no private host and require HTTPS.

*Where in the code:* `contracts/src/dc_contracts/cards.py`, `api/cards.py`, `subscriptions.py`,
`pins.py`, `notices.py`, `notice_consumer.py`, `delivery.py`, `webhooks.py`, `mailer.py`,
`scheduler.py`; `infra/nats/nats.conf.tmpl`.

## How are extra rule sets attached to a contract?

A contract owner can attach extra rule sets to a contract, beyond the mandatory ones its folder
already enforces:

- list them with `GET /contracts/{contract_id}/rule-sets`;
- attach or re-pin one with `PUT /contracts/{contract_id}/rule-sets/{rule_set_id}`;
- detach one with `DELETE /contracts/{contract_id}/rule-sets/{rule_set_id}`.

Every change bumps `contract.attachments_revision`, so a publish that raced with a change answers
409 `rules-changed`. Rule sets themselves are explained in
[04](04-validation-and-rules.md).

## How are two versions compared?

The service can compare two documents and classify every change as **breaking**,
**non-breaking** or **informational**.

- **First normalize.** Lists such as `schema[]` and `properties[]` are keyed by name, so
  reordering them is not a change.
- **Then walk.** The classifier walks both documents and classifies each difference with a fixed
  rule table (`dc_odcs.diff`, classifier version `odcs-compat-2`).

The service uses it in three places:

1. **At publish**, validation compares the draft with the baseline. A breaking change without a
   new major version above the stable major floor is a blocking finding
   (`semver-breaking-change`), and the publish answers 422. No override exists.
2. **On demand**, `GET /contracts/{contract_id}/diff?from=&to=` returns the classified changes
   between two refs. A ref is a SemVer string, `latest` or, for team members, a draft id. The response includes the
   `required_bump` (`major`, `minor`, `patch` or `none`). The service computes it on the fly, never
   stores it and pages it with a cursor.
3. **For notices**, the breaking-change notice compares each pinned version with the newly
   published one.

The rule table, the floor logic and the report format are described in
[04 Validation and rules](04-validation-and-rules.md).

*Where in the code:* `shared/dc-odcs/src/dc_odcs/diff/`, `contracts/src/dc_contracts/diffs.py`,
`compat.py`.
