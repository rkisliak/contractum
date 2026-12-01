# Local stack (Docker Compose)

This page is for contributors. It starts the whole platform on one machine with Docker Compose,
then shows how to run the tests and work on the stack. The Compose stack is for development and
tests only. To run Contractum in production, see [Deploy on Kubernetes](../admin/deploy-kubernetes.md).

Run every command on this page from the repository root.

## Before you start

| You need | Notes |
|---|---|
| Docker Desktop or Docker Engine | With the Compose v2 plugin, version 2.21 or newer. Check with `docker compose version` |
| 6 GiB or more of memory for Docker | On Docker Desktop, set it in **Settings > Resources**. The start script only warns below 6 GiB |
| Port 8443 free | The gateway is the only port the stack publishes |
| `curl` and `python3` | For the smoke test in the first run. On Windows, the smoke test also needs Git Bash or WSL |
| uv | For the tests only. CI pins uv 0.13.10; uv installs Python 3.14 from `.python-version` on first use |
| Node and pnpm | For UI development only: the Node version in `ui/.nvmrc` and the pnpm version in `packageManager` of `ui/package.json`. Without them, `scripts/ci.sh` runs the UI checks in Docker |

You do not need any environment variables to start the stack. On the first start, the `dev-init` container generates
every secret, every key and the development TLS certificate. It stores them in a Docker volume,
never in the repository.

## Try it locally

This first run starts the stack and signs you in to the web UI as the first admin. The first start
also builds the images, so it takes longer than later starts.

1. Start the stack. On macOS, Linux, WSL or Git Bash:

   ```bash
   ./run.sh
   ```

   On Windows PowerShell:

   ```powershell
   .\run.ps1
   ```

   If PowerShell blocks the script, run `powershell -ExecutionPolicy Bypass -File .\run.ps1`.

   The script checks the prerequisites, then builds and starts every container and waits until
   each one is healthy. It ends with `Stack is up.` and the addresses of the web UI and the API
   docs. If a prerequisite is missing, the script stops and says what to fix.

2. Get the admin password. The first user is `admin`, and its one-time secret is in
   `.dev/bootstrap_admin_secret`. The smoke test signs in with that secret, sets a new random
   password and saves it to `.dev/admin_password`:

   ```bash
   ./run.sh smoke
   ```

   On Windows, run `.\run.ps1 smoke`. The script prints `skeleton OK` when the password is set and
   the change reached the audit trail.

