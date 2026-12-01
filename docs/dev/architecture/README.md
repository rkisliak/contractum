# Contractum architecture guide

This guide explains how the Contractum platform works and why its parts fit together the way they
do. Contributors and reviewers who change or review the services are its readers. Start with the system
overview, then read the page for the area you work on. The glossary at the end of this page defines
every term the guide uses.

## What the system is

Contractum is a central service where data-engineering teams store, version and publish **data
contracts** in the ODCS format. Contracts live in a folder tree that mirrors the company, with the levels
Root, Organization, Project and Team. **Policy Managers** write reusable, versioned validation rules. A
contract that breaks a mandatory rule for its place in the tree cannot be published.

Engineers and their pipelines fetch the version they need through an authenticated HTTPS API: the
Latest, an older one or an upcoming Preview. The audit trail records every change, read of contract
content and refusal. The platform is a set of Python (FastAPI) services with PostgreSQL databases,
NATS JetStream for events and a Traefik gateway. Deployments run on Kubernetes with the Helm chart
in `deploy/helm/contractum`. The Docker Compose stack runs the same services for development and
tests.

## Reading order

| # | Page | What it explains |
|---|---|---|
| 01 | [System overview](01-system-overview.md) | The components, who calls whom, the life of one request, the design principles and the repository map. |
| 02 | [Identity and access](02-identity-and-access.md) | Sign-in and tokens (local, Entra, personal access tokens, service account keys), the folder tree, roles and grants, and how the access check decides. |
| 03 | [Contracts and lifecycle](03-contracts-and-lifecycle.md) | Contracts, drafts, publishing, Latest, Preview and older versions, deprecation, fetching, subscriber cards and notices. |
| 04 | [Validation and rules](04-validation-and-rules.md) | Rule sets, mandatory rules and their warn and enforce periods, the sandbox, the publish gate, validation reports and breaking-change checks. |
| 05 | [Audit and events](05-audit-and-events.md) | The outbox, the NATS streams, audit events, access events and denials, and the audit query. |
| 06 | [Platform and operations](06-platform-and-operations.md) | The gateway, the Compose and Helm topologies, secrets, start-up order, health checks, configuration and tests. |

Related pages outside this guide:

- [Local stack](../local-stack.md): start the stack on your machine with Docker Compose.
- [Deploy on Kubernetes](../../admin/deploy-kubernetes.md): install a release with the Helm chart.
- [API guide](../../user/api-guide.md): sign-in, the URL scheme, versions, paging and every problem
  type.
- [HTTP API reference](../../user/reference/http-api.md): every route, generated from the OpenAPI
  document.
- [API design decisions](../api-design-decisions.md): why the API looks the way it does.
- [Entra setup](../../admin/entra-setup.md): connect a Microsoft Entra tenant.

## Which page answers which question

