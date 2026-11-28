# Outgoing mail

Contractum sends notification mail, such as subscriber notices and test emails, through the mail
service. By default the mail service uses the SMTP server from your Helm values. A Global admin can
store a different setup instead: an SMTP server or Microsoft Graph. This page is for administrators.
It explains how a stored setup is kept safe and what a save needs.

## How stored secrets are protected

A stored setup holds one secret: the SMTP password or the Graph client secret.

- **Encrypted on arrival.** Identity encrypts a secret before storing it. The key pair comes from
  Kubernetes Secrets.
- **Identity can only encrypt.** It holds the public key, so it can seal a secret but never read
  one back.
- **Only the mail service can decrypt.** It holds the private key and opens a secret only when it
  sends a message.
- **Tied to its destination.** A secret belongs to the server and account you entered it for.
  If someone changes the stored server in the database, the secret no longer opens.
- **Never read back.** No page, API answer, export, log line or audit event shows a secret. The
  settings show only whether a secret is set, not set or unreadable.

A secret is unreadable when the mail service cannot open it, for example after its key was
replaced. Enter the secret again to fix it.

## Changes take effect at once

The next message uses the saved setup. You do not restart any service.

## Saving a mail setup

A Global admin saves the setup with `PUT /api/v1/identity/settings/mail`. The save needs an
interactive sign-in. A personal access token or a service-account key cannot save mail settings.

A save is refused, and nothing changes, unless it follows these rules:

- **Enter the secret again when mail goes somewhere new.** Changing the SMTP server, port,
  encryption or user name, or the Graph tenant, client ID or mailbox, needs the password or client
  secret in the same save. A stored secret is never reused for a new destination. The answer is
  422 `mail-secret-required`.
- **Enter your own password.** Changing where mail goes, or entering a secret, needs the password
  of the admin who saves. A missing password is 403 `step-up-required` and a wrong one is 403
  `step-up-invalid`. A wrong password counts towards the sign-in lockout, like a wrong sign-in.
- **Sign in locally to save.** An account that signs in with Microsoft has no password in
  Contractum, so a save from it answers 403 `step-up-required`. Use a local Global admin.
- **Expiry dates need neither.** Changing only the date the Graph client secret expires needs no
  secret and no password.
- **Helm may hold the setup.** When `smtp.managedByHelm` is `true`, the Helm values are the setup
  and a save answers 409 `settings-managed-by-helm`.
- **The mail service must answer.** A save checks with the mail service first. If it cannot be
  reached, the save answers 503 `service-unavailable`.
- **A secret has at most 256 bytes.** A longer or empty secret is 422.

Saving one method removes the stored secret of the other method and keeps its other fields.
Saving the same values again writes nothing.

To return to the Helm default, send `DELETE /api/v1/identity/settings/mail`. A reset needs no
password. It removes the stored setup and both stored secrets, and it works even while Helm manages
mail.

Every save and every reset is audited as one `settings.updated` event. The event says whether each
secret was set, replaced or cleared. It never holds a secret.
