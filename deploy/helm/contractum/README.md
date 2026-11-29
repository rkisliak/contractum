# contractum Helm chart

Installs the Contractum platform on Kubernetes: the identity, contracts, validation, audit and
mail services, the web UI, the API docs, the Traefik gateway with its problem responder, a
migration Job per install or upgrade, NetworkPolicies, and optionally a bundled PostgreSQL, NATS
and Mailpit for evaluation.

Full guide: [docs/admin/deploy-kubernetes.md](../../../docs/admin/deploy-kubernetes.md)
(prerequisites, Secrets, configuration, ingress, Entra, security, scaling, and a local kind trial).

## Install

Run these from `deploy/helm/contractum`:

```bash
bash scripts/create-secrets.sh                    # or create the Secrets with your secret manager
helm install dc . -n contractum -f my-values.yaml
```

The install notes print how to open the gateway and read the one-time admin secret.

## Mail values

Release 1.3.0 adds every value below except `mailpit.enabled`. Before you upgrade a release
installed with an older chart, run `scripts/add-mail-keys.sh` (see
[Upgrade](../../../docs/admin/upgrade-backup.md#add-the-mail-key-pair-to-an-existing-release)).

- `smtp.managedByHelm`, `smtp.allowedHosts`, `smtp.allowedPorts`: what an administrator may save
  in the Mail tab. Only Helm changes them.
- `mail.configMaxStaleS`: how long the mail service sends with a setup it cannot refresh.
- `mail.graph.baseUrl`, `mail.graph.tokenUrlTemplate`: the Microsoft Graph addresses.
- `mail.secretKeys.check`: makes a real install or upgrade stop when a mail key is missing.
- `mailpit.enabled`: all mail goes only to Mailpit (evaluation).

The mail key pair is not a value: the public key is `mail_secret_public_key.pem` in the identity
Secret and the private key is `mail_secret_private_<kid>.pem` in the mail Secret.

## What is in this folder

- `values.yaml`: every option, commented.
- `scripts/create-secrets.sh`: creates every Secret the chart expects, with fresh random values.
  It never overwrites a Secret that already exists.
- `scripts/add-mail-keys.sh`: adds the mail key pair to a release that has none. It never
  overwrites a key.
- `files/`: copies of the compose gateway configuration, the problem responder and the Postgres
  init script. `tests/repo/test_helm_chart_sync.py` fails when a copy differs from its source.
- `templates/`: the Kubernetes resources.
