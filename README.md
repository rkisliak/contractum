<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/readme-header-dark.svg"><img src="docs/images/readme-header-light.svg" alt="Contractum: data contract governance. Author, version and publish data contracts that pass every governance rule." width="480"></picture></p>

<!-- markdownlint-disable-file MD041 -->

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-evaluation%20%26%20noncommercial-lightgrey" alt="License: evaluation and noncommercial"></a>
  <a href="https://bitol-io.github.io/open-data-contract-standard/"><img src="https://img.shields.io/badge/ODCS-v3.2.0-6A5ACD" alt="ODCS v3.2.0"></a>
</p>

<p align="center">
  <a href="https://github.com/rkisliak/contractum/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://github.com/rkisliak/contractum/actions/workflows/ci.yml/badge.svg?branch=main" alt="Continuous Integration"></a>
  <a href="https://github.com/rkisliak/contractum/actions/workflows/security.yml?query=branch%3Amain"><img src="https://github.com/rkisliak/contractum/actions/workflows/security.yml/badge.svg?branch=main" alt="Security"></a>
  <a href="https://github.com/rkisliak/contractum/actions/workflows/sdk.yml?query=branch%3Amain"><img src="https://github.com/rkisliak/contractum/actions/workflows/sdk.yml/badge.svg?branch=main" alt="SDK"></a>
  <a href="https://github.com/rkisliak/contractum/actions/workflows/docs.yml?query=branch%3Amain"><img src="https://github.com/rkisliak/contractum/actions/workflows/docs.yml/badge.svg?branch=main" alt="Documentation"></a>
  <a href="https://github.com/rkisliak/contractum/actions/workflows/e2e-nightly.yml?query=branch%3Amain"><img src="https://github.com/rkisliak/contractum/actions/workflows/e2e-nightly.yml/badge.svg?branch=main" alt="E2E Nightly"></a>
  <a href="https://github.com/rkisliak/contractum/actions/workflows/dast-nightly.yml?query=branch%3Amain"><img src="https://github.com/rkisliak/contractum/actions/workflows/dast-nightly.yml/badge.svg?branch=main" alt="DAST Nightly"></a>
  <a href="https://github.com/rkisliak/contractum/actions/workflows/docs-links-weekly.yml?query=branch%3Amain"><img src="https://github.com/rkisliak/contractum/actions/workflows/docs-links-weekly.yml/badge.svg?branch=main" alt="Docs Links Weekly"></a>
</p>

Contractum is one central place where data-engineering teams write, version and publish
**ODCS data contracts**. Contracts live in a folder tree: Root, then Organization, Project and Team.

- **Policy Managers** write reusable, versioned rules. A contract that breaks a mandatory rule for its
  folder cannot be published.
- **Data engineers and pipelines** fetch the exact version they need: the Latest, an older one, or the
  upcoming Preview. They use the web UI, the HTTPS API, or the `contractum` Python SDK and CLI, which
  also tests your own data against a contract.
- **Subscribers** hear about contract changes by webhook or email. Administrators set up outgoing
  mail in the web app, through an SMTP server or Microsoft Graph.
