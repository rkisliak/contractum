# Microsoft Entra ID setup

This guide takes an operator from an empty Microsoft Entra tenant to a Contractum release that
admits Entra users and service principals. You need an Entra admin who can register apps and
grant admin consent, and access to the Helm release.

The guide uses placeholders only. Replace `<tenant-id>`, `<api-client-id>`, `<graph-client-id>` and
`<spa-client-id>` with your own GUIDs. No secret value belongs in a values file or a repository:
the Graph client secret is a key in the identity Kubernetes Secret.

To try Entra sign-in locally without a tenant, the compose development stack ships a mock identity
provider. See [the local stack guide](../dev/local-stack.md#mock-identity-provider-and-fake-graph).
Never use it in production.

## How Entra access works

A token only proves who the caller is. What the caller may do comes from two places: registration
in Contractum (admission) and grants. Identity resolves both against Microsoft Graph. That is why
the API app emits no groups claim, and why identity needs its own Graph application.

## Register the apps in Entra

Create these registrations in the tenant: in the Entra admin center, open **App registrations**.

### Register the API app

The API app is the audience of every token.

1. Choose **New registration** with the supported account types "Accounts in this organizational
   directory only" (single tenant). Note the Application (client) ID: this is `<api-client-id>`.
2. Open **Expose an API**. Set the Application ID URI (the default `api://<api-client-id>` is fine) and add
   one delegated scope, for example `Contracts.Access`, so a user token can be requested.
3. Open **App roles** and create one application role named `Contracts.Access` for daemon callers, with the
   allowed member type **Applications**. Contractum does not require `roles` in a token, because
   admission by registration is the gate. But only a daemon that holds the role may ask for a
   token for this API.
4. Open **Manifest** and set:

   ```json
   {
     "requestedAccessTokenVersion": 2,
     "groupMembershipClaims": null
   }
   ```

   `requestedAccessTokenVersion` is the current name of the legacy `accessTokenAcceptedVersion`.
   Left at `null` or `1`, Entra issues v1 tokens (a different issuer and audience form), and
   Contractum answers 401 to every one of them. `groupMembershipClaims` must stay `null`: group
   membership always comes from Graph, never from a token. This also removes the 200-group overage
   case from the token.

### Register the identity Graph app

Identity reads the directory through this app.

1. Choose **New registration**, single tenant. Make it multi-tenant only when you connect more than
   one tenant (see [Connect another tenant](#connect-another-tenant)). Note its Application (client)
   ID: this is `<graph-client-id>`.
2. Open **Certificates & secrets**, create a client secret and copy its value once into the identity
   Secret (see [Set the Graph settings of identity](#set-the-graph-settings-of-identity)). Do not
   paste it anywhere else.
3. Open **API permissions** and add these three Microsoft Graph **Application permissions** (not
   delegated), then choose "Grant admin consent for <tenant>":

   | Permission | Used for |
   |------------|----------|
   | `User.Read.All` | A user's group memberships and enabled state, and the directory search for users |
   | `Application.Read.All` | A service principal's group memberships and enabled state, the directory search for applications, and the client secret expiry |
   | `GroupMember.Read.All` | Reading a group at registration, the directory search for groups, and an Entra group's live member list |

   The calls behind them:

   - `User.Read.All`: `GET /users/{id}/transitiveMemberOf`, `accountEnabled` and
     `GET /users?$search`.
   - `Application.Read.All`: `GET /servicePrincipals/{id}/transitiveMemberOf`, `accountEnabled`,
     `GET /servicePrincipals?$search` and `?$filter=appId eq '<guid>'`.
   - `GroupMember.Read.All`: `GET /groups/{id}`, `GET /groups?$search` and
     `GET /groups/{id}/transitiveMembers`.

   All three are read-only. Every directory search sends `ConsistencyLevel: eventual` (Graph
   requires it for `$search`), asks for at most 20 items and never follows a next link.
   `Directory.Read.All` is broader than needed and is not requested, not even as a fallback.

   **Permission exceptions.** Microsoft documents `GroupMember.Read.All` as covering
   `GET /groups/{id}`, which identity calls when a group is registered. If your tenant refuses it, registering a group
   (`POST /api/v1/identity/entra/groups`) answers 503, because identity treats a Graph 401 or 403
   as an outage. The only known fallback is the read-only application permission `Group.Read.All`.
   Add it, or any other permission beyond the three, only after your security team approves it.
   Record the approval: who, when, the exact permission, the failing call and its error.

   The same applies to the admin directory search. Microsoft lists `GroupMember.Read.All` as the
   least-privileged application permission for listing groups, so group search should work with
   it. If the tenant refuses `GET /groups?$search`, searching groups answers 503 (the dialog says
   the directory cannot be searched), and entering a group's object ID still registers it.

   The Entra group page lists the group's members live, from `GET /groups/{id}/transitiveMembers`
   with `$select=id,displayName,mail,userPrincipalName,appId,accountEnabled`, `$count=true` and
   `ConsistencyLevel: eventual`. Nested groups are expanded, at most 200 members are shown, and
   the answer is cached for 30 seconds. `GroupMember.Read.All` covers it. Contractum never stores
   Entra membership, so the list is always what Entra reports now. A Graph refusal or outage shows
   a warning on the card, not an error page.

### Register the mail app

You need this app only when you send mail through Microsoft Graph. Mail uses its own app
registration, separate from the identity Graph app. The reason is least privilege: the directory
app can only read, and this one can only send mail. Neither app can do what the other does.

The steps are on [Outgoing mail](outgoing-mail.md#register-the-mail-app-in-microsoft-entra): the
registration, the client secret and its expiry, and the `Mail.Send` permission. Then restrict that
permission to the sender mailbox, as described in
[Restrict the mail app to one mailbox](outgoing-mail.md#restrict-graph-mailsend-to-one-mailbox).
Never put the client secret in a values file.

The Graph addresses are Helm values only: `mail.graph.baseUrl` and `mail.graph.tokenUrlTemplate`.
Change them only for a national cloud, and then set both to that cloud's addresses. Mail asks for
its token for the Graph in `mail.graph.baseUrl`. For example, `https://graph.microsoft.us/v1.0`
gets a token for `https://graph.microsoft.us/.default`.

### Register clients for testing and pipelines

- A delegated client, for user access tokens: a SPA or native registration with the redirect URI
  your test tool needs. Give it permission to the API app's `Contracts.Access` scope.
- A daemon client: a registration with a client secret or certificate. Assign it the API app's
  `Contracts.Access` application role. Do this under **Enterprise applications**, the API app,
  **Users and groups**, or in the client's API permissions with admin consent. The client requests
  tokens with `scope=<api-client-id>/.default`.

A token for this API must be a **v2 access token**: `ver` is `2.0`, `iss` is
`https://login.microsoftonline.com/<tenant-id>/v2.0` and `aud` is the bare `<api-client-id>`
GUID. An ID token for the same user (no `scp`) is refused.

## Configure the release

### Add the issuer entry

The chart passes `auth.issuers` to every service as `DC_AUTH_ISSUERS`. Add one entry for the
tenant and keep the local issuer as the first entry:

```yaml
auth:
  issuers:
    - issuer: http://identity:8000
      jwks_uri: http://identity:8000/.well-known/jwks.json
      audiences: [contractum]
      namespace: local
    - issuer: https://login.microsoftonline.com/<tenant-id>/v2.0
      jwks_uri: https://login.microsoftonline.com/<tenant-id>/discovery/v2.0/keys
      audiences: ["<api-client-id>"]
      namespace: entra
      kind: entra
      tenant_id: "<tenant-id>"
```

`tenant_id` is a lowercase GUID. The namespaces `entra` and `sa` are reserved: no generic OIDC
entry may use them. The gateway does no authentication, so this entry is the only place a tenant
is trusted.

### Set the Graph settings of identity

| Setting | How to set it |
|---------|---------------|
| Graph client id | `auth.graph.clientId: "<graph-client-id>"` (the chart sets `DC_GRAPH_CLIENT_ID`) |
| Graph client secret | the key `graph_client_secret` in the `dc-identity` Secret, holding only the client secret value |
| Graph base URL | `auth.graph.baseUrl`, default `https://graph.microsoft.com/v1.0`; leave it |
| Graph token URL | `auth.graph.tokenUrlTemplate`, default `https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token` (must contain `{tenant_id}`); change it only for a sovereign cloud or a proxy |
| Graph scope | `DC_GRAPH_SCOPE` through `identity.extraEnv`, default `https://graph.microsoft.com/.default` |
| Directory cache | `DC_DIRECTORY_CACHE_TTL_S` through `identity.extraEnv`, default `60`; the bound on revocation lag (see [Operations](#operations)) |

`create-secrets.sh` puts a random placeholder into `graph_client_secret`. Replace it with the real
client secret, for example:

```bash
kubectl -n contractum get secret dc-identity -o json \
  | jq --arg v "$(printf %s "$GRAPH_CLIENT_SECRET" | base64 | tr -d '\n')" '.data.graph_client_secret=$v' \
  | kubectl apply -f -
kubectl -n contractum rollout restart deployment/identity
```

Only identity uses this app and its secret. The mail service has its own app registration (see
[Register the mail app](#register-the-mail-app)).

**Network.** Identity must reach `login.microsoftonline.com` and `graph.microsoft.com`, and every
service must reach `login.microsoftonline.com` for the token signing keys. The mail service must
reach both hosts too when you send mail through Graph. The chart restricts no egress, but your
platform may: allow these hosts there.

**Startup refusal.** An Entra issuer in `auth.issuers` without `auth.graph.clientId` makes
identity refuse to start ("an Entra issuer is configured but no Graph directory: set
DC_GRAPH_CLIENT_ID"). If identity stops starting after you add the entry, set the client id and
the secret.

### Connect another tenant

A second tenant is configuration only:

1. Add one more issuer entry with its own `tenant_id`, its own `<api-client-id>` for that tenant's
   API registration, and its own namespace such as `entra-<name>`.
2. Make the Graph app multi-tenant and grant admin consent for its three application permissions
   in that tenant (admin consent URL:
   `https://login.microsoftonline.com/<other-tenant-id>/adminconsent?client_id=<graph-client-id>`).
   Identity requests one client-credentials token per tenant from that tenant's token endpoint.
3. Pass `tenant_id` when you register groups, users and service principals. With more than one
   tenant configured, `tenant_id` is required, unless a default tenant is set (see
   [Settings in the web app](#settings-in-the-web-app)).

Principal ids have the form `entra:<tid>:<oid>`, so two tenants never collide.

## Admit users and pipelines

Nobody signs in only because their tenant is trusted. Before a person or pipeline can use
Contractum, a Global admin or the owning folder's admin registers them. In the web app, use the
**New** menu on **Administration > Users**, **Groups** or **Service accounts**. Through the API:

- a group: `POST /api/v1/identity/entra/groups` (every transitive member is admitted);
- a user: `POST /api/v1/identity/entra/users`;
- a service principal: `POST /api/v1/identity/entra/service-principals`.

Registration grants no role. Grant access separately to the registered group, user or service
principal (`principal_type: entra_group` with the group GUID, and so on; see
[First run](first-run.md#grant-access)). Principals are keyed by tenant id and object id, never by
email, UPN or `preferred_username`. An unregistered principal gets 403 `principal-not-registered`,
and identity stores nothing about it.

## Operations

- **Cache and outage.** Directory answers are cached for 60 seconds per tenant and principal.
  Failures are never cached. Once a cached answer has expired, a Graph outage is a 503, never an
  admission from stale data.
- **Revocation lag.** You may disable or delete an Entra user or service principal, or remove it
  from a registered group. That takes effect within the cache window plus the Graph replication
  delay, even while the access token is still valid. Continuous access evaluation does not apply to
  this API, so Entra cannot push a revocation. Deactivating in Contractum (`POST .../deactivate`)
  is immediate.
- **Throttling.** Graph throttling answers 429 (with `Retry-After`), which identity treats as an
  outage. Watch for 503 bursts and for `graph_unexpected_status` or `graph_token_refused` in
  identity's logs. A 401 or 403 from Graph is the same 503: it usually means a missing or
  unconsented permission or an expired client secret. Rotate the client secret before it expires.
- **Reactivation.** A reactivated Entra user or service principal must present a token issued
  after the reactivation (whole-second precision). A token issued at or before it stays 401, so a
  daemon holding a cached token must get a new one. Entra may issue a token with a backdated
  `iat`, which is refused against the cutoff. If a fresh token is refused, request another one a
  second later.

### Settings in the web app

**Administration > Settings > Entra** gives a Global admin three things without a redeploy:

- **Default tenant and default owner** (saved settings). With more than one tenant configured, a
  register call or directory search without `tenant_id` uses the default tenant, which must be one
  of the configured tenants. A tenant that is later removed from the issuers is ignored. The
  default owner (Root or an Organization) only pre-fills the register dialogs.
- **Overview** (view only, never stored or exported): the configured tenants, whether the Graph
  client and its secret are set, and the **client secret expiry**. Identity reads it with
  `GET /applications(appId='<graph client id>')?$select=passwordCredentials` and keeps only each
  credential's `endDateTime`. `Application.Read.All` covers this call. The expiry reads "unknown"
  when Graph refuses, or when the Graph app's home tenant is not one of the configured tenants; the
  page then shows a rotation reminder. It also warns when fewer than 30 days remain.
- **Test connection:** requests a Graph token and calls
  `GET /servicePrincipals?$filter=appId eq '<graph client id>'&$select=id&$top=1` (also covered by
  `Application.Read.All`), then answers one fixed code (`ok`, `not-configured`, `token-refused`,
  `graph-forbidden`, `graph-throttled`, `graph-unreachable` or `graph-error`). At most 6 per minute
  per admin. It changes nothing and is not audited.

Which tenants are trusted stays in Helm (`auth.issuers`). Nothing on the Settings page can change
token validation. See also [Runtime settings](settings.md).

## Set up web UI sign-in

The web UI signs users in with MSAL Browser: the authorization code flow with PKCE, a full-page
redirect and no pop-ups. For a real tenant:

1. **Register a SPA app** (or add the SPA platform to an existing public client). Add the redirect
   URI `https://<host>/redirect.html` under **Single-page application**, exactly, including any
   port. MSAL returns every flow to this bridge page, which then sends the browser back to
   `/auth/callback`. The `/auth/callback` route is not itself a redirect URI. Note the SPA's
   Application (client) ID: this is `<spa-client-id>`.
2. **API permission.** Give the SPA delegated access to the API app's scope, for example
   `api://<api-client-id>/Contracts.Access`, and grant admin consent. The access token's `aud` is
   then the API audience that the issuer entry accepts.
3. **Configure the release** (public identifiers only):

   ```yaml
   ui:
     entra:
       enabled: true
       clientId: "<spa-client-id>"
       authority: https://login.microsoftonline.com/<tenant-id>
       scopes: "openid profile offline_access api://<api-client-id>/Contracts.Access"
       protocol: aad
   ```

   `ui.localLoginEnabled: false` hides the local sign-in form.
4. **Admission** is unchanged (see [Admit users and pipelines](#admit-users-and-pipelines)): a
   user signs in only after they, or one of their groups, are registered. Otherwise the callback ends on a failure card with the
   API's `principal-not-registered` problem.
5. **Add the `auth_time` claim to the ID token.** Changing the outgoing mail setup asks a Microsoft
   admin to sign in again. Contractum accepts the new sign-in only when the ID token says when it
   happened. In the SPA app registration open **Token configuration**, choose **Add optional claim**,
   pick token type **ID** and tick `auth_time`. Without it, mail changes from a Microsoft sign-in
   are refused with `step-up-unavailable`. A local Global admin can still save.

   About the audience and age of that sign-in:

   - The chart passes `ui.entra.clientId` to identity as the audience of that ID token. A SPA that
     is a separate app registration from the API works without more settings.
   - To accept another audience, set `identity.extraEnv.DC_MAIL_STEP_UP_AUDIENCES` to
     `["<client-id>"]` (a JSON list). It replaces the chart's value.
   - Without `ui.entra.clientId`, identity accepts the API audiences of the issuer entry.
   - `identity.extraEnv.DC_MAIL_STEP_UP_MAX_AUTH_AGE_S` (300, from 60 to 900) sets how old the
     sign-in may be.
6. **Headers when you replace the UI's nginx.** Serve the bridge page `/redirect.html` with
   `frame-ancestors 'self'` and **no** `Cross-Origin-Opener-Policy` header. MSAL's silent renewal
   loads it in a hidden iframe. Every other page keeps `frame-ancestors 'none'` and COOP
   `same-origin`. The bundled `ui` image already does this.

MSAL keeps its cache in `sessionStorage` (per tab). The API access token itself lives only in
memory, as for local sign-in. A reload restores the session silently from that cache. A new tab
signs in again through Entra, usually without a prompt.

## CLI and SDK sign-in

The `contractum` command line and Python library need no app registration. They sign in with a
token only:

- **People** (local or Entra users) create a personal access token in the web app (account menu,
  **Access tokens**) and store it with `contractum login --token -`.
- **CI with a service account:** a Contractum service-account key in `CONTRACTUM_TOKEN`.
- **CI with an Entra service principal:** its own access token for the Contractum API app in
  `CONTRACTUM_TOKEN`, for example from
  `az account get-access-token --scope api://<api-client-id>/.default`. Its app needs the API
  app's `Contracts.Access` application role (see
  [Register clients for testing and pipelines](#register-clients-for-testing-and-pipelines)). It
  must also be registered in Contractum and hold a role (see
  [Admit users and pipelines](#admit-users-and-pipelines)). The token does not
  refresh, so fetch it in the job that uses it.

See [the SDK and CLI guide](../user/sdk-cli.md) for details.
