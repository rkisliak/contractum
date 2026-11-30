# Troubleshooting

This page helps operators fix a Contractum release on Kubernetes. Each entry lists a symptom, what
to check and how to fix it. The commands assume the namespace `contractum`. For problems with the
docker compose development stack, see [the local stack guide](../dev/local-stack.md).

## Where the logs are

Every service writes JSON logs to standard output. Read them with `kubectl logs`:

```bash
kubectl -n contractum get pods
kubectl -n contractum logs deployment/identity          # also contracts, validation, audit, mail, ui, gateway
kubectl -n contractum logs deployment/contracts --since=15m
kubectl -n contractum describe pod <pod name>           # events: scheduling, image pulls, probes
```

Every API answer carries an `X-Request-ID` header. Search the logs for it to follow one request
through the services. Logs never contain passwords, tokens or the `Authorization` and `Cookie`
headers.

## Pods stay `Pending`

**Check:** `kubectl -n contractum describe pod <pod name>` and read the events at the end.

**Fix:**

- `Insufficient cpu` or `Insufficient memory`: the node cannot fit the requests. Add nodes, or
  lower the requests in your values file (each component has a `resources` block).
- `unbound immediate PersistentVolumeClaims`: the bundled Postgres or NATS needs a volume. Set
  `postgres.storageClass` and `nats.storageClass` to a storage class your cluster has, or use
  managed services.

## Image pull errors

**Symptom:** `ErrImagePull` or `ImagePullBackOff`.

**Check:** `kubectl -n contractum describe pod <pod name>` shows the image name it tried.

**Fix:**

- The name is `[global.imageRegistry/]contractum/<component>:<global.imageTag>`. The defaults
  give `ghcr.io/rkisliak/contractum/<component>:<chart appVersion>`: a released chart
  (`oci://ghcr.io/rkisliak/charts/contractum --version X.Y.Z`) names its own version, while the
  chart in a source checkout names `dev`, which only exists for images you built. Set
  `global.imageTag` to a released version, or install the released chart. With your own registry
  or tag, make sure every image was pushed with that tag.
- A private registry needs a pull Secret listed in `global.imagePullSecrets`.
- Images you built and imported into a local cluster need `global.imageRegistry` set to `""` and
  `global.imageTag` to their tag (for example `dev`).
