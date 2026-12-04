# Contractum Helm chart

This chart installs the Contractum platform on Kubernetes, for operators. It deploys:

- the identity, contracts, validation, audit and mail services;
- the web UI and the API docs;
- the Traefik gateway with its problem responder;
- a migration Job per install or upgrade, and NetworkPolicies;
- optionally, a bundled PostgreSQL, NATS and Mailpit for evaluation.

[Deploy Contractum on Kubernetes](../../../docs/admin/deploy-kubernetes.md) is the full guide. It
covers prerequisites, Secrets, configuration, ingress, Entra, security, scaling and a local kind
trial.

## Install

Create the Secrets, then install a released chart. Run the first command from a checkout of the
repository, or create the Secrets with your secret manager instead:

```bash
IMAGE=ghcr.io/rkisliak/contractum/identity:1.5.0 bash deploy/helm/contractum/scripts/create-secrets.sh
helm install dc oci://ghcr.io/rkisliak/charts/contractum --version 1.5.0 -n contractum -f my-values.yaml
```

The example pins release `1.5.0`. Every release is listed on the
[GitHub Releases page](https://github.com/rkisliak/contractum/releases). The install notes print
how to open the gateway and read the one-time admin secret. The next steps are in
[First run](../../../docs/admin/first-run.md).

## Glossary values

Release 1.5.0 adds the business glossary. The gateway then routes `/api/v1/glossary/` to the
contracts service, and the `contracts` database needs the `pg_trgm` extension.

- `contracts.glossaryDetect.enabled` and `contracts.glossaryDetect.intervalSeconds`: the job that
  finds candidate terms in published contracts.

Before you upgrade, read
[Upgrade to 1.5.0](../../../docs/admin/upgrade-backup.md#upgrade-to-150-business-glossary).

## Mail values

Release 1.3.0 added every value in this list except `mailpit.enabled`. Before you upgrade a release
installed with an older chart, run `scripts/add-mail-keys.sh` (see
[Upgrade](../../../docs/admin/upgrade-backup.md#add-the-mail-key-pair-to-an-existing-release)).

- `smtp.managedByHelm`, `smtp.allowedHosts`, `smtp.allowedPorts`: what an administrator may save
  in the Mail tab. Only Helm changes them.
- `mail.configMaxStaleS`: how long the mail service sends with a setup it cannot refresh.
- `mail.graph.baseUrl`, `mail.graph.tokenUrlTemplate`: the Microsoft Graph addresses.
- `mail.secretKeys.check`: makes a real install or upgrade stop when a mail key is missing.
- `mailpit.enabled`: all mail goes only to Mailpit (evaluation).

The mail key pair is not a value. The public key is `mail_secret_public_key.pem` in the identity
Secret, and the private key is `mail_secret_private_<kid>.pem` in the mail Secret.

## What is in this folder

- `values.yaml`: every option, commented.
- `scripts/create-secrets.sh`: creates every Secret the chart expects, with fresh random values.
  It never overwrites a Secret that already exists.
- `scripts/add-mail-keys.sh`: adds the mail key pair to a release that has none. It never
  overwrites a key.
- `files/`: copies of the gateway configuration and the problem responder from `gateway/`, and of
  the Postgres init script from `infra/postgres/init/`. `tests/repo/test_helm_chart_sync.py` fails
  when a copy differs from its source.
- `templates/`: the Kubernetes resources.
