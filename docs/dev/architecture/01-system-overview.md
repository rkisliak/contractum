# 01. System overview

This page explains the big picture: which components make up Contractum, how a request crosses
them and which design principles hold everywhere. Read it to learn where a change belongs before
you read the page for one area.

Contractum is a set of small services behind one gateway. Clients send HTTPS requests to Traefik,
which routes them by URL prefix to four public services: `identity`, `contracts`, `validation` and
`audit`. Each service checks the caller's token itself and asks `identity` whether the caller may do
the action. Each write saves an audit event in the same database transaction as the change. A relay
later moves that event through NATS to the audit service.

![Component map of the calls: people and pipelines reach the Traefik gateway, which routes / and the docs to the edge containers, /api/v1/identity/ to identity and the other module prefixes to contracts, validation and audit; those services and mail ask identity for the access check, contracts calls validation before a publish and asks mail to send notice email](../../images/diagrams/01-system-overview-2.png)

Three services talk to systems outside the platform. The Compose stack replaces each one with a
development stand-in:

![Outside systems: identity reads Entra signing keys and Microsoft Graph, mail sends through an SMTP server or Graph sendMail, and contracts sends signed webhooks to card receivers; each has a development stand-in in the Compose stack](../../images/diagrams/01-system-overview-4.png)

The data and the events take their own path. Each service keeps its own database, and each change
writes an outbox row in the same transaction:

![Data and events: identity, contracts and validation write each change and its outbox row to their own PostgreSQL database; outbox relays publish to the NATS stream AUDIT, contracts sends content reads to the stream ACCESS, audit consumes both and stores each event once, and the contracts notice consumer reads the contracts events](../../images/diagrams/01-system-overview-3.png)

## Which components make up the platform?

Each platform box in these maps is one container in `compose.yaml`, and so is each development
stand-in. The Helm chart runs the same services on Kubernetes;
[06](06-platform-and-operations.md) explains how the two topologies differ.

| Component | What it does | Database | Reached from outside? |
|---|---|---|---|
| **Traefik** (gateway) | Ends TLS. Applies CORS, a 2 MiB body limit and rate limits. Strips client headers that look like identity claims. Routes `/api/v1/<module>/` to the right service, and `/api/v1/glossary/` to `contracts`. Does **no** authentication. | none | Yes. Its port is the only one published (host `8443` to container `443`). |
| **`ui`** | The web app: a React single-page app that nginx serves as static files at `/`. It signs people in (Entra with PKCE, or a local account) and calls the same public API as any other client. A person can do in the UI only what the API allows that person. | none | Through Traefik (`/`) |
| **`problem-responder`** | A small app built on the Python standard library. It turns the errors that Traefik itself produces (404 for unknown paths, 413, 429 and 5xx) into `application/problem+json`. | none | Only through Traefik |
| **`api-docs`** | Fetches each service's `/openapi.json` at start-up, merges them and serves `/api/v1/openapi.json` with Swagger UI at `/api/v1/docs/`. | none | Through Traefik |
| **`identity`** | The local identity provider: sign-in, tokens and the JWKS endpoint. It also owns the folder tree, users, groups, grants, personal access tokens and service accounts. It acts as the **policy decision point (PDP)**: the one place that decides whether a principal may do an action on a folder. | `identity` | `/api/v1/identity/` |
| **`contracts`** | Stores ODCS contracts byte for byte in folders of any kind. Handles drafts, publishing, the version lifecycle, templates, subscriber cards and notices (webhook and email). | `contracts` | `/api/v1/contracts/` and `/api/v1/glossary/` |
| **`validation`** | Stores the versioned rule sets that Policy Managers write. Runs every rule in a sandboxed worker process and gives the publish verdict. | `validation` | `/api/v1/validation/` |
| **`audit`** | Consumes events from NATS, stores each one once and serves the audit query. | `audit` | `/api/v1/audit/` |
| **`mail`** | Sends one plain-text email per call, over SMTP or Microsoft Graph, for the notice worker of `contracts`. | none | No. It has an internal route only. |
| **`postgres`** | PostgreSQL 18, with one database and one database role per service. | | No |
| **`nats`** | NATS JetStream with two streams: `AUDIT` (subjects `audit.>`) and `ACCESS` (subjects `access.>`). | | No |
| **`dev-init`** | A one-shot job. It generates every secret, every key and the development TLS certificate into a Docker volume. | | No |
| **`*-migrate`** | One-shot Alembic jobs, one per service with a database. Each service starts only after its migration has finished. | | No |
| **`mock-oidc`** (development only) | Stands in for Microsoft Entra ID and a generic OpenID Connect issuer. It issues tokens and serves their JWKS. | | Yes, in development only: Traefik routes `/entra/` to it, so the browser can sign in with it |
| **`fake-graph`** (development only) | Stands in for Microsoft Graph. `identity` calls it to look up Entra users and group membership. `mail` calls it to send through Graph, with a separate app registration. | | No |
| **`mailpit`** (development only) | Catches the email that `mail` sends. | | No |
| **`webhook-sink`** (development only) | Records the webhook deliveries of subscriber cards. | | No |

