---
name: mail-service
description: Change the mail service (request contract, refused-recipient and 503 rules, SMTP TLS modes and the smtp_password secret, the counts-only logging rule) without letting a caller choose the sender or leak content.
---

# mail-service

Use when changing `mail/src/dc_mail/` or `dc_core.mail`, or when wiring a new caller of
`POST /internal/v1/mail/send`.

1. **Request contract.** `dc_core.mail.MailSendIn` is `to` (1..20 addresses), `subject` and plain
   `text`, with `extra="forbid"`. There is no sender, Bcc or header field and there must not be
   one: From comes from the stored sender, else `MailSettings.smtp_from`. Address, subject and text
   validators raise fixed messages so a 422 never echoes what was submitted. The response is `MailSendOut(accepted,
   refused, deferred)`. A change to either model is a change for every caller; update both sides
   together.
2. **Refusals are counts, not errors.** A partially or fully refused recipient list
   (`SMTPRecipientsRefused` or a non-empty refused map) is still `200` with the counts. `deferred` is
   the temporary (SMTP 4xx) part of `refused`. The caller decides what a refusal means; the contracts
   worker retries when anything is deferred.
3. **503 mapping.** Every failed send is `503 mail-delivery-failed` with a `code` from the closed
   `dc_core.mail.MailOutcome` set (`connection-failed`, `tls-failed`, `tls-required`,
   `credentials-rejected`, `server-busy`, `server-rejected`, `smtp-not-configured`, `incomplete`,
   `secret-unreadable`, `graph-error` ...). `smtp.classify` is the only exception-to-code mapping; add a
   case there and in `test_outcome_codes.py`, never format a server reply into a code. All of them are
   `DeliveryFailed` and leave through `transport.deliver`, the one dispatch (SMTP, and `GraphTransport`;
   `graph.classify_graph` is the only Graph status-to-code mapping, and Graph retries only a 429, a
   connection that never started and one 401 after a forced token refresh). When identity cannot
   answer the config pull and no answer younger than the stale bound exists, or identity refuses it, the answer is
   `503 mail-config-unavailable`. The service retries only a rotated credential (once) and the Graph
   cases above; the contracts delivery worker retries the rest.
4. **TLS and credentials.** `DC_SMTP_TLS` is `none`, `starttls` (default, runs before login) or
   `implicit`. Both TLS modes use the one `verified_tls_context()` in `smtp.py` (certificate required,
   host name checked, TLS 1.2 minimum, passed explicitly to `SMTP_SSL` and `starttls`); never build
   another context. `none` is a dev mode (Mailpit): `MailSettings` refuses it at startup unless
   `is_internal_smtp_host(host)` (loopback, a single-label name such as `mailpit`, `.svc` or
   `.svc.cluster.local`) and refuses it together with a username (no credentials without TLS).
   The check is on the name syntax, not on what the name resolves to: a single-label name relies on
   the resolver search list, so a host with a corporate search domain could resolve it externally.
   No explicit allow-list of plaintext hosts exists.
   `tests/repo/test_mail_plaintext_hosts.py` proves compose.yaml and the Helm mailpit branch pass
   the validator. `DC_SMTP_USERNAME` plus the password log in only when both are set; one without
   the other fails settings validation at startup. The password is read only from the secret file
   `/run/secrets/smtp_password` (the `smtp_password` key of the mail Kubernetes Secret); the
   environment source drops it, and it must never be added to a Helm env value or to compose
   `environment:`.
