# API guide

This guide is for developers who call the Contractum HTTP API directly. It shows how to sign in,
fetch contract versions, check documents and read the audit trail. It then lists the roles,
limits, errors and report fields you meet on the way. Every route is in the
[HTTP API reference](reference/http-api.md). If you work in Python, the
[SDK and CLI guide](sdk-cli.md) wraps most of this for you.

## Make your first call

Send a bearer token in the `Authorization` header. The same header works for every kind of token:

```bash
curl -H "Authorization: Bearer $DC_TOKEN" https://contractum.example.com/api/v1/identity/me
```

The answer names you, your groups and your grants. To get a token, see
[Sign in and get a token](#sign-in-and-get-a-token).

Every public route goes through the gateway under one prefix per module:

```text
https://<your-contractum-host>/api/v1/<module>/...
```

`<module>` is one of these:

- `identity`: sign-in, folders, users, groups, grants, tokens and settings.
- `contracts`: contracts, drafts, versions, templates and subscriber cards.
- `validation`: rule sets and on-demand checks.
- `audit`: the audit trail.

Two more public paths sit outside a module:

- `/api/v1/docs/` is the interactive API reference (Swagger UI). Paste a token with the
  **Authorize** button, then send real requests with **Try it out**.
- `/api/v1/openapi.json` is the merged OpenAPI 3.1 document of every module.

Every route needs a token, except the sign-in routes, the version routes and the API docs.

### Read the server version

Each module answers `GET /api/v1/<module>/version` without a token. The API docs answer
`GET /api/v1/docs/version`. Each answer has the same shape:

```json
{"service": "identity", "version": "1.4.0", "commit": "0123456789ab", "built_at": "2026-11-21T07:00:00+00:00"}
```

- `version` is the platform version. One release gives every component the same version. A
  release candidate reads `1.4.0-rc.1`, and a local build reads `dev`.
- `commit` is the 12-character git commit, and `built_at` is the commit time.
- The answer may be cached for 60 seconds.

`contractum --version` prints the server's version under the CLI's own.

## Sign in and get a token

Which token you use depends on who you are:

- A person with a local account signs in with a username and password.
- A person or an application in Microsoft Entra ID sends an Entra access token.
- A script, pipeline or the CLI acting for you uses a personal access token.
- A shared pipeline uses a service-account key.

### Local sign-in

Sign in with your username and password:

```bash
curl -X POST -H "Content-Type: application/json" \
  -d '{"username": "<username>", "password": "<password>"}' \
  https://contractum.example.com/api/v1/identity/auth/login
```

The answer holds these fields:

- `access_token`: a short-lived signed token for the `Authorization` header. It lasts 15 minutes
  by default.
- `expires_in`: its lifetime in seconds.
- `refresh_token`: an opaque token that gets a new access token from
  `POST /api/v1/identity/auth/refresh`. Each refresh returns a new refresh token, and the old one
  stops working. Presenting an old one again ends the whole session.

`POST /api/v1/identity/auth/logout` ends the session. `GET /api/v1/identity/auth/policy` tells a
client which sign-in methods are on and which rules a new password must meet.

The first sign-in with the bootstrap secret gets a restricted token that can only change the
password. Every other call answers 403 `password-rotation-required` until the password is changed.

> [!NOTE]
> The web UI keeps its refresh token in an HttpOnly cookie instead of the response body. It asks
> for this with the header `X-Token-Delivery: cookie` on login, refresh and logout. API clients do
> not need it: without the header you get the token in the body and no cookie.

### Microsoft Entra ID tokens

Use an Entra token when your administrator has connected Microsoft Entra ID. A person or an
application calls the API with an Entra v2 access token issued for the Contractum API app
registration. Ask your administrator for the scope to request.

Your Entra account, one of your Entra groups or your application must be registered in Contractum
first. Otherwise every call answers 403 `principal-not-registered`. Registration lets you in but
grants nothing: access still comes from role grants.

### Personal access tokens

A personal access token (PAT) is for scripts, pipelines and the CLI. It acts as you, with your
current access, and stops working when you lose that access.

- Create one in the web UI: open the account menu and choose **Access tokens**. The API route is
  `POST /api/v1/identity/pats`. Only a person who signed in interactively can create one.
- Every token has an expiry date. Your administrator sets the longest allowed lifetime, 365 days by
  default.
- A token can be read-only. It then holds only your read permissions, and every write is refused.
- The token is shown once, when you create it. Store it in a secret store.
- A token starts with `dcp_`, then 16 lowercase hex characters, an underscore and a 43-character
  random secret. The fixed `dcp_` prefix lets secret scanners find leaked tokens.
- Revoke a token at any time with `DELETE /api/v1/identity/pats/{credential_id}`. Revocation takes
  effect on the next request.

### Service-account keys

A service account is a non-human identity for a shared pipeline. Its id looks like `sa:<uuid>`.

- An administrator creates the account and its keys.
- A key has the same `dcp_` format as a PAT and is sent the same way.
- The account holds only what is granted to it, directly or through a local group.
- An account can hold two active keys at once. To rotate without downtime, create the second key,
  move the pipeline to it, then revoke the first.

### Actions that need an interactive sign-in

Some actions need a person who signed in with a password or with Entra. They are managing
credentials, group members, registrations and grants, deactivating accounts, and approving or
rejecting glossary terms. A PAT, a service-account key or an Entra application token is refused
with 403 `interactive-session-required`, whatever roles it holds.

## Check what you may do

Ask the server what you hold before you show or try an action:

```text
GET /api/v1/identity/me
GET /api/v1/identity/me/capabilities?folder_id=<id>
```

The first returns your identity, groups and grants. The second returns your roles and permissions
at one folder. These answers only inform a client. The server checks every request again. The
roles themselves are in [Roles and permissions](#roles-and-permissions).

## Fetch contract versions

Fetch a version by `latest` or by an exact SemVer as `{ref}`:

```text
GET /api/v1/contracts/contracts/{contract_id}/versions/latest
GET /api/v1/contracts/contracts/{contract_id}/versions/1.4.0
GET /api/v1/contracts/contracts/{contract_id}/versions/1.4.0/metadata
GET /api/v1/contracts/contracts/{contract_id}/versions
```

- The list returns every version you may see, highest SemVer first.
- A Consumer sees a contract only once it has a Latest.
- `GET .../diff?from=<ref>&to=<ref>` lists the changes between two versions and says which version
  bump they need.
- Each row of the contract list carries `version.deprecated`, true when the row's version is
  deprecated. The row's version is the Latest, or the newest draft before the first publish.

### Version statuses

Every published version has a status, computed on every read:

| Status | Meaning |
| --- | --- |
| `latest` | The one current version. Every contract with a published version has exactly one. |
| `preview` | A version with a higher SemVer than the Latest: an upcoming release you can test against. |
| `older` | A version with a lower SemVer than the Latest. |

### Drafts, publishing and version rules

A contract has drafts and published versions.

- A draft is editable. Only readers, editors and admins of the folder see drafts.
- Publishing a draft turns it into a version. A published version is immutable: its bytes never
  change again.
- The document's top-level `version` must be a quoted SemVer 2.0.0 string, such as `"1.4.0"`, of
  at most 255 characters. It must be higher than every earlier version of the contract. A version
  number is never reused.
- A released version (no prerelease part, such as `"1.4.0"`) must declare `status: active`. A
  prerelease such as `"1.4.0-rc.1"` may keep `draft` or `proposed` and gets a warning.

The platform rule set `odcs-publication` checks the `status` rule. A refused publish names
`released-status-active` in its report. Like every new mandatory version, the check warns during
its grace period, then blocks.

### Promote, deprecate and unpublish

An owner can also act on a published version:

- **Promote** makes a Preview or older version the Latest.
- **Deprecate** flags a version with a sunset date. It stays fetchable, before and after that date.
  Fetches of a deprecated version carry the headers `Deprecation` (RFC 9745) and `Sunset`
  (RFC 8594).
- **Unpublish** hides a version from everyone except owners. The current Latest cannot be
  unpublished. **Republish** brings it back as a Preview or older version.

### Read the meanings of a version

One call returns what every bound column of a published version means:

```text
GET /api/v1/contracts/contracts/{contract_id}/versions/latest/meanings
GET /api/v1/contracts/contracts/{contract_id}/versions/1.4.0/meanings
```

```json
{"contract_id": "019b...", "version_id": "019b...", "semver": "1.4.0",
 "bindings": [{"pointer": "/schema/0/properties/2",
               "binding_pointer": "/schema/0/properties/2/authoritativeDefinitions/0/url",
               "column": "order_total", "term_id": "019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d",
               "major": 1, "version": "1.2", "recorded": true, "state": "approved",
               "available": true, "name": "Order Total",
               "meaning": "The amount the customer pays, tax included.",
               "logical_type": "number", "classification": "internal"}]}
```

- You need the same access as for the version's document. An unpublished version answers 404
  to a reader, like its document. Each answer is recorded as a read of the contract.
- `version` is the term version the binding resolved to when the version was published, and
  `recorded` is true. A version published before bindings were recorded is resolved at the time
  of the call, with `recorded` false.
- `state` is the term's state for the pinned major today: `approved`, `superseded`,
  `deprecated`, `proposed` or `not_found`. A term outside the contract's folder and the folders
  above it counts as `not_found`.
- `name`, `meaning`, `logical_type` and `classification` are set only for terms you may read.
  For any other term `available` is false and the four fields are null.
- Bindings are listed in document order.

## Choose the document format

Contracts are ODCS documents in YAML or JSON. A version fetch returns the exact stored bytes with
the stored media type. Ask for the other format with `Accept`:

```bash
curl -H "Authorization: Bearer $DC_TOKEN" -H "Accept: application/json" \
  https://contractum.example.com/api/v1/contracts/contracts/<contract-id>/versions/latest
```

- `Accept: application/json` on a YAML document, or `Accept: application/yaml` on a JSON document,
  returns a converted copy. It holds the same data, but comments and formatting are not kept.
- No `Accept`, `*/*` or the stored type returns the original bytes.
- An `Accept` that names no format the service can produce is 406 `not-acceptable`.

When you upload a document, send `Content-Type: application/yaml` or `application/json`. Another
type is 415 `unsupported-media-type`.

## Cache with conditional requests

Version fetches, draft documents and stored validation reports carry a strong `ETag` and
`Cache-Control: private, no-cache`. Send the tag back to skip an unchanged download:

```bash
curl -H "Authorization: Bearer $DC_TOKEN" -H 'If-None-Match: "<etag>"' \
  https://contractum.example.com/api/v1/contracts/contracts/<contract-id>/versions/latest
```

- If nothing changed, the answer is 304 with no body.
- Each format has its own tag (the original, `-json` and `-yaml`), so one format's tag never
  matches another.
- A 304 is only sent after the permission check, so it never reveals more than a 200 would.

Drafts use the tag `"r<revision>"`. Saving, deleting and publishing a draft need it in `If-Match`.
Without the header, the answer is 428 `precondition-required`. With a stale tag, the answer is 412
`precondition-failed`: fetch the draft again and retry.

Every other JSON answer carries `Cache-Control: no-store`, so no browser or proxy keeps a copy.

## Page through lists

Long lists are paged with a cursor:

```text
GET /api/v1/contracts/contracts?limit=100
GET /api/v1/contracts/contracts?limit=100&cursor=<next_cursor>
```

- `limit` sets the page size. Most lists allow 1 to 100 and default to 50. The audit trail allows
  up to 200.
- The answer has `items` and `next_cursor`. Pass `next_cursor` back as `cursor` to get the next
  page. `next_cursor` is `null` on the last page.
- The cursor is opaque. Do not build or change it. An invalid cursor is 422 `validation-error`.
- Lists carry no total count.

`GET /api/v1/contracts/contracts` takes `sort=id` (the default, creation order) or `sort=name`.

- `sort=name` orders by the contract's name, ignoring case. A contract with no name sorts by its
  ODCS id. Ties sort by the contract's id.
- Only the first 128 characters of a name take part, so names that match that far keep creation
  order.
- A cursor belongs to the sort it came from. Pass it back with the same `sort`. A cursor with
  another sort is 422 `validation-error`.

## Check a document on demand

Check a document against the rules of a folder without storing anything:

```bash
curl -X POST -H "Authorization: Bearer $DC_TOKEN" -H "Content-Type: application/yaml" \
  --data-binary @orders.yaml \
  https://contractum.example.com/api/v1/validation/folders/<folder-id>/validate
```

- Send the raw YAML or JSON as the body.
- Add `?rule_set=<id>` or `?rule_set=<id>@<version>` to try extra published rule sets. Repeat the
  parameter for more than one.
- Check a stored draft with `POST /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/validate`.

The answer holds a [validation report](#validation-reports) in its `report` field. To read the
report a version was published with, call
`GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}/validation-report`.

## Use the business glossary

The business glossary holds agreed business terms, such as "Customer ID", with their meaning and
technical spec. A term lives in a folder. A term at ROOT is company-wide; an Organization,
Project or Team holds its own terms. The routes start with `/api/v1/glossary`.

Propose a term in a folder:

```text
POST /api/v1/glossary/folders/{folder_id}/terms
```

```json
{
  "name": "Customer ID",
  "meaning": "The identifier a customer keeps in every system.",
  "synonyms": ["Client ID"],
  "examples": ["C-000123"],
  "logical_type": "string",
  "classification": "internal",
  "pii": false,
  "owner": {"type": "user", "id": "local:6f1c8d2e-4a7b-4c1e-9d3f-2b5a8e7c1f04"},
  "related_term_ids": ["019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d"]
}
```

- Editors, admins and Data Stewards of the folder may propose. The name, meaning, logical type,
  classification, PII flag and owner are required. Format, allowed values, unit and related terms
  are optional.
- `related_term_ids` links up to 20 related terms. Each must be another approved term you can see.
  Any other id is 422 at `/body/related_term_ids`, with one message whatever the reason.
- The owner is a user (`local:<uuid>` or `entra:<tenant>:<object>`) or a group (`local_group` or
  `entra_group` with its id). Your own `principal_id` from `GET /api/v1/identity/me` always works.
- The answer is 201. The term is `proposed`, and its `proposal` is version 1.0.

Approve a proposal, with an optional review date:

```text
POST /api/v1/glossary/proposals/{version_id}/approve
{"review_by": "2027-12-01"}
```

- A Data Steward of the folder, or of a folder above it, approves. A Global admin may approve too.
  Both need an interactive sign-in: a personal access token or an API key gets 403
  `interactive-session-required`. Editors and admins of the folder cannot approve.
- Nobody approves their own proposal (403 `self-approval-refused`), except a Global admin. That
  approval is marked `self_approved` on the version and in the audit trail.
- The first approved version is 1.0. Without `review_by`, the term is due for review 12 months
  after the approval. See [Review dates](#review-dates).
- An approved term with the same name or synonym in the same folder chain refuses the approval
  with 409 `term-name-taken`. See [One name per folder chain](#one-name-per-folder-chain).
- For a change, `change_type` takes `minor` or `breaking`. Without it, the server's verdict
  applies. The approver may raise a minor change to breaking, but never lower a breaking change
  (422 `change-type-too-low`). A new term takes no `change_type`.
- The final number follows the current approved version: 1.1 becomes 1.2 for a minor change and
  2.0 for a breaking one. The earlier version becomes `superseded` and stays readable.
- A change that lowers the classification, or turns PII from yes to no, is marked
  `classification_lowered`. Only a Global admin approves it (403
  `classification-downgrade-refused` for anyone else). The mark stays on the version and in the
  audit trail.

Reject a proposal, with the reason the proposer sees:

```text
POST /api/v1/glossary/proposals/{version_id}/reject
{"reason": "Use the CRM wording for the meaning."}
```

- The same people as for approving may reject, with an interactive sign-in only. Nobody but a
  Global admin rejects their own proposal (403 `self-approval-refused`); withdraw it instead.
- A Data Steward may reject a change that lowers the classification, even though only a Global
  admin may approve it.
- The reason is required, 1 to 1000 characters. It stays on the rejected version for the proposer
  to read. The audit trail records the decision, never the reason.
- A new term becomes `rejected`. A rejected change leaves the term at its approved version, and
  the term takes a new proposal.

Withdraw your own proposal while it waits:

```text
POST /api/v1/glossary/proposals/{version_id}/withdraw
```

- Only the person who made the proposal may withdraw it, a new term or a change. Anyone else gets
  403 `proposal-not-yours`.
- A new term becomes `withdrawn`. A withdrawn change leaves the term at its approved version, and
  the term takes a new proposal.
- A proposal that was already approved, rejected or withdrawn is 409 `term-proposal-decided`. The
  same answer goes to the second of two people who decide at the same moment.

Propose a rejected or withdrawn term again: send the full content to
`POST /api/v1/glossary/terms/{term_id}/proposals`. A term that was never approved keeps its id and
becomes `proposed` again, with a new version 1.0 for review.

Propose a change to an approved term:

```text
POST /api/v1/glossary/terms/{term_id}/proposals
```

- Send the full new content, with the same fields and limits as a new term. A term never moves to
  another folder.
- Every change is a new version that needs approval. The approved version never changes, and its
  address keeps answering while the change waits.
- A term holds one open proposal at a time. A second one is 409 `term-has-pending-proposal`. A
  deprecated term is 409 `term-deprecated`.
- The server decides how big the change is, against the current approved version:
  - Breaking (a new major version, such as 2.0): the logical type, format, unit, classification
    or PII flag changes, or an allowed value is added or removed.
  - Minor (such as 1.1): the name, meaning, synonyms, examples, related terms or owner changes.
  - The order of a list does not count. Content equal to the approved version is 422.
- The answer is 201. The `proposal` carries a provisional version number, `computed_change` and
  `reason_codes`, such as `["logical_type_changed"]`.

Ask what a change would be, before you submit it:

```text
POST /api/v1/glossary/terms/{term_id}/change-check
```

```json
{"change": "minor", "reason_codes": ["meaning_changed"], "classification_lowered": false,
 "provisional_version": "1.1"}
```

The body is the same as for a change proposal. Nothing is saved, and the owner is not checked. A
term that is not approved, such as a rejected one, is 409 `term-not-approved`.

Deprecate an approved term, optionally naming the term that replaces it:

```text
POST /api/v1/glossary/terms/{term_id}/deprecate
{"replaced_by_term_id": "019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d"}
```

- A Data Steward of the folder, or a Global admin, deprecates. The body is optional.
- The successor must be another approved term you can see; anything else is 422.
- Deprecation is final. A deprecated term stays readable, and its address keeps answering, so
  contracts that link to it keep working. It takes no new change, and its name and synonyms are
  free for a new term.
- Only an approved term without an open proposal can be deprecated (409 `term-not-approved` or
  `term-has-pending-proposal`). Deprecating a deprecated term again changes nothing.
- No route deletes a term.

Read a term and its versions:

```text
GET /api/v1/glossary/terms/{term_id}
GET /api/v1/glossary/terms/{term_id}/versions/1
GET /api/v1/glossary/terms/{term_id}/versions/1.0
```

- You see the approved terms of your folders and of every folder above them. A Team sees the terms
  of its Project, its Organization and ROOT. A term you may not see answers 404, like a term that
  does not exist.
- `/versions/<major>` returns the newest approved minor version of that major, and
  `/versions/<major>.<minor>` returns exactly that version. This address never changes: keep the
  `stable_url` of an answer to link to a term.
- Proposals are visible only to people who may propose or approve in the folder. For them, the
  term also carries `pending_proposal` while a change waits, for example
  `{"version_id": "...", "version": "1.2", "proposed_by": "local:...", "proposed_at": "..."}`.
  Everyone else gets `null`.
- `related` lists the related terms you can see, as `{id, name, state}`. A related term may be
  `deprecated` by now. A related term you cannot see is left out.
- No answer names a term you cannot see: `related_term_ids` of every version and
  `replaced_by_term_id` in the history hold only ids you can see. A change you propose keeps the
  related terms you cannot see.

List every version of a term, newest first:

```text
GET /api/v1/glossary/terms/{term_id}/versions
```

- Anyone who may read the term sees its approved and superseded versions.
- People who may propose or approve in the term's folder also see the proposed, rejected and
  withdrawn versions. A rejected version carries the reason in `decision_reason`.
- Pages work like the term list: `limit` (default 50, at most 100), `cursor` and `next_cursor`,
  and no total.

See who changed a term, and when:

```text
GET /api/v1/glossary/terms/{term_id}/history
```

```json
{"items": [{"id": "019b2c4d-...", "occurred_at": "2026-12-01T09:30:00Z",
            "action": "glossary_term.version_approved",
            "actor": {"type": "user", "id": "local:..."}, "version": "1.1",
            "version_state": "approved", "term_state": "approved", "change_type": "minor",
            "classification": "internal", "pii": false, "self_approved": false,
            "classification_lowered": false, "changed_fields": [],
            "replaced_by_term_id": null, "review_by": "2027-12-01"}],
 "next_cursor": null}
```

- Only people who may propose or approve in the term's folder see the history. Anyone else gets
  404, like a term that does not exist.
- Each entry says who did what and when: the action, the version, the change type, the flags and
  the names of the changed fields. A field the change did not touch is `null` or empty.
- The history never shows the meaning, examples, synonyms, allowed values or a rejection reason.
- Pages work like the version list, newest first.

List and search the terms you may see:

```text
GET /api/v1/glossary/terms?q=cust_id
GET /api/v1/glossary/terms?letter=C&classification=confidential&pii=true
```

- `q` finds a term by its name, a synonym, an abbreviation or a word of its meaning. It forgives
  typos: "custimer" finds "Customer ID".
- Abbreviations work both ways: "cust id" finds "Customer ID", and so does "customer identifier".
  A term reads the built-in abbreviations and those of its own Organization (see
  [Abbreviations](#abbreviations)).
- A `q` of one or two characters matches the start of a name. `%` and `_` are plain characters.
  `q` takes at most 200 characters.
- Without `q` the terms come in name order. With `q` the best matches come first.
- When a synonym or an abbreviation matched, the item's `matched` says which one, for example
  `{"kind": "synonym", "value": "Client"}`. A name or meaning match leaves it `null`.
- Filters: `state` (`approved` by default, `proposed`, `deprecated`, `rejected`, `withdrawn` or
  `any`), `classification`, `pii`, `folder_id`, and `owner_type` together with `owner_id`.
  Filters combine: each one narrows the list.
- `letter` keeps names that start with that letter, `A` to `Z`. `#` keeps names that start with
  anything else, such as a digit.
- `letters` in the answer lists the first letters of the terms you could list with the same
  filters, the letter aside. An A-Z bar can then show only the letters that lead somewhere.
- Each item carries the name, the start of the meaning, the type, the classification, the PII
  flag, the state, the review date and `overdue`. `overdue` is true when the review date has
  passed.
- Each item also carries its `folder_id` and `organization_id`, like the term itself.
  `organization_id` is `null` for a company-wide term at ROOT, so you can tell one apart even
  when you cannot read the ROOT folder.
- Pages hold up to `limit` terms (default 50, at most 100). Pass `next_cursor` as `cursor` for the
  next page; a changed cursor is 422. The answer has no total, and nothing counts terms you
  cannot see.

### One name per folder chain

A folder chain is a folder with every folder above it and every folder below it. Two approved
terms in one chain never share a name or a synonym:

- Names compare without case, spaces, `_` or `-`. "Customer ID" and `customer_id` are the same
  name.
- A synonym counts like a name, both ways. Abbreviation spellings, such as "Cust ID", do not
  count.
- Sibling folders may reuse a name. Two Projects of one Organization may each define "Campaign".
- A deprecated term frees its name and synonyms.

Approval checks the whole chain, including folders you cannot see. A conflict is 409
`term-name-taken`. When you may see the other term, the answer names it:

```json
{"type": "urn:dc:problem:term-name-taken", "status": 409,
 "conflicting_term": {"id": "019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d", "name": "Customer ID",
                      "folder_id": "019b2c4d-0000-7a1b-9c2d-3e4f5a6b7c8d"}}
```

When you may not see it, the detail only says that an approved term in the chain uses the name.
Proposing a term, a change or a rejected term again gets the same 409 at once for an approved
term you can see. A conflict you cannot see is refused at approval.

Look for similar terms before you propose one, for example while someone types a name:

```text
GET /api/v1/glossary/similar?name=custimer%20id&folder_id={folder_id}
```

```json
{"items": [{"id": "019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d", "name": "Customer ID",
            "folder_id": "019b2c4d-0000-7a1b-9c2d-3e4f5a6b7c8d", "state": "approved",
            "reason": "similar_to", "blocking": false}]}
```

- The answer lists up to 5 approved or proposed terms you can see in the folder chain. Exact
  matches come first, then the most similar.
- `reason` is `same_name` (the same name), `synonym_of` (the name is one of the term's synonyms)
  or `similar_to` (a close spelling).
- `blocking` is true for an exact match with an approved term. Approval would refuse that name.
- Pass `exclude_term_id` to leave out the term you are editing.
- A name under three characters gets an empty list. `name` takes at most 120 characters. A folder
  you cannot read answers 404, like a folder that does not exist.

### Review queue

Data Stewards and Global admins find the proposals waiting for them in the review queue:

```text
GET /api/v1/glossary/review-queue
```

```json
{"items": [{"version_id": "019b2c4d-...", "term_id": "019b2c4d-...", "name": "Customer ID",
            "version": "2.0", "base_version": "1.1", "computed_change": "breaking",
            "flags": {"own": false, "classification_lowered": true},
            "folder_id": "019b2c4d-...", "proposed_by": "local:...",
            "proposed_at": "2026-12-01T09:30:00Z"}],
 "next_cursor": null}
```

- The queue lists the open proposals in the folders where you may approve, and in the folders
  below them. The oldest proposal comes first.
- `base_version` is the approved version the proposal changes, or `null` for a new term.
- Your own proposals appear only if you may approve them, which only a Global admin may. They
  carry `flags.own` set to `true`.
- A change that lowers the classification carries `flags.classification_lowered` set to `true`.
  A Data Steward sees it too and may reject it, but only a Global admin may approve it.
- Without approve rights you get an empty list, not an error.
- Pages work like the term list: `limit` (default 50, at most 100), `cursor` and `next_cursor`,
  and no total.

Count the proposals waiting for you, for a badge:

```text
GET /api/v1/glossary/review-queue/summary
{"pending": 3}
```

`pending` counts the same proposals as the queue, up to 100. It never counts higher, so show
"99+" above 99. This is the only count the glossary gives.

Read a proposal for review:

```text
GET /api/v1/glossary/proposals/{version_id}
```

- `proposal` is the proposed version. `base` is the approved version it changes, so you can
  compare the two. `base` is `null` for a new term.
- `computed_change` and `reason_codes` are the server's verdict, such as `breaking` with
  `["classification_changed"]`. `flags` is the same as in the queue.
- `near_duplicates` lists up to 5 terms you can see with a similar name, in the same shape as
  the similar-terms answer.
- `decision` is `{by, at, reason}` once someone approved or rejected the proposal. `reason` is
  the rejection reason. A waiting or withdrawn proposal has `decision` set to `null`.
- `can_approve` and `can_reject` say what you may do now. When you may not approve,
  `approve_blocked_reason` says why: `own` (your own proposal) or `downgrade` (a lower
  classification, which only a Global admin approves). A proposal that was decided already offers
  neither action.
- These fields only help a screen show the right buttons. Approving and rejecting check
  everything again.
- People who may propose or approve in the term's folder can read its proposals. Anyone else gets
  404, like a proposal that does not exist.

### Review dates

Every approved term has a review-by date: 12 months after the approval unless the approver chose
another date. When the date has passed, the term is overdue. An overdue term stays fully usable:
it reads, resolves and appears in searches as before, with `overdue` set to `true` in the list.

List the overdue terms you answer for:

```text
GET /api/v1/glossary/overdue
```

```json
{"items": [{"term_id": "019b2c4d-...", "name": "Customer ID", "folder_id": "019b2c4d-...",
            "version": "1.2", "owner": {"type": "local_group", "id": "019b2c4d-..."},
            "review_by": "2026-11-28", "days_overdue": 3, "is_owner": true,
            "last_confirmed_at": null, "last_confirmed_by": null}],
 "next_cursor": null}
```

- You see the terms you own, yourself or through a group, and the terms in folders where you
  approve terms (Data Stewards of the folder or above, and Global admins). `is_owner` tells which.
- The most overdue term comes first. Dates compare against today in UTC.
- You only see terms you can open. Pages work like the term list, with no total.

Confirm a term is still valid:

```text
POST /api/v1/glossary/terms/{term_id}/confirm
{"review_by": "2027-06-30"}
```

- The body is optional. Without `review_by`, the new date is 12 months from today. A date in the
  past is 422.
- Confirming creates no new version. The term answer shows `last_confirmed_at` and
  `last_confirmed_by`, and the term's history records the confirmation.
- The owner, a member of the owner group, a Data Steward of the folder or a Global admin may
  confirm. Anyone else who can see the term gets 403 `forbidden`; anyone who cannot gets 404.
- A Data Steward or Global admin who is not the owner needs an interactive sign-in (403
  `interactive-session-required`). A read-only personal access token never confirms.
- Only an approved term can be confirmed (409 `term-not-approved`).
- If you may confirm only as the owner and an approval changes the term at the same moment, the
  answer is 403 `forbidden`. Open the term again.

### Your proposals and their outcome

List every proposal you made, newest first:

```text
GET /api/v1/glossary/my-proposals
```

- Each item has the term and version, `base_version` (the approved version a change starts from,
  or `null` for a new term), `computed_change`, the folder and the `state`.
- A rejected proposal carries `rejection_reason`. `withdrawable` is `true` while the proposal
  waits, so you can still withdraw it.
- You only ever see your own proposals.

Read the decisions others made on your proposals:

```text
GET /api/v1/glossary/notices
```

```json
{"items": [{"version_id": "019b2c4d-...", "term_id": "019b2c4d-...", "name": "Basket",
            "version": "1.0", "folder_id": "019b2c4d-...", "outcome": "rejected",
            "decided_by": "local:...", "decided_at": "2026-12-01T10:15:00Z",
            "reason": "Use the ledger wording instead."}],
 "next_cursor": null}
```

- A notice is an approval or a rejection of your proposal from the last 30 days, newest first.
  `reason` is set for a rejection.
- A decision you made on your own proposal is not a notice.
- Notices are shown in the app only. Nothing is sent by email.

Dismiss a notice when you have read it:

```text
POST /api/v1/glossary/notices/{version_id}/dismiss
```

- The notice disappears for you only. Dismissing it again changes nothing.
- A version you did not propose, or one nobody decided, is 404.
- A read-only personal access token cannot dismiss.

### Import terms from a file

Data Stewards and Global admins can load a list of terms at once from a CSV or JSON file. Every
row becomes a proposal in one folder and goes through the normal approval. Nothing is approved by
an import.

Check the file first. A check writes nothing:

```text
POST /api/v1/glossary/folders/{folder_id}/imports?dry_run=true
Content-Type: text/csv
```

```csv
name,meaning,synonyms,examples,logical_type,format,allowed_values,unit,classification,pii,owner,related_terms
Order Total,What the customer pays for one order.,Basket Total,12.50|99.00,number,,,EUR,internal,no,payments-stewards,Customer ID
```

- The CSV file is UTF-8 with a header row. The columns are `name`, `meaning`, `synonyms`,
  `examples`, `logical_type`, `format`, `allowed_values`, `unit`, `classification`, `pii`,
  `owner` and `related_terms`, in any order. `name`, `meaning`, `logical_type`, `classification`,
  `pii` and `owner` are required; you may leave out the other columns.
- List columns (`synonyms`, `examples`, `allowed_values`, `related_terms`) separate values with
  `|`. `pii` is `yes` or `no`.
- A JSON file (`Content-Type: application/json`) is an array of objects with the same keys. Lists
  are arrays and `pii` is `true` or `false`.
- `owner` is a username, an email address or a group name. It must match exactly one active user
  or group.
- `related_terms` holds the names or ids of approved terms you can see. A name means the approved
  term with that name in the folder, a folder above it or a folder below it.
- Each field has the same limits as when you propose a term.

The check answers 200, with the same fields as the import's answer, and lists every problem:

```json
{"dry_run": true, "rows": 3, "ready": 2, "imported": 0, "import_id": null, "term_ids": [],
 "errors": [{"row": 2, "field": "owner",
             "problem": "No single active user or group has this name."}],
 "warnings": [{"row": 3, "similar_term_id": "019b2c4d-...", "similar_name": "Customer ID",
               "folder_id": "019b2c4d-..."}]}
```

- `row` counts the terms from 1 in file order. The header and blank lines do not count.
- `field` names the column, or is `null` for a problem with the whole row. `problem` is a fixed
  text: it never repeats a value from your file.
- A name, or a synonym, that an approved term you can see already uses in the same folder chain is
  an error. Two rows with the same name are both errors.
- A warning names a term you can see with a similar name. Warnings never block the import.

Import the file when the check finds no errors:

```text
POST /api/v1/glossary/folders/{folder_id}/imports?dry_run=false
```

- The import is all or nothing. A file with any error imports nothing and answers 422
  `import-invalid`, with the same errors in `row_errors`.
- Owner names are looked up within a per-minute limit. Above it, the check or the import is 429
  `too-many-requests`. Wait for the seconds in `Retry-After`.
- Otherwise the answer is 201 with `imported`, `import_id` and `term_ids`. Every term is
  `proposed` with version 1.0. You are its proposer, so someone else must approve it.
- The audit trail records one event for the whole import. Each term's history shows the import.
- A file is at most 1 MiB and 500 terms by default (`DC_GLOSSARY_IMPORT_MAX_BYTES` and
  `DC_GLOSSARY_IMPORT_MAX_ROWS`). Above either limit the answer is 413 `payload-too-large`.
- Another content type is 415. An archived folder is 409 `folder-archived`.
- A file that is not UTF-8 or not valid CSV or JSON is 422 `import-unreadable`. So is a CSV
  header with a missing, unknown or repeated column.

### Abbreviations

Column names often use short forms, such as `cust_id` or `ord_amt`. Search reads them as the
words they stand for, so `cust_id` finds "Customer ID". The glossary has a built-in list of 27
short forms, and each Organization can add its own.

List the abbreviations you may see:

```text
GET /api/v1/glossary/abbreviations
GET /api/v1/glossary/abbreviations?organization_id={organization_id}&q=amt
```

```json
{"items": [{"id": null, "abbr": "amt", "expansion": "amount", "source": "builtin",
            "organization_id": null, "added_by": null, "added_at": null},
           {"id": "019b2c4d-...", "abbr": "stl", "expansion": "settlement",
            "source": "organization", "organization_id": "019b2c4d-...",
            "added_by": "local:6f1c8d2e-...", "added_at": "2026-12-01T09:30:00Z"}],
 "next_cursor": null}
```

- You see the built-in list and the list of every Organization whose terms you may read. You
  never see another Organization's list.
- `organization_id` keeps the built-in rows and that Organization's rows. An Organization you
  cannot read adds nothing, as if it had no list.
- `q` keeps the rows whose short form or word contains it. Pages work like the term list, in
  short-form order, with no total.

Data Stewards of an Organization, and the Global admin, add a short form to its list:

```text
POST /api/v1/glossary/organizations/{organization_id}/abbreviations
{"abbr": "stl", "expansion": "settlement"}
```

- `abbr` is 1 to 12 lowercase letters or digits, as it appears in column names. `expansion` is
  the one word it stands for. The word is stored the way search compares words: "Settlements"
  becomes `settlement`.
- A short form that is already in the built-in list or in the Organization's list is 409
  `abbreviation-exists`. Two Organizations may each use one short form for a different word.
- The folder must be an Organization. Any other folder is 404. An archived Organization is 409
  `folder-archived`.
- Search reads the new short form from the next request on, for the Organization's terms only.
  It never changes search in another Organization or for ROOT terms, which use the built-in list
  only.

Remove a short form with its id:

```text
DELETE /api/v1/glossary/organizations/{organization_id}/abbreviations/{abbreviation_id}
```

- The answer is 204. The Organization's terms stop matching that short form at once.
- The built-in list cannot be changed. An id from another Organization's list is 404.
- The audit trail records each addition and removal.
- When the Organization folder is deleted, its list goes with it. The list never blocks the
  delete, and the deletion check counts it under `purges` as `glossary_abbreviations`.

### Find terms that match column names

The contract editor asks which glossary terms a contract's columns look like. Send the contract's
folder and the column names:

```text
POST /api/v1/glossary/term-matches
{"folder_id": "019b2c4d-0000-7a1b-9c2d-3e4f5a6b7c8d",
 "columns": ["cust_id", "order_total", "notes"]}
```

```json
{"columns": [{"column": "cust_id", "more": false,
              "terms": [{"id": "019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d", "name": "Customer ID",
                         "state": "approved", "major": 1, "matched_on": "abbreviation",
                         "meaning_preview": "The id of a customer.",
                         "logical_type": "string", "classification": "internal"}]}]}
```

- A column matches a term when its name compares equal to the term's name, a synonym or an
  abbreviation spelling, the way names compare for one name per folder chain. A close spelling
  never matches.
- Only terms you may read match: approved terms, and proposed terms where you may read
  proposals. They must be in the contract's folder or a folder above it. Terms in sibling folders,
  in folders below or in another Organization never match.
- `matched_on` is `name`, `synonym` or `abbreviation`. Each column lists up to 5 terms, approved
  first. `more` is true when the column matched more terms than that.
- Only columns with a match are in the answer, in the order you sent them. The answer carries
  no count.
- `columns` takes at most 1000 names of 1 to 512 characters, without control characters. More is
  422 `validation-error`, never a shortened answer.
- A folder you cannot read answers 404, like a folder that does not exist. The call changes
  nothing and is not audited.

The same call checks the contract's column bindings. Send the term id and the major of each
binding URL in `bindings`:

```text
POST /api/v1/glossary/term-matches
{"folder_id": "019b2c4d-0000-7a1b-9c2d-3e4f5a6b7c8d", "columns": [],
 "bindings": [{"term_id": "019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d", "major": 1}]}
```

```json
{"columns": [],
 "bindings": [{"term_id": "019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d", "major": 1,
               "status": "resolved", "state": "approved", "version": "1.1",
               "name": "Customer ID", "meaning": "The id of a customer.",
               "logical_type": "string", "format": "uuid", "classification": "internal",
               "allowed_values": [], "unit": null}]}
```

- `resolved` carries the spec the binding URL pins: the newest approved version of that major.
  A deprecated term still resolves, with `state` `deprecated`. A term that was never approved
  resolves to its proposal, with `state` `proposed`, when you may read proposals in its folder.
- `outside_chain` is a term you may read that is not in the contract's folder or a folder above
  it. Only its `name` is set.
- `not_available` is an unknown term, a term you may not read or a major that was never
  approved. They answer alike, with every other field null.
- Each distinct binding is answered once, in the order you sent them. `bindings` takes at most
  1000 entries, and `major` is a whole number from 1 to 999999. More, or another value, is 422
  `validation-error`.

### Where a term is used

Before you change a term, list the published contracts that bind it:

```text
GET /api/v1/glossary/terms/{term_id}/usage?limit=50
```

```json
{"items": [{"contract_id": "019b...", "odcs_id": "urn:dc:orders", "folder_id": "019b...",
            "name": "Orders",
            "newest": {"version_id": "019b...", "semver": "2.1.0",
                       "columns": [{
                         "pointer": "/schema/0/properties/2",
                         "binding_pointer": "/schema/0/properties/2/authoritativeDefinitions/0/url",
                         "column": "order_total", "major": 1, "resolved_version": "1.2"}]},
            "older": [{"version_id": "019b...", "semver": "2.0.0", "majors": [1]}],
            "more_versions": false}],
 "next_cursor": null}
```

- You need to be allowed to read the term. A term you may not read answers 404, like a term
  that does not exist.
- Only contracts in folders where you may read published versions are listed. A term at ROOT
  shows only the contracts inside your own Organizations.
- Each contract lists the bound columns of its newest published version that binds the term,
  then up to 20 older binding versions. `more_versions` is true when there are more.
  Unpublished versions and deleted contracts are left out.
- Contracts come in id order, `limit` is 1 to 100 (default 50), and `next_cursor` gets the next
  page. The answer has no total and no count.

### Preview the impact of a change

Before you approve or reject a pending proposal, see which contracts it would affect:

```text
GET /api/v1/glossary/proposals/{version_id}/impact
```

```json
{"bound": [{"contract_id": "019b...", "odcs_id": "urn:dc:orders", "folder_id": "019b...",
            "version_id": "019b...", "semver": "2.1.0", "name": "Orders",
            "columns": [{"pointer": "/schema/0/properties/2", "column": "order_total",
                         "major": 1, "key": null}]}],
 "new_matches": [{"contract_id": "019b...", "odcs_id": "urn:dc:invoices",
                  "folder_id": "019b...", "version_id": "019b...", "semver": "1.0.0",
                  "name": "Invoices",
                  "columns": [{"pointer": "/schema/0/properties/4", "column": "gross_amount",
                               "major": null, "key": "gross amount"}]}],
 "next_cursor": "MDE5YjJj..."}
```

- You need to be allowed to read proposals in the term's folder, like for the proposal itself.
  Otherwise the answer is 404, like a proposal that does not exist. A decided or withdrawn
  proposal answers 409 `term-proposal-decided`.
- Only the Latest versions of contracts in the term's folder and below, in folders where you may
  read published versions, are checked. Nothing you may not read is listed or counted.
- `bound` is filled for a breaking proposal: the columns bound to the term's current major.
- `new_matches` is filled for a proposal that adds a name or a synonym: unbound columns whose
  name would now match it, by the same exact rule as the binding switch. Columns marked
  intentionally unbound are left out, and `id`, `name`, `status` and `code` match only with
  their object's name.
- Each page checks 25 contracts and lists only those affected, so a page can be empty while
  `next_cursor` is set. Follow `next_cursor` until it is null. The answer has no total.

### Glossary updates for your contracts

Terms move on: a breaking change approves a new major, and a term can be deprecated. Bound
columns keep their pinned major, so nothing changes in your contract on its own. Contractum does
not send you a message either. Ask instead:

```text
GET /api/v1/contracts/contracts/{contract_id}/glossary-updates
GET /api/v1/contracts/glossary-updates
```

```json
{"contract_id": "019b...",
 "updates": [{"term_id": "019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d", "name": "Order Total",
              "pinned_major": 1, "current_major": 2, "state": "superseded"},
             {"term_id": "019b2c4d-8a9b-7a1b-9c2d-3e4f5a6b7c8d", "name": "Order Note",
              "pinned_major": 1, "current_major": 1, "state": "deprecated"}]}
```

- The first call is for one contract and needs edit access to it: editors and admins of its
  folder. Anyone else gets 404.
- It reads the bindings of the contract's Latest version, or of its newest published version
  when it has no Latest. `superseded` means the term has a newer major than the one pinned.
  `deprecated` means the term was deprecated.
- `name` is null for a term you may not read.
- The second call feeds the Home page: the contracts in folders where you may edit contracts
  that have at least one such term, in id order, as `{items, next_cursor}`. Each item carries
  the contract, the version read and its `updates`. It answers an empty page when you may edit
  nothing, and it has no total.

### Make binding mandatory

By default a column that looks like a glossary term only gets a warning. A folder can make
binding mandatory with its glossary binding switch:

```text
PUT /api/v1/validation/folders/{folder_id}/glossary-policy
{"mode": "matching"}
```

```json
{"folder_id": "019b...", "own": {"folder_id": "019b...", "mode": "matching",
 "matching_enforce_at": "2026-12-16T09:00:00Z", "every_enforce_at": null, "grace_days": 14,
 "revision": 1, "updated_at": "2026-12-02T09:00:00Z", "updated_by": "local:steward"},
 "effective": {"mode": "matching",
   "matching": {"active": true, "enforced": false, "enforce_at": "2026-12-16T09:00:00Z",
                "grace_days": 14, "source_folder_id": "019b..."},
   "every": {"active": false, "enforced": false, "enforce_at": null, "grace_days": 0,
             "source_folder_id": null}}}
```

- A Data Steward, a Policy Manager or a Global admin sets it. Anyone who may read the folder's
  approved terms reads it with `GET` on the same path.
- `matching` asks for a binding on every column whose name equals the name or a synonym of an
  approved term in the contract's folder or a folder above it. `every` asks for a binding on
  every column.
- A column matches only by its exact name. Abbreviation spellings and close spellings never
  count.
- The switch applies to the folder and every folder below it, and the strongest level wins. A
  lower folder may ask for the same or a stronger level. A weaker level answers 409
  `glossary-policy-weaker`.
- `DELETE` on the same path removes the folder's own switch. Switches of folders above still
  apply. Removing a switch that is not there is a 204 too.
- Every set and every removal is recorded in the audit trail.

The switch warns before it blocks:

- When a level is turned on, it starts in warning mode for the governance grace period (14 days
  by default). `enforce_at` says when it starts to block.
- A match created by a newly approved name or synonym gets its own grace period, counted from
  that approval.
- Under the switch, a column bound to a term that was never approved blocks too, once the level
  is enforced.

The names `id`, `name`, `status` and `code` never match on their own. They match only with the
object around them: a column `id` in the object `customer` matches a term named, or with the
synonym, "customer id". A plural object name counts as singular, so a column `id` in the object
`orders` matches "Order ID".

To leave a column unbound on purpose, mark it in the contract:

```yaml
customProperties:
  - property: glossaryBinding
    value: intentionallyUnbound
    description: A technical surrogate key with no business meaning.
```

The column then gets the `info` finding `glossary-binding-optout` instead of a warning or a
block. The publish event counts the marked columns. The findings are listed under
[Validation reports](#validation-reports).

### Glossary candidates

Contractum looks for column names that two or more published contracts share and lists them as
glossary candidates. A candidate is a suggestion for a new term. It never becomes a term, and it
never binds a column, until a steward acts on it.

- A background job reads the Latest published version of each contract. It reads only each
  column's name, `logicalType`, `physicalType` and description, never examples or other values.
- Columns are grouped per Organization. Columns at ROOT form their own group.
- A group becomes a candidate when at least two sources have it. A source is a contract, or one
  table of an uploaded column list (see [Upload a column list](#upload-a-column-list)).

You see a candidate only when at least one of its columns is in a folder where you may read
published contracts, or, for an uploaded column, where you may curate the glossary. Its label,
type and columns come only from the columns you may see.

- `GET /api/v1/glossary/candidates` lists the candidates you may see, oldest first. Filters:
  `state` (`open` by default, or `dismissed`, `promoted`, `merged`), `partition_folder_id` (the
  Organization), `q` (part of a column name), `limit` (1 to 100, default 50) and `cursor`. The
  answer is `{items, next_cursor}`, with no count or total.
- `GET /api/v1/glossary/candidates/{candidate_id}` returns one candidate with up to 50 of the
  columns you may see: the folder, the contract and version, the table, the column name, the
  types and the description. A candidate you may not see answers 404, like an unknown id.
  - `meaning` holds the name, definition and logical type a Data Steward fixed (or `null`).
  - `merged_into_id` points at the candidate that took its columns, `term_id` at the term it
    became.
  - `meaning`, `merged_into_id` and `term_id` are a curator's working notes. They are `null`
    unless `can_act` is `true`.
  - `can_act` is `true` when you may decide on the candidate (see below).

#### Upload a column list

Data Stewards and Global admins can add columns that no contract describes yet: a database's
column list from `contractum catalog export`, a JSON array or a CSV file. The columns join the
detection of the folder's Organization. Check the file first; a check stores nothing:

```text
POST /api/v1/glossary/folders/{folder_id}/candidate-sources?dry_run=true
Content-Type: text/csv
```

```csv
table,column,type
crm.accounts,customer_email,varchar(320)
erp.orders,CustomerEmail,text
```

- A `contractum-catalog` version 1 file is sent as `application/json` exactly as the CLI wrote
  it. Its table is kept as `schema.name`.
- A JSON array holds objects with `table`, `column`, `type`, `nullable` and `comment`. A CSV file
  has a header row with the same columns in any order. `column` and `type` are required.
- Only the table, the column name and the type are stored. `nullable` and `comment` are checked,
  then dropped. Any other field, such as sample values, is an error.
- A table, column or type cell that starts with `=`, `+`, `-`, `@`, a tab or a carriage return, or
  holds a control character, is an error. Such a cell is never stored, so the list cannot carry a
  spreadsheet formula.
- A table is at most 256 characters (schema included), a column name and a type 128, a comment
  1000. The same table and column twice is an error on both rows.

The check answers 200 with `rows`, `ready` and `errors` (`{row, field, problem}`, a fixed text
that never repeats a value from your file). Store the file when the check finds no errors:

```text
POST /api/v1/glossary/folders/{folder_id}/candidate-sources?dry_run=false
```

- The upload is all or nothing: a file with any error stores nothing and answers 422
  `import-invalid` with `row_errors`. Otherwise the answer is 201 with `added` and `upload_id`.
- A newer upload replaces the columns an older upload stored for the same table in the same
  folder. The upload starts the next detection pass.
- The audit trail records one event per upload, with ids, counts and a hash of the file's columns.
- A file is at most 1 MiB, 5000 columns and 1000 tables by default
  (`DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_BYTES` and `DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_ROWS`). Above a
  limit the answer is 413 `payload-too-large`.
- Another content type is 415, an archived folder 409 `folder-archived`, and a file that is not
  UTF-8, CSV or JSON, or a catalog file with an unknown field, 422 `import-unreadable`.

#### Decide on a candidate

Data Stewards of the candidate's Organization (and Global admins) decide on it. Every decision
needs `glossary:curate` at the Organization folder (the ROOT folder for a ROOT candidate). Each one
is one audit event without the texts.

- `PATCH /api/v1/glossary/candidates/{candidate_id}` with `name`, `definition` and
  `logical_type` fixes the meaning. Send only what changes; `null` clears a part. The limits are
  those of a term.
- `POST .../candidates/{candidate_id}/merge` with `{"into_candidate_id": ...}` moves the
  candidate's columns to another open candidate of the same Organization that you can see. The
  candidate becomes `merged`. Itself, an unknown or hidden candidate, a closed one or one of
  another Organization is 422 `candidate-merge-refused`.
- `POST .../candidates/{candidate_id}/dismiss` with `{"reason": ...}` (1 to 500 characters)
  dismisses it for good. New matching columns join the dismissed candidate, so it does not come
  back.
- `POST .../candidates/{candidate_id}/promote` with `folder_id` and the fields of a new term
  proposes a term. The folder must be the Organization folder or a folder below it where you may
  curate; otherwise the answer is 422 `candidate-target-refused`. The name checks of a proposal
  apply (409 `term-name-taken`). The answer is 201 with `term_id` and `version_id`.
- A promoted term is `proposed`. The promotion never approves or binds it: the term waits in the
  review queue, and someone other than you approves it.
- A decision on a candidate that is not open is 409 `candidate-closed`. If you can see the
  candidate but may not curate its Organization, the answer is 403. A candidate you cannot see is
  404, like an unknown id.
- In an archived Organization, every decision is 409 `folder-archived`.

## Read the audit trail

`GET /api/v1/audit/events` shows who changed, read or was refused what, and when. For example,
this query shows what one pipeline read:

```text
GET /api/v1/audit/events?actor_id=sa:<uuid>&category=access
```

- Filter with `aggregate_type`, `aggregate_id`, `actor_id`, `action`, `category` and the time
  window `from` and `to`.
- `category` is `change`, `access` or `denial`.
- You see the events of the folders where you hold an admin role or the Global reader role.
  Everyone else gets an empty page.

## Set your email and test the mail setup

A local user sets or clears their own email address with `PUT /api/v1/identity/me/email`:

```json
{"email": "name@example.com"}
```

Send `{"email": null}` to clear it. The address is where the test email of the mail settings goes.
The route needs an interactive sign-in, and an Entra account cannot use it.

A Global admin tests the saved mail setup with `POST /api/v1/identity/settings/mail/test`:

- It needs an interactive sign-in and takes no body fields.
- It sends one fixed message to your own address and to nobody else.
- A local account uses the address from `PUT /api/v1/identity/me/email`. An Entra account uses its
  sign-in name, but only when that name is an email address.
- Without a usable address, the answer is 409 `mail-test-no-address` or
  `mail-test-address-unusable`, and nothing is sent.
- Every other result is a 200 with `outcome` and `tested_at`. `outcome` is `accepted`, one of the
  [mail delivery codes](#outgoing-mail) or `mail-unreachable` when the mail service could not be
  asked.
- `sent_to` holds your address only when the outcome is `accepted`. Accepted means the server took
  the message, not that it reached the inbox.
- You can send 5 tests per 10 minutes. More answer 429 `too-many-attempts` with `Retry-After`.

## Handle errors

Every error is a [problem details](#problem-details) body. Match on its `type`,
such as `urn:dc:problem:not-found`, and quote its `request_id` when you ask for help.

### Not found or forbidden

Contractum does not reveal that something exists to a caller who may not see it:

- **404 `not-found`**: you cannot see the target. The answer is the same whether it exists or not.
- **403 `forbidden`**: you can see the target, but you may not do this action on it.
- **401 `unauthenticated`**: no token, or the token is invalid, expired or revoked.

List and search routes never answer 403. They return only what you can see, and an empty page when
you can see nothing. They carry no totals that would leak what is hidden.

### Send a request ID

Send your own `X-Request-ID` header, a UUID. Problem bodies echo it as `request_id`, and the audit
trail records it, which helps support find your request.

- A UUID comes back in the dashed form (`8-4-4-4-12`), also when you send it without dashes.
- An ID the platform makes for you is always dashed.

## Roles and permissions

Contractum keeps contracts in a folder tree with four levels. **Root** is at the top, then
**Organization**, **Project** and **Team**. Contracts, templates, rule sets and subscriber cards
can live in a folder of any kind.

Access comes from role grants:

- A grant gives one role at one folder to a user, a group, an Entra group, an Entra application or
  a service account.
- A grant applies to that folder and to every folder below it.
- Grants add up: what you can do is the union of all your grants, direct and through groups.
- No rule denies access.

The [roles table](../admin/first-run.md#roles) lists every role by the id the API uses
(`team_editor`, `consumer`), where it can be granted, what it allows and which roles it may grant.
It also explains how an Organization or Team folder blocks inherited grants.

## Names

Names you type, such as folder, group, card, rule-set, token and contract names, follow one rule:

- Allowed: letters, marks and numbers of any script, the normal space and
  `- _ . , ( ) & ' / : # + @`.
- Refused: emoji, other symbols, control characters and invisible characters.
- Spaces at both ends are trimmed.

A refused name is 422 `validation-error`, and the message names the first bad character as
`U+XXXX`.

## Request limits

- The gateway refuses a request body above 2 MiB with 413 `payload-too-large`.
- A single contract document is limited to 1 MiB by default.
- A glossary import file is limited to 1 MiB and 500 terms by default.
- A candidate column list is limited to 1 MiB, 5000 columns and 1000 tables by default.
- The gateway limits the request rate per client. Above it, you get 429 `too-many-requests`. The
  sign-in routes have a stricter limit.

## Problem details

Every error is a JSON body with the media type `application/problem+json` (RFC 9457):

```json
{
  "type": "urn:dc:problem:validation-error",
  "title": "Unprocessable Content",
  "status": 422,
  "detail": "The request is not valid.",
  "instance": "/api/v1/identity/folders",
  "request_id": "6f1c8d2e-4a7b-4c1e-9d3f-2b5a8e7c1f04",
  "errors": [{"pointer": "/body/display_name", "detail": "Must not be blank."}]
}
```

- `type` is the stable identifier, `urn:dc:problem:<slug>`. Match on `type`, not on `title` or
  `detail`.
- `errors` lists each invalid field as a JSON Pointer with a message. It appears on 422 answers.
- Some problems add members, such as `report` and `run_id` on a refused publish, `blockers` on a
  refused folder delete, or `reasons` on a refused unpublish or delete.
- Problem bodies never echo a submitted value, a password or a token.

### Errors from the gateway

The gateway itself also answers in problem format in these cases:

- an unknown path (404);
- a body that is too large (413);
- a request rate above the limit (429);
- a service that fails or does not answer (502, 503 and 504).

These answers have a generic `detail`. They drop headers such as `Retry-After` that the service
may have sent.

One case is not problem format. The gateway refuses a request that is not valid HTTP, such as a
broken `%` escape in the path, with an empty 400 before any routing.

### Problem types

Statuses are the typical ones. The route reference and the interactive docs list what each route
can return.

#### General

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:bad-request` | 400 | The request is malformed in a way no more specific type covers. |
| `urn:dc:problem:invalid-path` | 400 | The path contains an encoded character the API does not accept. |
| `urn:dc:problem:unauthenticated` | 401 | No token, or the token is invalid, expired or revoked. |
| `urn:dc:problem:forbidden` | 403 | You can see the target but may not do this action. |
| `urn:dc:problem:not-found` | 404 | The target does not exist, or you may not see it. |
| `urn:dc:problem:method-not-allowed` | 405 | The path does not support this HTTP method. |
| `urn:dc:problem:not-acceptable` | 406 | The `Accept` header names no format the service can produce. |
| `urn:dc:problem:conflict` | 409 | The request conflicts with the current state, for example a duplicate name. |
| `urn:dc:problem:precondition-failed` | 412 | The `If-Match` tag is stale. Fetch again and retry. |
| `urn:dc:problem:payload-too-large` | 413 | The body or document is above the size limit. |
| `urn:dc:problem:unsupported-media-type` | 415 | Send `application/yaml` or `application/json`. |
| `urn:dc:problem:validation-error` | 422 | A field or parameter is invalid. See `errors`. |
| `urn:dc:problem:precondition-required` | 428 | This write needs an `If-Match` header. |
| `urn:dc:problem:too-many-attempts` | 429 | A limited action was tried too often. Wait for `Retry-After`. |
| `urn:dc:problem:too-many-requests` | 429 | The rate limit was reached. Slow down. |
| `urn:dc:problem:internal-error` | 500 | An unexpected error. The detail is generic; quote the `request_id`. |
| `urn:dc:problem:bad-gateway` | 502 | The gateway got no valid answer from a service. |
| `urn:dc:problem:service-unavailable` | 503 | A service the request needs cannot answer. Try again later. |
| `urn:dc:problem:gateway-timeout` | 504 | A service did not answer the gateway in time. |
| `urn:dc:problem:gateway-error` | 4xx or 5xx | Any other error the gateway generates. |

#### Sign-in, accounts and tokens

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:invalid-credentials` | 401 | Wrong username or password, or an unknown, expired or reused refresh token. |
| `urn:dc:problem:password-rotation-required` | 403 | Change the bootstrap password before anything else. |
| `urn:dc:problem:principal-not-registered` | 403 | Your Entra account or application is not registered in Contractum. |
| `urn:dc:problem:interactive-session-required` | 403 | This action needs a person signed in interactively, not a PAT or key. |
| `urn:dc:problem:sign-in-method-disabled` | 403 | An administrator turned this sign-in method off. Tokens and keys are not affected. |
| `urn:dc:problem:csrf-check-failed` | 403 | A browser request failed the cross-site request check. |
| `urn:dc:problem:password-policy` | 422 | The new password does not meet the password rules. |
| `urn:dc:problem:bootstrap-unavailable` | 503 | The bootstrap secret has not been provisioned, so the first sign-in fails until an operator provisions it. |
| `urn:dc:problem:bootstrap-consumed` | 409 | The bootstrap secret was already used to set a password. Sign in with that password. |
| `urn:dc:problem:current-session-unknown` | 409 | The current session cannot be identified. Sign in again and retry. |
| `urn:dc:problem:display-name-managed-externally` | 409 | The display name comes from Entra ID, or the account is renamed elsewhere. |
| `urn:dc:problem:last-global-admin` | 409 | The last direct Global admin cannot be revoked or deactivated. |
| `urn:dc:problem:expiry-out-of-range` | 422 | The token or key expiry is in the past or beyond the allowed lifetime. |
| `urn:dc:problem:credential-limit-reached` | 409 | The service account already has two active keys. Revoke one first. |
| `urn:dc:problem:token-limit-reached` | 409 | You already hold the most active tokens allowed. The body has `limit` and `active_count`. |

#### Folders, grants and groups

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:folder-archived` | 409 | The folder, or one above it, is archived and read-only. |
| `urn:dc:problem:folder-not-empty` | 409 | The folder still holds live content, such as a contract or a glossary term. `blockers` lists each kind with a count. |
| `urn:dc:problem:block-inheritance-not-allowed` | 422 | Only Organization and Team folders can block inheritance. |
| `urn:dc:problem:role-level-mismatch` | 422 | This role cannot be granted at this kind of folder. |
| `urn:dc:problem:grant-ceiling-exceeded` | 403 | The role is above what you may grant at this folder. |
| `urn:dc:problem:self-grant-forbidden` | 403 | You cannot grant a role to yourself, directly or through a group. |
| `urn:dc:problem:unknown-principal` | 422 | The grantee or member does not exist or cannot receive grants. |
| `urn:dc:problem:group-owner-not-allowed` | 422 | A group can only be owned by ROOT or an Organization. |
| `urn:dc:problem:owner-not-allowed` | 422 | This owner must be ROOT or an Organization. |
| `urn:dc:problem:principal-scope-mismatch` | 422 | The service account belongs to another Organization and cannot be used here. |
| `urn:dc:problem:group-scope-mismatch` | 422 | The group or application belongs to another Organization and cannot be granted here. |

#### Platform settings

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:settings-section-not-found` | 404 | No settings section has this name. |
| `urn:dc:problem:settings-import-invalid` | 422 | The settings file has an unknown format, version, section or field, or its `mail` section changes where mail is sent. |
| `urn:dc:problem:settings-unavailable` | 503 | The list of allowed webhook hosts cannot be read right now. Try again. |
| `urn:dc:problem:signin-lockout-risk` | 409 or 422 | The change would lock admins out: it turns off your own sign-in method, the last one an admin can use, or both methods (422). |

#### Outgoing mail

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:step-up-required` | 403 | This change needs a confirmation. A local admin sends their own password as `current_password`; a Microsoft admin sends the `step_up_grant` of a fresh sign-in. |
| `urn:dc:problem:step-up-invalid` | 403 | The password is not correct, or the Microsoft grant is not valid (used, expired, or not yours). Wrong passwords count towards the sign-in lockout. |
| `urn:dc:problem:step-up-unavailable` | 403 | This account cannot confirm the change: it has no password, or its Microsoft ID token carries no `auth_time`. |
| `urn:dc:problem:mail-secret-required` | 422 | Enter the SMTP password or client secret again: the server or account changed, or the secret is empty. |
| `urn:dc:problem:secret-store-unavailable` | 503 | Secrets cannot be stored right now because the mail secret key is not available. Nothing was saved. |
| `urn:dc:problem:settings-managed-by-helm` | 409 | The operator fixed this setting in the Helm values, so it cannot be changed here. |
| `urn:dc:problem:settings-dedicated-route` | 409 | This settings section is saved through its own route, not through the generic one. |
| `urn:dc:problem:mail-config-unavailable` | 503 | The mail service cannot read the mail setup right now, so it sends nothing. Try again later. |
| `urn:dc:problem:mail-delivery-failed` | 503 | The mail was not sent. The `code` member names why; see the paragraph after this table. |
| `urn:dc:problem:mail-test-no-address` | 409 | Your account has no email address, so there is nowhere to send the test email. |
| `urn:dc:problem:mail-test-address-unusable` | 409 | Your sign-in name is not an email address, so the test email cannot be sent to you. |
| `urn:dc:problem:email-managed-externally` | 409 | The email address of this account comes from Entra ID and cannot be changed here. |

A mail delivery that failed answers 503 `mail-delivery-failed` with one `code` from a closed list.
A code never includes the server's reply, a host name, an address or any part of a password. The
mail test returns the same codes as its `outcome`. Each code and what to check is listed in
[Test results](../admin/outgoing-mail.md#test-results).

#### Contracts, drafts and versions

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:duplicate-contract-id` | 409 | A contract with this ODCS id already exists in this Organization (or at ROOT). |
| `urn:dc:problem:malformed-document` | 422 | The document is not valid YAML or JSON. |
| `urn:dc:problem:unsupported-odcs-version` | 422 | The document's `apiVersion` is not a supported ODCS version. |
| `urn:dc:problem:too-many-links` | 422 | The document has more contract links or glossary bindings than the limit (1000 each). Remove links or split the contract. |
| `urn:dc:problem:odcs-id-mismatch` | 422 | The document `id` must stay the contract's ODCS id. The body names both ids. |
| `urn:dc:problem:invalid-version` | 422 | The document `version` is not a quoted SemVer 2.0.0 string of at most 255 characters. |
| `urn:dc:problem:semver-conflict` | 409 | The version is not higher than every existing version. The body names `highest_semver`. |
| `urn:dc:problem:draft-already-published` | 409 | This draft was already published. The body names `version_id`. |
| `urn:dc:problem:draft-limit-reached` | 409 | The contract holds the most drafts allowed. Publish or discard one. |
| `urn:dc:problem:last-draft-protected` | 409 | A never-published contract keeps at least one draft. Delete the contract instead. |
| `urn:dc:problem:copy-field-not-editable` | 422 | The source `version` or `id` cannot be changed in place. Copy with `bump: none` and edit it yourself. |
| `urn:dc:problem:version-not-published` | 409 | The action needs a published version, and this one is unpublished. |
| `urn:dc:problem:latest-version-protected` | 409 | The Latest cannot be unpublished. Promote another version first. |
| `urn:dc:problem:invalid-sunset-date` | 422 | The sunset date is in the past. |
| `urn:dc:problem:lifecycle-reason-required` | 422 | An administrator requires a `reason` to unpublish or deprecate. |
| `urn:dc:problem:contract-referenced` | 409 | Another contract's published version links to this one. The body lists the `referrers` you may see and counts the rest. |
| `urn:dc:problem:contract-pinned` | 409 | A subscriber card pins a version of this contract. `reasons` names the cards. |
| `urn:dc:problem:version-pinned` | 409 | A subscriber card pins this version. `reasons` names the cards. |
| `urn:dc:problem:template-version-deprecated` | 422 | A deprecated template version cannot start a contract. |
| `urn:dc:problem:template-override-not-allowed` | 422 | Template overrides may not replace `apiVersion`, `kind` or `id`. |

#### Publishing and validation

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:contract-validation-failed` | 422 | The publish was refused by validation. The body has `report` and `run_id`. |
| `urn:dc:problem:validation-unavailable` | 503 | Validation cannot answer now. Nothing was published. Retry after the `Retry-After` time. |
| `urn:dc:problem:rules-changed` | 409 | The attached rule sets changed during the publish. Nothing was published. Retry. |
| `urn:dc:problem:baseline-changed` | 409 | The previous version or a linked contract changed during the publish. Nothing was published. Retry. |
| `urn:dc:problem:glossary-changed` | 409 | A glossary term the document binds was approved or deprecated during the publish, or a term was approved for one of its column names. Nothing was published. Retry. |
| `urn:dc:problem:glossary-unavailable` | 503 | The glossary terms the document binds could not be checked. Nothing was published. Retry later. |
| `urn:dc:problem:glossary-facts-too-large` | 422 | The glossary terms the document binds carry too much data for one check, for example terms with long allowed-value lists. Bind fewer terms or split the contract. |
| `urn:dc:problem:validation-report-not-recorded` | 404 | This version was published before validation reports were stored. |
| `urn:dc:problem:rule-set-not-attachable` | 422 | The rule set is not a published rule set visible at this folder. |

#### Rule sets

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:rule-set-name-taken` | 409 | Another rule set in the folder has this name. |
| `urn:dc:problem:rule-set-published` | 409 | A rule set with a published version cannot be deleted. Deprecate its versions instead. |
| `urn:dc:problem:rule-set-not-published` | 422 | Publish a version before making the rule set mandatory. |
| `urn:dc:problem:rule-set-not-mandatory` | 409 | The rule set is not mandatory, so it has no enforcement date to change. |
| `urn:dc:problem:rule-invalid` | 422 | The rule set failed its check. The `check` member lists the problems per rule. |
| `urn:dc:problem:ruleset-fixtures-failed` | 422 | The rule set failed only because of its test fixtures. See `check`. |

#### Subscriber cards

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:card-name-taken` | 409 | Another active card in the folder has this name. |
| `urn:dc:problem:card-archived` | 409 | An archived card cannot be changed. |
| `urn:dc:problem:invalid-member` | 422 | This group or service account cannot be linked to the card. |
| `urn:dc:problem:invalid-webhook-url` | 422 | The webhook URL is not allowed (https, a public host, no credentials in the URL). |
| `urn:dc:problem:webhook-host-not-allowed` | 422 | The webhook host is not on the administrator's list of allowed hosts. |
| `urn:dc:problem:webhook-not-configured` | 409 | Set a webhook URL before asking for a webhook secret. |
| `urn:dc:problem:version-deprecated` | 409 | A deprecated version cannot be newly pinned. Existing pins stay. |
| `urn:dc:problem:subscription-ended` | 409 | The subscription has ended and cannot be moved. |

#### Business glossary

| Type | Status | Meaning |
| --- | --- | --- |
| `urn:dc:problem:term-name-taken` | 409 | An approved term in the same folder chain already uses this name or synonym. |
| `urn:dc:problem:term-has-pending-proposal` | 409 | The term already has an open proposal. Wait for its decision or withdraw it. |
| `urn:dc:problem:term-proposal-decided` | 409 | Someone already approved, rejected or withdrew this proposal. |
| `urn:dc:problem:term-not-approved` | 409 | This action needs an approved term. |
| `urn:dc:problem:term-deprecated` | 409 | A deprecated term cannot change. |
| `urn:dc:problem:change-type-too-low` | 422 | The chosen change type is lower than the change needs. A breaking change cannot be a minor one. |
| `urn:dc:problem:self-approval-refused` | 403 | You cannot approve or reject your own proposal. Another data steward must decide it. |
| `urn:dc:problem:classification-downgrade-refused` | 403 | Only a Global admin may approve a lower classification or the removal of the PII flag. |
| `urn:dc:problem:proposal-not-yours` | 403 | Only the person who made a proposal may withdraw it. |
| `urn:dc:problem:import-invalid` | 422 | The import file or the column list has errors, so nothing was stored. See the row errors. |
| `urn:dc:problem:import-unreadable` | 422 | The import file or the column list cannot be read: not valid CSV or JSON, a missing, unknown or repeated column, or a catalog file with an unknown field. |
| `urn:dc:problem:candidate-closed` | 409 | The candidate was dismissed, merged or promoted already. |
| `urn:dc:problem:candidate-merge-refused` | 422 | A candidate merges only into another open candidate of the same Organization that you can see. |
| `urn:dc:problem:candidate-target-refused` | 422 | A candidate is promoted only into its Organization folder or a folder below it that you can see. |
| `urn:dc:problem:abbreviation-exists` | 409 | The abbreviation is already in the built-in list or in the Organization's list. |
| `urn:dc:problem:glossary-policy-weaker` | 409 | A folder above already asks for a stronger glossary binding level. A folder may only make the switch stricter. |

## Validation reports

Saving a draft, an on-demand check and publishing all return the same report shape:

```json
{
  "status": "completed",
  "structural": {
    "valid": true,
    "error_count": 0,
    "errors": []
  },
  "findings": [
    {
      "rule_set": {"id": "...", "name": "Org naming", "folder_id": "...",
                   "folder_kind": "organization", "scope": "folder", "version": 1},
      "source": "mandatory",
      "mode": "enforce",
      "enforce_at": null,
      "paused": false,
      "rule_key": "unique-property-names",
      "severity": "error",
      "outcome": "fail",
      "message": "Property names must be unique.",
      "location": {"pointer": "/schema/0", "path": "$.schema[0]"},
      "blocking": true,
      "error_code": null
    }
  ],
  "findings_total": 1,
  "findings_truncated": false,
  "rule_sets": [{"rule_set_id": "...", "version": 1, "source": "mandatory", "mode": "enforce",
                 "paused": false, "passed": 0, "failed": 1, "errored": 0}],
  "summary": {"publishable": false, "blocking_count": 1}
}
```

- `structural` holds the ODCS JSON Schema errors, each with a JSON Pointer, the schema keyword and
  a fixed message. Any structural error makes the document unpublishable.
- `findings` lists rule results. Each finding names these:
  - the rule set (name, folder and version) and the `rule_key`;
  - the `severity`: `error`, `warning` or `info`;
  - the `outcome`: `fail` or `error`;
  - the location, as a JSON Pointer and a JSONPath.
- `source` says why the rule ran:
  - `mandatory`: the rule set applies to the folder;
  - `explicit`: the rule set is attached to this contract;
  - `adhoc`: you asked for it on a check call;
  - `native`: a platform check.
- `mode` is `enforce` or `warn`. A new mandatory rule-set version warns for a grace period (14 days
  by default) before it enforces.
- `blocking` is true only for an `error`-severity finding that is enforced. Warnings, info and any
  finding in `warn` mode never block.
- A rule that cannot run to the end has `outcome: error` and an `error_code`, such as `timeout`.
  It blocks where a failure would block.
- `summary.publishable` is true when there is no structural error and `blocking_count` is 0.
- Reports never quote the document. Messages are the rule author's text or a fixed text.

Reports also carry a `compatibility` section that compares the document with the previous
published version. It lists each change as `breaking`, `warning` or `info` and gives
`required_bump`. A breaking change needs a new major version. Otherwise, the report carries the
blocking finding `semver-breaking-change`. Linking a column to a different glossary term, or moving
its pin to another major, is a breaking change; removing a link is a warning.

Reports also carry a `glossary` section with one row for each column binding, in document order:

```json
"glossary": {
  "bindings": [
    {"pointer": "/schema/0/properties/2/authoritativeDefinitions/0/url",
     "term_id": "0198...", "major": 2, "version": "2.3", "state": "approved"}
  ]
}
```

- `version` is the exact term version the binding resolved to when the check ran, for example
  `"2.3"` for a binding to major 2. A binding that resolved to nothing has `null`.
- `state` is `approved`, `superseded` (an older major of the term), `deprecated`, `proposed` (a
  term that was never approved), `not_found` or `unverifiable` (the term could not be looked up).
- A term counts only when it lives in the contract's folder or a folder above it. A term anywhere
  else is `not_found`, the same as an unknown id. Who runs the check does not change the answer.
- The section holds ids, versions and states only, never a term's meaning.
- `ref_facts.terms` counts the bindings per state.

Four `native` findings report on how columns are bound to glossary terms. Two of them depend on
the folder's [glossary binding switch](#make-binding-mandatory):

| `rule_key` | Severity | When |
| --- | --- | --- |
| `glossary-binding-suggested` | `warning` | No switch applies, and an unbound column's name equals the name or a synonym of an approved term. It never blocks. |
| `glossary-binding-required` | `error` | The switch asks for a binding, and the column has none and is not marked intentionally not bound. |
| `glossary-binding-proposed` | `error` | The switch is on, and a column is bound to a term that was never approved. |
| `glossary-binding-optout` | `info` | The column is marked intentionally not bound. It never blocks. |

- `glossary-binding-required` and `glossary-binding-proposed` are in `warn` mode during the grace
  period. In that case `enforce_at` says when they start to block.
- A blocking one is listed first. The others come after the rule findings, so they never
  push a rule finding past the findings cap.

To read the report a version was published with, call
`GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}/validation-report`.

### Which refusal slug

When a **contract publish** is refused, the type tells you what to do:

| Type | What happened | What to do |
| --- | --- | --- |
| `contract-validation-failed` (422) | The document fails its ODCS schema, an enforced mandatory rule, an attached error-severity rule or the breaking-change check. | Read `report`, fix the draft, publish again. |
| `validation-unavailable` (503) | Validation could not give a verdict. | Retry later. Publishing never passes without a verdict. |
| `rules-changed`, `baseline-changed` or `glossary-changed` (409) | Something the check relied on changed before the publish finished. | Retry the publish. |
| `glossary-unavailable` (503) | The bound glossary terms could not be checked. | Retry later. A publish never passes on unchecked terms. |
| `glossary-facts-too-large` (422) | The bound terms carry too much data for one check. | Bind fewer terms or split the contract. |
| `precondition-failed` (412) | The draft changed since you read it. | Fetch the draft and its new `ETag`, then retry. |

When a **rule-set publish** is refused with 422, the slug depends on the problems found:

- `ruleset-fixtures-failed`: every problem is about the rule set's test fixtures. A pass or fail
  fixture is missing, the fixtures are too large or too many, or a fixture does not give the
  declared result.
- `rule-invalid`: any other problem, such as a compile error, a size limit, an empty set or a
  duplicate key.

In both cases, the `check` member lists the problems per rule, and no version is created.

## Where to go next

- [HTTP API reference](reference/http-api.md): every route, its permission and whether it needs a
  token.
- [SDK and CLI guide](sdk-cli.md): fetch and test contracts from Python or the command line.
- [Writing rules](writing-rules.md): how Policy Managers write rule sets.