The shared libraries under `shared/` are not containers. Each service image links them in:

- `dc-core`: the app factory, route policies, problem details, the unit of work, the outbox relay
  and events.
- `dc-auth`: token checks, the issuer registry, the `identity` client and the role tables.
- `dc-odcs`: ODCS parsing, the vendored JSON Schemas and the breaking-change classifier.
- `dc-rules`: the CEL and JSONPath rule engine and its sandbox worker.

## How do a read and a write cross the system?

Two flows show the main paths through the map. The first is a read, the second a write.

**Flow 1: read a published version** (`GET /api/v1/contracts/contracts/{contract_id}/versions/latest`)

1. The client sends an HTTPS request with `Authorization: Bearer <token>` to Traefik.
2. Traefik matches the `/api/v1/contracts/` prefix and forwards the request to `contracts:8000`.
3. `contracts` verifies the token. It then asks `identity` (`POST /internal/v1/authz/check`) for the
   permission `contract:read-published` on the contract's folder.
4. `identity` answers allow. `contracts` reads the stored bytes from its own database and returns
   them with an `ETag`.
5. `contracts` puts an **access event** (subject `access.contracts.contract.read`) on a small
   in-memory queue. A background task publishes it to the NATS stream `ACCESS`.
6. The consumer `audit-access-writer` of `audit` stores it with category `access`.

**Flow 2: publish a draft** (`POST /api/v1/contracts/contracts/{contract_id}/drafts/{draft_id}/publish`)

1. The request arrives through Traefik as in flow 1. `contracts` asks `identity` for
   `contract:publish`.
2. `contracts` sends the draft to `validation` (`POST /internal/v1/validation/folders/{folder_id}/runs`)
   with the caller's own token. `validation` runs every rule set that applies and answers with a
   verdict.
3. If the verdict allows the publish, `contracts` writes **one transaction**. The version becomes
   immutable, and an `outbox` row holds the audit event `contract.version_published`.
4. The client gets `201 Created`.
5. The **outbox relay** of `contracts` reads the new row and publishes it to NATS as
   `audit.contracts.contract.contract.version_published` (stream `AUDIT`). The subject is
   `audit.<service>.<aggregate type>.<action>`. The action `contract.version_published` brings its
   own dot, so `contract` appears twice.
6. The consumer `audit-writer` of `audit` stores it. The consumer `contracts-notices` of
   `contracts` also reads `audit.contracts.>` and creates notices for subscriber cards.

## Who calls whom, and what happens when a callee is down?

