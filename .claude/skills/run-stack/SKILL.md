---
name: run-stack
description: Start, smoke-test, e2e-test, reset and tear down the local Docker Compose development and test stack (run.sh, run.ps1, scripts/e2e.sh, scripts/e2e-ui.sh, scripts/ci.sh), and find where its generated development secrets live.
---

# run-stack

Use when you need the running platform on this machine: manual checks, e2e tests, UI journeys,
demos. The human-facing guide is `docs/dev/local-stack.md`; this skill adds what an agent needs.

**Compose is the local development and test stack only.** The deployment is the Helm chart
`deploy/helm/contractum` (local trial: release `dc`, namespace `contractum`, on kind or Docker
Desktop Kubernetes; see `docs/admin/deploy-kubernetes.md`). Both publish the gateway on port 8443
in the local setup, so only one of them can run at a time.

## Start, smoke test, stop

Run everything from the repository root. On Windows PowerShell, use `.\run.ps1` with the same
subcommands.

| Command | What it does |
|---------|--------------|
| `./run.sh` | Checks the prerequisites, then `docker compose up -d --build --wait --wait-timeout 300` |
| `./run.sh smoke` | Runs `scripts/skeleton-smoke.sh`: signs in as `admin` through the gateway, runs the bootstrap rotation when no working password is stored, waits for its audit event, prints `skeleton OK` |
| `./run.sh e2e [pytest args]` | Runs the e2e container on the Compose networks (default `tests/e2e`). It does not skip `performance` tests, so prefer `scripts/e2e.sh` |
| `./run.sh status`, `./run.sh logs [svc]` | `docker compose ps`, `docker compose logs -f` |
| `./run.sh down` | Stops and removes the containers and keeps the data |
| `./run.sh reset` | Asks, then deletes every volume, the generated secrets and `./.dev/`. Without a prompt: `docker compose -f compose.yaml -f compose.test.yaml --profile test down -v --remove-orphans`, then `rm -rf .dev` |

- On first start, `dev-init` generates every secret, key and the TLS certificate. Each
  `<service>-migrate` job runs `upgrade head`, then the services report healthy.
- Only Traefik publishes a host port: `https://localhost:8443`. The web UI is at `/`, the merged
  OpenAPI document at `/api/v1/openapi.json`, Swagger UI at `/api/v1/docs/`.
- Run one stack command at a time. `scripts/e2e.sh`, `scripts/e2e-ui.sh` and `run.sh` bring the
  stack up first and can recreate containers under a run that is still going.
- Tear down with `./run.sh down` when you are done, so the port is free for the next run.

## Secrets and the admin password

- Secrets live in the `dev-secrets` volume, one subdirectory per consumer, mounted read-only at
  `/run/secrets` in that consumer only.
- Only three files reach the host, in `./.dev/` (git-ignored): `ca.crt` (use
  `curl --cacert .dev/ca.crt`), `bootstrap_admin_secret` and, after the first rotation,
  `admin_password` (mode 600). The smoke test, the Python e2e and the UI e2e share it.
- A reset, `CI_E2E=1` and the full gate all start from new secrets, so back up
  `.dev/admin_password` first if you need the old one. The smoke test and the e2e fixtures run
  the bootstrap again on their own.
- `tests/repo/test_no_default_secrets.py` keeps secret values out of the repository.

## Run the tests

| Command | What it runs |
|---------|--------------|
| `bash scripts/e2e.sh [pytest paths and args]` | The e2e suite on the warm stack, for example `bash scripts/e2e.sh tests/e2e/test_gateway.py -k cors`. It never removes containers or volumes |
| `bash scripts/e2e-ui.sh [spec] [playwright args]` | Playwright in the pinned `ui-e2e` runner, for example `bash scripts/e2e-ui.sh e2e/smoke.spec.ts -g axe` |
| `bash scripts/ci.sh` | The default gate: lock, lint, types, import rules, unit and integration tests, UI static checks |
| `CI_E2E=1 bash scripts/ci.sh` | The default gate, then a cold stack (volumes removed) with the UI e2e and the whole `tests/e2e` suite |
| `CI_FULL=1 bash scripts/ci.sh` | The full gate. Two to three hours on a cold stack (`scripts/ci.sh` header): run it once before a release, not per edit |

- The e2e container reaches the gateway as `https://traefik` and a service directly as
  `http://identity:8000`.
- Both runners are non-root. Always start them through `scripts/e2e.sh`, `scripts/e2e-ui.sh` or
  `run.sh`, which source `scripts/e2e-runner-env.sh` for your uid, gid and groups.
- Tests marked `performance` are skipped by `scripts/ci.sh` and `scripts/e2e.sh` unless
  `DC_PERFORMANCE=1`.
- `CI_PART` (`checks`, `ui`, `ui-e2e`, `py-e2e`, `operation-coverage`) runs one part of the gate.
  The parts and the full-gate steps are listed in the header of `scripts/ci.sh` and in
  `docs/dev/local-stack.md` ("Run the CI script").

## Stand-ins on the backend network

None of these has a published port or a gateway route. Reach them from the e2e container.

- **Mock Entra issuer** (`mock-oidc`, issuer `https://localhost:8443/entra`, tenant
  `11111111-2222-4333-8444-555555555555`). The dev-only router `gateway/dynamic/dev-mock-oidc.yml`
  serves it to the browser at `/entra/`.
  - Personas: `alice` (Data Eng group), `bob` (no groups), `carol` (Data Eng plus 250 generated
    groups), `pipeline` (service principal), and the bad tokens `alice-idtoken` (no `scp`) and
    `alice-wrong-aud`. The SPA clients `ui-alice` and `ui-bob` are picked by `client_id`.
  - Get a persona token with a form `POST http://mock-oidc:8080/entra/token`:
    `grant_type=client_credentials`, `client_id=<persona>`, `client_secret=<anything>`,
    `scope=<persona>`, plus the headers `Host: localhost:8443` and `X-Forwarded-Proto: https`.
    Without the headers `iss` is wrong and every service refuses the token. In tests, use the
    `entra_token("alice")` fixture.
  - After editing `infra/mock-oidc/config.json`, run `docker compose restart mock-oidc`.
    `docker compose up -d` does not restart it for a changed bind mount.
