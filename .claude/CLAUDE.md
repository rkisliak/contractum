## Project

**Contractum** is a central data-contract service for a company with many data-engineering
teams. Teams author, version and publish ODCS data contracts in a folder hierarchy
(ROOT → Organization → Project → Team). Policy Managers author reusable, versioned declarative
rules that check contracts. A contract that breaks a mandatory rule for its place in the
hierarchy cannot be published. Data engineers and their pipelines fetch the latest published
contract, an older version or an upcoming preview through an authenticated API, the web UI or
the `contractum` SDK and CLI, and test their own data against it.

**Core value:** every published contract has passed every mandatory governance rule for its
place in the hierarchy, a data engineer can fetch exactly the version they need, and every
change is audited.

## Repository map

Five services (`identity`, `contracts`, `validation`, `audit`, `mail`), the shared libraries in
`shared/`, the Traefik `gateway/`, the React `ui/` and the `contractum` SDK and CLI in
`clients/python/`. Each module folder has its own `CLAUDE.md` and skills: read that file before
you change the module. The deployment is `deploy/helm/contractum/`, and the local stack is
`compose.yaml` with `run.sh`. The folder layout is in `README.md` ("Repo layout") and the
component map in `docs/dev/architecture/01-system-overview.md`.

## Constraints

- **Stack:** Python and FastAPI on PostgreSQL. The UI is React and TypeScript.
- **Deployment:** the Helm chart `deploy/helm/contractum` on Kubernetes. Local evaluation uses
  kind or Docker Desktop Kubernetes (release `dc`, namespace `contractum`), see
  `docs/admin/deploy-kubernetes.md`. Docker Compose (`./run.sh`, `.\run.ps1`) is the local
  development, test and e2e stack only, never a deployment target.
- **Secrets:** Kubernetes Secrets in the chart, mounted at `/run/secrets`. In the Compose stack
  the `dev-init` container generates them into the `dev-secrets` volume. No secret value is ever
  in the repository.
- **Identity:** Microsoft Entra ID and local accounts. The IdP layer is pluggable through the
  issuer registry (`DC_AUTH_ISSUERS`, kinds `oidc` and `entra`).
- **Contract format:** ODCS.
- **Gateway portability:** the gateway can be replaced (APIM, an ingress, a load balancer). No
  authentication and no security control lives only in the gateway.
- **Security:** declarative rules only. No user-supplied code is executed. The
  `security-first` skill applies to every change.

## Stack decisions

The exact versions live in `pyproject.toml` files and `uv.lock` (Python), `ui/package.json`
(UI, also listed in `ui/CLAUDE.md`), `compose.yaml` and `deploy/helm/contractum/values.yaml`
(images). Read them there; this file names only the choices.

1. **One uv workspace, one `uv.lock`.** Members are `shared/*`, `identity`, `contracts`,
   `validation`, `audit` and `mail`. One resolved FastAPI, Pydantic and SQLAlchemy for the whole
   server. Python `>=3.14,<3.15` (the cap follows `cel-expr-python`, which ships no newer wheel).
   uv is pinned in `infra/docker/service.Dockerfile` and in CI.
2. **Pin FastAPI exactly** (`fastapi==` in `shared/dc-core/pyproject.toml`). FastAPI ships
   breaking changes in minor releases, so upgrade deliberately, never by range. Most runtime
   dependencies are exact pins too; SQLAlchemy is `>=2.1.9,<2.2`.
3. **SQLAlchemy 2.1 (async) with psycopg 3 and Alembic.** One database, database role, Alembic
   directory and version table per service (`alembic_version_<service>`); `mail` has no
   database. Constraint naming comes from `dc_core.db.new_metadata()`. Use the `add-migration`
   skill.
4. **PostgreSQL 18.** JSONB, `ltree` for the folder tree, `uuidv7()`, and
   `FOR UPDATE SKIP LOCKED` for the outbox relay. Tests use real Postgres through
   testcontainers, never SQLite.
5. **Contracts keep the author's bytes.** `ContractVersion.raw_document` holds exactly what was
   sent. Lifecycle state (Draft, Preview, Latest, Unpublished, Deprecated) lives outside the
   ODCS document, because the ODCS `status` field means something else.
6. **ODCS structural validation** uses `jsonschema-rs` against the vendored official schemas in
   `shared/dc-odcs/src/dc_odcs/schemas/` (v3.1.0 and v3.2.0, recorded in `MANIFEST.json`),
   selected by the contract's `apiVersion`. Never fetch the moving `-latest.json` schema.
   `dc_odcs.diff` classifies breaking changes with its own rule table.
7. **Rules are CEL plus JSONPath.** Conditions run on `cel-expr-python` behind the
   `ExpressionEngine` port (`dc_rules.ports`); targets use `python-jsonpath` (RFC 9535). Rules
   run in `python -m dc_rules.worker` subprocesses with memory and time limits. The validation
   web process never imports the engine (an import-linter contract). An evaluation error is a
   rule error, never a pass. Use the `rules-engine` skill.