- **A business glossary** keeps agreed business terms, with their meaning and technical spec, in the
  folder tree. A second person with the `data_steward` role, or a Global admin, approves every term
  version, and each version stays at a stable address. See [the glossary in the UI guide](docs/user/ui-guide.md#glossary).
- **Every change and every access refusal** is audited, and so is each read of a contract document.

Sign-in works with Microsoft Entra ID or local accounts. Each person sees only the folders, contracts
and actions their roles allow.

<table>
<tr>
<td width="50%"><a href="docs/images/ui/glossary-term.png"><img src="docs/images/ui/glossary-term.png" width="100%" alt="A glossary term: its meaning, synonyms, technical spec, classification, owner and the ODCS column it gives a contract"></a></td>
<td width="50%"><a href="docs/images/ui/glossary-review.png"><img src="docs/images/ui/glossary-review.png" width="100%" alt="The review of a proposed term change: the changed field, the Breaking change mark and the Reject and Approve buttons"></a></td>
</tr>
<tr>
<td valign="top"><b>Business glossary.</b> One agreed meaning, type and classification for each business term, ready to bind to a contract column.</td>
<td valign="top"><b>Term review.</b> A second person approves every change, and sees when it breaks the contracts that use the term.</td>
</tr>
<tr>
<td width="50%"><a href="docs/images/ui/draft-editor.png"><img src="docs/images/ui/draft-editor.png" width="100%" alt="The draft editor: the contract document, the Save draft, Validate draft, Publish and Compare with Latest buttons, and the validation findings"></a></td>
<td width="50%"><a href="docs/images/ui/contract-versions.png"><img src="docs/images/ui/contract-versions.png" width="100%" alt="A contract's versions with their lifecycle state (Preview and Latest) and how to fetch each one"></a></td>
</tr>
<tr>
<td valign="top"><b>Draft editor.</b> Write the contract in YAML or JSON, check it against every rule set for its folder, compare it with the Latest, and publish.</td>
<td valign="top"><b>Versions.</b> Every version with its lifecycle state and how to fetch it.</td>
</tr>
<tr>
<td width="50%"><a href="docs/images/ui/rule-set-editor.png"><img src="docs/images/ui/rule-set-editor.png" width="100%" alt="The rule set editor with a rule's JSONPath target and CEL condition"></a></td>
<td width="50%"><a href="docs/images/ui/audit.png"><img src="docs/images/ui/audit.png" width="100%" alt="The audit log with filters and one row per event"></a></td>
</tr>
<tr>
<td valign="top"><b>Rule sets.</b> Declarative rules: a JSONPath target and a CEL condition, with a dry run before you publish.</td>
<td valign="top"><b>Audit log.</b> Every change, contract read and access refusal, filtered by time, person, category and object.</td>
</tr>
</table>

## Pick your path

### Users and Policy Managers

- [Getting started](docs/user/getting-started.md): sign in, find a contract, fetch a version.
- [SDK and CLI](docs/user/sdk-cli.md): fetch contracts and test your data from the command line, Python,
  pytest or CI.
- [Test a live table](docs/user/live-sources.md): check a PostgreSQL, SQL Server, Snowflake or
  Databricks table against a contract where it lives.
- [Subscriptions](docs/user/subscriptions.md): subscriber cards that tell your team before a contract
  it uses changes.
- [API guide](docs/user/api-guide.md): sign-in, URLs, errors, paging and versions for direct API calls.
- [Writing rules](docs/user/writing-rules.md): rule sets for Policy Managers.
- [UI guide](docs/user/ui-guide.md): a tour of the web UI screens by role, the business glossary
  included.

### Administrators

- [Deploy on Kubernetes](docs/admin/deploy-kubernetes.md): the Helm chart, the supported way to run
  Contractum.
- [First run](docs/admin/first-run.md): the first admin sign-in and the first access grants.
- [Entra setup](docs/admin/entra-setup.md): connect a Microsoft Entra ID tenant.
- [Upgrade and backup](docs/admin/upgrade-backup.md): back up, upgrade, roll back, restore and
  uninstall a release.
- [Troubleshooting](docs/admin/troubleshooting.md): symptoms, checks and fixes for common problems.
- [Settings](docs/admin/settings.md): the platform settings a Global admin changes without a
  redeploy.
- [Outgoing mail](docs/admin/outgoing-mail.md): send mail through SMTP or Microsoft Graph, and keep it
  safe.
- [Security](docs/security.md): how Contractum is protected and the checks every change goes
  through (CodeQL, Dependabot, Trivy, gitleaks, OWASP ZAP).

### Developers

- [Local stack](docs/dev/local-stack.md): run, test and reset the platform on Docker Compose.
- [Architecture guide](docs/dev/architecture/README.md): how the system works, with diagrams.
- [CI and GitHub](docs/dev/ci-and-github.md): the workflows and the repository settings.
- [API design decisions](docs/dev/api-design-decisions.md): the conventions every route follows.
- [Contributing](CONTRIBUTING.md): how changes are made and checked. Everyone follows the
  [Code of Conduct](CODE_OF_CONDUCT.md).
- [Accessibility](ACCESSIBILITY.md): what the UI is tested for and how to report a barrier.

## Try it locally

You need Docker with Compose v2 (2.21 or newer) and port 8443 free. Docker should have 6 GiB of memory
or more. No environment variables are needed.

```bash
./run.sh          # Windows PowerShell: .\run.ps1
```

`run.sh` checks these prerequisites, then builds and starts the whole platform with Docker Compose and
waits until every container is healthy. On the first start a one-shot container generates every secret,
the signing keys and a development TLS certificate into `.dev/`. When the stack is up:

- Web UI: `https://localhost:8443/`
- API docs (Swagger UI): `https://localhost:8443/api/v1/docs/`
- TLS: `.dev/ca.crt` is the local development CA that `run.sh` creates for this Compose stack only.
  Trust it with `curl --cacert .dev/ca.crt`, import it into the macOS keychain or the Windows
  certificate store, or accept the browser warning. A Kubernetes deployment does not use it: it has
  its own certificate, see [Deploy on Kubernetes](docs/admin/deploy-kubernetes.md).
- Admin sign-in: user `admin`, with the first-time password in `.dev/bootstrap_admin_secret`. You must
  change it at the first sign-in. `./run.sh smoke` does that for you and saves the new password to
  `.dev/admin_password`.

Other commands: `./run.sh check`, `status`, `logs [service]`, `e2e`, `down` (keeps the data) and
`reset` (deletes all data and generated secrets, after asking). The Compose stack is for a local trial,
development and tests. It also runs local stand-ins for Entra ID, Microsoft Graph, a mail relay and a
webhook receiver. See [Local stack](docs/dev/local-stack.md).

> [!NOTE]
> Production runs on Kubernetes with the Helm chart in `deploy/helm/contractum`. Follow
> [Deploy on Kubernetes](docs/admin/deploy-kubernetes.md).

## How it fits together

- A **gateway** (Traefik) is the only entry point. It terminates TLS and routes `/api/v1/<module>/` to
  a service and `/` to the web UI. It does no authentication, so another gateway can replace it.
- Five **services** hold the business logic. The first four each have their own PostgreSQL
  database:
  - `identity`: sign-in, folders, users, groups, role grants, tokens and every access decision;
  - `contracts`: contracts, drafts, versions, templates and subscribers;
  - `validation`: rule sets and the publish verdict;
  - `audit`: the event store and the audit query;
  - `mail`: an internal service, without a database, that sends notice emails.
- Services send audit events through **NATS JetStream**. Each write saves its event in the same database
  transaction, so no change goes unrecorded.
- The **web UI** (a static React app) and the **API docs** (one merged OpenAPI document with Swagger UI)
  also sit behind the gateway. The UI calls the same public API as everyone else.

The [architecture guide](docs/dev/architecture/README.md) explains each part with diagrams.

## Repo layout

Each service, the web UI, the shared libraries, the SDK in `clients/python/` and the Helm chart in
`deploy/helm/` have their own top-level folder.
[Where is each part in the repository?](docs/dev/architecture/01-system-overview.md#where-is-each-part-in-the-repository)
maps every folder.

## License

The Contractum server is free to install, run and test for up to 90 days, and free for
personal, educational and research use that is not commercial. Production and other commercial use
need a commercial license. See [LICENSE](LICENSE) for the full terms and for how to get a commercial
license. Third-party components keep their own licenses
([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).

The Python SDK and CLI in `clients/python/` are licensed separately under the Apache License 2.0
([clients/python/LICENSE](clients/python/LICENSE)).