5. **Guard and pin an admin-set SMTP host.** Only `source == "admin"` is guarded; the env, Helm and
   Mailpit default is operator-controlled and has only its startup validation. `transport.deliver` calls
   `guards.resolve_destination` on every send: the port allow-list always applies, the host
   allow-list only when `DC_MAIL_ALLOWED_HOSTS` is set (the pure checks `smtp_port_allowed`,
   `smtp_host_allowed` and `denied_address` live in `dc_core.mail` so identity reuses them at save
   time; never use `webhook_host_allowed`, an empty list means any host here). DNS is resolved
   fresh each time (no cache), and one denied answer refuses the whole host. `smtp.send(...,
   pinned_ips=...)` connects only to the validated addresses, in order, through `PinnedSMTP` or
   `PinnedSMTP_SSL`, while STARTTLS and implicit TLS still verify the certificate against the
   stored name through the one `verified_tls_context()`. Every refusal (port, host, address, no
   answer) is `connection-failed`, so the reply never says which rule refused, and no host or
   address goes into an exception or a log line. `_get_socket` is a private `smtplib` hook: a test
   pins that it exists. EHLO uses an explicit `local_hostname` (the From domain, else `localhost`)
   so `socket.getfqdn` never runs. Tests use `mail/tests/unit/smtp_tls_sink.py` (`TlsSmtpSink`: EHLO,
   STARTTLS, implicit TLS, AUTH, peer addresses; `make_test_ca`: a throwaway CA trusted through
   `SSL_CERT_FILE`); the sink lives on loopback, so tests of the full path stub
   `guards.resolve_destination` or `guards._system_resolver`.
6. **Per-send config.** `effective.resolve_effective` picks the source per send: Mailpit evaluation,
   then Helm management (both use `DC_SMTP_*` and never ask identity), then a saved setup, then the
   `DC_SMTP_*` default. In the open mode every send asks identity for the saved setup
   (`MailConfigClient`, caller's own bearer, `If-None-Match`). A saved setup is used whole and its
   secret is opened by `resolve_effective` with `PrivateKeyRing` (`DC_MAIL_SECRET_KEY_DIR`, every
   `mail_secret_private*.pem`, rechecked at most every 30 s and at once for an unknown key id). Never
   fall back to `DC_SMTP_*` for a saved setup, and never combine the Helm password with a saved host.
   The stale bound (`DC_MAIL_CONFIG_MAX_STALE_S`, ceiling 900 s) is measured from identity's last 200
   or 304 with an injectable clock; 401, 403, 409 and other statuses are `ConfigRefused` and never use
   the cache. `credentials-rejected` and `graph-token-refused` refetch once without `If-None-Match` and
   retry once only when the ETag changed. `StatusReporter` posts each outcome to `MAIL_STATUS_PATH` in
   the background (bounded, 60 s per outcome, never retried). Any change here needs a row in the
   matrix test (`test_effective_config.py`) and must keep `test_mail_canary.py` green.
7. **Logging rule.** Log request id, principal id, recipient count, accepted, refused and an outcome
   code (`sent`, `partial`, `refused`, or a failure code of the closed set, or `config-unavailable`).
   Never addresses, subject, body, SMTP reply text, host or the password.
8. **Authorization.** The route is `require("mail:send")` on the internal `PolicyRouter`; the body
   is read only after the policy dependency ran. Any new route gets a policy and a walker entry in
   `mail/tests/unit/test_route_policies.py`, and any new problem slug a row in
   `docs/user/api-guide.md` ("Problem details").
9. **Operator settings and About.** The `DC_MAIL_*` settings (mode flags, allowed hosts and ports,
   stale bound with a 900 s ceiling, operator-only Graph URLs) are validated in `MailSettings` and stop the
   service at startup with a message that names the setting. An empty host list means any host. The About
   (`setting_defaults.mail`) is built per request by `mail_about_defaults`; keep it free of secrets and
   keep lists sorted.
10. **Imports.** Only `dc_core` and `dc_auth`. No database, outbox or audit events here.
11. **Verify.** `uv run pytest -m unit mail shared/dc-core tests/repo`, `uv run mypy mail/src`,
   `uv run lint-imports`. Tests use the in-process SMTP sink in `test_mail_service.py`, the TLS sink above,
   `structlog.testing.capture_logs` for the logging rule, and the walker for route policies.
