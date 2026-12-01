# Runtime settings

This page lists the platform settings that a Global admin can change while Contractum runs,
without a redeploy. Each table gives the setting as the web app shows it, its API field, its
default and the values it allows. The settings live on **Administration > Settings** in the web
app, and under `/api/v1/identity/settings` in the API.

## How settings work

- **Helm values stay the defaults.** Identity stores only the values an admin saved (the
  *overrides*), one record per section. A field that was never saved uses the owning service's
  Helm or environment value. To change a default, set the environment variable through the
  service's `extraEnv` in your values (for example `identity.extraEnv`), then run `helm upgrade`.
- **Secrets are never shown.** Secrets stay in Kubernetes Secrets, with one exception: the
  password or client secret an admin saves for outgoing mail. Identity stores that secret only in
  sealed form, which only the mail service can open. No page, export or audit event shows it. The
  settings pages show only metadata about secrets, such as an expiry date.
- **Who may change them.** Only a Global admin may read and change settings. A change needs an
  interactive sign-in: a personal access token or a service-account key cannot change settings.
- **Every change is audited.** Each effective save writes one audit event (`settings.updated`, or
  `settings.imported` for an import). Saving the same values again writes nothing.
- **Concurrent edits are refused.** A section save through the API needs `If-Match` with the
  section's ETag (`"<section>-r<revision>"`), so two admins cannot overwrite each other.
- **Bounds always apply.** Each setting has limits, listed in the tables on this page. A value
  outside them is refused.
- **Reset to default.** Each field has a reset button that removes the override. The **Mail** tab
  has one **Reset to default** for the whole saved setup.

### When a change takes effect

Identity caches its own reads for 5 seconds. The other services read the sections they need from
identity and cache them for 30 seconds. If identity cannot answer, a service keeps its last good
value. It uses its Helm or environment default only when it never read the section. The audit
retention is the exception: audit takes it from the newest settings event in its own log.

| Section | Read by |
|---------|---------|
| Entra | identity |
| Notifications | contracts and mail |
| Mail | identity; the mail service asks it before every message, so a save applies at once (no 30 second cache) |
| Governance | contracts and validation |
| Sign-in & security | identity only (never sent to another service) |
| Platform | identity serves the banner; audit reads the retention from the settings events it already stores |

## Entra

| Setting (API field) | Default | Allowed | Effect |
|---------------------|---------|---------|--------|
| **Default tenant** (`default_tenant_id`) | the only configured tenant, if exactly one is configured | a configured tenant id (GUID shape) | The tenant that register calls and directory searches use when they name none. |
| **Default owner for registered Entra identities** (`default_owner_folder_id`) | none | Root or an Organization | Pre-fills the owner in the register dialogs. |

