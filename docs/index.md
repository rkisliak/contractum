# Contractum

Contractum is a central service where data-engineering teams write, version and publish ODCS data
contracts in a folder tree: Root, then Organization, Project and Team. These docs are for the
people who use it, run it and develop it.

- Policy Managers write reusable, versioned validation rules. A contract that breaks a mandatory
  rule for its place in the tree cannot be published.
- Engineers and pipelines fetch the exact version they need: the Latest, an older one, or the
  upcoming Preview. They use the web UI, the HTTPS API, or the Python SDK and CLI.
- Subscribers hear about contract changes by webhook or email.
- A business glossary keeps agreed business terms in the folder tree. A second person with the
  `data_steward` role, or a Global admin, approves every term version, and each version stays at a
  stable address. See
  [the glossary in the UI guide](user/ui-guide.md#glossary).
- Every change and every access refusal is audited, and so is each read of a contract document.

## Where to start

- **[Users](user/getting-started.md)** sign in, find contracts, fetch versions and test their data
  against them. They can also [test a live table](user/live-sources.md) where it lives, and
  [subscribe](user/subscriptions.md) to hear when a contract changes.
- **[Administrators](admin/deploy-kubernetes.md)** deploy Contractum with the Helm chart, set up
  sign-in and keep it running. They set up [outgoing mail](admin/outgoing-mail.md) in the web app,
  through an SMTP server or Microsoft Graph.
- **[Developers](dev/local-stack.md)** run the stack locally, change the code and work with the CI.

## Try it locally

On a machine with Docker, run `./run.sh` (on Windows, `.\run.ps1`) from the repository root. It
starts the whole platform with Docker Compose. [Local stack](dev/local-stack.md) walks you through
the first start and the first sign-in.

## Security

[Security](security.md) explains how Contractum is protected and how every change is checked.

## Reference

- [CLI reference](user/reference/cli.md): every `contractum` command and option.
- [SDK API reference](user/reference/sdk-api.md): the public Python API of the `contractum` package.
- [HTTP API reference](user/reference/http-api.md): every API operation and the permission it checks.

## How you reach Contractum

Every request goes through one gateway. It serves the web UI to browsers and sends API calls to
the service that owns them.

![How you reach Contractum: people, the CLI and pipelines reach the Traefik gateway, which serves the web UI and routes API calls to identity, contracts, validation and audit, which keep one PostgreSQL database each and send their events through NATS to the audit service; contracts sends notice email through the internal mail service](images/diagrams/index-1.png)
