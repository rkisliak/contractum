# UI tests: Vitest, msw and Playwright

Read this before you write or change a UI test. The commands are in `ui/CLAUDE.md`
("Commands and gates").

## Unit and screen tests (Vitest)

- `src/test/setup.ts` starts the msw server of `src/test/msw.ts` (`server`, `http`,
  `HttpResponse`) with the "error" strategy for unhandled requests (msw 3 `onUnhandledFrame`).
  - It also records every unmocked call and fails the running test in `afterEach`, because the
    screens absorb a failed request.
  - Its base handlers answer the public `GET /auth/policy` and `GET /settings/public`
    (`defaultAuthPolicy`, `defaultPublicSettings`). The server is reset after each test; add
    handlers with `server.use(...)`.
  - It resolves same-origin paths against the jsdom origin for `Request` and `fetch`, as a
    browser does (Node throws on a relative URL).
  - It turns off CSS animations and transitions in the test DOM. jsdom computes `animation-name`
    but never fires `animationend`, so a closing Radix dialog would otherwise stay mounted.
- `src/test/renderApp.tsx` mounts the real router signed in, with msw defaults for `/me`,
  `/me/capabilities`, `GET /folders` and `GET /folders/{id}`:
  `renderApp(path, { me, folders, permissions, handlers })`, plus `makeMe`, `makeFolder` and
  `rootFolder`. Screen tests use it instead of building their own router.
  - It also answers `/auth/policy`, the full `/settings/public`, the six identity principal lists
    (empty pages), `GET /groups/:id/members` and the Review queue count (`{ pending: 0 }`) by
    default.
  - `config: { entraEnabled: true }` switches Entra on.
- Under Vitest, `userEvent.setup()` replaces `navigator.clipboard`, so install a clipboard stub
  after it. With fake timers, use `fireEvent` inside `act` (Testing Library only waits on real
  timers).
- Under Vitest, `CodeEditor` and `DiffView` render a plain textarea with the same props, so screen
  tests can type into them.
- `src/test/pins.test.ts` checks the pins offline, including that the two dependency tables
  under "Pins" in `ui/CLAUDE.md` equal `package.json`. Keep those table headings and row format.
- `src/test/layoutCoverage.test.ts` fails when a route or overlay is missing from
  `e2e/layout-coverage.ts` (see "Layout audit").

## Playwright setup

- Run a spec with `bash scripts/e2e-ui.sh e2e/<spec>.ts [playwright args]`. A leading `ui/` on a
  path is accepted. Traces and failure artifacts land in `ui/test-results`
  (`pnpm exec playwright show-trace <trace.zip>`).
- Chromium maps `https://localhost:8443` to `traefik:443` (`--host-resolver-rules` in
  `ui/playwright.config.ts`), so the page origin is the production one. Only browser traffic is
  mapped: fetch from inside the page (`page.evaluate`), not with the Node-side `request` fixture.
- `e2e/global-setup.ts` exports `DC_UI_E2E_ADMIN_PASSWORD` from `/dev-out/admin_password`. It
  bootstraps through the API when the file is absent or stale, like
  `tests/e2e/conftest.py::admin_password`. It reaches the gateway as `https://traefik`, because
  Playwright's Node client ignores the Chromium host mapping.
  - It drives the forced bootstrap rotation in a browser only on a cold stack and then sets
    `DC_UI_E2E_ROTATED=1`. The smoke test "the bootstrap rotation landed the admin signed in"
    skips otherwise. Never run the rotation against a warm stack: the bootstrap secret is
    consumed.
