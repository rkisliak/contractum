# mail (package `dc_mail`, workspace member `dc-mail`)

Sends one plain-text notification email over SMTP or Microsoft Graph on behalf of other services.

## What this module owns

- `POST /internal/v1/mail/send`: internal only, not in OpenAPI, never routed by the gateway, reachable
  on the backend network only. Wire models `MailSendIn` / `MailSendOut` live in `dc_core.mail`,
  shared with the caller (the contracts delivery worker).
- Delivery through one dispatch (`transport.deliver`): SMTP through stdlib `smtplib` in a worker
  thread (`asyncio.to_thread`), and Microsoft Graph `sendMail` (`graph.py`). SMTP TLS modes
  `none`, `starttls` and `implicit`, and `MailSettings` (`DC_SMTP_*`, the password only from the
  secret file `/run/secrets/smtp_password`: the `smtp_password` key of the mail Kubernetes Secret,
  `dc-mail` by default). These are the default, used when no mail setup is saved in the platform
  settings, and the only source in the Helm and Mailpit modes. STARTTLS and implicit TLS share one
  verified context
  (`verified_tls_context`: certificate and host name checked, TLS 1.2 minimum). `none` is accepted
  only for a loopback, single-label (service name such as `mailpit`) or cluster `.svc` host and
  never with credentials; any other host fails settings validation at startup.
- Which setup a send uses is decided per send in `effective.resolve_effective`, in this order:
  Mailpit evaluation (`DC_SMTP_*`), Helm management (`DC_SMTP_*`, password included), a setup saved
  by an admin, then the `DC_SMTP_*` default. In the first two modes identity is never asked. Each
  source is used whole: the Helm password is never combined with a saved host, and a saved setup
  that cannot be used is a refusal, never a fall back to `DC_SMTP_*`.
- The saved mail setup: when the mode is open, every send asks identity for it
  (`MailConfigClient`, the caller's own bearer, `If-None-Match` of the last answer; a 304 keeps the
  cached answer), so a save is effective on the next send of every replica. A saved SMTP setup is
  used with its host, port, TLS mode and user name, the password opened by the mail private key; a
  saved Graph setup is used with its tenant, client and mailbox and the opened client secret. If
  identity cannot be reached (connection error, timeout, 5xx), the last answer is used for at most
  `DC_MAIL_CONFIG_MAX_STALE_S` (default and ceiling 900 s) after identity's last 200 or 304; later,
  or with no earlier answer (a fresh pod), the send is refused with 503 `mail-config-unavailable`.
  A 401, 403, 409, any other status or an unusable body is refused at once, never answered from the
  cache, and a refusal drops the cached answer.
- After `credentials-rejected` or `graph-token-refused` the setup is fetched once more without
  `If-None-Match`; only if its ETag differs (a rotation just happened) is the send retried, once.
  This is the only retry besides the Graph rules below, and happens before any message data is sent.
- The private key ring (`PrivateKeyRing`) loads every `mail_secret_private*.pem` in
  `DC_MAIL_SECRET_KEY_DIR` (default `/run/secrets`) and derives each key id from the key itself. It
  looks at the files at most every 30 s and reloads when one appears, changes or goes away; an
  envelope that names a key id the ring does not hold, and the About call, make it look at once. An
  empty or unreadable directory, or a garbage file, is a smaller ring and never a crash: the default
  path keeps working and a saved setup answers `secret-unreadable`. A password that does not open
  for the destination identity served (a changed host, port, TLS mode or user name) is refused
  before any connection is made.
- After every send the outcome code is reported to identity's status route with the caller's bearer
  (`StatusReporter`): in the background through a bounded queue, at most once per 60 s for the same
  outcome (a different outcome at once), never retried, and a full queue drops the report. It never
  delays or changes the answer of a send. The route is `MAIL_STATUS_PATH`.
- Admin-set SMTP destinations are guarded on every send (`guards.py`): the port allow-list always
  applies, the host allow-list when one is set, the host is resolved fresh and refused as a whole if
  any answer is a denied address (`dc_core.mail.denied_address`, which judges an IPv6 form that embeds
  IPv4 by the IPv4 address), and the connection goes only to the validated addresses (`PinnedSMTP`,
  certificate still checked against the host name). The Helm and Mailpit sources are not guarded.
- Every failed send is `503 mail-delivery-failed` with a `code` from the closed set in
  `dc_core.mail.MailOutcome`. `smtp.classify` is the only mapping from an SMTP or socket exception to a
  code; no server reply, host, address or exception text reaches a problem body or a log line. A
  rejected login (`credentials-rejected`) is distinct from `connection-failed` and `server-busy`.
- Operator settings, checked at startup (an invalid value stops the service and names the setting):
  `DC_MAIL_MANAGED_BY_HELM` and `DC_MAIL_MAILPIT_EVALUATION` (flags that give the mode `helm`,
  `mailpit` (wins over Helm) or `open`), `DC_MAIL_ALLOWED_HOSTS` (JSON array of `host` or `*.domain`;
  unset, empty or `[]` means any host), `DC_MAIL_ALLOWED_PORTS` (default 25, 465, 587, 2525; never
  empty), `DC_MAIL_CONFIG_MAX_STALE_S` (default and ceiling 900) and the operator-only (env, never an admin
  setting) `DC_MAIL_GRAPH_BASE_URL`, `DC_MAIL_GRAPH_TOKEN_URL_TEMPLATE` (must hold `{tenant_id}`) and
  `DC_MAIL_GRAPH_TIMEOUT_S`. The Graph URLs are https unless the host is a single-label or `.svc` name.
  The token scope is the origin of `DC_MAIL_GRAPH_BASE_URL` plus `/.default` (`graph.graph_scope`).