8. **Hand-rolled hierarchical RBAC in identity.** Grants live in `role_assignments` on `ltree`
   folders and are inherited downward. `dc_auth.roles` maps roles to permissions. Every service
   asks identity through `dc_auth.remote.RemoteAuthorizer` on each request; there is no decision
   cache. Authority never comes from a token claim.
9. **Tokens.** PyJWT with an explicit algorithm allow-list, behind the async `dc_auth.jwks`
   cache (never `PyJWKClient` in async code). Identity issues short-lived RS256 access tokens
   and opaque rotating refresh tokens. Entra uses OIDC validation plus Microsoft Graph, called
   with httpx (no msal). Opaque `dcp_` PATs and API keys are resolved by identity on every
   request (`dc_auth.opaque`), never cached, so a revocation applies at once. Passwords are
   Argon2id (`argon2-cffi`).
10. **Audit through a transactional outbox.** Each write inserts its domain row and one outbox
    row in the same transaction (`dc_core.uow`). The relay (`dc_core.relay`) publishes to NATS
    JetStream, and the audit consumer stores each event once by `event_id`. Contract document
    reads are sent as best-effort access events through a bounded queue (`dc_core.access`);
    identity reads are not audited. Use the `audit-events` skill.
11. **Synchronous calls stay HTTP.** Contracts calls validation before every publish. All httpx
    clients are built in `dc_core.http`, so a client swap is a one-file change.
12. **Gateway: Traefik v3, file provider only.** It does TLS, CORS, rate limits, the body cap
    and routing. The Helm chart keeps byte-identical copies of the gateway files, checked by
    `tests/repo/test_helm_chart_sync.py`. Use the `gateway-routing` skill.
13. **Background work** runs as asyncio tasks inside each service. A job that must run on one
    replica at a time takes a Postgres advisory lock. There is no Celery and no Redis.

## Do not use

| Avoid | Why | Use instead |
|-------|-----|-------------|
| `datacontract-cli` as a dependency | Heavy application with conflicting pins | The dev-only oracle: `uv run --no-project --with datacontract-cli==<version>` (see `shared/dc-odcs/tests/oracle/run_oracle.py`) |
| Pure-Python `jsonschema` on the request path | Hundreds of times slower on large contracts | `jsonschema-rs` |
| SQLModel | Merges API and DB types | SQLAlchemy typed models plus Pydantic DTOs |
| `passlib`, `python-jose` | Unmaintained or a history of algorithm-confusion bugs | `argon2-cffi`, PyJWT |
| JSON-Logic, `eval`, `simpleeval`, `asteval` | No type checking or cost limits, or code execution | CEL |
| Alpine base images for the Python services | `cel-expr-python` and `jsonschema-rs` ship glibc wheels only | `python:3.14-slim-trixie` |
| A floating FastAPI version | Breaking changes in minor releases | An exact pin |
| `FastAPI(root_path=...)` or a gateway strip-prefix | Deprecated, and ties services to the gateway | The real `/api/v1/<module>` prefix in the app. A service may own a second documented prefix, declared in the gateway, the API merge and its walker test: contracts owns `/api/v1/glossary/` |
| `pydantic.v1` | Dead end | Pydantic 2 |
| Celery or Redis | Extra infrastructure for a small job set | The outbox relay and asyncio tasks |

## Tests and gates

- `uv run pytest -m unit` needs nothing else. `uv run pytest -m integration` needs Docker
  (testcontainers). The e2e suites run on the Compose stack: see the `run-stack` skill.
- `bash scripts/ci.sh` is the single CI entry point. `CI_FULL=1 bash scripts/ci.sh` is the full
  gate with coverage floors and operation coverage. It takes two to three hours on a cold stack,
  so run it before a release, not per edit.
- Test tools: pytest, pytest-asyncio, testcontainers, respx, Hypothesis, Schemathesis, ruff,
  mypy (strict) and import-linter. Entra is stood in by `navikt/mock-oauth2-server` and a fake
  Graph in the Compose stack, and by `dc_auth.testing` fakes in unit tests.
- Docs change with the code, in the same change: see the `keep-docs-current` skill.

## Skills

Repository skills in `.claude/skills/`:

- `run-stack`: start, test, reset and tear down the local Compose stack.
- `add-route`: add an HTTP route with a policy, an audited write, problem slugs and docs.
- `add-migration`: add an Alembic migration to one service.
- `keep-docs-current`: which doc to update for a change, the writing rules and the docs gate.
- `security-first`: the security checks every change needs.
- `typeui-design-system`, `typeui-fundamentals`: the vendored UI design system (do not edit).

Each module also has skills in `<module>/.claude/skills/`, listed in its `CLAUDE.md`.
