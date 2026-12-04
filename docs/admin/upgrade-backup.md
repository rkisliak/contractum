# Upgrade, roll back, back up and restore

This page covers regular operations for operators: backups, upgrades, roll-backs, restores and
the uninstall. The commands use a Helm release named `dc` in the namespace `contractum`. Change
the names if yours differ.

## Back up

Back up these three things together, and always before an upgrade.

### PostgreSQL databases

Back up all four databases: `identity`, `contracts`, `validation` and `audit`. They refer to each
other's ids, so always restore them together, from the same moment.

- **Managed PostgreSQL:** use your service's point-in-time restore or scheduled backups. Or run
  `pg_dump` per database with each service's login.
- **Bundled PostgreSQL (evaluation):** dump each database from the `postgres-0` pod, then store
  the dump files somewhere safe outside the cluster.

  ```bash
  for db in identity contracts validation audit; do
    kubectl -n contractum exec postgres-0 -- pg_dump -U postgres -Fc "$db" > "$db.dump"
  done
  ```

### The NATS JetStream volume

JetStream holds events in transit: audit and access events, and notices waiting for delivery. The
audit database is the durable record. Losing the stream loses at most the events that were still
in transit. If that matters to you, back up the JetStream storage with a volume snapshot. The
bundled NATS keeps it on the PersistentVolumeClaim of the `nats-0` pod.

### Secret values

Keep every value from the Secrets in your secret manager. Three of them cannot be recreated:

- Without `jwt_signing_key.pem` (in `dc-identity`), tokens that identity issued stop verifying,
  and everyone must sign in again.
- Without `webhook_secret_key` (in `dc-contracts`), the stored webhook secrets cannot be
  decrypted, and every webhook needs a new secret.
- Without the mail private key (`mail_secret_private_<kid>.pem` in `dc-mail`), the mail passwords
  and client secrets saved in the web app cannot be opened. An administrator must enter them
  again. Back up `dc-mail` together with the databases, and restore both from the same time.

The database and NATS passwords must match what the servers hold, so back them up as well. Never
commit Secret values to a repository.

## Upgrade

You need the Helm release, your values file and a fresh backup.

