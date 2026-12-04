# Sign-in, app shell, access and account screens

## Session and tokens

- `src/auth/tokenStore.ts` holds the access token in one module-level variable
  (`get`, `set`, `clear`, `subscribe`): never Web Storage, a cookie or the URL. A grep acceptance
  check guards `src/auth` and `src/api`.
- The refresh token is the HttpOnly `__Secure-dc_refresh` cookie and is never visible to the UI.
- `src/auth/session.ts`: `createSession(api, { navigate, withLock?, channel?, now?, currentPath? })`
  gives:
  - `signIn`: login with `X-Token-Delivery: cookie`. A `password:rotate` scope is kept in a
    separate restricted slot and resolves `rotation-required`.
  - `refresh`: cookie POST; a 401 gives false and other failures throw. Concurrent callers share
    one request, run inside the `dc-refresh` Web Lock (`withLock` in `src/auth/locks.ts`, with an
    in-tab fallback).
  - `rotate(newPassword)`: posts `/auth/password` with the restricted bearer, clears the
    restricted slot, then signs in again on the cookie path with the same username.
  - `restore`, `restrictedToken`, `redirectToSignIn`, `dispose`, and a proactive refresh at 80%
    of `expires_in`.
  - `signOut`: cookie-path logout, then clear, a `BroadcastChannel("dc-session")` `logout`
    message and navigation. A failed logout rejects and changes nothing.
  - `expire`: clear, then `/signin` with the current path, and the `session-expired` notice only
    when a session existed in this page.
- `createApiClient` injects `Authorization: Bearer <token>` from the store unless the caller set
  one. `installAuthRetry` (`src/api/client.ts`, called by `createSession`) replays a request once
  after a refresh on a 401, never for `/api/v1/identity/auth/` paths or a caller-set
  `Authorization`. A second 401 expires the session.
- `clearCacheOnSessionChange` (`src/auth/cacheReset.ts`) clears the query cache when the token's
  principal changes (`principalOf`: issuer and subject), not only on sign-out, so no screen shows
  another principal's data.
- `src/auth/notices.ts` is the one definition of the sign-in notice enum (`NOTICES`, `Notice`,
  `isNotice`). `/signin` validates against it, and `SignInPage` renders the fixed copy as an info
  Alert.
- `src/auth/redirect.ts` is `safeRedirect` (single-slash same-origin paths only). `/signin`'s
  `beforeLoad` sends a signed-in user to `safeRedirect(search.redirect)`; it skips the cookie
  probe when a notice is set.

## Sign-in methods and password rules

- `SignInPage` offers a method only when the runtime config enables it and
  `GET /api/v1/identity/auth/policy` (public) says it is on. Nothing shows while loading; the
  config alone decides when the call fails.
