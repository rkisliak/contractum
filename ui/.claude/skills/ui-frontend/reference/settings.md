# Settings screens

`src/features/settings/`, route `/admin/settings?tab=entra|notifications|mail|governance|security|platform`
(file `routes/_app/admin/settings/index.tsx`), nav entry gated by `settings:read`.

## Page and data

- `SettingsPage` renders one tab per settings section the API returns, from the fixed
  `TAB_REGISTRY`: Entra, Notifications, Mail, Governance, Sign-in & security, Platform. An unknown
  or unavailable `tab` falls back to the first available one. Export and Import are page-level
  actions.
- A principal without `settings:read` sees `NotAvailable`, and no settings request is made:
  `useSettings`, `useEntraOverview` and `useAbout` are `enabled` only for
  `hasGlobal(me, "settings:read")`.
- `api.ts` keeps the query keys under `["settings", ...]`: `useSettings`, `usePublicSettings`
  (key `["settings","public"]`), `useSaveSection` (`If-Match` = the section ETag),
  `useEntraOverview`, `useEntraTest`, `useAbout`, `useExportSettings` (a blob download, the file
  name from `Content-Disposition`) and `useImportSettings` (the file's own text as the body; dry
  run first, then Apply sends the combined ETag).
- Every tab form shows "Default: X" beside each field. "Reset to default" clears the override and
  saves. A field equal to its default is not stored.
- Errors: a 412 reads "These settings changed elsewhere" with "Reload settings" (`SaveProblem`);
  422 pointers land on fields; a 429 or 503 on Test connection is a warning, never a red alert.
- `ImportSettingsDialog` (title "Import settings", size 896) refuses a file over 256 KiB.
- Public settings used elsewhere: `NewContractPage` starts a blank document with
  `default_odcs_api_version` (v3.2.0 when the call fails). The deprecate and unpublish dialogs
  (`VersionActions`) have a Reason field, optional or required by `require_lifecycle_reason`,
  sent as `{reason}`. The token expiry picker caps at `credential_max_ttl_days`.

## Entra and Platform tabs

- `EntraTab`: the default-tenant Select (configured tenants only), the default-owner
  `FolderSelect` (ROOT and Organizations), and the "Managed in Helm (view only)" card (tenants,
  Graph client, secret metadata, the expiry with a rotation reminder when unknown or under 30
  days, Test connection).
- The Register Entra dialogs pre-fill the default tenant and, only when it is one of the caller's
  own `entra:manage` owner options, the default owner.
- `PlatformTab`:
  - The banner form: plain text up to 500 characters, severity, an optional window in local time
    sent as UTC, and a live preview.
  - The Audit retention card: "Keep forever" or "Delete after N days" (at least 90), with
    "Settings changes are always kept".
  - The banner and retention forms each send the whole `platform` section; the other field rides
    along.
  - About as a `DataTable`: the UI build plus the five services. "Unreachable" is a neutral
    badge.

## Notifications tab

`NotificationsTab` is one form over the whole `notifications` section, saved with `If-Match`.

- Email templates: a Notice Select with plain labels (Version published, Published with breaking
  changes, Latest version changed, Version deprecated, Sunset approaching, Unpublish blocked, Pin
  removed, Other notices). Subject and Body are plain text in the normal font, with the
  allow-listed placeholders as `code` tokens.
  - Preview (`usePreviewTemplate`, `POST /settings/notifications/preview`) shows plain text with
    `white-space: pre-wrap`; a 422 pointer lands on the field.
  - A per-template "Reset to default" saves the stored values without that template.
  - A save 422 at `/email_templates/<event>/subject` selects that event.
- Sender name and address, with "Default: <address>" and "Send test email". That opens
  `SendTestEmailDialog` ("Send a test email", `useSendTestEmail`,
  `POST /api/v1/contracts/settings/test-email`, using the saved sender). The outcome is an info
  Alert (sent) or a warning Alert (refused, unavailable, not configured, or a 429 with the wait
  from the `retry_after_s` problem member).
- The Sender card adds an info note with an "Open the Mail tab" link when the mail section says
  `active_method` graph from an admin setup. The fields stay editable.
- Retries: delays in seconds, comma separated, echoed in plain units ("1 min, 5 min, 30 min",
  `humanSeconds`), and maximum attempts. Sunset lead days.
