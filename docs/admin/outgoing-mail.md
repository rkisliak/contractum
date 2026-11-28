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

The next message uses the saved setup. You do not restart any service. The mail service asks
identity for the setup before every message, so every mail pod switches at the same time.

Helm has the final say. With `smtp.managedByHelm` set, or with the Mailpit evaluation on, the mail
service uses the Helm values and does not ask identity at all. A saved setup is always used as a
whole. The Helm password is never sent to a server you entered, and a saved setup that cannot be
used is refused, not swapped for the Helm server.

If you replace a password at the mail server and in Contractum at about the same time, the first
message can meet the old one. When the server refuses the password, the mail service looks for a
newer saved setup and tries once more if it finds one.

If identity cannot be reached, the mail service keeps using the last setup it got for at most 15
minutes (`mail.configMaxStaleS` caps it). After that, or when identity refuses it, it sends nothing
and answers `mail-config-unavailable`. A freshly started mail pod has nothing to keep.

## Saving a mail setup

A Global admin saves the setup with `PUT /api/v1/identity/settings/mail`. The save needs an
interactive sign-in. A personal access token or a service-account key cannot save mail settings.

A save is refused, and nothing changes, unless it follows these rules:

- **Enter the secret again when mail goes somewhere new.** Changing the SMTP server, port,
  encryption or user name, or the Graph tenant, client ID or mailbox, needs the password or client
  secret in the same save. A stored secret is never reused for a new destination. The answer is
  422 `mail-secret-required`.
- **Use a server that mail may reach.** A new SMTP server or port is checked when you save. The
  port must be one the mail service allows, the host must pass the optional host list, and the name
  must resolve to addresses that are allowed. Loopback, link-local and similar addresses are
  refused; private company addresses are fine. The answer is 422 with "This host could not be used."
  or "This port is not allowed." and never says which rule refused it. The mail service checks again
  at every send.
- **Confirm the change.** Changing where mail goes, or entering a secret, needs a confirmation
  from the admin who saves. A local admin sends their own password. A missing password is 403
  `step-up-required` and a wrong one is 403 `step-up-invalid`. A wrong password counts towards the
  sign-in lockout, like a wrong sign-in. An admin who signs in with Microsoft confirms with a fresh
  Microsoft sign-in instead (see below).
- **Expiry dates need neither.** Changing only the date the Graph client secret expires needs no
  secret and no confirmation.
- **Helm may hold the setup.** When `smtp.managedByHelm` is `true`, the Helm values are the setup
  and a save answers 409 `settings-managed-by-helm`.
- **The mail service must answer.** A save checks with the mail service first. If it cannot be
  reached, the save answers 503 `service-unavailable`.
- **A secret has at most 256 bytes.** A longer or empty secret is 422.

Saving one method removes the stored secret of the other method and keeps its other fields.
Saving the same values again writes nothing.

To return to the Helm default, send `DELETE /api/v1/identity/settings/mail`. A reset needs no
confirmation. It removes the stored setup and both stored secrets, and it works even while Helm manages
mail.

Every save and every reset is audited as one `settings.updated` event. The event says whether each
secret was set, replaced or cleared. It never holds a secret.

## Admins who sign in with Microsoft

A Global admin who signs in with Microsoft has no password in Contractum. Before the mail form
opens for a change, Microsoft asks them to sign in again. The confirmation lasts 10 minutes and
works once: one save uses it up, and the next change asks again. A save that is refused leaves it
usable until it runs out.

Two API calls make this work, and the web app makes them for you:

1. `POST /api/v1/identity/settings/mail/step-up/start` returns a one-time `nonce`, valid for 5
   minutes. The app sends it to Microsoft with a forced sign-in.
2. `POST /api/v1/identity/settings/mail/step-up` takes the ID token Microsoft returns and answers a
   one-time `grant`, valid for 10 minutes. The save sends it as `step_up_grant`.

