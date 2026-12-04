# First run

This page takes an operator from a fresh Helm install to a working platform. You sign in as the
first admin, create folders, users and grants, and give pipelines access.

## Before you start

- Create the namespace `contractum`, the Secrets and a values file as described in
  [Deploy Contractum on Kubernetes](deploy-kubernetes.md). The secret script creates the namespace
  and every Secret, the bootstrap admin secret included. This page calls the values file
  `my-values.yaml`.
- Point `kubectl` and Helm 3.8 or newer at your cluster.
- Pick a release. The examples on this page install release `1.5.0`. Every release is listed on
  the [GitHub Releases page](https://github.com/rkisliak/contractum/releases). The chart version
  is the same as the release version.

The Secret names on this page are the defaults of the chart's `secrets.*` values, for example
`dc-identity`. They stay the same whatever you name the release.

## Install and wait for the pods

1. Install the release from the chart registry:

   ```bash
   helm install dc oci://ghcr.io/rkisliak/charts/contractum --version 1.5.0 \
     -n contractum -f my-values.yaml
   ```

   Helm prints the install notes: how to open the web app and how to read the bootstrap
   admin secret.

2. Watch the migration Job and the pods:

   ```bash
   kubectl -n contractum get jobs,pods
   ```

   The Job `migrate-r1` runs first and brings the four databases to the current schema. The
   `identity`, `contracts`, `validation` and `audit` pods wait in their `wait-for-migrations` init
   container until the Job completes. The install is done when the Job pod shows `Completed` and
   every other pod shows `Running` with all its containers ready (for example `1/1`).

3. Optional: wait in a script instead of watching:

   ```bash
   kubectl -n contractum wait --for=condition=complete job/migrate-r1 --timeout=10m
   kubectl -n contractum wait --for=condition=Available deployment --all --timeout=10m
   ```

The Job name ends with the Helm revision: `migrate-r1` for the install, `migrate-r2` for the first
upgrade and so on. If a pod or the Job does not get ready, see [Troubleshooting](troubleshooting.md).

## Open the web app

The bundled gateway serves the web app and the API. How you reach it depends on its Service type:

- **`LoadBalancer`** (the default): show the external address, then open `https://<address>/`.
  Once DNS points your host name at that address, use the host name instead.

  ```bash
  kubectl -n contractum get service gateway
  ```

- **No load balancer:** forward a local port, then open `https://localhost:8443/`.

  ```bash
  kubectl -n contractum port-forward service/gateway 8443:443
  ```

  If you changed `gateway.service.port`, use that port instead of `443`.

You see the sign-in page. Without a certificate of your own, the gateway uses a self-signed
certificate for `localhost`, so the browser shows a certificate warning. The API documentation is
at `https://<host>/api/v1/docs/`.

## Sign in as the bootstrap admin

On its first start, the identity service creates the Root folder and a Global admin named `admin`.
That account signs in once with the bootstrap secret, then sets its own password.

1. Read the bootstrap secret from the key `bootstrap_admin_secret` of the identity Secret
   (`dc-identity`, unless you changed `secrets.identity`):

   ```bash
   kubectl -n contractum get secret dc-identity -o jsonpath='{.data.bootstrap_admin_secret}' | base64 -d
   ```

2. Sign in with the user name `admin` and that secret. The app asks you to choose a new password at
   once.
3. Enter a new password. It needs at least 12 characters, and the app refuses common passwords.
   The app then signs you in with the new password.
4. Store the new password in your password manager.
5. Create a second Global admin as a fallback: a local user (see
   [Create users and groups](#create-users-and-groups)) with `global_admin` on Root (see
   [Grant access](#grant-access)). Without it, a lost admin password locks you out.

What to know about the bootstrap sign-in:

- **It gives a restricted session.** The session lasts 10 minutes and cannot be refreshed. It can
  only change the password. Every other call answers 403 `password-rotation-required`. If the
  session runs out first, sign in with the secret again.
- **The secret works once.** Changing the password uses it up. A later sign-in with the secret
  answers 409 `bootstrap-consumed`.
- **A password change ends every session** of that user, on every device.

Through the API, call `POST /api/v1/identity/auth/login` with `username` and `password`. The
answer holds the restricted `access_token`. Then call `POST /api/v1/identity/auth/password` with
`new_password`, and send the token as `Authorization: Bearer <access_token>`.

## Create the first folders

Contracts, rule sets and access live in a folder tree with four levels. Root is the top, then come
Organization, Project and Team. A new folder is one level below its parent.

1. Open **Folders** and select the parent folder. Root shows as **Root**.
2. Choose **Create organization**, **Create project** or **Create team**, whichever the parent
   allows.
3. Enter a slug and a display name, and save. The new folder appears in the tree.

The slug is part of the folder path and never changes. The display name can change later.

| Folder level | Who can create it |
|--------------|-------------------|
| Organization | Global admin |
| Project | Global admin, Org admin |
| Team | Global admin, Org admin, Project admin |

Only a Global admin can archive a folder or delete an empty one. A folder is empty when nothing
live is left in it: no subfolders, contracts, templates, subscriber cards, glossary terms or
mandatory rule sets. The **Delete folder** action in the folder menu names what still blocks it.
Its confirmation lists what goes with the folder for good: deleted contracts, archived cards,
unused rule sets, glossary terms that were rejected or withdrawn and never approved, and an
Organization's glossary abbreviations. The abbreviations never block a delete.
Auto-detected glossary candidates and uploaded candidate sources of the folder are removed with
it too, and they never block a delete either.

Through the API, call `POST /api/v1/identity/folders` with `parent_id`, `slug` and `display_name`.

## Create users and groups

Grant roles to groups rather than to each person. Then a new team member needs only a group
membership.

- **Local users:** on **Administration > Users**, open the **New** menu and choose **Create local
  user**. Only a Global admin creates users. A new user has no access until you grant a role.
  Through the API, call `POST /api/v1/identity/users` with `username`, `password`, `display_name`
  and, optionally, `email`.
- **Local groups:** on **Administration > Groups**, create the group and add its members. A group
  belongs to Root or to an Organization. A Global admin, or the Org admin of that Organization,
  creates it. Through the API, call `POST /api/v1/identity/groups` with `owner_folder_id` and
  `name`.
- **Microsoft Entra users, groups and service principals:** connect Entra first (see
  [Microsoft Entra ID setup](entra-setup.md)). Then register them from the **New** menu on
  **Administration > Users**, **Groups** or **Service accounts**. A registration belongs to Root
  or to an Organization, like a group.

## Grant access

Grant a role on a folder. The role then applies to that folder and every folder below it.

1. Open the folder and its **Access** tab.
2. Choose **Grant access**.
3. Pick the user, group, service account or service principal, and the role. The role list shows
   only the roles you may grant at this folder.
4. Confirm with **Grant access**. The grant appears under **Grants at this folder**.

To remove a grant, choose **Revoke** on its row and confirm with **Revoke grant**.

The **Access** tab also shows the effective access: who can do what in this folder, including
grants inherited from above. A principal with more than one grant holds the permissions of
every grant.

Rules for granting:

- Granting needs an interactive sign-in: the web app, or an access token from
  `POST /api/v1/identity/auth/login`. A personal access token or a service-account key cannot
  change grants.
- You can grant only the roles that the [roles table](#roles) lists for your role. An Org,
  Project or Team admin never grants its own role or a higher one.
- Nobody can grant a role to themselves.

A good start is one Org admin on each Organization. That person then creates the projects, teams
and grants below it. Keep the number of Global admins small.

Through the API, call `POST /api/v1/identity/folders/{folder_id}/grants` with `principal_type`,
`role` and either `principal_id` or, for a local user, `username`. The `principal_type` is one of
`user`, `local_group`, `entra_group`, `service_principal` and `service_account`.

## Access for pipelines

The CLI, the Python SDK and pipelines sign in with tokens, not passwords:

- **Personal access token:** for a person's own scripts. Create one from the account menu under
  **Access tokens**, or with `POST /api/v1/identity/pats`. The token acts with that person's
  access. It always has an expiry date and can be read-only.
- **Service account and key:** for continuous integration (CI) and other machines.
  1. On **Administration > Service accounts**, open the **New** menu and choose **Create service
     account**. Through the API, call `POST /api/v1/identity/service-accounts` with
     `owner_folder_id` and `name`.
  2. Open the account and choose **Create key**. Enter a name and an expiry date. The key is
     shown once: copy it into your pipeline's secret store.
  3. Grant the account a role on a folder, like any other principal.

  A service account belongs to Root or to an Organization. A Global admin, or the Org admin of
  that Organization, creates it and its keys.

  To rotate a key without downtime, create a second key and switch the pipeline to it. Then
  choose **Revoke** on the old key's row. An account holds at most two active keys.
- **Entra service principal:** with Entra connected, a registered service principal signs in with
  its own Entra access token.

A token or key is shown once, when you create it. Its lifetime is capped by the access token
ceiling in [Runtime settings](settings.md). How data engineers use tokens is in
[the SDK and CLI guide](../user/sdk-cli.md).

For example, a pipeline that reads the published contracts of one team needs a service account
with a key and a `consumer` grant on that Team folder.

## Roles

A role is granted on a folder and applies to that folder and every folder below it. Each role can
be granted only at the folder level shown. The web app shows the role names (Global admin, Team
editor); the API uses the role ids in the first column.

Only Organization and Team folders can block inheritance. A Global admin blocks it on an
Organization folder; a Global, Org or Project admin blocks it on a Team folder. On the folder's
**Access** tab, choose **Block inheritance**. Grants made above that folder then stop applying
there and below it. Only `global_admin` still applies, so a `global_reader` grant stops too.

"Full contract access" means: read contracts and drafts, create and edit them, check them against
the rule sets, publish, promote, deprecate, unpublish and republish versions, and delete contracts.
Every role in the table can also open the folders where it applies and read the approved glossary
terms there. Editors and admins also read proposed terms, and propose new terms and changes.

| Role | Granted at | What it allows | May grant |
|------|------------|----------------|-----------|
| `global_admin` | Root | Everything, everywhere: users, settings, every folder (archive and delete included), contract, template, rule set and subscriber card, and the audit log. | every role |
| `global_reader` | Root | Read every contract and draft, and check them against the rule sets. Read every folder, published template, published rule set and subscriber card, and the audit log. Changes nothing. | nothing |
| `org_admin` | Organization | Full contract access, and restore deleted contracts. Create and rename folders in its Organization, and block inheritance on its Team folders. Manage grants, local groups, service accounts and Entra registrations. Create and manage subscriber cards. Read published rule sets, the drift report and the audit log. | `org_reader`, `project_admin`, `project_editor`, `team_admin`, `team_editor`, `team_reader`, `policy_manager`, `data_steward`, `consumer` |
| `org_reader` | Organization | Read contracts and drafts, and check them against the rule sets. Read folders, published rule sets and subscriber cards. | nothing |
| `project_admin` | Project | Full contract access. Create and rename folders in its Project, and block inheritance on its Team folders. Manage grants. Create and manage subscriber cards. Read published rule sets and the audit log. | `project_editor`, `team_admin`, `team_editor`, `team_reader`, `policy_manager`, `data_steward`, `consumer` |
| `project_editor` | Project | Full contract access. Read published rule sets and subscriber cards. | nothing |
| `team_admin` | Team | Full contract access. Rename the team. Manage grants. Create and manage subscriber cards. Read published rule sets and the audit log. | `team_editor`, `team_reader`, `policy_manager`, `data_steward`, `consumer` |
| `team_editor` | Team | Full contract access. Read published rule sets and subscriber cards. | nothing |
| `team_reader` | Team | Read contracts and drafts, and check them against the rule sets. Read folders, published rule sets and subscriber cards. | nothing |
| `policy_manager` | any level | Create, edit, publish, deprecate and make mandatory rule sets. Create, edit, publish and deprecate templates. Run dry runs and read the drift report. Read contract metadata and check contracts against the rule sets, but never read contract content. Read folders and subscriber cards. | nothing |
| `data_steward` | any level | Read every contract and draft, and check them against the rule sets. Propose, approve, reject and deprecate glossary terms. Import terms and manage the abbreviation list. Review candidate terms (fix, merge, dismiss or promote them to proposals) and upload column lists as candidate sources. Read folders, published rule sets and subscriber cards. Cannot approve its own proposals. | nothing |
| `consumer` | any level | Read folders, published contract versions and published rule sets. Read subscriber cards, create them and manage the ones it created. | nothing |

**What a consumer cannot do.** A consumer sees only contracts that have a Latest version. It cannot
see drafts, unpublished versions or a contract's **Subscribers** tab. It cannot create, edit,
publish or delete contracts, and cannot check them against the rule sets. It cannot read the audit
log or grant roles.

**The `notifier` role is for the platform only.** The identity service grants it at Root to its own
notifier service account. With it, the platform sends notices by email. The mail service reports the
result of its last send with it. At its first start, the platform also uses it to copy the hosts of
existing webhook channels into the allowed-hosts list. Do not grant it to anyone.

## Next steps

- [Microsoft Entra ID setup](entra-setup.md) connects single sign-on.
- [Runtime settings](settings.md) lists the defaults an admin can change while the platform runs.
- [Upgrade, roll back, back up and restore](upgrade-backup.md) covers backups. Plan them before
  real data arrives.