- **Fake Graph** (`fake-graph`, seed `infra/fake-graph/directory.json`, fixture `fake_graph`).
  Test mutators: `POST http://fake-graph:8080/_fake/principals/{oid}` and
  `POST /_fake/groups/{id}`. Always call `POST /_fake/reset` afterwards: every e2e test shares
  the state. Identity caches directory answers for 60 seconds.
- **Mailpit** (`http://mailpit:8025`, fixture `mailpit`) and **webhook sink**
  (`http://webhook-sink:8080`, fixture `webhook_sink`). The fixtures empty them before and after
  a test. After manual use, reset them: `DELETE /api/v1/messages` on Mailpit,
  `POST /_sink/reset` on the sink.
- **Mailpit with a login** (`mailpit-auth`, test overlay only, STARTTLS on 2525, fixture
  `mailpit_auth`). Its password is the e2e secret `mailpit_auth_password`.
- Notices are asynchronous (outbox, NATS, the contracts consumer, the delivery worker), so poll
  with the `wait_for` fixture; never assert right after the lifecycle call.

## Know these before you debug

Symptoms and fixes (a failed `*-migrate` job, TLS errors, 429s, publish answering 503
`validation-unavailable`, `api-docs` unhealthy or stale, missing audit or access events, NATS
permission errors) are in the "Troubleshooting" table of `docs/dev/local-stack.md`. Read it
first. On top of it:

- **Rule workers** run as `python -m dc_rules.worker` subprocesses in the validation container
  (at most `DC_EVAL_WORKERS`, default 2). Each is limited to `DC_WORKER_MEMORY_BYTES` (1 GiB,
  pinned in `compose.yaml`). The limit works on Linux only, so the memory case of the hostile
  rules suite needs this stack. Never set a container memory limit below that plus the service.
- **The platform rule set** `odcs-structural` v1 is created by the validation migration
  `0005_seed_platform_rule_set.py` and applies from the first publish. Published rule sets cannot
  be deleted: a test that governs ROOT keys its rules on a per-run marker and clears the
  mandatory flag in a `finally` (see `tests/e2e/test_phase5_rules_journey.py`).
- **Rule impact page limits.** Contracts' `DC_IMPACT_PAGE_SIZE`, `DC_IMPACT_PAGE_MAX_FOLDERS` and
  `DC_IMPACT_PAGE_MAX_BYTES` must not exceed validation's `DC_MAX_BATCH_ITEMS`,
  `DC_MAX_BATCH_FOLDERS` and `DC_MAX_BATCH_BYTES`. Lower both together. Keep validation's
  `DC_BATCH_PAGE_BUDGET_S` below contracts' `DC_VALIDATION_IMPACT_TIMEOUT_S`.
- **UI rebuild.** After a change under `ui/`, run `docker compose up -d --build ui`. The UI e2e
  seeds what it reads through `ui/e2e/demo-seed.ts`, so it also runs on a cold stack. Playwright
  maps `https://localhost:8443` to `traefik:443` for browser traffic only, so fetch from inside
  the page (`page.evaluate`). Traces land in `ui/test-results`.

## Special suites

- **Schemathesis:** `bash scripts/e2e.sh tests/e2e/test_phase7_schemathesis.py` (about 3
  minutes). It fuzzes every operation of the merged document through the gateway as the Global
  admin, at most 30 requests per second. It excludes `/api/v1/identity/auth/*` and
  `POST /api/v1/identity/users`, with the reasons in `EXCLUDED`. Never exclude anything else to
  make it pass: fix a status every route can produce in `dc_core/openapi.py`, and a
  route-specific one in that route's `responses=`.
- **Operation coverage:** `tests/e2e/test_zz_operation_coverage.py` runs last and writes
  `.dev/phase7-operation-coverage.json`. It fails only when the whole `tests/e2e` suite ran. Every
  public operation needs a 2xx or 3xx answer in some test, or an exemption with a reason in
  `tests/e2e/operation_exemptions.json`.
- **Denial and load harnesses:** `tests/e2e/test_phase7_denial_guarantee.py`
  (`DC_E2E_DENIALS`, default 2000, at `DC_E2E_DENIAL_CONCURRENCY`, default 25) stops NATS and
  restarts identity, then expects every denied request in the audit trail exactly once.
  `tests/e2e/test_phase7_authz_load.py` (`DC_E2E_LOAD_*`) is marked `performance`. Both call
  the services directly, because the gateway's rate limit would turn the burst into 429s, and
  both leave per-run folders and users behind.
- **Journeys** by area: `test_phase41_subscriptions_journey.py` (cards and notices),
  `test_phase20_glossary_journey.py` (glossary terms, approval, import and abbreviations),
  `test_phase23_bound_meaning_journey.py` (term hints, Where used, meanings, impact preview,
  glossary updates, the folder glossary switch and candidates),
  `test_phase17_mail.py` (admin mail setups), `test_phase12_sessions_journey.py` (own and admin
  session sign-outs), `test_phase12_admin_settings_journey.py` (settings tools, test email,
  per-run Entra registrations), `test_phase5_rules_journey.py` and
  `test_phase5_hostile_rules.py` (rules), `test_phase7_engineer_journey.py` (the data engineer
  path and its audit trail), all under `tests/e2e/`.