- `signin/passwordRules.tsx` (`useAuthPolicy`, `usePasswordRules`, `describeRules`, `unmetRule`,
  `PasswordRulesList`): `RotatePage` and `ChangePasswordPage` list the rules ("At least 14
  characters", ...) and check them before submit. The server still decides.

## Entra sign-in

- `src/auth/msal.ts`: `buildMsalConfig`, memoised `getMsal`, `startEntraSignIn`,
  `completeEntraSignIn`, `startEntraStepUp`, `completeEntraStepUp` (the Mail tab's
  re-authentication, see `settings.md`), `hasEntraAccount`, `acquireEntraToken`, `entraSignOut`.
  The library loads on demand.
- The redirect bridge is `redirect.html` plus `src/redirect.ts`, a second Vite entry calling
  `broadcastResponseToMainFrame`.
- `/auth/callback` (`routes/auth.callback.tsx`, `features/signin/CallbackPage.tsx`):
  - `?start=1` begins `loginRedirect` there, so the bridge returns there.
  - Completion adopts the token through `session.adoptEntraToken`, checks `GET /me`, then follows
    `safeRedirect(state)`.
  - It shows "Signing you in…", a 10 s "taking longer" backstop, and a failure card.
- `createSession` takes an optional `entra` adapter, built in `main.tsx` only when
  `entraEnabled`. An Entra session renews through MSAL, restores from MSAL's per-tab cache and
  signs out through `logoutRedirect`. `session.idp()` tells which IdP is in use.

## Forced bootstrap rotation

- `routes/signin_.rotate.tsx` (`/signin/rotate?redirect=`): `beforeLoad` sends a visit without
  `session.restrictedToken()`, such as a reload, to `/signin?notice=rotation-restart`.
- `features/signin/RotatePage.tsx` (strings in `copy.ts` `rotateCopy`): length and confirm checks
  on submit, then per field. `/new_password` 422 pointers land on the field and the rest in a
  ProblemAlert. A 401 restarts sign-in. Success toasts "Password set. You are signed in." and
  follows `safeRedirect`.
- `SignInPage` navigates there on `rotation-required`. `RotatePage.test.tsx` covers the whole
  journey with msw. For the e2e rules, see `testing.md`.

## App shell

`_app.tsx` renders `AppShell` (`src/features/shell/`):

- A skip link, one `<main id="main-content">` on the page surface, and route-change focus: the
  element a `#fragment` names inside `main`, else the `[data-page-heading]` h1, else `main`, plus
  a polite title announcement.
- At 1024px and up, the slate icon `Rail` (`nav` "Sections", tokens `--color-rail-*`): one icon
  per registry section (the current one a brand tile plus a light edge bar; a section holding an
  entry with a count above 0 carries a 12px danger dot with a white ring, and its name and tooltip
  add the count, "Glossary. Review queue, 3 waiting"); at the bottom
  "Versions" (`VersionsDialog`), the account avatar, API docs and the panel toggle.
  - The avatar opens `AccountMenu variant="rail"` (tooltip = display name) to the right: the
    name, "Role · Folder", the sign-in method, then "Account settings", "Access tokens",
    "Versions", "Sign out".
- The white navigation panel `Sidebar`: the product mark `LogoMark`, `GlobalSearch` (sends
  `/contracts?q=`, so `/contracts` must keep its `q` param), uppercase section labels, the active
  item in brand-softer with fg-brand. It has no folder tree: `/folders` is the folder navigator.
  The rail hides the panel, remembered in `localStorage` key `dc-sidebar-collapsed`.
- Under 1024px, a compact `TopBar` (toggle, mark, `AccountMenu variant="topbar"` at the end)
  opens a start `Drawer` with the panel.
- `features/shell/AnnouncementBanner.tsx`, above the page content: the active banner from
  `GET /settings/public` as React text (never HTML), as an info or warning Alert, dismissible per
  browser session (`sessionStorage` key `dc-banner-dismissed:<hash of severity, start and text>`).
  Nothing shows when it is absent or the call failed.
- `features/shell/MailExpiryBanner.tsx`, next to it: see `settings.md`.
- `src/features/placeholder/BeingBuilt.tsx` is not used by any route; every nav area has a real
  screen.

## Navigation registry

- `src/features/shell/nav.ts` `NAV_SECTIONS`: sections Explorer, Glossary, Governance,
  Subscriptions, Audit and Admin. Each entry is `{ id, label, to, icon, visible?(access),
activeFor? }`, with `access` the `HeldAccess` from `useHeldAccess`. `activeFor` lists other
  routes the entry is current on (Glossary > Terms is current on every Glossary list tab). Add or
  edit entries there; never hand-write sidebar markup.
- Glossary > Terms is shown with `glossary:read-approved` or `glossary:read` (every folder reader
  holds the first); `glossary:list` is a baseline permission and never shows it.
- Glossary > Review queue (`Inbox`) is shown with `glossary:approve` anywhere. An entry may carry
  `useCount` (a hook, called only while the entry is visible, one component per entry so the hook
  order never changes) and `countUnit`: the `Sidebar` shows the count as a pill (14/500
  fg-brand-strong on brand-softer, min 20 x 20px, not rendered at 0 or while unknown, "99+" above
  99, `countLabel`) and names the link `countedName` ("Review queue, 3 waiting"). A space text node
  sits between the label and the pill, so the visible text "Review queue 3" stays inside the name
  (axe `label-content-name-mismatch`); hidden words in a `VisuallyHidden` would not work, because
  Chrome puts spaces around an out-of-flow span ("Review queue , 3"). The Review queue count is
  `useReviewQueueSummary` (refetch every 60 s and on focus, invalidated with every glossary key).
- `visible` only hides. Gate on `holdsAny(access, ...)` with the permission the area's first
  request needs, never on a baseline principal permission (`audit:list`, `group:list`,
  `entra:list`, `service-account:list` and so on: every signed-in principal holds those).
- The Admin section lists exactly Users (`user:read`, `user:create`), Groups, Service accounts,
  Access tokens and Settings (`settings:read`, Global admin only). There is no Identities entry:
  the Entra registrations live on the merged Users, Groups and Service accounts lists, so Groups
  and Service accounts are also shown to holders of `entra:read` or `entra:manage`.

## Access hooks

`src/features/access/`:

- `useMe()` (query key `["me"]`) and `hasGlobal(me, permission)`.
- `useCapabilities(folderId?, { enabled? })` (key `["capabilities", folderId ?? "global"]`)
  returns `{ can(permission), data, isPending }` and only hides or disables controls.
- `useHeldAccess()` unions the `/me` global permissions with the capabilities at every folder
  holding a grant (the same cache keys) into `HeldAccess`. It also returns `byFolder`
  (`{ folderId, permissions }[]`; each capability answer already includes inherited roles, so it
  is used as is and never unioned across folders). Helpers: `holdsAny`, `isBaselinePermission`
  (dc_auth target `principal` or `special`) and `grantedGlobalPermissions` (what the Home
  "Global permissions" stat counts).
- **Non-admin rule:** never request what the capabilities rule out (`enabled:` on the query, or
  leave the section out). A read refused by design renders `NotAvailable`, never a red
  ProblemAlert. Admin and non-admin get the same layout and defaults; only the content differs.
- `roles.ts`: `roleLabel`, `roleMeaning`, `kindLabel`, `childKindOf`.
- `permissionRegistry.ts` is the snapshot of dc_auth `PERMISSIONS` and `Role`, guarded by
  `tests/repo/test_ui_permission_registry.py`. `permissionLabels.ts` gives every id a label,
  tooltip, area and capability column (`permissionLabels.test.ts` fails on an unlabelled id), plus
  `summarizeAccess`.
- `EffectiveAccess` (with `effectiveAccessModel.ts`: `folderRoles`, `folderInheritance`,
  `homeRoles`, `readableFolderPath`) is the one plain-language "Your effective access" view, used
  by the folder Access tab and the home "Your access" card. It is collapsed behind "See details"
  for everyone. Optional `scopes: AccessScope[]` and `initialScopeId` drive the folder switcher;
  the folder Access tab passes none.

## Home

- `src/features/home/HomePage.tsx`: "Welcome, {name}", the glossary tasks, the account card, the
  full-width "Your access" card (`EffectiveAccess` over `/me` plus the capabilities at each folder
  holding a grant) and quick links ("Glossary" for holders of `glossary:read-approved` or
  `glossary:read`).
- `GlossaryHomeTasks` (`src/features/glossary/`) sits directly under the `PageHeader`: the section
  "Your glossary tasks" renders only the cards with rows (or a failed request's `ProblemAlert`),
  and nothing at all when none has. "Updates on your proposals" (`useNotices`, proposers, one page
  of 5; each row "Open proposal" and an IconButton "Dismiss update for {name}" through
  `useDismissNotice`, which removes the row at once and puts it back on failure; "See all
  proposals" while there are more) spans the width. "Terms waiting for your review"
  (`useReviewQueue`, approvers, up to 5; "Open review queue ({n})" from the summary, `countLabel`
  caps at 99+) and "Terms overdue for review" (`useOverdueHome`, proposers and approvers, up to 5,
  each with "Confirm still valid") share a row from 1024px when both show. Each request runs only
  for the access that could fill its card; `renderApp` answers the three lists empty by default.
- Folder switcher: the role lines stay the full list. Inside "See details", a caller with grants
  on two or more folders gets a "Show access at" `SelectField` (Root first, then readable paths;
  default the folder of the first role line). The matrix, the "No access:" line and the technical
  names then describe only that folder and below ("What you can do at {folder} and below"), never
  the union of every grant.

## Account

`src/features/account/`, tabs Profile, Password and Access tokens:

- `ProfilePage.tsx` at `/account/profile` (the account menu's "Account settings" target):
  - A local interactive user edits the display name with `PATCH /api/v1/identity/me`. Success
    toasts, then `settle(users, principalName, principalNames)`, which also refreshes `["me"]`
    (Home, the account card and the account menu). 422 pointers arrive as `/body/display_name`.
    An Entra user sees the read-only field with "Your name comes from Microsoft Entra ID".
  - A local interactive user also gets an optional "Email address" field (`id="profile-email"`,
    pre-filled from `GET /me`), which Settings > Mail sends the test email to. Save sends
    `PATCH /me` only when the name changed (or when nothing changed) and
    `PUT /api/v1/identity/me/email` only when the email changed (empty sends `null`; a 422 at
    `/body/email` lands on the field). `/account/profile#profile-email` focuses it.
- `SessionsCard.tsx`, below the Profile card (`mode="self"`, `GET /me/sessions`): device, signed
  in, last active, ends, and a "This session" badge; no ids shown. An Entra account sees
  "Microsoft Entra ID manages your sign-in sessions." and requests nothing.
  - As `mode="admin"` it is on `/admin/users/$userId` (listed with `user:read`, sign-out controls
    with `user:deactivate`).
  - Interactive sign-ins only get "Sign out" per row and "Sign out everywhere else"
    (ConfirmDialogs, success toasts). The note says a sign-out applies at the next refresh and an
    issued access token lives up to `access_token_lifetime_s`.
- `ChangePasswordPage.tsx` at `/account/password`: current, new and confirm fields. Success clears
  the token and goes to `/signin?notice=password-changed` (the API revokes every session).
- `TokensPages` (`MyTokensPage` at `/account/tokens`, `AllPatsPage` at `/admin/pats`,
  `AccountTabs`). The token and key expiry picker caps at `credential_max_ttl_days` of
  `/settings/public` (`expiresAtFor(value, now, maxDays)`, 365 until it is read).