Every service treats an outage of a check it depends on as a refusal. The caller answers `503`
problem+json and never treats the outage as "allowed" or "valid". The cost is availability: when
`identity` is down, no protected route works. The following table lists every call and what its
caller does when the callee does not answer.

| Caller → callee | How | Route or subject | Purpose | If the callee is down |
|---|---|---|---|---|
| Client → Traefik | sync HTTPS | `https://<host>:8443/api/v1/...` | Every public call | No access at all |
| Traefik → `identity`, `contracts`, `validation`, `audit` | sync HTTP | `/api/v1/<module>/`, and `/api/v1/glossary/` to `contracts` | Route by prefix | `problem-responder` renders the Traefik 5xx as problem+json |
| Traefik → `api-docs` | sync HTTP | `/api/v1/openapi.json`, `/api/v1/docs/` | Merged API docs | 5xx problem+json |
| Traefik → `problem-responder` | sync HTTP | `/404`, `/{status}` | Gateway errors as problem+json | Traefik waits for it at start-up |
| every service → each issuer | sync HTTP | `GET /.well-known/jwks.json` of `identity`, and the JWKS of Entra (`mock-oidc` in development) | Keys to verify JWTs. Services cache them for 5 minutes and fetch them again on an unknown `kid`. | Cached keys keep working. When a key is needed and cannot be fetched: 503 `service-unavailable`. |
| every service → `identity` | sync HTTP | `POST /internal/v1/authz/principal` | Resolve a `dcp_` token (personal access token or service account key) on **every** request, with no cache, so a revoked key fails at once | 503 `service-unavailable` |
| every service → `identity` | sync HTTP | `POST /internal/v1/authz/check` | The access decision for one permission on one folder | 503 `service-unavailable`. Services do not cache decisions. |
| `contracts` → `identity` | sync HTTP | `POST /internal/v1/authz/accessible-folders` | Which folders the caller may see, to trim lists | 503. Never an unfiltered list. |
| `contracts` → `identity` | sync HTTP | `POST /internal/v1/authz/grantees`, `POST /internal/v1/authz/members/check` | Card membership, and whether a group may be linked to a card | 503, or the uniform 404 for card reads |
| `validation` → `identity` | sync HTTP | `POST /internal/v1/authz/principals/resolve` | Do the users and groups that a contract names exist? | The answer is `unverifiable`, never a false `not_found` |
| `identity` → Microsoft Graph (`fake-graph` in development) | sync HTTPS | `transitiveMemberOf`, `users`, `servicePrincipals`, `groups` | Entra group membership and registration checks | 503 `service-unavailable` for Entra callers. Failures are never cached. |
| `contracts` → `validation` | sync HTTP | `POST /internal/v1/validation/folders/{folder_id}/runs` | The publish gate, validation on save, and the check of a stored draft | **Publish:** 503 `validation-unavailable`, and nothing is published. **Save:** the save succeeds, and the response shows `"validation": {"status": "unavailable"}`. **Draft check:** 503 `validation-unavailable`. |
| `contracts` → `validation` | sync HTTP | `GET /internal/v1/validation/runs/{run_id}` | Show the stored validation report of a version | 503 `validation-unavailable`, never an empty report |
| `contracts` → `validation` | sync HTTP | `GET /api/v1/validation/folders/{folder_id}/available-rule-sets/{rule_set_id}`, `GET /api/v1/validation/rule-sets/{rule_set_id}` | May this rule set be attached? Which folder owns it? | 503 `validation-unavailable` |
| `contracts` → `validation` | sync HTTP | `POST /internal/v1/validation/rule-sets/{rule_set_id}/dry-run`, `POST /internal/v1/validation/folders/{folder_id}/drift` | Rule impact: dry runs and drift | 503 |
| `identity` → `contracts`, `validation` | sync HTTP | `GET /internal/v1/{contracts,validation}/folders/{folder_id}/usage` and `POST .../purge` | A folder delete: what the folder still holds, then a purge of its leftovers. Sent with the caller's own bearer token. | 503 `service-unavailable`, and nothing is deleted |
| `contracts` → `mail` | sync HTTP | `POST /internal/v1/mail/send` | One notice email, sent with the notifier service account key | The delivery worker retries on a schedule, then marks the delivery `failed`. No user write waits for it. |
| `mail` → `identity` | sync HTTP | `/internal/v1/authz/principal`, `/internal/v1/authz/check` | Authenticate the notifier key and check `mail:send` | 503 to `contracts`, which retries |
| `mail` → SMTP server (`mailpit` in development) | SMTP | port `1025` in development | Hand the email over | 503 `mail-delivery-failed` with a closed `code` to `contracts`, which retries |
| `contracts` → webhook URL (`webhook-sink` in development) | sync HTTPS | the card's `webhook_url` | A signed Standard Webhooks call for a notice | Retried on a schedule, then `failed` |
| `identity`, `contracts`, `validation` → NATS | async (outbox relay) | `audit.<service>.<aggregate type>.<action>`, stream `AUDIT` | Change and denial events | Rows wait in the outbox. Writes keep working, and the relay catches up later (at least once). |
| `contracts` → NATS | async, direct | `access.contracts.contract.read`, stream `ACCESS` | Access events for reads of content | Best effort. A bounded queue of 10,000 events drops the oldest and counts every loss. Reads keep working. |
| NATS → `audit` | async, durable pull consumers | `audit-writer` on `AUDIT`, `audit-access-writer` on `ACCESS` | Store each event once (unique `event_id`) | Events wait in the stream until `audit` is back. A message that cannot be stored goes to a dead-letter table. |
| NATS → `contracts` | async, durable pull consumer | `contracts-notices` on `AUDIT`, filter `audit.contracts.>` | Turn lifecycle events into card notices | Events wait in the stream |
| `audit` → `identity` | sync HTTP | `POST /internal/v1/authz/accessible-folders` | Trim the audit query to what the caller may see | 503. Never an unfiltered page. |
| `api-docs` → each service | sync HTTP, at start-up | `GET /openapi.json` | Build the merged document | `api-docs` stays unhealthy (503) and serves no partial document |