- `e2e/demo-seed.ts` (`ensureDemoData`, called by `global-setup.ts`) creates whatever part of the
  demo dataset the journeys read is missing, so the suite also runs on a cold stack. Each step
  looks before it creates. Add new demo records there, never by hand on a live stack. The
  dataset: Acme > Payments > Ledger and Fraud, Orders 1.0.0 and 1.1.0 plus a 1.2.0 draft, the
  three-rule `acme-baseline` set, the "Acme batch table" template, the glossary terms "Customer
  ID" (1.0 and 1.1) and "Order total" with a breaking change waiting for review (`Demo.proposal`,
  the review page's version id; an approved one is followed by a new proposal on the next run),
  the company-wide term "Country code" and the Fraud Team's term "Chargeback rate",
  the demo-analytics-team card, the Fraud contract "Disputes" (a 1.0.0 draft only, whose unbound
  `customer_id` gets a glossary binding finding when validated), two open glossary candidates at
  Acme (`settlement_reference` and `payout_batch_number`, from a candidate source upload; the seed
  waits for the detector's pass),
  demo-alice, the acme-data-engineers group, the acme-pipeline service account, and the Entra
  Alice and "Demo pipeline" registrations.
- `e2e/fixtures.ts`: journeys import `test`, `expect`, `expectNoSeriousA11yViolations` and
  `expectNoHorizontalOverflow` from it. Its automatic collector fails any test that triggers a
  CSP violation. Its `apiCalls` fixture records which operations each journey reached (the
  `ui_e2e` column of the operation coverage report).
- Specs look up the local submit with `{ name: "Sign in", exact: true }`, because the Microsoft
  button also matches "Sign in".
- Open the account menu with `openAccountMenu` and sign out with `signOut` from
  `e2e/personas.ts` (the rail at 1024px and up, the top bar below).

## Playwright projects

- `chromium` runs every spec except the volume files.
- `chromium-dark` (`colorScheme: "dark"`) runs only the read-only "every area renders cleanly"
  journey, `e2e/design-screens.spec.ts`, the layout audit and the Glossary axe test of
  `e2e/axe-routes.spec.ts`, so axe and the layout rules also guard the dark theme.
- `e2e/axe-routes.spec.ts` loads every route of the route tree as the Global admin. Its Glossary
  test also names each Glossary screen with its search, filter and compare states, and opens each
  Glossary dialog, menu and the phone Filters drawer for axe.
- `volume-setup`, `volume`, `volume-dark` and `volume-teardown`: see "Volume audit".
- `design-screens.spec.ts` writes full-page screenshots of home, a folder, folder contracts,
  contract versions, the rule set editor, audit, `/folders`, `/contracts` and a contract page to
  `test-results/design/<page>-<project>.png` for visual review. Its Glossary test shoots, at 1440
  and 390 (`-390` in the name), the Ledger editor's Terms list and propose form and the Acme
  steward's Home (`home-glossary`), the "Customer ID" term page and the "Order total" review page.

## Personas and journeys

- Add a persona in `e2e/personas.ts`, never in a spec. `ensurePersonas(adminApi)` recreates them
  idempotently and `signInAs` signs one in.
- `e2e/full-journey.spec.ts` (with `e2e/journey-helpers.ts`): the whole UI as admin. Every area
  and tab gets an h1, no ProblemAlert, no console, page or API error, and axe; plus real writes
  across areas. `cleanupJourneyTeams` (in `beforeAll` and `afterAll`) archives the cards,
  soft-deletes the contracts and archives every "Journey ..." team under Acme > Payments. Its
  Glossary part visits every Glossary route and opens every Glossary dialog, drawer and menu
  (each left with Escape, nothing submitted).
- `e2e/non-admin-journey.spec.ts` runs the same checks as four personas, and no API error is
  allow-listed:
  - the Ledger Team editor `ledger-editor` (through the group `demo-ledger-editors`);
  - the Team reader `ledger-reader` (direct grant);
  - the consumer `ledger-subscriber` (direct `consumer` grant: published reads plus
    `card:create`);
  - the Acme Data steward `acme-steward` (`data_steward` at Acme: the Review queue too).

  Admin-only navigation must be absent, and "Your access" stays collapsed until "See details".
  Each walk includes the Glossary: the list and its tabs, the demo term and its tabs, and the
  propose form, the change form and the review pages where the persona's links lead.
  The "subscriber flow" creates a card in Ledger as the consumer, subscribes it to the published
  Orders version, finds it listed and archives it. Leftover "Subscriber journey ..." cards are
  archived as admin before and after. The layout audit also runs the editor's and the
  subscriber's pages.

- `e2e/glossary.spec.ts`: the Glossary as people use it, in order on one run token. The editor
  finds "Customer ID" from a typo and proposes a term; the steward sees the Review queue pill,
  proposes a similar term (the form warns), approves the editor's proposal, finds its own blocked
  ("another data steward must approve it") and withdraws it; the reader sees the company-wide
  "Country code" and the Acme terms but never the Fraud Team's "Chargeback rate" (a 404 page); the
  Global admin approves its own proposal with "Approve and flag" and sees Self-approved. Leftover
  "Journey ..." terms are deprecated or rejected through the API before and after.
- `e2e/session-switch.spec.ts`: users switching in one tab (reader to admin, admin to reader,
  editor to subscriber, subscriber to admin). Each signs out through the account menu, signs in
  as the next user and checks the same pages with no ProblemAlert or API error and the next
  user's own navigation and folders. A sign-out in a second tab sends the first to `/signin`
  (guards `src/auth/cacheReset.ts`).
- `e2e/entra-search.spec.ts`: the Register Entra dialogs search the fake Graph (user by name in
  the dropdown under the input, already-registered option disabled, Escape closes only the list,
  keyboard pick, register, group search, the object-ID toggle), plus the live Entra group members
  card (links, the 200-member cut, the 503 warning with Retry loading).
- `e2e/entra.spec.ts`: Entra sign-in as Alice, the failure card, the bridge headers.
- `e2e/sessions.spec.ts`: the Sessions card as the persona `sessions-user` (Team reader, in
  `PERSONAS`) in two browser contexts, and as the Global admin.
- `e2e/settings.spec.ts` (admin journey plus the `ledger-editor` refusal) and
  `e2e/mail-settings.spec.ts` (the Mail tab; see `settings.md`).
  `journey-helpers.ts` has `saveSmtpSetup` and `resetMailSetup` for specs that need a stored mail
  setup.

## Layout audit

Files: `e2e/layout.spec.ts`, `e2e/layout-helpers.ts`, `e2e/layout-coverage.ts`,
`e2e/layout-crawl.ts`.

- Rules R1 to R12 cover row alignment, token sizes, label gaps, stacking, viewport, containment,
  clipping, card heights, icon centring, overlap, table row centres and field spacing. They are
  measured on every route at 1440, 1024 and 390 pixels, and on every dialog, menu, drawer, tab and
  form state a page button opens. Screenshots land in `test-results/audit/<project>/<width>/`.
- Rules R14 to R17 (both audits): popups and menus stay in the viewport and scroll themselves;
  dialogs fit with reachable header and footer actions; buttons, badges, tabs, menu items, nav
  items and crumbs never wrap to a second line; user text is bidi-isolated.
- Measured exemptions are commented in `layout-helpers.ts`: R15 ignores a combobox popup floating
  over its dialog (R14 measures it), and R16 ignores visually hidden helper text.
- The audit (and the volume audit) stores an SMTP setup with a 200-character user name in
  `beforeAll` and clears it in `afterAll`, so the Mail tab's "Reset to default" and its
  confirmation dialog are reached. Otherwise `layout.spec.ts` never clicks "Reset to default"
  (it writes).
- `explicitStates` in `layout.spec.ts` opens by hand what the crawl cannot reach: invalid
  submits, the show-once token, the Mail reset confirmation, the term form's leave confirmation,
  the Import terms check, the draft editor's Glossary panel, the "Disputes" draft validated with
  its "Mark column intentionally not bound" dialog, and the demo candidate's Promote, Merge and
  Dismiss dialogs. Each dialog is left with Escape.
- The crawl's `DENY` skips only an exact "Sign out" button, so the session dialogs open. It opens
  a table row action once per verb (`oncePerRowAction`), and the spec scrolls to the top before
  measuring a long list on a phone.
- `layout-crawl.ts` holds the shared settle, audit, crawl, dismiss and `DENY`. Its context object
  carries the screenshot root, the `opened` and `crawled` sets and a per-state hook (the volume
  spec runs axe and the issue check there).
- Register a new route or overlay component in `e2e/layout-coverage.ts`. Register a new route in
  `VOLUME_ROUTES` too, and a new searchable popup (a file rendering `<Combobox`,
  `<PrincipalPicker` or `<EntraDirectorySearch`) in `POPUPS`. `layoutCoverage.test.ts` fails
  otherwise.
- Layout hooks the rules read: `data-field`, `data-control`, `data-checkbox`, `data-button`,
  `data-card`, `data-badge`.
- A native `select` is measured as an element and by option count; its browser-drawn list cannot
  be measured.

## Volume audit

Files: `e2e/volume.spec.ts`, `e2e/volume-seed.ts`, `e2e/seed-client.ts`, `e2e/volume.setup.ts`,
`e2e/layout-crawl.ts`.

- The layout rules run again over a large, hostile-but-valid dataset seeded through the admin
  API: 40 folders, 320 users, 160 groups, 30 service accounts, 55 Entra registrations, 120 grants,
  40 rule sets with 127 versions, 210 contracts (ten with 25 versions), 20 templates, 110
  subscriber cards, 120 tokens and 150 approved glossary terms in the long-named team
  (`glossaryTerm(n)`: 120-character, Arabic, Hebrew and accented names, meanings up to 2,000
  characters, up to 20 synonyms). Names include 200 characters without spaces, Arabic, Hebrew,
  CJK, emoji and bidi controls.
- "the glossary toolbar, long names and the A-Z strip" measures the Terms list at 1024, 1280,
  1440 and 390: the toolbar may give the search box a row of its own, but never leaves one filter
  alone on a row; names wrap inside the row header; the A-Z strip is one row and scrolls on a
  phone.
- **Compose test stack only.** Never run the seed against the Kubernetes release.
- Projects: `volume-setup` (idempotent seed; asserts every minimum, runs itself twice and demands
  zero writes the second time), then `volume` and `volume-dark` (`dependencies:
["volume-setup"]`), then `volume-teardown` (the setup's `teardown`). The teardown revokes the
  admin's 110 `vol-pat-*` tokens: the settings spec resets the raised token limit, and an admin
  left above it gets 409 on every new token in the other suites. The seed counts only active
  tokens, so the next run creates them again. `chromium` ignores these files.
- Run `bash scripts/e2e-ui.sh --project=volume-setup`, then
  `bash scripts/e2e-ui.sh --project=volume --project=volume-dark` (about 25 minutes for the route
  test per theme). To iterate: `--project=volume --no-deps -g "<title>"`.
- `seed-client.ts` is the paced admin client that `demo-seed.ts` shares: at most 6 requests in
  flight and 40 per second, retry on 429 and 503 with `Retry-After`.
- The fake Graph (`generated` in `infra/fake-graph/directory.json`) adds 60 groups, 60 users and
  40 service principals, plus the 600-member "Volume Entra big group". Restart the fake-graph
  container after editing it.
- `VOLUME_WANDERER` (exported from `personas.ts`, not in `PERSONAS`) is the non-admin persona with
  24 folders of access ("Show access at" lists them).
- Shared behaviour the audit relies on:
  - `DataTable` marks a cell with a word of 40 or more characters (or 80 characters of text)
    `data-longword` (layout effect plus a `MutationObserver`). Only such cells break anywhere and
    drop `nowrap`. The caption wraps.
  - `Badge` caps at min(100%, 16rem). A `Button` label caps at 22rem and ends in an ellipsis (a
    child span with the full text as `title`).
  - `Breadcrumb` crumbs are one line each, with an ellipsis and a `title`.
  - `PageHeader`'s grid track is `minmax(0, 1fr)`.
  - `global.css` gives every text container `unicode-bidi: isolate`.
  - `src/styles/volumeText.test.ts` pins the CSS-only rules.