3. Open `https://localhost:8443/` in your browser. The browser warns about the certificate,
   because a local development certificate authority signed it. Accept the warning, or trust
   `.dev/ca.crt` as described in [Trust the development certificate](#trust-the-development-certificate).
   You see the **Sign in** page.

4. Sign in with the user name `admin` and the password from `.dev/admin_password`. Print it with
   `cat .dev/admin_password`, or `Get-Content .dev\admin_password` in PowerShell. You see the Home
   page with the heading **Welcome, admin**.

> [!NOTE]
> Without Git Bash or WSL on Windows, sign in with `admin` and the one-time secret instead. The
> web UI asks you to set a new password. Save that password to `.dev/admin_password`: the smoke
> test and the end-to-end tests sign in as `admin` with the password in that file.

Next steps:

- Run the tests: see [Run the tests](#run-the-tests).
- Learn what each service does: see the [architecture overview](architecture/README.md).
- Sign in through the mock Microsoft Entra ID tenant: see
  [Mock identity provider and fake Graph](#mock-identity-provider-and-fake-graph).

## Use the stack

`run.sh` and `run.ps1` take the same commands. Without a command they start the stack.

| Command | What it does |
|---|---|
| *(none)*, `up` or `start` | Checks the prerequisites, then builds, starts and waits until every container is healthy |
| `check` | Checks the prerequisites only |
| `smoke` | Signs in as `admin` through the gateway. On the first run it also sets the admin password |
| `e2e [args]` or `test [args]` | Runs the end-to-end tests in a container. The default is `tests/e2e` |
| `status` or `ps` | Shows the containers |
| `logs [service]` | Follows the logs of all services, or of one |
| `down` or `stop` | Stops and removes the containers. The data stays |
| `reset` | Deletes all data, the generated secrets and `.dev/`. It asks first |
| `help` | Prints the command list |

The stack serves these addresses:

- **Web UI:** `https://localhost:8443/`
- **API docs (Swagger UI):** `https://localhost:8443/api/v1/docs/`
- **Merged OpenAPI document:** `https://localhost:8443/api/v1/openapi.json`

On Windows, `.\run.ps1 smoke` needs `bash` from Git Bash or WSL, plus `curl` and `python3`.
The files in `.dev/` are git-ignored. Never commit them, and never paste their content anywhere.

### Trust the development certificate

The gateway certificate is signed by a local certificate authority, `.dev/ca.crt`. The `dev-init`
container creates it for this Compose stack only. Choose one way to trust it:

- Pass it to `curl`: `curl --cacert .dev/ca.crt https://localhost:8443/api/v1/openapi.json`.
- Import it into the macOS keychain or the Windows certificate store.
- Accept the browser warning.

A Kubernetes deployment does not use this certificate authority. It has its own certificate: see
[Deploy on Kubernetes](../admin/deploy-kubernetes.md).

### Sign in as a demo user

The UI end-to-end suite creates demo users and demo data. Run it once on a running stack, after
`./run.sh smoke` has saved the admin password. On Windows, run it from Git Bash or WSL:

```bash
bash scripts/e2e-ui.sh
```

It creates these users, each with a role on one folder:

| User | Role | Folder |
|---|---|---|
| `ledger-editor` | Team editor, through the `demo-ledger-editors` group | `acme/payments/ledger` |
| `ledger-reader` | Team reader | `acme/payments/ledger` |
| `ledger-subscriber` | Consumer | `acme/payments/ledger` |
| `acme-org-admin` | Org admin | `acme` |
| `acme-policy-manager` | Policy Manager | `acme` |
| `acme-steward` | Data steward | `acme` |
| `sessions-user` | Team reader | `acme/payments/ledger` |

Their passwords are in `ui/e2e/personas.ts`. The demo data, such as the `Orders` contract, the
`acme-baseline` rule set and the glossary terms, comes from `ui/e2e/demo-seed.ts`. Each run creates only what is
missing. Sign in as a demo user on the same **Sign in** page as `admin`.

## Run the tests

Run the Python unit tests. They need nothing but uv:

```bash
uv run pytest -m unit
```

| Command | What it runs |
|---|---|
| `uv run pytest -m unit` | Unit tests. They need nothing else |
| `uv run pytest -m integration` | Integration tests against real PostgreSQL and NATS containers (testcontainers). They need Docker |
| `bash scripts/e2e.sh [pytest args]` | End-to-end tests on a running stack. It starts or updates the stack first and never removes containers or volumes |
| `./run.sh e2e [pytest args]` | The same tests through the start script. It checks the prerequisites first and also runs the `performance` tests, so prefer `scripts/e2e.sh` on a laptop |
| `bash scripts/e2e-ui.sh [spec] [playwright args]` | UI end-to-end tests (Playwright) on a running stack, for example `bash scripts/e2e-ui.sh e2e/smoke.spec.ts -g axe` |
| `bash scripts/skeleton-smoke.sh` | The smoke test that `./run.sh smoke` runs |

On Windows, run the `bash` commands from Git Bash or WSL. `./run.sh test` is another name for
`./run.sh e2e`, not the unit tests. The UI unit tests are `pnpm --dir ui test` (see
[Develop the UI](#develop-the-ui)).

Tests marked `performance` check throughput and scale budgets. `scripts/ci.sh` and
`scripts/e2e.sh` skip them unless you set `DC_PERFORMANCE=1`. Docker on development hardware
usually cannot hold their budgets.

### Run the CI script

`scripts/ci.sh` is the single CI entry point. Any CI system runs exactly this script:

```bash
bash scripts/ci.sh
```

| Command | What it runs | When |
|---|---|---|
| `bash scripts/ci.sh` | Lock check, lint, format, types, import rules, unit and integration tests, the UI static checks | Every change. This default run is the fast one |
| `CI_E2E=1 bash scripts/ci.sh` | The default steps, then a cold stack (volumes removed) with the UI and API end-to-end tests | Before a larger merge |
| `CI_FULL=1 bash scripts/ci.sh` or `bash scripts/ci.sh --full` | The full gate | Before a release, not for every edit |

Two more switches turn steps off. `CI_INTEGRATION=0` skips the integration tests. `CI_UI=0`
skips the UI step and the UI end-to-end tests.

`CI_PART` runs one part of the gate, so a CI system can run the parts as parallel jobs. The
nightly end-to-end workflow does this. `CI_PART` also works with `CI_FULL=1`:

| `CI_PART` | What it runs |
|---|---|
| `all` (default) | The whole gate, in order |
| `checks` | Lock check, lint, format, types, import rules, unit and integration tests. Under the full gate, also coverage and the coverage floors |
| `ui` | The UI step |
| `ui-e2e` | A cold stack, then the UI end-to-end tests. `CI_UI_E2E_ARGS` goes to `scripts/e2e-ui.sh`, for example `--project=volume` or `--project=chromium --shard=1/4` |
| `py-e2e` | A cold stack, then the whole `tests/e2e` suite |
| `operation-coverage` | The operation coverage gate (full gate only), over the coverage data and test results of the other parts |

`tests/repo/test_ci_parts.py` checks that the parts together run every step of the gate.

The full gate runs every step with more checks:

- line and branch coverage, with a floor for each package;
- the timing-sensitive tests on their own, without coverage tracing;
- Vitest coverage with thresholds;
- every Playwright spec and project, and the whole `tests/e2e` suite with Schemathesis;
- the operation coverage gate (`scripts/operation_coverage.py --gate`).

The operation coverage gate checks four things for every API operation:

- a backend test reaches it;
- a backend test checks its authorization refusal;
- the generated role and operation matrix has a row for it;
- a UI screen calls it.

To exempt an operation, list it with a reason in
`tests/repo/operation_coverage_exemptions.json`.

The full gate needs Docker and port 8443, and it takes hours on a cold stack. It refuses
`CI_E2E=0`, `CI_INTEGRATION=0` and `CI_UI=0`. It writes its reports to `.coverage-data/` (Python
coverage data, `coverage.json`, `operation-coverage.json`) and to `ui/coverage/`. Both folders are
git-ignored.

The same steps run on GitHub as workflows: see [CI and GitHub](ci-and-github.md).

## Develop the UI

Install the UI dependencies once, then start the Vite dev server on `http://127.0.0.1:5173`:

```bash
pnpm --dir ui install --frozen-lockfile
pnpm --dir ui dev
```

The UI needs the Node version in `ui/.nvmrc` and the pnpm version that `packageManager` pins in
`ui/package.json`. The dev server forwards `/api` to the running stack on port 8443. It offers
local sign-in only (`ui/dev/config.json`).

- Open the dev server as `127.0.0.1`, never as `localhost`. Once the browser has seen HSTS from
  `https://localhost:8443`, it upgrades `http://localhost:5173` to HTTPS. The dev server does not
  serve HTTPS.
- Use Chrome or Firefox, or the gateway address. Safari refuses the session cookie on the
  plain-HTTP address.
- After a change under `ui/`, rebuild only the UI container: `docker compose up -d --build ui`.

Run the other UI scripts with `pnpm --dir ui <script>`:

| Script | What it does |
|---|---|
| `test` | Vitest unit tests |
| `test:coverage` | Vitest with coverage and the thresholds of `ui/vitest.config.ts` |
| `lint` | ESLint and Stylelint |
| `typecheck` | TypeScript, no output |
| `format` | Prettier check. It does not rewrite files |
| `build` | Production build |
| `gen:api` | Regenerates the API client `ui/src/api/schema.gen.ts` from `ui/openapi/openapi.json` |
| `gen:api:check` | Fails when the generated client is out of date |
| `ci:static` | `gen:api:check`, `format`, `lint`, `typecheck`, `test` and `build` in a row |

After a backend change that alters the API, regenerate the OpenAPI snapshot, then the client:

```bash
uv run python scripts/export_openapi.py
pnpm --dir ui gen:api
```

## Optional settings

| Variable | Default | Used for |
|---|---|---|
| `WAIT_TIMEOUT` | `300` | Seconds `run.sh` and `run.ps1` wait for the stack to become healthy |
| `E2E_WAIT_TIMEOUT` | `300` | The same for `scripts/e2e.sh` and `scripts/e2e-ui.sh` |
| `COMPOSE_PROJECT_NAME` | `contractum`, set by `name:` in `compose.yaml`, so the name of the checkout folder does not matter | Running a second copy side by side. Change port 8443 in `compose.yaml` too. Set it as an environment variable or with `-p`. The e2e runner follows it through `DC_E2E_COMPOSE_PROJECT` |
| `DC_E2E_DENIALS`, `DC_E2E_DENIAL_CONCURRENCY`, `DC_E2E_LOAD_*` | see `compose.test.yaml` | Sizes for the e2e load and denial tests |
| `DC_E2E_UID`, `DC_E2E_GID` | your user and group (`id -u`, `id -g`); 10001 when you run as root | The non-root user of the `e2e` and `ui-e2e` runners, so they can write `.dev` and `ui/test-results` on a Linux host. Set by `scripts/e2e-runner-env.sh` |
| `DC_DOCKER_GID` | the group that owns the Docker socket inside a container | Added to the `e2e` runner only, for the tests that stop and start containers. Set by `scripts/e2e-runner-env.sh` |
| `DC_PERFORMANCE` | unset | `1` runs the `performance` tests in `scripts/ci.sh` and `scripts/e2e.sh` |

A stack started before the project name was pinned runs under a project name taken from the
folder. The first `./run.sh` then starts a fresh stack, with new volumes, secrets and admin
password. Find the old project name with `docker compose ls`, then remove the old stack with
`docker compose -p <old-project> down -v`.

To use a real Entra tenant instead of the mock, see [Entra setup](../admin/entra-setup.md).

## Mock identity provider and fake Graph

The Compose stack ships a stand-in for Microsoft Entra ID. The stack, the end-to-end suites and the
**Sign in with Microsoft** button of the web UI work without a real tenant. The stand-in is for
development only. A real deployment uses none of the following and configures a real tenant
instead.

- **Mock issuer.** The `mock-oidc` container plays an Entra tenant. Its issuer is
  `https://localhost:8443/entra` and its tenant ID is `11111111-2222-4333-8444-555555555555`. The
  discovery document is at `https://localhost:8443/entra/.well-known/openid-configuration`.
- **Development router.** `gateway/dynamic/dev-mock-oidc.yml` routes `/entra/` to `mock-oidc`, so
  a browser can reach it. The file is marked `DEV ONLY`. No other gateway file names `mock-oidc`,
  and a repository test pins this. It strips no prefix, because the mock builds `iss`
  and every endpoint from the `Host` and `X-Forwarded-Proto` headers and the issuer ID in the path.
  Deleting the file removes the browser path and nothing else.
- **One Entra issuer entry.** `DC_AUTH_ISSUERS` has exactly one `kind: entra` entry, for the
  development tenant. Its `issuer` is the browser address `https://localhost:8443/entra`. Its
  `jwks_uri` stays the in-network `http://mock-oidc:8080/entra/jwks`. A second entry for the same
  tenant stops every service from starting, because the issuer registry refuses a duplicate
  tenant.
- **Personas.** `alice` is a member of the Data Eng group in the fake directory. `bob` has no
  groups. `carol` has Data Eng plus 250 generated groups, for the group overage case. `pipeline`
  is a service principal. Two personas give bad tokens on purpose: `alice-idtoken` (no `scp`) and
  `alice-wrong-aud`.
- **Persona tokens.** Get a token from inside the Compose network, for example from the e2e
  container or with `docker compose exec identity ...`. Send a form `POST` to
  `http://mock-oidc:8080/entra/token` with `grant_type=client_credentials`,
  `client_id=<persona>`, `client_secret=<anything>` and `scope=<persona>`. Send the headers
  `Host: localhost:8443` and `X-Forwarded-Proto: https` too. Without them, `iss` is
  `http://mock-oidc:8080/entra` and every service refuses the token. The mock picks the persona's
  claims by `scope`, so a request without it gets a token with no persona claims.
- **Web UI personas.** The public clients `ui-alice` and `ui-bob` carry the same claims as
  `alice` and `bob`, picked by `client_id`. So the browser's authorization code flow with PKCE
  yields a token that identity accepts. The Compose `ui` service sets
  `DC_UI_ENTRA_CLIENT_ID=ui-alice`, `DC_UI_ENTRA_AUTHORITY=https://localhost:8443/entra` and
  `DC_UI_ENTRA_PROTOCOL=oidc`. These values are public identifiers.
- **Sign-in again client.** The **Mail** tab asks an Entra admin to sign in again before a mail
  change. The mock puts an `scp` claim into the ID token of `ui-alice`, as it does into the access
  token. A real ID token never carries `scp`, and identity refuses such an ID token. So the browser
  cannot finish this second sign-in against the mock. The client `stepup-alice` has Alice's claims
  without `scp`. The e2e suite drives the mock's authorization code flow with it, using
  `prompt=login`, `max_age=0` and the nonce from identity. The mock then shows its sign-in form,
  echoes the nonce and adds `auth_time`.
- **Fake Graph.** Identity's real Microsoft Graph client talks to the Compose-only `fake-graph`
  service. It runs on the backend network only, with no published port. Its seed is
  `infra/fake-graph/directory.json`. Tests change it with `POST http://fake-graph:8080/_fake/principals/{oid}`
  and `POST /_fake/groups/{id}`, and restore the seed with `POST /_fake/reset`. Always reset
  afterwards, because every e2e test shares the state. Identity caches directory answers for 60
  seconds, so it sees a disabled or reset principal after up to a minute.
- **Fake Graph mail.** The same service stands in for sending mail through Graph. It accepts a
  second app, the mail app, with its own client ID and a generated secret. The secret is the
  `mail_graph_client_secret` file, given only to `fake-graph` and the e2e runner. Each app gets its
  own token, and each app's token is refused by the other app's routes. The routes are:
  - `POST /v1.0/users/{mailbox}/sendMail` answers 202 and records the message.
  - `GET /_fake/mail/sent` lists the recorded messages, with the `saveToSentItems` flag.
  - `POST /_fake/mail/mode` with `{"mode": "..."}` sets how the next sends answer: `ok`, `429`
    (once, with `Retry-After: 1`), `403`, `401-once` or `500`.
  - `POST /_fake/reset` clears the recorded messages and the mode.

  The `mail` service reaches the fake through `DC_MAIL_GRAPH_BASE_URL` and
  `DC_MAIL_GRAPH_TOKEN_URL_TEMPLATE`.

The mock reads `infra/mock-oidc/config.json` once at start. After you edit it, restart the mock:

```bash
docker compose restart mock-oidc
```

`docker compose up -d` does not restart the container for a changed bind mount.

## Mail catcher and webhook sink

The `mail` service sends notices to `mailpit`, a Compose-only mail catcher. Subscriber card
webhooks go to `webhook-sink`, a Compose-only receiver that can be told to fail the next
deliveries. Both run on the backend network only, with no published port and no gateway route.
From the e2e container they are `http://mailpit:8025` and `http://webhook-sink:8080`. After any
manual use, reset them: `DELETE /api/v1/messages` on Mailpit, `POST /_sink/reset` on the sink.

Notices are asynchronous, so they arrive a moment after the lifecycle call. Each change writes an
event in the same transaction, NATS carries it to the contracts consumer, and the delivery worker
sends the notice.

An admin can save their own mail setup in the platform settings. The stack supports that with a
mail key pair that `dev-init` creates once. The public key goes to `identity`, which seals the
saved SMTP password with it. The private key goes to `mail`, which opens the password for each
send. No other service gets either half. The `mail` container also trusts the development
certificate authority, so it can verify the TLS certificate of the server a saved setup names.

The test overlay `compose.test.yaml` adds a second catcher, `mailpit-auth`. It accepts mail on
port 2525 only after STARTTLS and only for one login. Its certificate names `mailpit-auth` and is
signed by the development certificate authority. A wrong password gets a real SMTP 535 answer.
The mail journeys in the e2e container save a setup for this server, send through it and read the
result at `http://mailpit-auth:8025`. The login password is in the e2e secrets as
`mailpit_auth_password`. Like `mailpit`, this server has no published port and no gateway route.

## Logs, health and secrets

- `docker compose ps` shows every container and its health. `docker compose logs -f <service>`
  follows one service. The services log JSON, and secret values such as `Authorization` are
  scrubbed.
- Each service answers `/healthz` (alive) and `/readyz` (its database is reachable) inside the
  Compose network only. The gateway never routes them.
- The secrets live in the `dev-secrets` volume, one folder for each consumer. Each folder is
  mounted read-only at `/run/secrets` in its consumer only. Only `.dev/ca.crt`,
  `.dev/bootstrap_admin_secret` and, after the smoke test, `.dev/admin_password` reach the host.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `run.sh` stops before starting | It prints what is missing, for example Docker not running, Compose older than 2.21 or port 8443 busy |
| A container stays "starting" or "unhealthy" | Run `docker compose ps`, then `docker compose logs <service>` |
| A `*-migrate` job failed | Run `docker compose logs <service>-migrate`. The service does not start until its migration succeeds |
| `dev-init` failed with "CA state inconsistent" | One of the certificate authority files is missing. Reset with `./run.sh reset` |
| Browser or `curl` TLS error | Trust `.dev/ca.crt`, or use `curl --cacert .dev/ca.crt` |
| Admin sign-in fails after a reset | The reset generated new secrets, so the old `.dev/admin_password` no longer works. `./run.sh smoke` sets a new password with the new `.dev/bootstrap_admin_secret` |
| Every request answers a 404 problem | The gateway does not route the path. It routes only `/api/v1/<module>/...`, `/api/v1/glossary/...` (to contracts), the docs paths and the web UI |
| 502 or 503 problem from the gateway | The target service is down or not healthy yet. Run `docker compose ps` and `docker compose logs <service>` |
| 429 `too-many-requests` | The gateway's rate limit for each client address: 50 requests per second on the API, 5 per second on `/api/v1/identity/auth/` and 300 per second for web UI files. Slow down |
| 413 `payload-too-large` | The body is over 2 MiB at the gateway, or over the service's own document limit (`DC_MAX_DOCUMENT_BYTES`, 1 MiB by default in contracts and validation) |
| `/api/v1/openapi.json` answers 503 | Run `docker compose logs api-docs`. A merge collision names both services. Rename the model in one service |
| The API docs miss a change | `api-docs` merges the documents once at start. Run `docker compose restart api-docs` |
| Publish answers 503 `validation-unavailable` | Run `docker compose logs validation` and look for `rule_worker_not_ready` and OOM kills. Then run `docker compose logs contracts` and look for `validation_unreachable`, `validation_bad_status`, `validation_bad_answer` or `validation_hash_mismatch` |
| An audit event never appears | Check that NATS is healthy, then look for `outbox_relay_publish_failed` in the logs of the service that made the change. Its `outbox` table shows unsent rows (`published_at` empty, `attempts` counting up). A message the audit service could not store lands in `audit_dead_letter` in the audit database |
| Access events are missing | Expected while NATS has trouble. Look for `access_events_dropped` in the contracts logs |
| NATS permission errors after editing `infra/nats/nats.conf.tmpl` | Run `docker compose up -d` again: `dev-init` renders `nats.conf` again. A stream change other than the `ACCESS` limits needs a reset: see [Reset and tear down](#reset-and-tear-down) |
| Audit query answers 503 | `identity` is down or overloaded. The query refuses rather than show unfiltered rows |
| Notices (email, webhook) do not arrive | They are asynchronous: outbox, NATS, the `contracts-notices` consumer, then the delivery worker. Check Mailpit and the webhook sink from the backend network |

## Reset and tear down

Stop the stack and keep the data:

```bash
./run.sh down
```

`docker compose down --remove-orphans` does the same.

Delete everything and start over:

```bash
./run.sh reset
```

It asks for confirmation, then deletes the containers, the `dev-secrets`, `pgdata` and `natsdata`
volumes, and `.dev/`. The next `./run.sh` generates every secret again, including a new one-time
admin secret. Then run `./run.sh smoke` to set the admin password again. The end-to-end tests also
set it on their own after a reset.

The reset also deletes the development certificate authority, the demo users and the demo data.
If you imported `.dev/ca.crt` into your system, import the new one. Run `bash scripts/e2e-ui.sh`
again to create the demo users.