- Webhook security: HTTPS only, shown as an "Enforced" badge (no control), and the allowed hosts,
  one per line. The list is mandatory.
  - Helper: "Webhooks are sent only to these hosts, one per line (hooks.example.com or
    *.example.com)." and "Default: no host is allowed".
  - With the list empty, a warning Alert: "No webhook host is allowed, so card owners cannot add
    webhooks and none are sent."
  - `CardFormDialog` maps a 422 `webhook-host-not-allowed` to the Webhook URL field ("This host
    is not on the list of allowed webhook hosts."). For `hasGlobal(me, "settings:read")` it adds
    the link "Add it in Settings" (`/admin/settings?tab=notifications`); anyone else reads "Ask a
    Global admin to add it in Administration > Settings > Notifications." A 503
    `settings-unavailable` stays the warning `ProblemAlert`.

## Governance and Sign-in & security tabs

- `GovernanceTab`: the grace period in days ("0 enforces new mandatory versions at once"), the
  default ODCS version Select from `choices.odcs_api_versions`, and the "Require a reason to
  unpublish or deprecate" checkbox.
- `SecurityTab`:
  - The sign-in methods card, with Microsoft disabled and a reason when
    `choices.microsoft_signin_available` is false.
  - A `signin-lockout-risk` refusal (409 or 422) is a warning Alert "This change could lock you
    out" with the problem detail and "Nothing was changed.", never a red alert. The stored value
    stays.
  - The access-token ceiling in days, the session length in hours, the idle timeout in minutes,
    the lockout thresholds and the longest lock in minutes, and the password rules with "Applies
    to new passwords only".
  - Hours and minutes convert to the API's seconds in `settings/units.ts` (`toDisplay`,
    `fromDisplay`, `rangeHint`; tests in `units.test.ts`). Each card has "Reset to default for
    ...".

## Mail tab

Building blocks:

- `mailCopy.ts` is the one module for every mail string: labels, helpers, notices, the dialog,
  the Entra re-sign-in wording, the expiry text, the two provider presets and the runbook link. No
  screen writes mail copy of its own.
- `outcomeCopy(code)` maps a send or test outcome to a fixed label and text; any code outside its
  table reads "Failed". Never put server text, a host or an address into a message.
- `SecretField` is the one write-only control for the SMTP password and the Graph client secret.
  - It takes the server's state word (`set`, `not-set`, `unreadable`) and the text being typed.
    It has no prop that could carry a stored value, so it can never show one.
  - No copy button. `autocomplete="new-password"` for the SMTP password, `off` for the client
    secret. Nothing goes to Web Storage, the URL or a query cache.
  - The typed text lives in the parent's state; the parent clears it after a save and on unmount.
    A mutation that sends a secret must not be cached.
- `MailExpiryNotice` shows the server's expiry level, never the browser clock: a warning for 30 to
  8 days, a danger notice for 7 to 1 days and for an expired secret, nothing otherwise. Only the
  warning can be dismissed.
- `mailExpiry.ts` (`mailExpiryApplies`) is the one rule for when it shows: a stored setup saved
  here (not Helm, not the Mailpit override) with a recorded date. The Mail tab and
  `features/shell/MailExpiryBanner.tsx` both use it.
- `MailExpiryBanner`, mounted by `AppShell` next to `AnnouncementBanner`, renders only for
  `settings:read` holders on `/admin` routes (the settings request lives in an inner component,
  so no other page or person makes one). It links "Replace client secret" to
  `/admin/settings?tab=mail`, is left out on that tab, and dismisses the 30-day warning per
  browser session under `sessionStorage` key `dc-mail-expiry-dismissed:<expires_on>`.
- `mailDraft.ts` holds the pure rules: the draft, the fields a stored secret is bound to
  (`destinationChanged`), the presets and the request body.
- `waitText.ts` is the shared rate-limit wording.

`MailTab` (after Notifications) composes them from the `mail` section's write-only state. Cards
from the top:

1. Notices: expiry, unreadable secret, Mailpit, Helm.
2. Active setup: facts only. The Server row is left out under Helm, whose view-only card carries
   it. **Send test email** sits here, in every mode.
