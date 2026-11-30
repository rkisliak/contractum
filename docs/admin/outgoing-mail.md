# Outgoing mail

Contractum sends notification mail, such as subscriber notices and test emails, through the mail
service. By default, the mail service uses the SMTP server from your Helm values. A Global admin can
store a different setup instead: an SMTP server or Microsoft Graph.

This page is for Global admins and operators. It helps you choose a method and set it up. It also
explains what a save needs and how Contractum protects the stored secrets.

## Choose a method

Pick the method that matches the mail system your company already runs.

| | SMTP | Microsoft Graph |
|---|------|-----------------|
| You enter | Host, port, encryption, user name and password | Tenant ID, client ID, client secret and sender mailbox |
| Signs in as | A mailbox or relay account | A mail-only app registration in Microsoft Entra |
| Sender | The sender address on the **Notifications** tab | The mailbox you enter |
| Copy of each message | Whatever the server keeps | Saved in the Sent Items folder of the mailbox |
| Fits | A company relay or any standard mail server | Microsoft 365 |
| Watch for | Microsoft's timeline (checked 2026-11-28) turns SMTP password sign-in off by default for existing Microsoft 365 tenants at the end of December 2026 (see [Sources](#sources)) | Restrict `Mail.Send` to one mailbox, and replace the client secret before it expires |

