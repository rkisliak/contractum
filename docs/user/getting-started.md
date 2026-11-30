# Getting started

This tutorial takes you from your first sign-in to a contract version fetched in the web UI, with
curl and with the `contractum` CLI. Follow it if you are a data engineer, an analyst or anyone else
who reads contracts. It takes about 15 minutes.

## Before you start

- You need the address of your Contractum server. The examples use
  `https://contractum.example.com`; replace it with your own address.
- You need an account. Your administrator gives you a username and password, or tells you to sign
  in with your Microsoft work account.
- You need read access to at least one contract. If you see no contracts after you sign in, ask
  your administrator for access.
- For the curl steps, you need a terminal with `curl`. For the CLI steps, install the CLI first
  (see [Install](sdk-cli.md#install)).

## Sign in

1. Open the Contractum address in your browser. The **Sign in** page shows the sign-in methods your
   administrator turned on.
2. Use one of these sign-in methods:
   - For a local account, enter your **Username** and **Password** and choose **Sign in**.
   - For a Microsoft Entra ID account, choose **Sign in with Microsoft**. This button appears only
     when an administrator has connected Entra ID.

   You see **Home**, with a welcome line, your folder roles, your groups and your sign-in method.

3. Optional: change the password of a local account. Open the account menu, choose
   **Account settings**, then the **Password** tab. The account menu is the button with your
   initials, at the bottom of the left rail. On a narrow screen, it sits at the right end of the
   top bar.

Only the first administrator account must change its password at the first sign-in. It signs in
with a one-time password, and Contractum shows **Set a new password** before **Home** appears.
Other local accounts keep the password your administrator gave them until you change it.

You see only the folders, contracts and actions that your roles allow.

## Find a contract

Contracts live in a folder tree with four levels. Root is at the top, then Organization, Project
and Team.

1. In the navigation panel on the left, type part of the contract's name into the
   **Search contracts** box and press Enter. The **Contracts** page opens with the matching
   contracts. To browse all contracts instead, choose **Contracts** in the navigation panel.
2. Choose a contract. The contract page opens on its **Overview** tab, with the ODCS id, folder,
   domain, ODCS status and the Latest version. ODCS is the Open Data Contract Standard, the format
   of every contract document.

To browse by folder, choose **Folders**, open a folder and then its **Contracts** tab. The
[UI guide](ui-guide.md#a-contract-page) describes every tab of a contract page.

## Look at the versions

1. On the contract page, open the **Versions** tab. You see a table with one row per published
   version. The **Status** column shows each version's state:
   - **Latest**: the current version. Most consumers use this one.
   - **Preview**: a published version with a higher version number than the Latest. Test your data
     against it before it becomes the Latest.
   - **Older**: a version with a lower version number than the Latest. You can still fetch it.

   A version may also show **Deprecated**, sometimes with a sunset date. You can still fetch a
   deprecated version, but plan your move to a newer one.

2. Open the menu in the **Actions** column of the Latest row and choose **Download YAML**. Your
   browser saves the contract document as a YAML file.

The **How to fetch** card under the table shows the fetch addresses of this contract.

## Create an access token

Scripts, pipelines, curl and the CLI sign in with a personal access token, never with your
password.

1. Open the account menu and choose **Access tokens**.
2. Choose **Create token**. The **Create token** dialog opens.
3. In **Name**, say where you use the token, for example `laptop-curl`.
4. Check the **Expires on** date. The default is 30 days from today.
5. Tick **Read-only**. A read-only token can read but never write, which is all this tutorial needs.
6. Choose **Create token**. The **Your new token** dialog shows the token.
7. Choose **Copy token**. Contractum shows the token only this once.
8. In your terminal, store the token in the `DC_TOKEN` variable:

   ```bash
   read -rs DC_TOKEN
   ```

   Paste the token and press Enter. The terminal does not show the token. The variable lasts until
   you close the terminal, so keep using this terminal for the rest of the tutorial.

9. Back in the browser, tick the box that confirms you stored the token, then choose
   **Close after storing token**. The new token appears in the list.

The token acts as you, with your access. Revoke it on the **Access tokens** page when you no
longer need it.

## Fetch a version with curl

1. On the **Versions** tab, open the menu of a version row and choose **Copy curl example**.
2. Paste the command into the same terminal and run it. It looks like this:

   ```bash
   curl -H "Authorization: Bearer $DC_TOKEN" -H "Accept: application/yaml" https://contractum.example.com/api/v1/contracts/contracts/<contract-id>/versions/1.4.0
   ```

   You see the contract document in YAML.

3. Replace the version number at the end of the address with `latest` and run the command again.
   You see the Latest version. The address `.../versions/latest` always returns the current
   Latest, so pipelines that should follow the Latest use it.

The `<contract-id>` is the UUID in the address of the contract page. A Preview has no alias: fetch
it by its version number, as in step 2. To list every version with its state, call
`GET /api/v1/contracts/contracts/<contract-id>/versions`.

Without an `Accept` header, you get the exact bytes that were published, in the format they were
written in. `Accept: application/yaml` or `Accept: application/json` asks for that format. When it
differs from the stored format, you get a converted copy.

If curl prints an error instead of the document, the [API guide](api-guide.md) explains each
error and what to do about it.

## Fetch a version with the CLI

The CLI names a contract by its ODCS id, such as `payments.orders`, and an optional version after
`@`. The ODCS id is on the contract's **Overview** tab. The CLI looks up the contract UUID for you.

1. Point the CLI at your server and sign in with the token from your terminal variable. The CLI
   stores the token, so you sign in once:

   ```bash
   contractum config set url https://contractum.example.com
   printf '%s' "$DC_TOKEN" | contractum login --token -
   ```

2. List the versions of the contract. You see every version with its state:

   ```bash
   contractum versions payments.orders
   ```

3. Print a version:

   ```bash
   contractum show payments.orders
   contractum show payments.orders@preview
   contractum show payments.orders@1.4.0
   ```

   The first command prints the Latest, the second the Preview and the third an exact version.
   When a contract has more than one Preview, the CLI picks one and warns you; name the exact
   version instead.

4. Save a version and pin it:

   ```bash
   contractum pull payments.orders@1.4.0
   ```

   The CLI writes the contract file into a `contracts` folder in the current directory. It records
   the exact version and its hash in `contractum.lock`.

## Next steps

- [SDK and CLI](sdk-cli.md): test your data against a contract from the command line, Python,
  pytest or CI.
- [Subscriptions](subscriptions.md): be told before a contract you use changes, is deprecated or
  is retired.
- [API guide](api-guide.md): sign-in, addresses, errors, paging and versions for direct API calls.
- [UI guide](ui-guide.md): every screen, by role.
- [Writing rules](writing-rules.md): for Policy Managers who write rule sets.
- [HTTP API reference](reference/http-api.md): every route with its permission.