- Graph sends as the stored mailbox only (`from` is the mailbox plus the Notifications sender name,
  `SEND_DISPLAY_NAME` drops the name), keeps a copy in Sent Items and answers 202 as accepted, never
  delivered. It retries only a 429 (within a bounded total wait), a connection that never started
  and one 401 after one forced token refresh; a 5xx or a timeout after the request went out is never
  retried, so a message cannot be sent twice. At most four requests run at once per process. The
  restriction of `Mail.Send` to one mailbox is the tenant admin's job and is never read from a token.
- No database, no outbox, no audit events and no retries beyond those Graph rules. The contracts
  delivery worker owns retries and the record of what was sent; this service answers once per call.

## What it must never import

Services import only the `dc_*` libraries. This module imports `dc_core` and `dc_auth` and nothing
else: never `dc_identity`, `dc_contracts`, `dc_validation` or `dc_audit`. Authorization reaches
identity over HTTP through `dc_auth.remote`. The `dc_*` libraries never import services.
`uv run lint-imports` enforces it.

## Key files and entry points

- `src/dc_mail/main.py`: `create_mail_app` (`uvicorn --factory dc_mail.main:create_mail_app`) and
  the one route `send_mail`.
- `src/dc_mail/smtp.py`: `render` (a `MailMessage` to the wire message), `SmtpConnection` (one
  send's destination from either source), `send(connection, ...)`, `classify(exc)`,
  `SmtpUnavailable` (a `DeliveryFailed` that carries a closed `code` only).
  `src/dc_mail/transport.py`: `MailMessage`, `DeliveryFailed`, `Transports`, `build_transports`,
  `deliver`. `src/dc_mail/graph.py`: `GraphTokenProvider` (client credentials over `dc_core.http`,
  cached per tenant, client id and secret fingerprint, refreshed single-flight), `GraphTransport`
  and `classify_graph`, the only mapping from a Graph status or exception to a `graph-*` code.
- `src/dc_mail/config_client.py`: `MailConfigClient` (`get`, `fetch`, injectable clock),
  `ConfigUnavailable`, `ConfigRefused`. `src/dc_mail/effective.py`: `resolve_effective` (mailpit,
  helm, saved or default setup) and `EffectiveMailConfig`. `src/dc_mail/keyring.py`:
  `PrivateKeyRing` (`keys`, `kids`, `refresh`). `src/dc_mail/status_client.py`: `StatusReporter`.
  `src/dc_mail/guards.py`: `resolve_destination`. `smtp.py` also holds `PinnedSMTP` and
  `PinnedSMTP_SSL`; `Transports` carries the `settings` the guards read.
- `src/dc_mail/main.py` also holds `resolve_sender` and `settings_client_hook`. Mail's About reports
  `setting_defaults` computed on every request: `notifications.sender.address` (`DC_SMTP_FROM`) and
  `mail` with `mode`, sorted `allowed_hosts` (or null) and `allowed_ports`, the sorted `key_ids` of the
  loaded private keys (public fingerprints, a key added later shows up) and the `DC_SMTP_*` view with
  `password_set`. Nothing secret is in it.
- `src/dc_mail/settings.py`: `MailSettings`.
- `shared/dc-core/src/dc_core/mail.py`: `MailSendIn`, `MailSendOut`, `MAIL_SEND_PATH`, the caps.

## Tests

- Unit (no Docker; an in-process SMTP sink): `uv run pytest -m unit mail`
- Route policy walker: `mail/tests/unit/test_route_policies.py`.
- Service behaviour: `mail/tests/unit/test_mail_service.py`; the saved setup, key ring and config
  pull: `mail/tests/unit/test_admin_config_send.py`; the precedence matrix and the rotation retry:
  `test_effective_config.py`; the stale bound: `test_config_client.py`; key ring reload:
  `test_keyring.py`; the write-back: `test_status_writeback.py`; the leak check with a planted
  secret: `test_mail_canary.py` (helpers in `route_helpers.py`); the settings, modes and About:
  `mail/tests/unit/test_modes_about.py`; the failure codes and the dispatch:
  `mail/tests/unit/test_outcome_codes.py`; Graph: `test_graph_token.py` and `test_graph_transport.py`
  (respx, injectable sleep).
- Types: `uv run mypy mail/src`. Whole repo gate: `bash scripts/ci.sh`.

## Platform rules that apply here

- The route is declared with `require("mail:send")` on a `PolicyRouter` and listed in the walker
  test. Only the notifier service account and Global admins hold `mail:send`.
- The saved mail setup is read per send and never replaced by `DC_SMTP_*` when it is saved but
  unusable; logs carry only an outcome code for it, never the host, address or password. The opened
  secret lives only in memory for one send and appears in no response, log line or report.
- From comes from the platform settings store, never from the caller: the service
  reads `notifications.sender` (`name`, `address`) from identity with the request's own bearer
  (`RuntimeSettingsClient`, 30 s cache `DC_SETTINGS_TTL_S`, last good value kept) and uses
  `DC_SMTP_FROM` for an address that is not stored or cannot be read. A caller cannot choose the
  sender, Bcc or headers: the request model forbids extra fields and control characters in
  addresses and subject.
- Logs carry the request id, principal id and counts plus an outcome code, never addresses, the
  subject, the body or the SMTP password.
- Errors are RFC 9457 problems with `urn:dc:problem:<slug>` types listed in
  `docs/user/api-guide.md` ("Problem details");
  every slug raised here must be documented there, and so must every `code`.

## Skills

- `.claude/skills/mail-service/SKILL.md`: request contract, refusal and 503 rules, TLS and secret,
  logging rule, how to test.
- Repo-level skills (for example run-stack, add-route, add-migration, security-first and
  keep-docs-current) live in the root `.claude/skills/`.