| Question | Page |
|---|---|
| What are the parts of the system, and how do they talk to each other? | [01](01-system-overview.md) |
| What happens, step by step, during one API call? | [01](01-system-overview.md#what-happens-during-one-api-request) |
| What happens when one service is down? | [01](01-system-overview.md#who-calls-whom-and-what-happens-when-a-callee-is-down), [06](06-platform-and-operations.md) |
| How do people and pipelines sign in and get tokens? | [02](02-identity-and-access.md) |
| Why does a caller get 404 for something that exists? | [02](02-identity-and-access.md) (an unreadable thing looks exactly like a missing one) |
| Who may grant which role, and how do roles flow down the tree? | [02](02-identity-and-access.md) |
| How does a client fetch the Latest contract, or a specific version? | [03](03-contracts-and-lifecycle.md) |
| How do Latest, Preview, older, Unpublished and Deprecated differ? | [03](03-contracts-and-lifecycle.md) |
| How does a consuming team learn that a contract it depends on changed? | [03](03-contracts-and-lifecycle.md) (subscriber cards) |
| How does a business term get proposed, approved and versioned, and who sees it? | [03](03-contracts-and-lifecycle.md#what-is-a-business-glossary-term) (business glossary) |
| Why was a publish refused? | [04](04-validation-and-rules.md) for 422 `contract-validation-failed` and 503 `validation-unavailable`; [03](03-contracts-and-lifecycle.md) for 409 `semver-conflict` and 412 `precondition-failed` |
| How do rule sets work, and what makes one mandatory? | [04](04-validation-and-rules.md) |
| What counts as a breaking change? | [04](04-validation-and-rules.md) |
| Who changed a contract, and who read it? | [05](05-audit-and-events.md) |
| Can an event be lost? | [05](05-audit-and-events.md) |
| How is the stack started, reset and tested, and where are the secrets? | [06](06-platform-and-operations.md), [Local stack](../local-stack.md) |
| Can another gateway, such as APIM, sit in front? | [06](06-platform-and-operations.md), [01](01-system-overview.md#which-design-principles-hold-everywhere) |

## Diagram conventions

Every diagram in the guide is a Mermaid diagram: a sequence, a state diagram or a flowchart. The
source is in `docs/diagrams/<page>-<n>.mmd`, and the page embeds the PNG image rendered from it
(`docs/images/diagrams/<page>-<n>.png`). The image looks the same in every browser and on GitHub.
When a picture numbers its steps, the numbers match the numbered steps in the text next to it.

All diagrams share one style: the Inter font and the colors of the web UI's design tokens, set in
`docs/diagrams/style/`. The Contractum logo sits in the bottom-right corner of every image.

### Color legend

Flowcharts color each box by its kind. Sequence and state diagrams use the same
palette for participants, notes and states.

| Look | Means |
|---|---|
| White box, dark border | A client: a person, the CLI, a pipeline or another caller |
| Dark slate box, white text | The gateway and the edge containers: Traefik, `ui`, `api-docs`, `problem-responder` |
| Light blue box, blue border | A service, or a step inside one |
| Blue box, dark blue border | A background task: an outbox relay, a consumer, a worker, a scheduler or a one-shot job |
| Gray cylinder | A database, a table or a volume |
| Orange box | NATS JetStream, a stream or a subject |
| White box, dashed gray border | A system outside the platform, or a development stand-in such as `mock-oidc`, `fake-graph`, `mailpit` or `webhook-sink` |
| Light gray box | A decision or a check |
| Green box | An allowed or successful outcome |
| Red box | A refusal, an error answer or a loss |
| White box, blue border | A folder in the hierarchy |
| Faded gray box | Out of scope: no access, nothing applies |
| Gray text in a thin box | A legend that explains a term in the picture |

Lines:

- A **solid arrow** is a synchronous call.
- A **dotted arrow** is an asynchronous event through NATS, or a path that is taken only sometimes,
  such as a refusal.

### Edit the diagrams

1. Edit the source in `docs/diagrams/<page>-<n>.mmd`. For a new diagram, add the next free number
   of the page and embed the PNG in exactly one page, with alt text that says what it shows. Give
   each flowchart node one of the classes above (`:::service`); never set colors in a source.
2. Run `bash scripts/render-diagrams.sh` from the repository root, or
   `bash scripts/render-diagrams.sh <name>` for one diagram. It needs Docker, uv and the UI
   packages (`pnpm --dir ui install --frozen-lockfile`).
3. Open the PNG at full size and check that nothing overlaps or is clipped, then commit the source
   and the PNG together.

The full rules (size limits, labels, layout and the review checklist) are in
`.claude/skills/keep-docs-current/rules/diagrams.md`. `tests/repo/test_docs_diagrams.py` checks
that every PNG is rendered from its current source and style, and that every PNG is embedded
exactly once. It also checks that sources set no colors of their own and use only the shared
classes.

## Glossary

Terms are in alphabetical order. Code names are in `monospace`.

| Term | Meaning |
|---|---|
| **Access event** | A record that someone read contract content (subject `access.contracts.contract.read`, stream `ACCESS`). Delivery is best effort: some events can be lost during a NATS outage, and the service counts every loss. The audit service stores it with category `access`. |
| **Accessible folders** | The set of folders where a caller holds a given permission. Services use it to trim lists, so a caller sees an empty page rather than an error. |
| **`api-docs`** | The container that merges the OpenAPI documents of the four public services. It serves `/api/v1/openapi.json` and Swagger UI at `/api/v1/docs/`. |
| **Audit event** | A record of a change, for example `contract.version_published`. It holds who, when, where in the tree, and before and after snapshots of allow-listed fields. The service writes it to its outbox in the same transaction as the change, and the relay sends it to the NATS stream `AUDIT`. The audit service stores it with category `change`. |
| **Business term** | One entry of the business glossary: an agreed business word with its meaning, the technical spec a contract column should follow, a classification and an owner. A folder holds it, which decides who sees it and whose Data Stewards approve it. Every version is approved by a second person and stays at the stable address `/api/v1/glossary/terms/{term_id}/versions/{major}`. |
| **Contract** | One data contract: an ODCS document stored byte for byte in a folder of any kind, with all its drafts and versions. |
| **Denial** | A recorded refusal by the access check: a 404, a 403, a gate refusal or "interactive sign-in required". `identity` commits it to its outbox before it answers (subject `audit.identity.authz.check.denied`). The audit service stores it with category `denial`. |
| **`data_steward`** | The glossary approver role, which looks after the business glossary in its folders: it reviews, approves, rejects and deprecates terms, imports terms and keeps the abbreviation list. It reads every contract there, and it never approves its own proposals. |
| **Deprecated** | A flag on a published version, with a **sunset date**. Clients can still fetch the version, and responses carry `Deprecation` and `Sunset` headers. |
| **Draft** | An editable working copy of a contract. Every save is a new revision, protected by `ETag` and `If-Match`. Publishing turns the draft, in place, into an immutable version. |
| **Entra ID** | Microsoft's identity provider. Services accept Entra tokens next to the tokens of `identity`. Group membership comes from Microsoft Graph, not from the token. |
| **Folder** | A node in the tree that holds contracts, rule sets, cards and grants. The four kinds are **Root** (exactly one, the whole company), **Organization**, **Project** and **Team**. Contracts live in folders of any kind. Grants flow down the tree, unless an Organization or Team folder sets **block inheritance**. |
| **Gateway** | Traefik, the single entry point. It handles TLS, CORS, rate limits, a body limit and routing. It does no authentication, so another gateway can replace it. |
| **Grant** | A role given to a principal (a user, local group, Entra group or service account) on one folder. It also applies to every folder below, unless inheritance is blocked. |
| **Issuer** | A trusted source of JWTs: the local `identity`, Entra or a generic OpenID Connect provider. Each issuer is an entry in `DC_AUTH_ISSUERS` with its JWKS URL and audience. |
| **JWKS** | The public keys of an issuer (`/.well-known/jwks.json`). Services use them to check token signatures and cache them for 5 minutes. |
| **Latest** | The one published version that `.../versions/latest` returns. A contract has at most one Latest at a time. The first publish becomes Latest; later publishes become Preview until someone promotes them. |
| **Mandatory (rule set)** | A rule set that applies to its folder and every folder below it, with no opt-out. Lower levels can only add rules. |
| **NATS stream** | A durable, replayable log in NATS JetStream. `AUDIT` (subjects `audit.>`) carries change and denial events, and delivery is guaranteed. `ACCESS` (subjects `access.>`) carries access events on a best-effort basis; it keeps 7 days with a size cap. |
| **ODCS** | Open Data Contract Standard (Bitol), the JSON or YAML format of a contract. The platform checks documents against the vendored ODCS v3.1.0 and v3.2.0 JSON Schemas, picked by the document's `apiVersion`. |
| **Older** | A published version below the Latest by SemVer. Clients can still fetch it by its version number. |
| **Outbox** | A table in each service database (`identity`, `contracts`, `validation`). The service inserts the audit event there in the same transaction as the change. A background **relay** publishes the rows to NATS. |
| **PAT (personal access token)** | A long-lived token that a user creates for scripts. It starts with `dcp_`, can be read-only, can expire and can be revoked. It acts with the user's own grants and cannot do actions marked "interactive sign-in only". |
| **PDP (policy decision point)** | The access check in `identity`: `POST /internal/v1/authz/check` and its sibling routes. Every service asks it whether this caller holds this permission on this folder. |
| **Permission** | One named action, for example `contract:publish` or `ruleset:read-published`. Every route requires exactly one permission or is marked public. |
| **Pin (subscription)** | A subscriber card's record that it depends on one published version. A pin never gives read access. A pinned version cannot be unpublished, and its cards receive notices. |
| **Policy Manager** | A role that writes and publishes rule sets, can make them mandatory and manages templates. It sees contract metadata, not contract content. |
| **Preview** | A published version above the Latest by SemVer: an upcoming version that consumers can test before someone promotes it. |
| **Principal** | The caller, as a typed id: `local:<uuid>` (local user), `entra:<tenant id>:<object id>` (Entra user or service principal) or `sa:<uuid>` (service account). |
| **problem+json** | The error format, RFC 9457 `application/problem+json`. The `type` is a URN such as `urn:dc:problem:contract-validation-failed`. The [API guide](../../user/api-guide.md#problem-details) lists every slug. |
| **Publish gate** | The check that `contracts` runs before a publish. It sends the draft to `validation` and publishes only on a "publishable" verdict. Without a verdict nothing is published (503 `validation-unavailable`). |
| **Relay** | The background task in each service that moves outbox rows to NATS. It delivers at least once. JetStream drops duplicates by `Nats-Msg-Id`, and the audit store drops them by its unique `event_id`. |
| **Role** | A named set of permissions bound to a folder level, for example Global admin, Org admin, Project editor, Team reader, Policy Manager or Consumer. The roles are fixed in code (`shared/dc-auth/src/dc_auth/roles.py`). |
| **Rule set** | A versioned, named group of declarative rules (CEL conditions over JSONPath targets) owned by a folder. It has one editable draft and immutable numbered versions. |
| **Service account key** | A `dcp_` token that belongs to a service account (principal `sa:<uuid>`), for pipelines. An account holds at most two active keys, so a pipeline can rotate keys without downtime. |
| **Subscriber card** | A record of what a consuming team depends on: its pins, contacts, linked groups and notice channels (webhook and email). A folder of any kind owns it. |
| **Unit of work** | One request's database transaction. It allows exactly one `uow.audit(...)` call per business write, so the change and its event commit together. |
| **Unpublished** | A published version hidden from consumers. The service keeps its bytes, and someone can publish it again. The Latest and pinned versions cannot be unpublished. |
| **Version** | An immutable, published snapshot of a contract. Its SemVer number comes from the document's own `version` field. A database trigger protects its bytes and validation pins. |
| **Warn and enforce** | The two modes of a mandatory rule set version. During the grace period (14 days by default), a failing rule is only a warning. From its `enforce_at` date, it blocks publishing. A Policy Manager can move the date earlier or later. A paused platform rule set only warns. |
| **`X-Request-ID`** | The id of one request. Every response returns it, and denials and audit events copy it, so you can follow the trail of one call. |