*Where in the code:* `shared/dc-auth/src/dc_auth/remote.py`, `opaque.py`, `jwks.py`, `verify.py`;
`contracts/src/dc_contracts/validation_client.py`, `delivery.py`, `mailer.py`, `notice_consumer.py`;
`shared/dc-core/src/dc_core/relay.py`, `access.py`, `events.py`; `audit/src/dc_audit/consumer.py`;
`infra/nats/nats.conf.tmpl` (who may publish which subjects).

## What happens during one API request?

Every protected route in every service follows the same eight steps. The example is the publish
call from flow 2.

![Sequence: the request passes Traefik, contracts verifies the token and asks identity, a publish asks validation first, the change and its outbox row commit in one transaction, the client gets 201, and the relay sends the event through NATS to audit](../../images/diagrams/01-system-overview-1.png)

1. **TLS at Traefik.** The client connects to `https://<host>:8443`. Traefik ends TLS (TLS 1.2 or
   later) with the certificate under `/run/secrets`. The gateway offers no plain HTTP.
2. **Gateway checks and rate limit.** On every API router, Traefik runs its middlewares in a fixed
   order:
   - security headers (HSTS) first, so they also reach the errors the gateway renders;
   - CORS;
   - the problem+json error renderer;
   - removal of client headers such as `X-User` or `X-Principal`;
   - the 2 MiB body limit (413 above it);
   - a rate limit: 50 requests per second with a burst of 100, or 5 per second with a burst of 10
     on `/api/v1/identity/auth/` (429 above it).
3. **Route to the service.** The path prefix picks the service, here `/api/v1/contracts/` to
   `contracts:8000`. Traefik never routes `/internal/...`, `/healthz`, `/readyz` or
   `/.well-known/...`. A low-priority catch-all answers 404 problem+json for them.