For SMTP on Microsoft 365 or Gmail, see [Provider presets](#provider-presets). For Microsoft Graph,
see [Register the mail app in Microsoft Entra](#register-the-mail-app-in-microsoft-entra).

Until an admin saves a setup, mail uses the SMTP values from your Helm chart. The default
`smtp.host` is a placeholder (`smtp.example.com`), so set it or save a setup before you rely on
mail.

## Set up mail in the web app

Save a mail setup on the **Mail** tab. You need a Global admin account and the details of your mail
server or of the mail app in Microsoft Entra.

1. Open **Administration > Settings > Mail**. Only a Global admin sees the tab.
2. Read the **Active setup** card. It shows the delivery method (SMTP, Microsoft Graph or Mailpit
   evaluation) and where the setup comes from (**Helm**, **Admin** or **Default**). It also shows
   the server or mailbox, the last test, the last send and, for Graph, when the client secret
   expires. A result reads **Never** until the first test or send.
3. Choose a delivery method: **SMTP** or **Microsoft Graph**. Saving one method removes the stored
   secret of the other.
4. For SMTP, fill in the server. A **Provider preset** for Microsoft 365 or Google Workspace fills
   only the host, port and encryption, and you can still edit them (see
   [Provider presets](#provider-presets)). Encryption is STARTTLS or Implicit TLS, and you cannot
   turn it off.
5. For Microsoft Graph, enter the tenant ID, the client ID, the client secret, the sender mailbox
   and, optionally, the date the secret expires. The card warns you to restrict the app to that one
   mailbox, because Contractum cannot tell whether you did. The steps are in
   [Register the mail app in Microsoft Entra](#register-the-mail-app-in-microsoft-entra) and
   [Restrict the mail app to one mailbox](#restrict-graph-mailsend-to-one-mailbox).
6. Type the password or client secret. The tab then shows it as **Set** and never shows it again.
   - To change it, press **Replace password** or **Replace client secret**.
   - If you change the server, user name, tenant, client ID or mailbox, enter it again.
   - A typed value stays in its field until you save, or until you press **Keep current password**
     or **Keep current client secret**. That holds even after you change those details back.
7. Confirm the change with your own password. The tab asks for it when you change where mail goes
   or enter a secret. A wrong password shows on that field and does not sign you out. A change to
   only the expiry date needs no password.
8. Press **Save mail settings**. The next message uses the new setup, with no restart.
9. Press **Send test email** on the **Active setup** card and check your inbox (see
   [Testing the setup](#testing-the-setup)).

**Reset to default** appears once an admin setup is saved. It asks for a confirmation, needs no
password, and removes the saved setup and its stored secret.

What the tab shows in other cases:

- **Helm manages mail.** The tab shows a **Managed in Helm (view only)** card and no form. Change
  the values in Helm and run `helm upgrade`.
- **Mailpit evaluation is on.** A warning says mail goes to the built-in test inbox. The form
  still saves, but Contractum does not use the saved setup until you turn the evaluation off in
  Helm (see [Switch from Mailpit to your mail server](#switch-from-mailpit-to-your-mail-server)).
- **A stored secret cannot be read.** A notice asks you to enter it again.
- **You sign in with Microsoft.** You have no Contractum password, so the tab shows the setup and
  a **Change mail setup** card with **Edit mail setup**. Microsoft asks you to sign in again, then
  sends you back to the tab. The tab says **You confirmed it's you.** and opens the form without a
  password field. The details are in
  [Admins who sign in with Microsoft](#admins-who-sign-in-with-microsoft).

## Provider presets

The **Provider preset** list on the **Mail** tab fills the host, port and encryption. You can edit
them afterwards. A preset never fills the user name or password.

| Preset | Host | Port | Encryption |
|--------|------|------|------------|
| Microsoft 365 / Exchange Online | `smtp.office365.com` | 587 | STARTTLS |
| Google Workspace / Gmail | `smtp.gmail.com` | 587 | STARTTLS |
| Custom server | your own | your own | your own |

Microsoft 365:

- The user name is the full address of the mailbox that sends. SMTP sign-in must be turned on for
  that mailbox.
- A message sent as a different address needs the Send As permission on that mailbox.
- Port 465 does not work with Microsoft 365. Use 587.
- Microsoft limits SMTP submission to 30 messages a minute and 10,000 recipients a day per mailbox.
- Microsoft's published timeline (checked 2026-11-28, see [Sources](#sources)) turns SMTP
  password sign-in off by default for existing tenants at the end of December 2026. An Exchange
  admin can turn it on again. Tenants created after December 2026 do not have it at all, and the
  timeline gives the second half of 2027 for the final removal. For Microsoft 365,
  [Microsoft Graph](#register-the-mail-app-in-microsoft-entra) is the safer choice.

Google Workspace and Gmail:

- Google accepts port 587 with STARTTLS or port 465 with implicit TLS on `smtp.gmail.com`.
- Use the full address as the user name. An account with 2-Step Verification needs an app
  password instead of the account password. Google does not recommend app passwords, and an
  organization account may not be allowed to create one.

Both providers change these rules from time to time. The [Sources](#sources) section lists the
pages checked and when.

## Mailpit evaluation

Mailpit is a mail catcher for trying Contractum out. With `mailpit.enabled: true` in your Helm
values, the chart runs it in the cluster and the mail service sends every message to it. Nothing
reaches a real recipient.

- **It overrides everything else.** The `smtp.*` Helm values and any setup saved in the web app are
  not used while Mailpit is on. A saved setup is kept, not deleted.
- **The Mail tab says so.** The **Active setup** card shows **Mailpit (evaluation)** and a warning.
  The form still saves, but the saved setup waits for you to turn Mailpit off.
- **A test email goes to Mailpit too.** It shows **Accepted by server**, and the message sits in the
  Mailpit inbox.
- **Read the inbox.** Mailpit has no route through the gateway. Forward its port and open the page:

  ```bash
  kubectl -n contractum port-forward service/mailpit 8025:8025
  ```

  Then browse to `http://localhost:8025`.

Use Mailpit only for evaluation. It takes mail as plain text inside the cluster and keeps what
it receives.

## Switch from Mailpit to your mail server

Do this when the evaluation is over and mail should reach real recipients. You need access to the
Helm values and a Global admin account.

> [!WARNING]
> A setup saved while Mailpit was on becomes active again the moment you turn Mailpit off. Check
> the **Mail** tab first, so mail does not go to a server you forgot about.

1. Set `mailpit.enabled: false` in your values and run `helm upgrade`. The mail pods restart and
   stop using Mailpit.
2. Open **Administration > Settings > Mail**. The **Active setup** card shows the setup that is
   active now, and where it comes from.
3. Save the setup you want, as described in [Saving a mail setup](#saving-a-mail-setup). Skip this
   step if you want the `smtp.*` Helm values to be the setup. In that case, set `smtp.host` and the
   other values. Add `smtp_password` to the `dc-mail` Secret if the server needs one. Set
   `smtp.managedByHelm: true` so the web app cannot change them.
4. Press **Send test email** and check your inbox. Accepted does not mean delivered.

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

- **Enter the secret again when mail goes somewhere new.** A change to where mail goes needs the
  password or client secret in the same save. That covers the SMTP server, port, encryption and
  user name, and the Graph tenant, client ID and mailbox. A stored secret is never reused for a new
  destination. The answer is 422 `mail-secret-required`.
- **Use a server that mail may reach.** A new SMTP server or port is checked when you save:
  - The port must be on the allowed list (by default 25, 465, 587 and 2525).
  - The host must be on the host list, when your operator set one.
  - The name must resolve, and every address it resolves to must be allowed. Loopback and
    link-local addresses are refused, and so are cloud metadata addresses.
  - An IPv6 address that carries an IPv4 address (IPv4-mapped, 6to4, NAT64 or Teredo) is judged by
    the IPv4 address inside it, so `::ffff:127.0.0.1` is refused like `127.0.0.1`. In the
    local-use NAT64 block `64:ff9b:1::/48`, the position of the IPv4 address depends on the prefix
    your network uses. The address is then refused when any possible position holds a refused
    address.
  - An IP address typed in place of a name follows the same rules, and is refused when a host list
    is set.
  - Private company addresses are fine, because relays live there.

  The answer is 422 with "This host could not be used." or "This port is not allowed." and never
  says which rule refused it. The mail service checks again at every send, so a name that later
  points to a refused address fails even though it worked when you saved.
- **Confirm the change.** Changing where mail goes, or entering a secret, needs a confirmation
  from the admin who saves. A local admin sends their own password. A missing password is 403
  `step-up-required` and a wrong one is 403 `step-up-invalid`. A wrong password counts towards the
  sign-in lockout, like a wrong sign-in. An admin who signs in with Microsoft confirms with a fresh
  Microsoft sign-in instead (see
  [Admins who sign in with Microsoft](#admins-who-sign-in-with-microsoft)).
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
confirmation. It removes the stored setup and both stored secrets, and it works even while Helm
manages mail.

Every save and every reset is audited as one `settings.updated` event. The event says whether each
secret was set, replaced or cleared. It never holds a secret.

## Admins who sign in with Microsoft

A Global admin who signs in with Microsoft has no password in Contractum. Before the mail form
opens for a change, Microsoft asks them to sign in again. The confirmation lasts 10 minutes and
works once: one save uses it up, and the next change asks again. A save that is refused leaves it
usable until it runs out.

In the web app:

- After the new sign-in, the browser's Back button skips the sign-in page and keeps the
  confirmation.
- Typed secrets are not kept when you have to sign in again.
- When the confirmation ran out or was refused, the tab says **Sign in again to save.** and closes
  the form.
- **Send test email** and **Reset to default** work without a new sign-in.
- When the tab says that re-authentication is not available, a Global admin with a local account
  can change mail.

Two API calls make this work, and the web app makes them for you:

1. `POST /api/v1/identity/settings/mail/step-up/start` returns a one-time `nonce`, valid for 5
   minutes. The app sends it to Microsoft with a forced sign-in.
2. `POST /api/v1/identity/settings/mail/step-up` takes the ID token Microsoft returns and answers a
   one-time `grant`, valid for 10 minutes. The save sends it as `step_up_grant`.

The ID token must be signed by your tenant and be meant for the web app. It must carry the nonce
and the admin's own object ID. Its sign-in may be at most 5 minutes old, unless the operator set
`DC_MAIL_STEP_UP_MAX_AUTH_AGE_S`. Only Microsoft admins can use these calls; a local admin gets 403
`step-up-unavailable`.

A token that fails a check is 403 `step-up-invalid`, never 401, so the admin stays signed in. If
the ID token has no `auth_time`, the answer is 403 `step-up-unavailable`: add the claim as
described in [the Entra setup guide](entra-setup.md#set-up-web-ui-sign-in). A local Global admin
can always save with their password.

## Testing the setup

A Global admin can send a test email with the saved setup. It goes to the admin's own address and
to nobody else, and the request cannot name another one.

- **Whose address.** A local admin needs an email address in their profile: open **Account
  settings > Profile** and fill in **Email address**. A Microsoft admin's address is their sign-in
  name, and only when that name is an email address. Otherwise the test is refused with 409
  `mail-test-no-address` or `mail-test-address-unusable` before anything is sent.
- **The result.** Every test answers with one outcome from [Test results](#test-results). The
  address is returned only when the message was accepted.
- **Limits.** At most 5 tests in 10 minutes per admin, and 30 per hour per identity process. The
  last test (result, time and who) is kept, and each test is audited with its outcome only.
- **Last send.** The mail service reports the result of its most recent send to identity, so the
  Mail tab can show it next to the last test. A test counts as a send.
- **Saved setup only.** **Send test email** on the **Active setup** card tests the saved setup,
  never changes you have not saved. The dialog says so when the form differs from the saved setup.
  It shows one result and never claims the message arrived. The card then shows the result as
  **Last test**, also when you close the dialog before the answer arrives.

### Test results

The Mail tab and the API show one result for each test. A result means "the mail server took the
message", never "the recipient got it".

The **Code** column is the `code` the API returns with 503 `mail-delivery-failed` and that the
mail service logs with `mail_send_failed`. The **Notifications** tab test writes it as `mail-` and
the code, for example `mail-credentials-rejected`. Operator checks for each code, such as Helm
values and Secret keys, are in [Mail is not delivered](troubleshooting.md#mail-is-not-delivered).

| Result | Code | What to check |
|--------|------|---------------|
| Accepted by server | `accepted` | The server took the message. Check your inbox: accepted does not mean delivered. |
| Could not connect | `connection-failed` | The server may be down, refusing connections or not answering in time. It also covers names, addresses, hosts and ports the platform does not allow (see [Saving a mail setup](#saving-a-mail-setup)). Check the host, the port and the allowed lists. |
| Secure connection failed | `tls-failed` | The certificate is not trusted or does not match the host name. Check the host name and the encryption setting. |
| Encryption not offered | `tls-required` | The server has no STARTTLS on this port. Choose Implicit TLS or another port. |
| Sign-in rejected | `credentials-rejected` | The user name or password was refused. Enter the password again and save. The mail service has already looked for a newer saved setup and tried once more. |
| Address refused | `recipient-refused` | The server refused your address as a recipient. |
| Address deferred | `recipient-deferred` | The server could not take the message for your address right now. Try again later. |
| Message rejected | `server-rejected` | The server refused the message for good. Check the sender address and the server's rules for the account. |
| Server busy | `server-busy` | The server answered with a temporary error. It clears on its own, and the notice worker tries again. |
| Setup incomplete | `incomplete` | A required value is missing from the saved setup. |
| Stored secret cannot be read | `secret-unreadable` | The stored secret cannot be opened. Enter the password or client secret again and save. |
| Mail setup unavailable | `config-unavailable` | The mail service could not load its setup from identity, so it sent nothing. Try again shortly. The API answers 503 `mail-config-unavailable`. |
| Email is not configured | `smtp-not-configured` | The mail service has no server: `smtp.host` is empty and no setup is saved. |
| Client credentials refused | `graph-token-refused` | Microsoft refused the tenant ID, client ID or client secret. Check them and that the secret has not expired. |
| Not allowed to send | `graph-forbidden` | Microsoft refused to send as this mailbox. Check that the app may send as it: `Mail.Send` with admin consent, or an Exchange assignment that includes this mailbox. A new restriction can take 30 minutes to 2 hours to apply. |
| Microsoft is throttling | `graph-throttled` | Microsoft asked the service to slow down for longer than it waits. Try again shortly; the notice worker tries again later. |
| Graph not reached | `graph-unreachable` | No answer came from Microsoft in time, or the connection failed. The message may still have been sent, so check the mailbox's Sent Items before trying again. |
| Graph returned an error | `graph-error` | Microsoft answered with an error that no other result covers, such as a server error. The mail service does not retry it, so the message is not sent twice. |
| Mail service not reached | `mail-unreachable` | The platform could not reach the mail service. Try again shortly. Only a test returns this result. |
| Failed | any other code | The mail service could not send the message and gave no known reason. |

## Sending through Microsoft Graph

Choose Microsoft Graph when your mail goes through Microsoft 365. Enter four things in the mail
setup: the tenant ID, the client ID, the client secret and the sender mailbox. The client ID and
secret belong to an app registration made for mail only. Identity's directory app cannot send
mail and this app cannot read the directory. The steps are in
[Register the mail app in Microsoft Entra](#register-the-mail-app-in-microsoft-entra).

- **One sender.** Every message is sent from the sender mailbox you entered. Nobody else can
  choose the sender, and the notification sender name is the display name.
- **A copy is kept.** Each message is saved in the Sent Items folder of that mailbox.
- **Accepted is not delivered.** A successful test says "accepted by the server". Microsoft
  confirms that it took the message, not that the recipient received it. Graph reports nothing
  per recipient, so every recipient counts as accepted.
- **Limited retries.** The mail service tries again in two cases. When Microsoft asks it to slow
  down, it waits for at most 30 seconds in total. When the connection never started, it tries
  again at once. After a refused sign-in token, it fetches a new token and tries once more.

  It never retries after a server error or a timeout once the message was sent, because that
  could send the message twice. The notice worker retries a failed send later.
- **Four at a time.** Each mail pod sends at most four messages to Microsoft at once.

A failed send through Graph has one of the `graph-*` codes in [Test results](#test-results). The
pod needs to reach `login.microsoftonline.com` and `graph.microsoft.com`. See
[Mail is not delivered](troubleshooting.md#mail-is-not-delivered) for what to check first.

## Register the mail app in Microsoft Entra

Do this once to send mail through Microsoft Graph. You need permission to register apps in your
Microsoft Entra tenant, a mailbox that sends the mail, and a Global admin account in Contractum.

Mail uses its own app registration. Do not reuse the app that identity uses to read the directory
(see [Entra setup](entra-setup.md#register-the-identity-graph-app)). That
app can only read, and the mail app can only send, so neither can do what the other does.

1. In the Microsoft Entra admin center, open **App registrations** and choose **New registration**.
   Name it, for example, `Contractum mail`. Choose a single-tenant account type. Leave the redirect
   URI empty.
2. On the **Overview** page, copy the **Application (client) ID** and the **Directory (tenant) ID**.
3. Open **Certificates & secrets** and create a client secret. Copy its value at once, because
   Microsoft shows it only once. Write down the expiry date.
4. Open **API permissions**, choose **Add a permission**, then **Microsoft Graph** and
   **Application permissions**, and add `Mail.Send`.
5. Decide who the app may send as. The app can send as any mailbox in the tenant once an admin
   grants `Mail.Send` tenant-wide. Restrict it to one mailbox instead, as described in
   [Restrict the mail app to one mailbox](#restrict-graph-mailsend-to-one-mailbox), and do not
   grant tenant-wide consent. Choose **Grant admin consent** only if you accept that the app can
   send as everyone.
6. In Contractum, open **Administration > Settings > Mail** and choose **Microsoft Graph**. Enter
   the tenant ID, the client ID, the client secret and the sender mailbox. Enter the expiry date
   from step 3 in **Client secret expiry**. Contractum warns every Global admin 30 and 7 days
   before that date, and again once it has passed. Press **Save mail settings**.
7. Send a test email after the restriction is in place, as the last step of the next section.

Replace the client secret before it expires: create a new one in Entra, then press **Replace
client secret** on the **Mail** tab and enter the new expiry date. An expired secret shows as
**Client credentials refused**.

## Restrict Graph Mail.Send to one mailbox

By default, `Mail.Send` as an application permission lets the app send as any mailbox in your
tenant. Exchange RBAC for Applications limits it to the mailbox Contractum needs. You assign the
Exchange role `Application Mail.Send` to the app and scope it to that mailbox.

> [!WARNING]
> Contractum never checks whether this restriction is in place. It cannot read it. The mail app
> stays able to send as everyone until you finish every step in this section, including the
> removal of the tenant-wide consent.

You need to be a member of the Organization Management role group in Exchange Online, or have the
Exchange Administrator role in Microsoft Entra. Connect with `Connect-ExchangeOnline` in
PowerShell. In the commands, `<client id>` is the **Application (client) ID** of the mail app.
`<object id>` is the **Object ID** of the same app on the **Enterprise applications** page. Do not
take it from **App registrations**, which shows a different value.

1. Create the Exchange pointer to the app:

   ```powershell
   New-ServicePrincipal -AppId <client id> -ObjectId <object id> -DisplayName "Contractum mail"
   ```

2. Create a scope that matches only the sender mailbox:

   ```powershell
   New-ManagementScope -Name "Contractum mail sender" -RecipientRestrictionFilter "PrimarySmtpAddress -eq 'notifications@example.com'"
   ```

3. Give the app the send role on that scope only:

   ```powershell
   New-ManagementRoleAssignment -App <object id> -Role "Application Mail.Send" -CustomResourceScope "Contractum mail sender"
   ```

4. Check the result. The first command must show `InScope` as `True` for the sender mailbox. Run
   the second one with any other mailbox, which must show `False`:

   ```powershell
   Test-ServicePrincipalAuthorization -Identity <object id> -Resource notifications@example.com
   Test-ServicePrincipalAuthorization -Identity <object id> -Resource someone.else@example.com
   ```

5. Remove any tenant-wide `Mail.Send` consent. In the Entra admin center, open the mail app under
   **App registrations**, open **API permissions**, and choose **Revoke admin consent** for
   `Mail.Send` if a grant exists. The two grants add up, so a tenant-wide one cancels the scope.
   The test in step 4 ignores Entra consent and cannot show this.
6. Wait 30 minutes to 2 hours. Exchange caches permissions, and a change takes that long to apply
   to an app that is in use. The check in step 4 skips the cache.
7. Open **Administration > Settings > Mail** and press **Send test email**. Check your inbox.

If the test says **Not allowed to send** after the wait, the sender mailbox is probably outside
the scope. Run the check in step 4 for it.

## What stays with the operator

Your operator sets these in the Helm values. The web app cannot change them, and they limit what
an admin can save. All are described in
[Deploy on Kubernetes](deploy-kubernetes.md#configure-the-release).

| Value | Default | What it does |
|-------|---------|--------------|
| `smtp.managedByHelm` | `false` | The `smtp.*` values are the setup, and a save answers 409. |
| `mailpit.enabled` | `false` | All mail goes to Mailpit, and a saved setup is not used. |
| `smtp.allowedHosts` | empty | The SMTP hosts an admin may enter. Empty allows any host that passes the address checks. |
| `smtp.allowedPorts` | 25, 465, 587, 2525 | The SMTP ports an admin may enter. |
| `mail.configMaxStaleS` | 900 | The most seconds mail keeps sending when identity cannot be reached. |
| `mail.graph.baseUrl` and `mail.graph.tokenUrlTemplate` | Microsoft's public addresses | The Graph and sign-in addresses. Change them only for a national cloud, and change both. The token is asked for the Graph in `baseUrl`. |
| `mail.secretKeys.check` | `true` | An install or upgrade stops when the mail key pair is missing. |

The mail key pair lives in two Kubernetes Secrets: the public key in `dc-identity` and the private
key in `dc-mail`. Back up `dc-mail` together with the databases. Without the private key, an admin
must enter every stored password and client secret again. See
[Add the mail key pair to an existing release](upgrade-backup.md#add-the-mail-key-pair-to-an-existing-release).

## Residual risks

These risks remain after every control on this page. Know them before you hand out the Global
admin role.

- **A Global admin can point mail at any host.** Unless Helm restricts it, a Global admin can enter
  any SMTP host that passes the address checks. Set `smtp.allowedHosts` to name the hosts you accept,
  or `smtp.managedByHelm` to take the choice away.
- **Private addresses are allowed.** Company relays live on private networks, so the mail service
  accepts private addresses. That includes a cloud metadata address in a private IPv6 range, such as
  `fd00:ec2::254`. A host list is the control that closes it.
- **The private key opens every stored secret.** Whoever controls the mail service's private key can
  read the saved passwords and client secrets. That includes secrets in old database backups, made
  before a secret was replaced. Limit who can read the `dc-mail` Secret and its backups.
- **Accepted is not delivered.** The mail server or Microsoft took the message. Contractum cannot
  tell whether the recipient got it.

## Sources

These pages back the provider facts on this page. Each one was read on the date shown. Check them
again before you rely on a date or a limit, because the providers change them.

- [RBAC for Applications in Exchange Online](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac)
  on Microsoft Learn (checked 2026-11-28) covers the cmdlets and the `Application Mail.Send`
  role. It also covers grants that add up and the cache of 30 minutes to 2 hours.
- [New-ManagementScope](https://learn.microsoft.com/en-us/powershell/module/exchange/new-managementscope)
  on Microsoft Learn (checked 2026-11-28) covers the recipient filter of a scope.
- [user sendMail](https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0)
  on Microsoft Learn (checked 2026-11-28) covers the `Mail.Send` application permission, the 202 answer and Sent Items by default.
- [Updated SMTP AUTH basic authentication timeline](https://techcommunity.microsoft.com/blog/exchange/updated-exchange-online-smtp-auth-basic-authentication-deprecation-timeline/4489835)
  by the Exchange Team (checked 2026-11-28) covers the default-off date for existing tenants at the end of December 2026.
- [Send email from a device or application using Microsoft 365](https://learn.microsoft.com/en-us/exchange/mail-flow-best-practices/how-to-set-up-a-multifunction-device-or-application-to-send-email-using-microsoft-365-or-office-365)
  on Microsoft Learn (checked 2026-11-28) covers `smtp.office365.com`, port 587, STARTTLS, SMTP sign-in per mailbox and the limits.
- [Send email from a printer, scanner or app](https://support.google.com/a/answer/176600) by Google
  (checked 2026-11-28) covers `smtp.gmail.com`, ports 587 and 465 and app passwords.
- [Sign in with app passwords](https://support.google.com/accounts/answer/185833) by Google
  (checked 2026-11-28) covers what an app password is and when you can use one.