- On a local kind cluster, images you built with Docker are not in the cluster until you import
  them into every node. See
  [Try it on a local cluster (kind)](deploy-kubernetes.md#try-it-on-a-local-cluster-kind).

## A component shows "Different version"

**Symptom:** the **Versions** dialog or **About** (in **Administration > Settings > Platform**)
marks a component "Different version".

**Check:** the chart gives every component the same version: `global.imageTag`, or else the
chart's app version. Compare the versions in the dialog, and list what each pod runs:

```bash
kubectl -n contractum get pods -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.containers[0].image}{"\n"}{end}'
helm history dc -n contractum
```

**Fix:**

- An upgrade that is still rolling out shows old and new versions side by side. Wait for the
  rollout to finish, then reload the page. The browser may keep the old web app until then.
- A failed upgrade can leave pods of the previous revision running. Check the newest revision in
  `helm history` and the migration Job, then finish the upgrade or roll back (see
  [Roll back](upgrade-backup.md#roll-back)).
- Images you built yourself report the version the chart gives them. To show the commit and build
  time as well, build every image with the same `GIT_SHA` and `BUILD_TIME` (see
  [Build and push the images yourself](deploy-kubernetes.md#build-and-push-the-images-yourself)).

## The migration Job failed or pods wait in `wait-for-migrations`

The `identity`, `contracts`, `validation` and `audit` pods wait in their `wait-for-migrations`
init container until the migration Job has brought their database to the current schema.

**Check:**

```bash
kubectl -n contractum get jobs
kubectl -n contractum logs job/migrate-r<revision> --all-containers
```

The Job has one init container per database (`identity`, `contracts`, `validation`, `audit`).
Each retries every 5 seconds, up to 60 times. A `database not ready (attempt N)` line means it
cannot reach or log in to the database.

**Fix:**

- **Cannot connect:** check `postgres.host` and `postgres.port`, and that the database server
  accepts connections from the cluster. With TLS or a special user name format, put a full
  `database_url` into the service Secret (see
  [Managed PostgreSQL](deploy-kubernetes.md#managed-postgresql)).
- **Password authentication failed:** the `db_password` in the service Secret must match the
  database role's password.
- **Extension `ltree` missing:** create it in the `identity` database.
- **A missing Secret:** a pod that mounts a Secret that does not exist stays in
  `ContainerCreating`. Create it (see [Secrets](deploy-kubernetes.md#secrets)).
- After a rollback to older images, a failing migration step usually means the newer release
  added a migration. See [Roll back](upgrade-backup.md#roll-back).

## The gateway is not reachable

**Check:**

```bash
kubectl -n contractum get service gateway
kubectl -n contractum get pods -l app.kubernetes.io/name=gateway
kubectl -n contractum logs deployment/gateway
```

**Fix:**

- `EXTERNAL-IP` stays `<pending>`: the cluster has no load balancer. Use
  `kubectl -n contractum port-forward service/gateway 8443:443` (with your `gateway.service.port`
  instead of `443` if you changed it) and open `https://localhost:8443/`, or set
  `gateway.service.type: ClusterIP` and put your own load balancer or ingress in front.
- The browser warns about the certificate: without your own certificate the gateway uses a
  self-signed certificate for `localhost`. Put your certificate into the `dc-gateway-tls` Secret
  and restart the gateway (`kubectl -n contractum rollout restart deployment/gateway`).
- A 404 problem for every request: the path is wrong. Only `/api/v1/<module>/...`, the API docs
  and the web app are routed. `/internal/`, `/healthz`, `/readyz` and `/.well-known/` are never
  routed on purpose.
- A 502 or 503 problem from the gateway: the target service is down or not ready. Check its pod
  and logs.
- A 429 `too-many-requests`: the gateway's rate limit. Slow down the client.
- A 413 `payload-too-large`: the body is over the gateway's 2 MiB limit, or over the contracts
  service's 1 MiB limit for a contract document.
- With your own ingress instead of the bundled gateway, compare its rules with
  [Gateway and ingress](deploy-kubernetes.md#gateway-and-ingress).

## Sign-in problems

**The bootstrap admin cannot sign in.**

- Read the secret again from the Secret the pods mount:
  `kubectl -n contractum get secret dc-identity -o jsonpath='{.data.bootstrap_admin_secret}' | base64 -d`.
- `bootstrap-unavailable`: identity could not read the secret file. The key is missing from the
  Secret or shorter than 32 characters. Fix the Secret and restart identity
  (`kubectl -n contractum rollout restart deployment/identity`).
- `bootstrap-consumed`: the secret was already used to set a password. Sign in as `admin` with
  that password. The bootstrap secret cannot be used again. If nobody knows the password, ask
  another Global admin.
- Repeated failed attempts lock the account or the client address for a while (see the lockout
  settings in [Runtime settings](settings.md)). Wait, then try again.

**Every call answers 403 `password-rotation-required`.** The session is the restricted bootstrap
session. Set a new password first (see [First run](first-run.md)).

**403 `sign-in-method-disabled`.** An admin turned that sign-in method off. If nobody can sign in
any more, follow [Locked out of sign-in](#locked-out-of-sign-in).

**Microsoft sign-in fails.** Check the Entra entry in `auth.issuers`, the `ui.entra` values and
the app registrations against [Microsoft Entra ID setup](entra-setup.md). Make sure the identity
pods may reach `login.microsoftonline.com` and `graph.microsoft.com`. The Entra overview under
**Administration > Settings > Entra** has a connection test and shows the Graph client secret's
expiry.

**Every token is refused after a key change.** The tokens were signed with the old signing key.
Follow [Signing key size and rotation](deploy-kubernetes.md#signing-key-size-and-rotation), which
keeps the old public key published while old tokens expire.

## Locked out of sign-in

Use this when a mistaken settings change leaves nobody able to sign in. You need access to the Helm
release and the password of a local Global admin.

1. Force local sign-in on and restart identity:

   ```bash
   helm upgrade dc oci://ghcr.io/rkisliak/charts/contractum --version X.Y.Z -n contractum \
     --reuse-values --set identity.extraEnv.DC_SIGNIN_LOCAL_FORCE_ENABLED=true
   ```

   Use the version you run in place of `X.Y.Z`. From a source checkout, use the chart folder
   `deploy/helm/contractum` instead of the registry address.
2. Sign in with a local Global admin: the bootstrap admin, or any other local Global admin.
3. Open **Administration > Settings > Sign-in & security**. Turn local sign-in back on, or fix
   whatever else is wrong, and save. While the force switch is on, a method that is already off
   may stay off in a save.
4. Remove the variable again: run `helm upgrade` with your values file and without
   `DC_SIGNIN_LOCAL_FORCE_ENABLED`.

The rules that prevent most lock-outs are in
[Sign-in lockout safety](settings.md#sign-in-lockout-safety).

## Publish answers 503 `validation-unavailable`

Contracts never publishes without a verdict from the validation service. When it cannot get one,
publish answers 503 `validation-unavailable` and nothing is published. A draft save during the
same outage still succeeds; it only reports that validation was unavailable.

**Check:**

```bash
kubectl -n contractum get pods -l app.kubernetes.io/name=validation
kubectl -n contractum logs deployment/validation
kubectl -n contractum logs deployment/contracts | grep -E 'validation_(unreachable|bad_status|bad_answer|hash_mismatch)'
```

**Fix:**

- In the validation logs, `rule_worker_not_ready` or out-of-memory kills point at the rule worker.
  Keep the pod memory limit well above `validation.workerMemoryBytes`, and give the pod enough CPU.
- `validation_unreachable` in the contracts logs: validation is down or not ready. Check its pod.
- A busy validation service answers 503 with `Retry-After: 1`. Retry the publish; add replicas if
  it happens often.

## Mail is not delivered

Notices are asynchronous. Contracts records a notice, and its delivery worker sends the notice to
the mail service. The mail service passes it to your SMTP server or to Microsoft Graph. The mail
service does not keep a failed message: contracts sends it again on its retry schedule. The mail
service itself tries again only when the message cannot go out twice. To see which
setup is in use, open **Administration > Settings > Mail**. How to choose and set up a method, and
when the mail service tries again, is on [Outgoing mail](outgoing-mail.md).

**Check:**

```bash
kubectl -n contractum logs deployment/mail | grep mail_send_failed
kubectl -n contractum logs deployment/mail --previous      # if the pod restarts
```

**Fix:**

- The mail pod does not start: check `smtp.tls`. `none` is only allowed for an in-cluster or
  loopback host, and never together with `smtp.username`. A malformed mail setting also stops the
  pod, and the log names the setting.
- Every failed send is logged as `mail_send_failed` with one code. The caller sees 503
  `mail-delivery-failed` with the same `code`. The mail service never logs a host name, an
  address or a server reply, so the code is the whole clue:
  - `connection-failed`: the platform could not connect to the SMTP server. The server may be
    down, refusing connections or not answering in time. Or the platform's rules may not allow
    the destination. That happens when the host name does not resolve, or resolves to a loopback
    or link-local address (cloud metadata addresses included), or to another refused address.
    An IPv6 address that carries an IPv4 address is judged by the IPv4 address inside it. That
    covers the IPv4-mapped, 6to4, NAT64 and Teredo forms, so `::ffff:127.0.0.1` is refused like
    `127.0.0.1`.
    It also happens when the port is not on the allowed list or the host is not on the host list.
    The message never says which. Check the host, the port and the network path from the mail
    pod. Then check the Helm values `smtp.allowedHosts` (empty means any host) and
    `smtp.allowedPorts` (default 25, 465, 587 and 2525). The lookup runs again at every send.
    A name that now points to a refused address fails even if it worked when saved.
    The same rules apply when you save a setup in **Administration > Settings**. The form
    answers "This host could not be used." or "This port is not allowed." and nothing is saved.
    The message never says which rule refused it: check the name, the allowed ports and hosts
    above, and that the name resolves from the identity pod.
  - `tls-failed`: the encrypted connection failed, usually because the server certificate is not
    trusted or does not match the host name. `tls-required`: the server does not offer STARTTLS.
    Check `smtp.tls` and the server's certificate.
  - `credentials-rejected`: the server refused the user name or password. Check `smtp.username`
    and the `smtp_password` key in the `dc-mail` Secret. For a setup saved in **Administration >
    Settings**, check the saved password. The mail service has already looked for a newer saved
    setup and tried once more, so a password you just changed is not the cause.
  - `server-busy`: the server answered with a temporary error. It clears on its own; contracts
    tries again. `server-rejected`: the server refused the message for good. Ask the mail
    administrator why.
  - `smtp-not-configured`: `smtp.host` is empty and no mail setup is saved.
  - `incomplete` or `secret-unreadable`: the saved mail setup is missing a part, or its secret
    cannot be opened. The mail pod needs a `mail_secret_private*.pem` key in the `dc-mail` Secret,
    and that key must be the one the secret was sealed with. Enter the secret again in
    **Administration > Settings**.
  - `config-unavailable` (the caller sees 503 `mail-config-unavailable`): the mail service could not
    read the saved mail setup from identity, so it sends nothing. It never falls back to the chart's
    `smtp.*` values. Check that the identity pod is ready. While identity is down, a mail pod that
    has already read the setup keeps using it for up to 15 minutes (`mail.configMaxStaleS`), so a
    newly started pod fails first. A refusal from identity is never covered by that grace period.
    This code does not appear when the chart manages mail (`smtp.managedByHelm`) or the Mailpit
    evaluation is on, because the mail service does not ask identity then.
  - `graph-token-refused`: the client ID or secret of the mail app registration was refused.
    Check the stored client ID and enter the client secret again; it may have expired.
    `graph-forbidden`: sending as the sender mailbox was refused. Check that the app has the
    `Mail.Send` permission, through admin consent or an Exchange assignment, and that any mailbox
    restriction includes this mailbox. A new restriction can take 30 minutes to 2 hours to apply.
    The steps are in
    [Restrict the mail app to one mailbox](outgoing-mail.md#restrict-graph-mailsend-to-one-mailbox).
  - `graph-throttled`: the service was asked to slow down for longer than the mail service
    waits. Contracts tries again later. `graph-unreachable`: no answer came in time or the
    connection failed. Check that the pod can reach `login.microsoftonline.com` and
    `graph.microsoft.com`.
  - `graph-error`: the answer was an error that no other code covers, such as a server
    error. The mail service does not retry it, so the message is not sent twice. Contracts tries
    again later.
- When a mail setup is saved in **Administration > Settings**, check that setup first: it replaces
  the chart's `smtp.*` values. With `smtp.managedByHelm: true` the chart's values are used and a
  saved setup is ignored.
- A mail server saved in **Administration > Settings** may be a private relay: private
  (RFC 1918) and unique-local IPv6 addresses are allowed, because company relays live there. That
  includes cloud metadata addresses in the private IPv6 range, such as `fd00:ec2::254`. To narrow
  where administrators can point mail, set `smtp.allowedHosts`.
- With `mailpit.enabled: true`, mail is caught by Mailpit and never delivered, whatever setup is
  saved. See [Mailpit evaluation](outgoing-mail.md#mailpit-evaluation) to read the inbox and
  [Switch from Mailpit](outgoing-mail.md#switch-from-mailpit-to-your-mail-server) to turn it off.
- A save in the **Mail** tab that is refused, and nothing changes: 409 `settings-managed-by-helm`
  means Helm holds the setup. 422 `mail-secret-required` means the server, port, encryption, user
  name, tenant, client ID or mailbox changed, so enter the password or client secret again. 403
  `step-up-required` or `step-up-invalid` means the confirmation is missing or wrong. The rules are
  in [Saving a mail setup](outgoing-mail.md#saving-a-mail-setup).
- **Send test email** answers 409 `mail-test-no-address` when a local admin has no email address:
  fill in **Email address** under **Account settings > Profile**. A Microsoft admin whose sign-in
  name is not an email address gets `mail-test-address-unusable`, and a local Global admin sends
  the test instead.
- Use **Send test email** on **Administration > Settings > Mail** to test the saved setup. It sends
  to your own address and shows one result, listed in
  [Test results](outgoing-mail.md#test-results). The button of the same name on
  **Administration > Settings > Notifications** tests the notification path to an address you type.
  A failed send there is shown with the code above, written as `mail-` and the code, for example
  `mail-credentials-rejected`.
- The delivery state of each notice (per channel) is on the subscriber card's **Notices** tab.

## Webhooks are not sent

- Saving a card with a webhook URL answers 422 `webhook-host-not-allowed`: add the host to the
  allowed webhook hosts (see [Runtime settings](settings.md#notifications)). An empty list allows
  no host.
- 503 `settings-unavailable`: contracts could not read the settings from identity. Check that
  identity is running; deliveries wait and are retried.
- A webhook URL must use HTTPS and resolve to a public address. A host that resolves to a private,
  loopback or link-local address is refused as `ssrf-blocked`. That includes an IPv6 address that
  carries such an IPv4 address (for example `::ffff:127.0.0.1`, a 6to4, NAT64 or Teredo form), which
  is judged by the IPv4 address inside it.

## An audit event is missing

- Check that the `nats` pod (or your NATS server) is healthy, and look for
  `outbox_relay_publish_failed` in the logs of the service that made the change. Events wait in
  that service's database until NATS accepts them.
- Access events (who read a contract) are best effort. During a NATS outage some can be lost by
  design, which shows as `access_events_dropped` in the logs.
- The audit query answers 503 when identity cannot answer the permission checks. It fails closed
  instead of showing unfiltered results.

## The API docs answer 503

`/api/v1/openapi.json` answers 503 when `api-docs` could not merge the service documents at start.
Check `kubectl -n contractum logs deployment/api-docs`, then restart it once all services are
ready: `kubectl -n contractum rollout restart deployment/api-docs`.