4. **Authenticate the token.** The service itself checks the bearer token and never relies on the
   gateway for it.
   - A JWT must come from a trusted issuer in `DC_AUTH_ISSUERS`: the local `identity`, or Entra
     (`mock-oidc` in development). The service checks its signature with that issuer's cached JWKS.
   - The service sends a `dcp_` token (a personal access token or a service account key) to
     `/internal/v1/authz/principal` of `identity` on every request.
   - The result is a typed **principal**, such as `local:<uuid>`, `entra:<tid>:<oid>` (tenant id and
     object id) or `sa:<uuid>`.
5. **Access check at `identity`.** The route's policy names one permission, for example
   `require("contract:publish")`. The service sends `POST /internal/v1/authz/check` with the
   caller's own token, the permission and the target folder. `identity` works out the principal
   from the token, never from the request body.
   - It checks that the principal is still active and, for Entra, still registered.
   - It reads the caller's grants on that folder and its parent folders. It answers allow, deny as
     404 or deny as 403.
   - Before it answers a denial, `identity` commits a `check.denied` row to its own outbox. When it
     cannot write that row, it answers 503.
6. **Handler, transaction and outbox row.** The handler does its work in one **unit of work**: one
   database transaction. Every business write calls `uow.audit(...)` exactly once. That call adds an
   `outbox` row with the event. The event holds before and after snapshots of allow-listed fields
   only, so secrets never enter events. The change and the outbox row commit together, or neither
   does. For a publish, the validation call happens before this transaction starts.
7. **Response.** The client gets the result, here `201 Created` with the version metadata. Every
   error is `application/problem+json` with a `type` such as
   `urn:dc:problem:contract-validation-failed`. Each response carries an `X-Request-ID`, which also
   ends up in the audit trail.
8. **Relay to NATS, then audit.** Each service with an outbox runs one relay task. A Postgres
   advisory lock makes sure that only one replica relays.
   - The relay polls about every 0.5 seconds and claims rows with `FOR UPDATE SKIP LOCKED`.
   - It publishes each event to `audit.<service>.<aggregate type>.<action>` with the header
     `Nats-Msg-Id` set to the event id, so JetStream drops duplicates.
   - It marks the row sent.
   - The consumer `audit-writer` of `audit` inserts the event. `event_id` is unique, so a
     redelivered event changes nothing.

## How are the networks separated?

The Compose stack defines two networks, so only the gateway faces the host:

- The **edge** network (`172.28.0.0/24`) holds Traefik (`172.28.0.10`), `problem-responder`, `ui`,
  `api-docs`, the four public services and `mock-oidc`.
- The **backend** network is `internal: true`: it has no route to the internet and no host ports.
  Postgres, NATS, `mail`, the migrate jobs, `dev-init` and the other development stand-ins
  (`fake-graph`, `mailpit`, `webhook-sink`) sit only on this network.

The four public services, `api-docs` and `mock-oidc` sit on both networks. The services trust
forwarded headers only from the fixed address of Traefik (`--forwarded-allow-ips 172.28.0.10`). [06](06-platform-and-operations.md) covers the networks in detail, with a picture.

## Which design principles hold everywhere?

- **Deny by default.** Every route declares either `require("<permission>")` or `public()`, and a
  route with neither stops the app at start-up. A test walks every route, so a new unguarded route
  breaks the build. Nobody has access until a grant gives it. When the access check cannot answer,
  the answer is 503, never "allowed".
- **Authority never comes from the token.** A token says who you are, never what you may do. The
  tokens of `identity` carry a fixed, small claim set: `iss`, `sub`, `aud`, `iat`, `nbf`, `exp`,
  `jti`, `ptype`, `scope` and `name`. Every check reads roles and group grants from the `identity`
  database. A revoked grant or a deactivated user takes effect on the next request.