3. Delivery method.
4. The SMTP or Microsoft Graph card.
5. Confirm it's you (local admins).
6. The result of the last save or reset, next to the buttons: Save mail settings, Discard changes
   (when the draft differs), and Reset to default at the far end (only when an admin setup is
   stored).

Saving and resetting:

- A save sends the values, the typed secret and the admin's password in one `PUT` with
  `If-Match`. `useSaveMail` is `gcTime: 0` and resets its observer when the call ends, so no typed
  value stays in the mutation cache.
- A 403 `step-up-invalid` or `step-up-required` shows on the password field (never a sign-out).
  409 `settings-managed-by-helm`, 503 `secret-store-unavailable` and 412 are warnings. 422
  pointers land on fields (host and port with fixed messages).
- Reset needs no password; a `ConfirmDialog` is the safeguard.

Test email: **Send test email** opens `SendMailTestDialog`.

- `useSendMailTest` posts an empty body; the server picks the admin's own address.
- The result is one Alert from `outcomeCopy`. Accepted reads "Accepted by server" and
  "Sent to <own address>", never "delivered".
- 409 `mail-test-no-address` and `mail-test-address-unusable` give a "Set my email" or "Change my
  email" link to the profile (an Entra admin gets a message with no link). A 429 shows the wait.
- Closing resets the dialog and, only after a test ran, invalidates `settingsKeys.all`, so Last
  test updates.

Microsoft re-authentication for an Entra admin (`mailStepUp.ts`, `msal.ts`, `CallbackPage.tsx`):

- The tab shows the Active setup and a "Change mail setup" card with **Edit mail setup**, not a
  disabled form.
- The button runs `startMailStepUp`: `POST .../step-up/start` for a nonce, then the marker
  `dc-mail-stepup` (the start time, no secret) in `sessionStorage`, then `startEntraStepUp`. That
  is `loginRedirect` with `prompt=login`, the nonce, `max_age=0` in `extraQueryParameters` (MSAL
  sends no `maxAge` of its own), the signed-in account as `loginHint`, and the same
  `/redirect.html` bridge and `/auth/callback` start page as a sign-in, so no new redirect URI.
- Back on `/auth/callback`, the page takes the marker once. A marker older than 10 minutes is
  dropped, and `?start=1` clears it, so a leftover cannot claim a later sign-in. The page then
  finishes the re-authentication instead of a sign-in:
  - `completeEntraStepUp` returns only the ID token and rejects an account other than the
    signed-in one (dropping it from MSAL's cache).
  - The page renews the session the usual way after the reload (`session.restore()`), posts only
    the ID token (`requestMailStepUpGrant`, a plain call, not a mutation), and keeps the one-time
    grant in a module variable of the tab (`setMailStepUpGrant`: never storage, the URL or a query
    cache; cleared when the token store empties). Then it goes to `/admin/settings?tab=mail`.
  - It never adopts a token or sets an active account, so the session is untouched.
- A failure (MSAL error, another account, no session, a refused grant) is kept once in the module
  and shown on the locked tab as "Sign-in again was not completed." `step-up-unavailable` reads
  "Re-authentication is not available." with no button.
- With a grant, the tab shows "You confirmed it's you." and the form without the password card. A
  save sends `step_up_grant` (only when a destination field or a secret changed) and clears the
  grant when it succeeds.
- 403 `step-up-required` or `step-up-invalid` on a save, or a grant that ran out, closes the form
  with "Sign in again to save." and clears every typed value. It is never a session expiry.

## Specs

- `e2e/settings.spec.ts`: the admin journey plus the `ledger-editor` refusal.
- `e2e/mail-settings.spec.ts`: a dedicated local Global admin `mail-admin` sets the profile
  email, saves SMTP and Graph setups, sends the test email, sees the expiry notice on
  `/admin/users` and resets. The Ledger editor gets `NotAvailable` with no settings request, and
  403 from the three mail routes. Alice, granted Global admin for the run, finds the tab locked,
  and "Edit mail setup" reaches the mock's sign-in form.
  - The mock puts `scp` into the ID token of `ui-alice`, which identity refuses, so the browser
    re-authentication ends on "Sign-in again was not completed." The success path is in
    `tests/e2e/test_phase17_mail.py`.