The Entra overview on this tab is view only: the tenants, the issuers, the Graph client, the
secret expiry and a connection test. Which issuers are trusted stays in Helm (`auth.issuers`). See
[Microsoft Entra ID setup](entra-setup.md#settings-in-the-web-app).

## Notifications

A change reaches the delivery worker, the sunset reminders and the mail service within about 30
seconds.

| Setting (API field) | Default (environment variable) | Allowed | Effect |
|---------------------|--------------------------------|---------|--------|
| **Email templates** (`email_templates`) | built-in texts | subject 1 to 200 characters, body 1 to 8000; only the listed `{placeholders}`, plain substitution | The subject and body of the email for each event type. |
| **Sender name** and **Sender address** (`sender`) | mail `DC_SMTP_FROM`, set by the chart from `smtp.from` | name up to 100 characters | The sender of notification mail. Mail through Microsoft Graph does not use the address. |
| **Retry delays (seconds)** (`retry_schedule_s`) | contracts `DC_NOTIFY_RETRY_SCHEDULE_S` (60, 300, 1800, 7200, 21600, 43200) | 1 to 10 entries, each 10 to 86400 | The wait before each new delivery attempt. |
| **Maximum attempts** (`max_attempts`) | contracts `DC_NOTIFY_MAX_ATTEMPTS` (7) | 1 to 20 | Delivery attempts per notice and channel. |
| **Reminder lead times (days before sunset)** (`sunset_lead_days`) | contracts `DC_SUNSET_LEAD_DAYS` (30 and 7) | 1 to 5 entries, each 1 to 365, no duplicates | When sunset reminders go out. |
| **Allowed webhook hosts** (`webhook_allowed_hosts`) | empty | up to 100 entries: an exact host or `*.example.com` | The hosts a webhook may call. |

**Email templates.** A template exists for each notice type, plus **Other notices** for any type
without its own. The body can use these parts:

- `{details}`: the card, event, contract and version lines.
- `{breaking_changes}`: the breaking changes per pinned version. Only for
  **Published with breaking changes**.
- `{affected_contracts}`: the card's affected contracts and pinned versions, then the term page
  link. Only for **Glossary term changed (breaking)**.
- `{term_url}`: the term page path, `/glossary/terms/<term id>`. Only for
  **Glossary term changed (breaking)**.

A part that does not apply to the notice is left empty. The default subject of a breaking term
notice is "A glossary term your subscription depends on changed". A body you saved before
`{affected_contracts}` existed does not show the list until you add the placeholder.

**Allowed webhook hosts.**

- The list is required. An empty list allows **no** webhook host.
- At its first start, contracts fills the list once from the hosts of existing webhook channels.
  A host you remove later is never put back.
- The list only narrows. Webhooks still must use HTTPS and a public address. An IPv6 address that
  carries an IPv4 address is judged by the IPv4 address too. The tab shows the HTTPS rule but
  cannot turn it off.
- `DC_WEBHOOK_ALLOWED_PRIVATE_HOSTS` (chart `notifications.webhookAllowedPrivateHosts`) can only be
  set in Helm. It loosens the rules against private addresses, so the web app can never widen it.
- If contracts cannot read the list at all, it refuses every webhook. Saving a card with a webhook
  URL answers 503 `settings-unavailable`. Webhook deliveries wait a minute without using up an
  attempt.

**Test email.** The tab can send a test email through the mail service to an address you type. An
admin can send at most 5 per 10 minutes, and the audit event records only the recipient's domain.

## Mail

The mail section holds the saved outgoing mail setup. That is the provider (SMTP or Microsoft
Graph), its server or its tenant and mailbox, and the date the Graph client secret expires. The
password or client secret is not part of the section.

- **Own route.** Mail is saved only through `PUT /api/v1/identity/settings/mail` and cleared with
  `DELETE`, never through the generic section save. The generic save refuses it with 409
  `settings-dedicated-route` and writes nothing. What a save needs is in
  [Saving a mail setup](outgoing-mail.md#saving-a-mail-setup).
- **State, never a secret.** The settings list adds a state to this section:
  - which setup is in use, where it comes from (Helm, admin or default) and the active server;
  - for each secret, only its state: set, not set or unreadable;
  - the last test and the last send result.
- **Expiry warning.** The state gives the days left until the Graph client secret expires, and a
  level. The level is a warning from 30 days, danger from 7 days and expired on the day itself. Days count from the
  UTC date, so the level changes at midnight UTC. A Global admin sees the same warning above every
  Administration page, and the **Mail** tab shows it once.

The steps on the **Mail** tab are in
[Set up mail in the web app](outgoing-mail.md#set-up-mail-in-the-web-app).

## Governance

| Setting (API field) | Default (environment variable) | Allowed | Effect |
|---------------------|--------------------------------|---------|--------|
| **Grace period (days)** (`mandatory_warn_days`) | validation `DC_MANDATORY_WARN_DAYS` (14) | 0 to 365 | How long a new mandatory rule-set version only warns before it blocks. |
| **Default ODCS version** (`default_odcs_api_version`) | contracts `DC_DEFAULT_ODCS_API_VERSION` (`v3.2.0`) | a version this deployment supports; otherwise the environment value applies | The ODCS version of new contracts. |
| **Require a reason to unpublish or deprecate** (`require_lifecycle_reason`) | contracts `DC_REQUIRE_LIFECYCLE_REASON` (off) | on or off | Whether unpublish and deprecate need a reason. |

The grace period is read when a rule set becomes mandatory, and when a version of a mandatory set
is published. The database migrations that create the built-in rule sets, or add a version of one,
read only the environment value. The chart's migration Job does not pass `extraEnv`. So on a first
install, and on an upgrade that adds a built-in version, those versions use the default of 14
days.

## Sign-in & security

The web app shows some durations in minutes or hours. The API fields and the environment variables
hold seconds.

| Setting (API field) | Default (identity environment variable) | Allowed | Effect |
|---------------------|-----------------------------------------|---------|--------|
| **Local sign-in** (`local_signin_enabled`) | on | on or off | Whether users can sign in with a Contractum password. |
| **Microsoft sign-in** (`microsoft_signin_enabled`) | on when an Entra issuer is configured | on or off; never on without an Entra issuer | Whether users can sign in with Microsoft Entra. |
| **Longest lifetime (days)** (`credential_max_ttl_days`) | `DC_CREDENTIAL_MAX_TTL_DAYS` (365) | 1 to 3650 | The longest lifetime of a new personal access token or service-account key. Existing tokens keep theirs. |
| **Maximum active access tokens per owner** (`max_active_tokens`) | `DC_MAX_ACTIVE_TOKENS` (10) | 1 to 1000 | Live personal access tokens per user, and keys per service account. |
| **Maximum sessions per user** (`max_sessions_per_user`) | `DC_MAX_SESSIONS_PER_USER` (5) | 1 to 100 | Signed-in sessions per user at one time. |
| **Session length (hours)** (`session_max_s`) | `DC_SESSION_MAX_S` (604800 seconds, 7 days) | 3600 to 7776000 seconds | The longest session, counted from sign-in. |
| **Idle timeout (minutes)** (`idle_timeout_s`) | `DC_REFRESH_TOKEN_TTL_S` (43200 seconds, 12 hours) | 900 to 604800 seconds, and at most the session length | How long a session lasts without use. |
| **Failed attempts per account** (`lockout_account_threshold`) | `DC_THROTTLE_ACCOUNT_THRESHOLD` (5) | 3 to 20 | Failed sign-ins before an account is locked for a while. |
| **Failed attempts per address** (`lockout_ip_threshold`) | `DC_THROTTLE_IP_THRESHOLD` (20) | 10 to 500 | Failed sign-ins before a client address is locked for a while. |
| **Longest lock (minutes)** (`lockout_max_lock_s`) | `DC_THROTTLE_MAX_LOCK_S` (900 seconds) | 60 to 86400 seconds | The longest lock after failed sign-ins. |
| **Minimum length** (`password_min_length`) | 12 | 12 to 128 | The shortest password a user can set. |
| **Require an upper-case letter**, **Require a lower-case letter**, **Require a digit**, **Require a symbol** (`password_require_upper`, `password_require_lower`, `password_require_digit`, `password_require_symbol`) | off | on or off, each | The character classes a new password needs. |

- **Sessions.** A password sign-in beyond the session limit ends that user's oldest session (one
  `user.sessions_evicted` audit event). The sign-in itself is never refused. A lowered limit
  changes nothing until the user's next sign-in.
- **Passwords.** The rules apply to new passwords only (a password change or a new user), never
  at sign-in.

### Sign-in lockout safety

Saving or importing this section is refused (422 or 409 `signin-lockout-risk`, no audit event)
when it would:

- turn off both sign-in methods;
- turn off the method the acting admin is signed in with;
- turn off local sign-in when no Entra issuer is configured and no active Entra Global admin
  exists;
- turn off Microsoft sign-in when no active local Global admin exists.

When a method is off:

- local sign-in and session refresh answer 403 `sign-in-method-disabled`, before the password is
  checked and without counting a failure;
- Entra user tokens are refused with the same problem.

Personal access tokens, service-account keys and Entra service principals are not sign-ins and
keep working. Access tokens that were already issued expire within their normal lifetime
(15 minutes).

If a mistaken change leaves nobody able to sign in, follow
[Locked out of sign-in](troubleshooting.md#locked-out-of-sign-in).

## Platform

| Setting (API field) | Default (environment variable) | Allowed | Effect |
|---------------------|--------------------------------|---------|--------|
| **Announcement banner** (`banner`) | none | text 1 to 500 characters; severity `info` or `warning`; optional start and end time | A banner above every page between its start and end time. |
| **Audit events** (`audit_retention_days`) | audit `DC_RETENTION_DAYS` (unset: keep every event) | `0` keeps every event; otherwise 90 to 36500 days | How long the audit service keeps events. |

The **About** card on the **Platform** tab is view only. It starts with the platform version of
the web app, for example "Contractum X.Y.Z". Then it shows each service's version, commit, build
time, database state and migration head.

One release gives every component the same version (`dev` for a local build). A service on another
version is marked **Different version** (see
[Troubleshooting](troubleshooting.md#a-component-shows-different-version)). Identity reads these
details from the other services, which the default NetworkPolicies allow.

### Audit retention

- The audit service deletes events older than the effective retention. It runs every
  `DC_RETENTION_INTERVAL_S` (3600) seconds, in batches of `DC_RETENTION_BATCH` (5000), at most
  `DC_RETENTION_MAX_BATCHES` (100) batches per run. A database lock makes sure only one replica
  works at a time.
- The effective value is the newest saved setting, otherwise `DC_RETENTION_DAYS`. The value never
  goes below `DC_RETENTION_MIN_DAYS` (90). The service refuses to start with a floor below 30.
- Settings events are **never** deleted, so the job cannot erase its own configuration.
- Each run that deleted events writes one `audit.retention_applied` event (retention days,
  cutoff, count).
- These variables are set on the audit service with `audit.extraEnv`.

## Export and import

- **Export** downloads a versioned `contractum-settings` JSON file of the saved overrides. The file
  holds no secrets, and its mail section holds values only.
- **Import** shows the differences first (a dry run), then applies them as one audited event. The
  same checks as a normal save apply, including the sign-in lockout safety.
- **Import cannot change where mail is sent.** Import refuses a mail section that changes where
  mail goes. That covers the provider, the SMTP host, port, encryption and user name, and the Graph
  tenant, client ID and mailbox. The answer is 422 `settings-import-invalid`. Only the Graph client secret expiry
  date can change by import, and an import never touches a stored secret.