1. Back up (see [Back up](#back-up)).
2. Note the migration head of each database. In the web app, open **Administration > Settings >
   Platform** and look at the **About** card. You need the heads later to decide whether a
   roll-back is safe.
3. Pick the new version on the
   [GitHub Releases page](https://github.com/rkisliak/contractum/releases). A stable release
   `vX.Y.Z` is marked Latest. A release candidate `vX.Y.Z-rc.N` is a pre-release, for a test
   installation first.
4. Read the release notes. A major version (the first number) lists its breaking changes.
5. If you set `global.imageTag` or run from your own registry, mirror or build the new images first
   and set the new tag (see [Images](deploy-kubernetes.md#images)). Otherwise, the chart of a
   release uses that release's tested images by digest.
6. From a release before 1.3.0, add the mail key pair first (see
   [Add the mail key pair to an existing release](#add-the-mail-key-pair-to-an-existing-release)).
7. Upgrade, with the new version in place of `X.Y.Z`:

   ```bash
   helm upgrade dc oci://ghcr.io/rkisliak/charts/contractum --version X.Y.Z \
     -n contractum -f my-values.yaml
   ```

   From a source checkout, run this instead:

   ```bash
   helm upgrade dc deploy/helm/contractum -n contractum -f my-values.yaml --set global.imageTag=X.Y.Z
   ```

8. Watch the migration Job and the pods. `helm history` shows the newest revision number, which
   is part of the Job name:

   ```bash
   helm history dc -n contractum
   kubectl -n contractum get jobs,pods
   kubectl -n contractum logs job/migrate-r<revision> --all-containers
   ```

9. Check the version. The **About** card (in **Administration > Settings > Platform**) and the
   **Versions** dialog show the version of every component. A component on another version is
   marked **Different version**.

To change only configuration (no new images), run the same `helm upgrade` with the changed values.
A migration Job still runs, and it finds nothing to do.

### What happens during an upgrade

- Each upgrade starts a new Job `migrate-r<revision>`. It brings the four databases, one after
  the other, to the schema of the new images. Each step retries while the database is not ready.
- The Job is retried up to `migrations.backoffLimit` times (default 6). Kubernetes removes it one
  day after it finishes (`migrations.ttlSecondsAfterFinished`).
- Every new service pod waits in its `wait-for-migrations` init container until its database is
  at the new schema. No pod serves traffic on an old schema, and two replicas never migrate at
  the same time.
- `api-docs` restarts on every upgrade and merges the service documents again. If an old service
  pod still answers at that moment, `api-docs` keeps that pod's document. When a new operation is
  missing from `/api/v1/docs/`, restart `api-docs` once every pod is ready:
  `kubectl -n contractum rollout restart deployment/api-docs`.
- Every image of a release reports the same version.
- Settings saved in the web app are kept. The values in your values file stay the defaults under
  them (see [Runtime settings](settings.md)).

### Upgrade to 1.5.0 (business glossary)

Release `1.5.0` adds the business glossary and these migrations:

| Database | Migrations |
|----------|------------|
| `identity` | `0017_data_steward_role` |
| `contracts` | `0020_glossary` to `0026_glossary_candidates` |
| `validation` | `0011_seed_glossary_rule_set` and `0012_glossary_policy` |

Before you upgrade:

- The `contracts` database needs the `pg_trgm` extension. On a managed PostgreSQL, allow it first
  (see [Managed PostgreSQL](deploy-kubernetes.md#managed-postgresql)). The migration then creates
  it as the database owner.
- Upgrade every service together, in one Helm release. Do not upgrade one service alone.
- If you replaced the gateway with your own ingress, forward `/api/v1/glossary/` to
  `contracts:8000`.
- Do not use `helm upgrade --reuse-values`: it leaves out the new chart defaults, and the upgrade
  fails. Pass your values file, or use `--reset-then-reuse-values`.

After the upgrade, the platform rule set for glossary bindings warns first and starts to block
publishing after the warn period, like every new platform rule set. A Global admin can pause it or
move its date.

### Move the bundled Postgres and NATS to new volume owners

The bundled Postgres and NATS run as uid and gid 10001. They cannot use a data volume that
another user owns. An example is a volume created by the images' own users: Postgres runs as 999
and NATS as root. Their pods then do not become ready. Move such an evaluation release over with a
dump:

1. Back up the databases (see [Back up](#back-up)) and stop the services.
2. Delete the two StatefulSets and their volumes:

   ```bash
   kubectl -n contractum delete statefulset postgres nats
   kubectl -n contractum delete pvc data-postgres-0 data-nats-0
   ```

3. Upgrade, then restore the databases (see [Restore](#restore)).

### Add the mail key pair to an existing release

Release 1.3.0 added the outgoing mail setup in the web app, and with it a mail key pair. A release
installed before 1.3.0 has no mail key pair. A `helm upgrade` to 1.3.0 or later then stops with a
message that names the missing key. Add the pair once, before the upgrade, with the identity image
of the version you upgrade to in place of `X.Y.Z`:

```bash
NAMESPACE=contractum KUBE_CONTEXT=my-cluster \
IMAGE=ghcr.io/rkisliak/contractum/identity:X.Y.Z \
  bash deploy/helm/contractum/scripts/add-mail-keys.sh
```

- The script puts the public key into `dc-identity` and the private key into `dc-mail`. It keeps
  every other key, such as `smtp_password`.
- It never overwrites a key. A second run prints `kept` and changes nothing.
- It stops without writing when only one of the two keys exists, because a new key would not
  match the other one. Restore the missing key from your backup first.
- It prints key names only. The running pods read the new keys within about a minute, so no
  restart is needed.
- `create-secrets.sh` does not add the pair to an existing release. It writes the mail private key
  only when it also creates `dc-identity` with the public key.

With Argo CD or `helm template`, the install check cannot read Secrets. Run the script before the
sync.

## Roll back

Migrations only move forward. Whether a roll-back is safe depends on the release you leave:

- **The newer release added no migration** (the migration heads on the **About** card did not
  change): roll back with Helm. `helm history` lists the revisions.

  ```bash
  helm rollback dc <revision> -n contractum
  ```

- **The newer release added a migration:** the older images do not know the newer schema, so
  `helm rollback` alone is not safe. Restore the database backup you took before the upgrade (see
  [Restore](#restore)), then roll back with Helm.

## Restore

Restore all four databases from the same backup. Run the images of the version that took the
backup.

1. Stop the services that use the databases:

   ```bash
   kubectl -n contractum scale deployment identity contracts validation audit mail --replicas=0
   ```

2. Restore each database:
   - **Managed PostgreSQL:** use your service's restore, for all four databases to the same moment.
   - **Bundled PostgreSQL:** load each dump file into the `postgres-0` pod.

     ```bash
     for db in identity contracts validation audit; do
       kubectl -n contractum exec -i postgres-0 -- pg_restore -U postgres --clean --if-exists -d "$db" < "$db.dump"
     done
     ```

3. If you also restore the Secrets, recreate them before the services start again. A database
   restored into a cluster without the matching mail private key in `dc-mail` cannot open its saved
   mail passwords. An administrator must then enter them again.
4. Start the services again with a `helm upgrade` (or `helm rollback`) and your values. It restores
   the replica counts from your values file. Its migration Job finds the restored schema at the
   version of those images.

## Uninstall

Remove the release:

```bash
helm uninstall dc -n contractum
```

The uninstall keeps the Secrets and the volumes (PersistentVolumeClaims) of the bundled Postgres
and NATS. Delete them yourself to remove all data.