The ID token must be signed by your tenant and be meant for the web app. It must carry the nonce and
the admin's own object ID, and show a sign-in no older than 5 minutes. Only Microsoft admins can use these
calls; a local admin gets 403 `step-up-unavailable`. A token that fails a check is 403
`step-up-invalid`, never 401, so the admin stays signed in. If the ID token has no `auth_time`, the
answer is 403 `step-up-unavailable`: add the claim as described in
[the Entra setup guide](entra-setup.md#5-web-ui-sign-in-spa-app-registration). A local Global admin
can always save with their password.

## Testing the setup

A Global admin can send a test email with the saved setup. It goes to the admin's own address and
to nobody else, and the request cannot name another one.

- **Whose address.** A local admin needs an email in their profile. A Microsoft admin's address is
  their sign-in name, and only when that name is an email address. Otherwise the test is refused
  with 409 `mail-test-no-address` or `mail-test-address-unusable` before anything is sent.
- **The result.** Every test answers with one outcome: `accepted`, one of the messages in
  the tables on this page and on the troubleshooting page, or `mail-unreachable`. The last one
  means the mail service could not be asked. The address is returned only when the message was
  accepted.
- **Limits.** At most 5 tests in 10 minutes per admin, and 30 per hour per identity process. The
  last test (result, time and who) is kept, and each test is audited with its outcome only.
- **Last send.** The mail service reports the result of its most recent send to identity, so the
  Mail tab can show it next to the last test. A test counts as a send.

### Test results

The Mail tab and the API show one result for each test. A result means "the mail server took the
message", never "the recipient got it".

| Result | What to check |
|--------|---------------|
| Accepted by server | The server took the message. Check your inbox: accepted does not mean delivered. |
| Could not connect | The server may be down or refusing connections. It also covers hosts and ports the platform does not allow. Check the host, the port and the allowed lists. |
| Secure connection failed | The certificate is not trusted or does not match the host name. Check the host name and the encryption setting. |
| Encryption not offered | The server has no STARTTLS on this port. Choose Implicit TLS or another port. |
| Sign-in rejected | The user name or password was refused. Enter the password again and save. |
| Address refused | The server refused your address as a recipient. |
| Address deferred | The server could not take the message for your address right now. Try again later. |
| Message rejected | The server refused the message. Check the sender address and the server's rules for the account. |
| Server busy | The server asked the platform to try again later. |
| Setup incomplete | A required value is missing from the saved setup. |
| Stored secret cannot be read | Enter the password or client secret again and save. |
| Mail setup unavailable | The mail service could not load its setup. Try again shortly. |
| Email is not configured | The mail service has no server on this deployment. |
| Client credentials refused | Microsoft refused the tenant ID, client ID or client secret. Check them and that the secret has not expired. |
| Not allowed to send | Microsoft refused to send as this mailbox. Check that `Mail.Send` has admin consent and, if you restricted it, that this mailbox is in scope. A new restriction can take 30 minutes to 2 hours to apply. |
| Microsoft is throttling | Microsoft Graph is throttling requests. Try again shortly. |
| Graph not reached | The result from Microsoft is not known. The message may still have been sent, so check the mailbox's Sent Items before trying again. |
| Graph returned an error | Microsoft answered with an error that no other result covers. |
| Mail service not reached | The platform could not reach the mail service. Try again shortly. |
| Failed | The mail service could not send the message and gave no known reason. |

The codes behind the Microsoft Graph results are in the table in the next section.

## Sending through Microsoft Graph

Choose Microsoft Graph when your mail goes through Microsoft 365. Enter four things in the mail
setup: the tenant ID, the client ID, the client secret and the sender mailbox. The client ID and
secret belong to an app registration made for mail only. Identity's directory app cannot send
mail and this app cannot read the directory. See
[the Entra setup guide](entra-setup.md#13-mail-app-registration).

- **One sender.** Every message is sent from the sender mailbox you entered. Nobody else can
  choose the sender, and the notification sender name is the display name.
- **A copy is kept.** Each message is saved in the Sent Items folder of that mailbox.
- **Accepted is not delivered.** A successful test says "accepted by the server". Microsoft
  confirms that it took the message, not that the recipient received it. Graph reports nothing
  per recipient, so every recipient counts as accepted.
- **Limited retries.** The mail service waits and tries again only when Microsoft asks it to slow
  down, for at most 30 seconds in total, or when the connection never started. After a refused
  sign-in token it fetches a new token and tries once more. It never retries after a server
  error or a timeout once the message was sent, because that could send the message twice. A
  failed send is retried later by the notice worker, not by the mail service.
- **Four at a time.** Each mail pod sends at most four messages to Microsoft at once.

When a send fails, the test result and the troubleshooting page show one of these messages:

| Message | Meaning |
|---------|---------|
| `graph-token-refused` | Microsoft refused the client ID or secret. The secret may be wrong or expired. |
| `graph-forbidden` | Microsoft refused to send as this mailbox. Check the `Mail.Send` permission and any mailbox restriction. |
| `graph-throttled` | Microsoft asked the service to slow down and the wait was too long. |
| `graph-unreachable` | Microsoft could not be reached in time. |
| `graph-error` | Microsoft answered with an error that no other message covers. |

The pod needs to reach `login.microsoftonline.com` and `graph.microsoft.com`. See
[Mail is not delivered](troubleshooting.md#mail-is-not-delivered) for what to check first.