- **The gateway has no authentication logic, so it can be swapped.** Traefik handles TLS, CORS,
  limits and routing only. Each service checks tokens, asks the access check and refuses suspicious
  encoded paths on its own. Services keep their real `/api/v1/<module>` prefix (contracts also serves
  `/api/v1/glossary/`), so APIM, an ingress or a load balancer can replace Traefik without code
  changes.
- **One database per service.** `identity`, `contracts`, `validation` and `audit` each own a
  database, a database role and a migration history. No service reads the tables of another; they
  talk over HTTP or through NATS events. The import linter makes sure that services import only the
  shared `dc_*` libraries, never each other.
- **Every write is audited in the same transaction.** The service writes the audit event in the
  same transaction as the change: the transactional outbox. A change without its event, or an event
  without its change, cannot exist. A NATS outage delays events but never loses them.
- **Published versions are immutable.** Publishing freezes a version's bytes and its validation
  pins, and a database trigger refuses later edits. A fix is a new version. A bad version can be
  unpublished or deprecated, but never rewritten.
- **No user code runs.** Rules are declarative: CEL expressions over JSONPath targets. They run in
  separate worker processes with time, memory and iteration limits. The platform has no `eval` and
  no plug-in code.

## Where is each part in the repository?

```text
.
├── identity/        identity service: local IdP, folders, grants, access check (dc_identity)
├── contracts/       contracts service: contracts, versions, cards, notices (dc_contracts)
├── validation/      validation service: rule sets, sandbox, publish gate (dc_validation)
├── audit/           audit service: NATS consumers, audit store and query (dc_audit)
├── mail/            mail service: internal email sender (dc_mail)
├── shared/          libraries every service uses
│   ├── dc-core/     app factory, policies, problems, unit of work, outbox relay, events
│   ├── dc-auth/     token checks, issuer registry, access check client, role tables
│   ├── dc-odcs/     ODCS parsing, vendored JSON Schemas, breaking-change classifier
│   └── dc-rules/    CEL + JSONPath rule engine and sandbox worker
├── ui/              web app: React single-page app served by nginx
├── clients/python/  Python SDK and the `contractum` CLI, with its own uv.lock
├── gateway/         Traefik config, problem-responder, api-docs merge and server
├── infra/           Dockerfiles, dev-init secret generator, Postgres init, NATS config,
│                    the dev stand-ins (mock-oidc, fake-graph, webhook-sink) and a Trivy policy
├── deploy/helm/     Helm chart for Kubernetes
├── tests/           cross-service tests: repository rules, integration, end-to-end (e2e)
├── scripts/         CI and helper scripts, for example ci.sh (fast gate by default,
│                    --full for the full gate), e2e.sh, e2e-ui.sh, skeleton-smoke.sh,
│                    docs_gate.py and render-diagrams.sh
├── docs/            the docs site: user/, admin/ and dev/ (this architecture guide is under
│                    dev/architecture/), diagram sources in diagrams/, images in images/
├── .github/         CI workflows, Dependabot, CODEOWNERS, issue and pull request templates
├── .claude/         notes and skills for coding agents; each module has its own CLAUDE.md
├── compose.yaml     the development stack; compose.test.yaml adds the e2e and ui-e2e runners
│                    and the mailpit-auth mail catcher
├── run.sh, run.ps1  one-command start, check, smoke, e2e, status, logs, stop and reset
├── mkdocs.yml       the docs site navigation
└── pyproject.toml   uv workspace root: one uv.lock for the services and shared libraries
```

Each service with a database has the same shape: `src/dc_<name>/` (with `main.py`, `settings.py`,
`models.py` and `migrations/`), `tests/unit`, `tests/integration` and a `CLAUDE.md` with the
module's rules. `mail` has no database, so it has no models, migrations or integration tests.

Next: [02. Identity and access](02-identity-and-access.md).
