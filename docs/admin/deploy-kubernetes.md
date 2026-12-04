# Deploy Contractum on Kubernetes

This guide is for operators who install Contractum with its Helm chart. The chart runs on any
Kubernetes cluster, for example AKS, EKS, GKE, OpenShift or an on-premises cluster.

The examples pin release `1.5.0`. Every release is listed on the
[GitHub Releases page](https://github.com/rkisliak/contractum/releases).

- To try the chart on your own machine first, see
  [Try it on a local cluster (kind)](#try-it-on-a-local-cluster-kind).
- To run the docker compose stack for development and tests, see
  [the local stack guide](../dev/local-stack.md). Compose is not a production deployment.

The install itself and the first sign-in are in [First run](first-run.md). Later releases are in
[Upgrade, roll back, back up and restore](upgrade-backup.md).

## What gets deployed

| Component | Kind | Notes |
|-----------|------|-------|
| `identity`, `contracts`, `validation`, `audit` | Deployment + Service | Python services, each with its own database. Port 8000. |
| `mail` | Deployment + Service | Sends email through your SMTP server or a Microsoft Graph mailbox. Port 8000. The only pod that mounts the mail private key. |
| `ui` | Deployment + Service | The web app (static files on unprivileged nginx). Port 8080. |
| `api-docs` | Deployment + Service | The merged OpenAPI document and Swagger UI at `/api/v1/docs/`. Port 8080. |
| `gateway` | Deployment + Service | Traefik with the routes, limits and security headers. Optional (see [Gateway and ingress](#gateway-and-ingress)). |
| `problem-responder` | Deployment + Service | The error pages the gateway answers with. Runs with the gateway. |
| `migrate-r<revision>` | Job | Runs the database migrations once per install or upgrade. |
| `postgres`, `nats` | StatefulSet | Optional bundled backing services, for evaluation only. Use managed ones in production. |
| `mailpit` | Deployment | Optional mail catcher, for evaluation only. It never delivers mail. |
| NetworkPolicies | | Only the gateway is reachable from outside the namespace. |

The services find each other by fixed names, such as `identity`, `contracts`, `postgres` and
`nats`. Install **one release per namespace**.

## Prerequisites

- Kubernetes 1.28 or newer, `kubectl`, and Helm 3.8 or newer (for charts from an OCI registry).
- Access to the release images on `ghcr.io/rkisliak`, or a registry of your own that the cluster
  can pull from (see [Images](#images)).
- **PostgreSQL 18** with the `ltree` and `pg_trgm` extensions, or the bundled one for evaluation.
  A managed server must allow both extensions (see [Managed PostgreSQL](#managed-postgresql)).
- **NATS 2.15 with JetStream** and persistent storage, or the bundled one.
- An SMTP server or a Microsoft Graph mailbox for email. [Outgoing mail](outgoing-mail.md) helps
  you choose.
- A TLS certificate for the public host name, for example from cert-manager.
- Optional: a Microsoft Entra tenant for single sign-on (see
  [Microsoft Entra sign-in](#microsoft-entra-sign-in)).
- A CNI plugin that enforces NetworkPolicies (most do). Without one, the cluster ignores the
  policies. In that case, set `global.trustedProxies` to your ingress address range instead of
  `*` (see [Security notes](#security-notes)).
- A checkout of the repository if you use the secret script or build images yourself.

## Try it on a local cluster (kind)

Use this for evaluation only, on Docker Desktop Kubernetes, kind or minikube. You need a checkout
of the repository and Docker.

1. Build the images from the repository root. The images are tagged `contractum/<component>:dev`.

   ```bash
   docker compose build
   ```

2. Make the images visible to the cluster:
   - Docker Desktop with the kubeadm provisioner: nothing to do.
   - kind, including Docker Desktop's kind provisioner: import each image into every node.

     ```bash
     for img in identity contracts validation audit mail ui api-docs; do
       for node in $(kind get nodes 2>/dev/null || docker ps --format '{{.Names}}' --filter name=desktop-); do
         docker save contractum/$img:dev | docker exec -i "$node" ctr -n k8s.io images import -
       done
     done
     ```

3. Create the Secrets. From `deploy/helm/contractum`, run:

   ```bash
   NAMESPACE=contractum bash scripts/create-secrets.sh
   ```

4. Install the release from the same folder. The `--set` values point the chart at the local
   images and turn on the Mailpit mail catcher:

   ```bash
   helm install dc . -n contractum --set mailpit.enabled=true --set gateway.service.port=8443 \
     --set global.imageRegistry= --set global.imageTag=dev
   ```

5. Open `https://localhost:8443/`. Docker Desktop publishes LoadBalancer services on localhost.
   Elsewhere, run `kubectl -n contractum port-forward service/gateway 8443:8443`.
6. Sign in as `admin` with the bootstrap secret. [First run](first-run.md) shows how to read it.

Without your own certificate, the gateway uses a self-signed certificate for `localhost`, so the
browser warns once.

## Images

Install a released chart straight from the registry. Its default image tag is its own version:

```bash
helm install dc oci://ghcr.io/rkisliak/charts/contractum --version 1.5.0 \
  -n contractum -f values-prod.yaml
```

Each release `vX.Y.Z` publishes the seven platform images and the chart to GitHub Container
Registry, all with the same version:

- the images `ghcr.io/rkisliak/contractum/<component>:X.Y.Z`, where `<component>` is `identity`,
  `contracts`, `validation`, `audit`, `mail`, `api-docs` or `ui`;
- the chart `oci://ghcr.io/rkisliak/charts/contractum`, version `X.Y.Z`.

A release candidate `vX.Y.Z-rc.N` publishes the same set with the version `X.Y.Z-rc.N`, for a
test installation.

### Image digests and versions

A published chart pins every platform image to the digest that was tested. Each image reference is
`<tag>@<digest>`, with the digests in `global.imageDigests`. So the cluster runs exactly the images
that passed the release's end-to-end and security tests. A stable release adds its tag to those
same images; it does not rebuild them.

The chart in a source checkout has placeholder versions. Its default image tag is `dev`, the tag of
images you build locally, and it pins no digests. To install a released version from a checkout,
set `global.imageTag`, for example `--set global.imageTag=1.5.0`.

An explicit `global.imageTag` always renders the tag alone, without a digest. That way your tag is
never paired with the digest of another build. The tag is also the version the platform reports.
Every resource carries the label `app.kubernetes.io/version` with the chart's app version.

### Verify the release artifacts

Every image and the chart archive carry SLSA build provenance, and every image carries an SBOM.
Check them with the GitHub CLI before you use them:

```bash
gh attestation verify oci://ghcr.io/rkisliak/contractum/identity:1.5.0 --repo rkisliak/contractum
gh release download v1.5.0 --repo rkisliak/contractum --pattern 'contractum-*.tgz'
gh attestation verify contractum-1.5.0.tgz --repo rkisliak/contractum
```

### Run from your own registry

Mirror the release images by digest, then set `global.imageRegistry` to your registry. The image
names below it stay `contractum/<component>:<tag>`.

```bash
docker buildx imagetools create --tag myregistry.azurecr.io/contractum/identity:1.5.0 \
  ghcr.io/rkisliak/contractum/identity@sha256:<digest>
```

`docker buildx imagetools create` keeps the digest that the chart pins. A copy tool can change
the digest, for example a rebuild or a tool that rewrites the manifest. The chart then points at a
digest your registry does not hold. In that case, set `global.imageTag` to your tag, which renders
the tag alone.

### Build and push the images yourself

Run this from the repository root. Set `REG` to your registry and `TAG` to your version:

```bash
REG=myregistry.azurecr.io TAG=1.5.0
ARGS="--build-arg GIT_SHA=$(git rev-parse --short=12 HEAD) \
  --build-arg BUILD_TIME=$(git log -1 --format=%cI HEAD)"
for svc in identity contracts validation audit mail; do
  docker build -f infra/docker/service.Dockerfile --build-arg PACKAGE=dc-$svc $ARGS \
    -t $REG/contractum/$svc:$TAG .
done
docker build -f infra/docker/api-docs.Dockerfile $ARGS -t $REG/contractum/api-docs:$TAG .
docker build -f infra/docker/ui.Dockerfile --target runtime $ARGS -t $REG/contractum/ui:$TAG ui
for img in identity contracts validation audit mail api-docs ui; do docker push $REG/contractum/$img:$TAG; done
```

Pass the same `GIT_SHA` and `BUILD_TIME` to every image. The images carry them as OCI labels. The
web app's **Versions** dialog and the `/version` routes show the commit and build time; without
them, a build reports `dev`. The images hold no version: the chart gives every container the
version it reports, which is `global.imageTag` or else the chart's app version.

Package the chart with the same version:

```bash
helm package deploy/helm/contractum --version $TAG --app-version $TAG
```

Set `global.imageRegistry` and `global.imageTag` to match. If the registry needs credentials,
create a pull Secret and list it in `global.imagePullSecrets`.

## Database and event bus

### Managed PostgreSQL

Set `postgres.bundled: false`. Then create one database and one login role per service, the
`ltree` extension in the `identity` database and the `pg_trgm` extension in the `contracts`
database. Use the passwords you put into the Secrets (see [Secrets](#secrets)):

```sql
CREATE ROLE identity   LOGIN PASSWORD '<identity db_password>';   CREATE DATABASE identity   OWNER identity;
CREATE ROLE contracts  LOGIN PASSWORD '<contracts db_password>';  CREATE DATABASE contracts  OWNER contracts;
CREATE ROLE validation LOGIN PASSWORD '<validation db_password>'; CREATE DATABASE validation OWNER validation;
CREATE ROLE audit      LOGIN PASSWORD '<audit db_password>';      CREATE DATABASE audit      OWNER audit;
REVOKE ALL ON DATABASE identity, contracts, validation, audit FROM PUBLIC;
\c identity
CREATE EXTENSION IF NOT EXISTS ltree;
\c contracts
CREATE EXTENSION IF NOT EXISTS pg_trgm;
```

`pg_trgm` powers the glossary search. The contracts migration also creates this trusted extension
as the database owner when the database lacks it. A managed service only creates extensions on
its allow-list. Add `ltree` and `pg_trgm` to that list first, for example the `azure.extensions`
server parameter on Azure Database for PostgreSQL. The bundled Postgres creates both extensions
itself.

Set `postgres.host` and `postgres.port`. Some servers need TLS options or another user name
format, such as `user@server` on some managed services. For those, put a full SQLAlchemy URL into
the service Secret as the key `database_url`. For example:

```text
postgresql+psycopg://identity:<password>@db.example.com:5432/identity?sslmode=require
```

The URL overrides the host, port, database name, user and password settings.

### External NATS

Set `nats.bundled: false` and `nats.url`. Run NATS 2.15 or newer with JetStream and persistent
storage. Create the per-service users and permissions from `infra/nats/nats.conf.tmpl`: one user
per service, each limited to its own subjects. The comments in the template explain each
permission. The audit service creates the `AUDIT` and `ACCESS` streams itself.

## Secrets

The chart never creates Secrets. Create them before you install, with
[the script](#create-the-secrets-with-the-script) or
[a secret manager](#create-the-secrets-with-a-secret-manager). Each service
Secret is mounted read-only at `/run/secrets`, and each key is a file name the service reads.

| Secret (values key) | Keys |
|---------------------|------|
| `dc-identity` (`secrets.identity`) | `db_password`, `nats_password`, `jwt_signing_key.pem` (RSA private key, PEM), `jwt_previous_public_key.pem` (the previous public key during a key rotation), `mail_secret_public_key.pem` (the mail public key, PEM; identity seals the mail secrets with it), `bootstrap_admin_secret` (one-time admin secret, at least 32 characters), `notifier_credential` (`<public id>:<sha256 hex of the notifier secret>`), `graph_client_secret` (used only with Entra) |
| `dc-contracts` (`secrets.contracts`) | `db_password`, `nats_password`, `webhook_secret_key` (Fernet key: urlsafe base64 of 32 random bytes), `mail_api_key` (`dcp_<public id>_<notifier secret>`, matching `notifier_credential`) |
| `dc-validation` (`secrets.validation`) | `db_password`, `nats_password` |
| `dc-audit` (`secrets.audit`) | `db_password`, `nats_password` |
| `dc-mail` (`secrets.mail`) | `mail_secret_private_<kid>.pem` (the mail private key, PEM, one file per key; `<kid>` is the key id), `smtp_password` (optional; the SMTP password) |
| `dc-gateway-tls` (`secrets.gatewayTls`) | type `kubernetes.io/tls`: `tls.crt`, `tls.key` |
| `dc-postgres` (`secrets.postgres`, bundled only) | `postgres_password`, and `<service>_db_password` for the four services |
| `dc-nats` (`secrets.nats`, bundled only) | `nats.conf` (rendered from `infra/nats/nats.conf.tmpl` with the four NATS passwords) |

Any service Secret may also hold `database_url` (see [Managed PostgreSQL](#managed-postgresql)).

### Create the Secrets with the script

`deploy/helm/contractum/scripts/create-secrets.sh` creates the namespace if needed,
generates every value and creates the Secrets, the mail key pair included. Run it from a checkout of
the repository, with Docker and access to the identity image:

```bash
NAMESPACE=contractum KUBE_CONTEXT=my-cluster \
TLS_CERT=fullchain.pem TLS_KEY=privkey.pem SMTP_PASSWORD='...' \
IMAGE=ghcr.io/rkisliak/contractum/identity:1.5.0 \
  bash deploy/helm/contractum/scripts/create-secrets.sh
```

- `IMAGE` is the identity image that runs the generator. The default is `contractum/identity:dev`,
  the locally built image.
- `SKIP_BUNDLED=1` skips the bundled Postgres and NATS Secrets. Use it with an external Postgres
  and NATS. Then copy the four database passwords from the created Secrets into your database
  roles, and the NATS passwords into your NATS users.
- Without `TLS_CERT` and `TLS_KEY`, the gateway gets a self-signed certificate for `localhost`
  only.
- `SMTP_PASSWORD` adds the key `smtp_password` when the script creates `dc-mail`.

What the script never does:

- It never changes a key in a Secret that already exists, and it always uses the default Secret
  names.
- It does not add the mail key pair to a release that already has `dc-identity`. Use
  `deploy/helm/contractum/scripts/add-mail-keys.sh` for that (see
  [Add the mail key pair to an existing release](upgrade-backup.md#add-the-mail-key-pair-to-an-existing-release)).

If you created `dc-mail` yourself before the first run, for example with only `smtp_password`, the
script adds the mail private key to it and keeps its other keys. If that `dc-mail` already holds a
mail private key but `dc-identity` is missing, the script stops without changing anything. Restore
`dc-identity` from your backup first.

### Create the Secrets with a secret manager

Create the same Secrets and keys from your secret manager, synced to Kubernetes Secrets. Examples
are Azure Key Vault, AWS Secrets Manager or Vault, through External Secrets Operator or the Secrets
Store CSI driver.

To rotate a database or NATS password, change it in the server and in the Secret, then restart the
service.

### The mail key pair

The mail key pair is one RSA-3072 key pair. Identity holds only the public key and the mail
service holds the private key. With this split, a stolen identity database cannot reveal a saved
mail password.

- The chart never generates the keys, and `helm upgrade` never replaces them.
- Only the mail pod mounts `dc-mail`.
- Both Secrets are mounted as directories. A key added later reaches running pods within about a
  minute, without a restart.

### Signing key size and rotation

New installs get a 3072-bit RSA signing key for the local identity provider. An existing release
keeps the key in its `dc-identity` Secret, because `create-secrets.sh` never changes an existing
Secret. A 2048-bit key still works, and identity logs `signing_key_below_recommended_size` at
start.

To rotate the key by hand and keep tokens of the old key valid until they expire:

1. Generate a key:

   ```bash
   openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out jwt_signing_key.pem
   ```

2. Save the current public key from the Secret as `jwt_previous_public_key.pem`:

   ```bash
   kubectl -n contractum get secret dc-identity -o jsonpath='{.data.jwt_signing_key\.pem}' \
     | base64 -d | openssl pkey -pubout -out jwt_previous_public_key.pem
   ```

3. Put both files into the Secret. The command replaces these two keys and keeps every other key:

   ```bash
   kubectl -n contractum get secret dc-identity -o json \
     | jq --arg k "$(base64 < jwt_signing_key.pem | tr -d '\n')" \
          --arg p "$(base64 < jwt_previous_public_key.pem | tr -d '\n')" \
          '.data["jwt_signing_key.pem"]=$k | .data["jwt_previous_public_key.pem"]=$p' \
     | kubectl apply -f -
   ```

4. Upgrade the release with your values plus the previous key file. Identity restarts and serves
   both keys in its JSON Web Key Set (JWKS).

   ```bash
   helm upgrade dc oci://ghcr.io/rkisliak/charts/contractum --version 1.5.0 -n contractum \
     --reuse-values \
     --set identity.extraEnv.DC_JWT_PREVIOUS_PUBLIC_KEY_FILE=/run/secrets/jwt_previous_public_key.pem
   ```

5. Wait 15 minutes. Access tokens signed by the old key keep working until they expire, which
   takes at most 15 minutes. Refresh tokens are opaque and are not affected.
6. Optional: remove the previous key from the Secret and the variable from your values.

### TLS certificate from Let's Encrypt (cert-manager)

The gateway reads its certificate from the Secret `dc-gateway-tls`. cert-manager can fill that
Secret with a free Let's Encrypt certificate and renew it. You need a public DNS name, for example
`contractum.example.com`. Let's Encrypt cannot issue a certificate for `localhost` or for a
private name it cannot verify.

**Use DNS validation (DNS-01).** The bundled gateway listens only on 443, and the HTTP-01 check of
Let's Encrypt needs port 80 reachable from the internet. DNS-01 proves ownership through a TXT
record instead. It works for private clusters too, and it supports wildcard names.

1. Install cert-manager. Add `--version` to pin the cert-manager release you tested:

   ```bash
   helm repo add jetstack https://charts.jetstack.io && helm repo update
   helm install cert-manager jetstack/cert-manager -n cert-manager --create-namespace --set crds.enabled=true
   ```

2. Create an issuer for your DNS provider. This Cloudflare example stores an API token with the
   "Zone DNS edit" permission as a Secret in the `cert-manager` namespace:

   ```bash
   kubectl -n cert-manager create secret generic cloudflare-api-token --from-literal=api-token='<token>'
   ```

   ```yaml
   apiVersion: cert-manager.io/v1
   kind: ClusterIssuer
   metadata:
     name: letsencrypt
   spec:
     acme:
       server: https://acme-v02.api.letsencrypt.org/directory
       # Try https://acme-staging-v02.api.letsencrypt.org/directory first: production has rate limits.
       email: platform-team@example.com
       privateKeySecretRef:
         name: letsencrypt-account-key
       solvers:
         - dns01:
             cloudflare:
               apiTokenSecretRef:
                 name: cloudflare-api-token
                 key: api-token
   ```

   Other providers change only the `dns01` block, for example Azure DNS with workload identity,
   Route 53 or Google Cloud DNS. See the cert-manager ACME DNS-01 documentation.

3. Request the certificate into the gateway's Secret, before you install the chart. The secret
   script then keeps that Secret and skips the gateway certificate.

   ```yaml
   apiVersion: cert-manager.io/v1
   kind: Certificate
   metadata:
     name: dc-gateway-tls
     namespace: contractum
   spec:
     secretName: dc-gateway-tls
     dnsNames: [contractum.example.com]
     issuerRef:
       kind: ClusterIssuer
       name: letsencrypt
   ```

   `kubectl -n contractum get certificate dc-gateway-tls` shows `READY True` once the certificate
   is issued, usually within minutes.

4. Point the DNS name at the gateway: an A or CNAME record for the address that
   `kubectl -n contractum get service gateway` shows.

#### Renewal

- cert-manager renews the certificate about 30 days before it expires and updates the Secret.
- Traefik reads the certificate files at start. Restart the gateway to load the renewed
  certificate: `kubectl -n contractum rollout restart deployment/gateway`.
- To restart it automatically, run [Stakater Reloader](https://github.com/stakater/Reloader) and
  annotate the gateway. The gateway then restarts whenever the Secret changes:

  ```bash
  kubectl -n contractum annotate deployment gateway secret.reloader.stakater.com/reload=dc-gateway-tls
  ```

#### With your own ingress

With your own ingress (`gateway.enabled: false`) on ports 80 and 443, HTTP-01 works too. Let
cert-manager manage the ingress certificate in the usual way, with the
`cert-manager.io/cluster-issuer` annotation on the Ingress.

#### On a local cluster

A local cluster has no public name. Use a locally trusted certificate instead:

- create one with [mkcert](https://github.com/FiloSottile/mkcert) (`mkcert localhost 127.0.0.1`)
  and pass it as `TLS_CERT` and `TLS_KEY` to `create-secrets.sh`;
- or use the `selfSigned` and `ca` issuers of cert-manager and trust that CA once on your machine.

## Configure the release

Start from `deploy/helm/contractum/values.yaml`, which comments every option. A typical production
file:

```yaml
global:
  imageRegistry: myregistry.azurecr.io
  imageTag: "1.5.0"
  publicUrl: https://contractum.example.com
postgres:
  bundled: false
  host: my-postgres.postgres.database.azure.com
nats:
  bundled: false
  url: nats://nats.messaging.svc:4222
smtp:
  host: smtp.example.com
  port: 587
  tls: starttls
  username: contractum
  from: contractum@example.com
  allowedHosts: [smtp.example.com]
gateway:
  service:
    type: LoadBalancer        # or ClusterIP behind your own load balancer
identity:
  replicas: 2
contracts:
  replicas: 2
validation:
  replicas: 2
```

With `smtp.username` set, the mail pod does not start until the `dc-mail` Secret holds
`smtp_password` (`SMTP_PASSWORD=` for `create-secrets.sh`).

To install, run `helm install` with your values file. [First run](first-run.md) has the install
command and what to check.

### Mail values

**Mail TLS.** `smtp.tls` is `starttls` by default, and `implicit` is the other checked mode. Both
verify the server certificate and host name, and both need TLS 1.2 or newer. `none` (plain text)
is only for an in-cluster or loopback host, such as the bundled Mailpit. The mail service refuses
to start when `none` names any other host, or when `none` is combined with `smtp.username`.

**Mail settings.** An administrator can enter the mail setup in the web app. These values limit
what that setup may be, and only Helm can change them:

- `smtp.managedByHelm` (default `false`): when `true`, the `smtp.*` values are the mail setup and
  the web app cannot change it.
- `smtp.allowedHosts` (default empty): the SMTP hosts an administrator may enter. Empty allows any
  host. At every send, the mail service still refuses a host that points at a loopback,
  link-local or other forbidden address.
- `smtp.allowedPorts` (default `25, 465, 587, 2525`): the SMTP ports an administrator may enter.
- `mail.configMaxStaleS` (default `900`, also the highest value): the most time in seconds that the
  mail service keeps sending with a setup it can no longer refresh from identity. A refusal from
  identity ends it at once.
- `mail.graph.baseUrl` and `mail.graph.tokenUrlTemplate`: the Microsoft Graph and sign-in
  addresses for Graph mail. Change them only for a national cloud or a test server.
- `mail.secretKeys.check` (default `true`): a real install or upgrade stops when `dc-identity` has
  no `mail_secret_public_key.pem` or `dc-mail` has no `mail_secret_private_<kid>.pem`. The message
  names the missing key. The check is off when `smtp.managedByHelm` is `true`. It cannot read
  Secrets under `helm template`, a client-side dry run or Argo CD, so it skips there. In those
  cases, add the keys first with `add-mail-keys.sh`.
- `mailpit.enabled`: all mail goes only to the bundled Mailpit, even when an administrator saved
  another setup. Use it for evaluation only.

[Outgoing mail](outgoing-mail.md#what-stays-with-the-operator) explains what each of these means
for an administrator.

### Other values

**Glossary candidates.** The contracts service looks for column names that two or more published
contracts share and lists them as glossary candidates. One replica does this at a time.

- `contracts.glossaryDetect.enabled` (default `true`) sets `DC_GLOSSARY_DETECT_ENABLED`. With
  `false` the service finds no new candidates. The candidates it already found stay readable, and
  it still removes the columns of contracts that no longer have a published version.
- `contracts.glossaryDetect.intervalSeconds` (default `900`) sets `DC_GLOSSARY_DETECT_INTERVAL_S`,
  the wait between two passes.
- Two more settings bound the work of one pass. `DC_GLOSSARY_DETECT_BATCH_VERSIONS` (default
  `100`) is the number of contract versions read. `DC_GLOSSARY_DETECT_MAX_KEYS` (default `20000`)
  is the number of distinct column names grouped per Organization. Set them through
  `contracts.extraEnv`.

**Extra environment.** `identity.extraEnv`, `contracts.extraEnv`, `validation.extraEnv` and
`audit.extraEnv` add environment variables to that service, for example
`--set identity.extraEnv.DC_MAX_SESSIONS_PER_USER=10`.

**Resources.** Every container has CPU and memory requests and limits in `values.yaml`:

- the services, the UI, the API docs, the gateway and the problem responder;
- the bundled Postgres, NATS and Mailpit;
- the migration Job (`migrations.resources`) and the wait-for-migrations init container of each
  service (`waitForMigrations.resources`).

The requests fit a single-node evaluation cluster. Raise the limits per service under load, for
example `--set identity.resources.limits.cpu=2`.

**Runtime settings.** A Global admin can change some settings later in the web app, without a
redeploy. The Helm values are then the defaults. See [Runtime settings](settings.md).

## Gateway and ingress

**Bundled Traefik (default).** The chart runs Traefik with the same configuration as the compose
stack: `gateway/traefik.yml` and `gateway/dynamic/`, copied into the chart's `files/` folder.
Expose it with `gateway.service.type: LoadBalancer`. Or keep `ClusterIP` and put your own load
balancer in front of the service port (`gateway.service.port`, default 443). Cloud load balancer
settings go into `gateway.service.annotations`.

**Your own ingress (`gateway.enabled: false`).** NGINX Ingress, Traefik IngressRoutes or Azure API
Management work. No authentication lives in the gateway, so security does not depend on it. Your
ingress must do what the bundled gateway does:

- TLS termination and HSTS.
- Routing:
  - `/api/v1/identity/`, `/api/v1/contracts/`, `/api/v1/validation/` and `/api/v1/audit/` go to
    the service of the same name on port 8000;
  - `/api/v1/glossary/` goes to `contracts:8000` too. The contracts service owns this second
    prefix for the business glossary, so your ingress must forward it as well;
  - `/api/v1/openapi.json` and `/api/v1/docs` go to `api-docs:8080`;
  - other `GET` and `HEAD` requests go to `ui:8080`.
- **Never** route `/internal/`, `/healthz`, `/readyz` or `/.well-known/`. Answer them, and unknown
  paths, with 404.
- A request body limit of 2 MiB. The contracts service also caps a contract document at 1 MiB.
- The rate limits, the CORS policy and the security headers from `gateway/dynamic/middlewares.yml`.
- Forward `X-Forwarded-For` and `X-Forwarded-Proto`.

## Microsoft Entra sign-in

Entra is off by default. Without it, users sign in with local accounts only, and the Entra screens
cannot reach a directory. The chart has no stand-in directory.

To turn it on:

1. Register the applications in your tenant.
2. Add an Entra entry to `auth.issuers`.
3. Set `auth.graph.clientId` and the `ui.entra` values.
4. Add the key `graph_client_secret` to the `dc-identity` Secret.
5. Allow egress from the identity pods to `login.microsoftonline.com` and `graph.microsoft.com`.

[Microsoft Entra ID setup](entra-setup.md) walks through every step.

`ui.entra.clientId` also sets the audience of the Microsoft sign-in that confirms a mail setup
change. [Set up web UI sign-in](entra-setup.md#set-up-web-ui-sign-in) explains it and how to
override it.

## Security notes

- **NetworkPolicies** (`networkPolicy.enabled`, default on): clients reach only the gateway. The
  gateway reaches the UI, the API docs and the services. Only the services reach Postgres and
  NATS. Egress is not restricted. Add egress policies if your platform requires them.
- **Trusted proxies.** `global.trustedProxies` (default `*`) is the address range whose
  `X-Forwarded-For` the services trust. It drives the per-IP login backoff of identity. `*` is
  safe only while the NetworkPolicies keep every path to the services through the gateway.
  Otherwise, set your ingress address range.
- **Containers.** Every container runs on a read-only root file system with no privilege
  escalation, all capabilities dropped and no Kubernetes API token.
- **Namespace.** Every resource names the release namespace. Install into a dedicated namespace,
  not `default`.
- **Users.** Every pod runs as a non-root user above uid 10000. This covers the services, the UI,
  the API docs, Traefik and the bundled Postgres and NATS. Traefik listens on 8443, and the
  `gateway` Service maps port 443 to it. Postgres and NATS run as uid and gid 10001, and `fsGroup`
  makes their data volumes writable. The optional Mailpit catcher (`mailpit.enabled`, evaluation
  only) is the exception: it runs with the defaults of its image.
- **Bootstrap secret.** The bootstrap admin secret works once: the admin uses it up by setting a
  new password. Keep the `dc-identity` Secret restricted anyway, because it also holds the signing
  key.
- The security standard the platform follows is in [ASVS Level 2](security/asvs-l2.md).

## Scaling and sizing

- `identity`, `contracts`, `validation`, `audit` and `mail` can each run more than one replica:
  - background jobs coordinate through database locks: the event relay, notification delivery,
    the sunset scheduler and audit retention;
  - login backoff is stored in the database;
  - authorization decisions are never cached.
- `identity` answers every permission check. In a load test, one replica handled about 45 checks
  per second. Add replicas before you raise traffic.
- `validation` runs each rule check in a subprocess capped at `validation.workerMemoryBytes`
  (1 GiB). Keep the pod memory limit well above it (default 3 GiB). Rule timeouts count CPU time.
  A tight CPU limit slows rule checks without failing them.
- `api-docs` merges the service documents at start. The chart restarts it on every upgrade.
- The bundled Postgres and NATS are single replicas for evaluation, not for production.

## Operations

- **Health:** every service answers `/healthz`, which the readiness and liveness probes use.
  `kubectl -n contractum get pods` shows the state.
- **Logs:** every service writes JSON to standard output, for example
  `kubectl -n contractum logs deployment/identity`. Traefik access logs drop the `Authorization`
  and `Cookie` headers.
- **API documentation:** `https://<public host>/api/v1/docs/`.
- **Problems:** see [Troubleshooting](troubleshooting.md).
- **Uninstall:** see [Uninstall](upgrade-backup.md#uninstall).
