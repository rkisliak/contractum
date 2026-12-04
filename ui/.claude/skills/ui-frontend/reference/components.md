# Shared UI components, tokens and problem handling

Reuse these building blocks; do not re-create them. Each component is a folder under
`src/components/` with `index.tsx` and a CSS Module.

## Tokens and styles

- `src/styles/tokens.css` is the **data-contracts-enterprise** token sheet
  (`.claude/skills/typeui-design-system/` at the repo root).
  - The registry hex values of `colors.md` sit in `:root` (light) and under
    `@media (prefers-color-scheme: dark)`. The dark theme is automatic, never swapped by hand.
  - Inter at 12, 14, 16, 20, 24 and 32. Radii: 6px controls (`--radius-control`), 8px cards
    (`--radius-card`), 12px overlays (`--radius-overlay`), with concentric inner radii
    (`--radius-overlay-inner`, `--radius-card-inner`).
  - Elevation from the `shadows.md` scale only (cards `xs`, menus `lg`, dialogs `xl`), plus
    `--shadow-button` (the glint) and the input focus rings.
  - Hex is uppercase, and the file is excluded from Prettier.
  - The fundamentals exceptions are listed at the top of the file: gray-500
    `--color-border-control` for interactive boundaries, one 2px `--color-focus-ring` outline, a
    dark `--color-border-danger`, no warning or success button.
- `tokens.test.ts` asserts every hex against the registry in both themes and the measured WCAG
  contrast of every shipped text and background pairing in light and dark. A new pairing goes
  into it with both measured ratios.
- `global.css` holds the universal focus ring and resets. `fonts.css` declares Inter latin and
  latin-ext only (the package's `wght.css` would ship all 42 subsets). `main.tsx` imports all
  three first.
- `.stylelintrc.json` forbids raw hex and color functions outside `tokens.css`, the glint parts
  (`--color-1-*`), `fg-disabled`, the old `--radius-xxl`, `--radius-none` and `--elevation-*`
  names, px font sizes, and any `box-shadow` other than `none` or one `var(--shadow-*)`.
  `src/styles/stylelint.test.ts` proves each rule. `pnpm lint` runs ESLint, then Stylelint.
- `src/lib/cx.ts` joins CSS Module class names (module lookups are `string | undefined` under
  `noUncheckedIndexedAccess`).

## Monospace and identifiers

- **Monospace is only for real code:** Monaco editors and diffs, YAML and JSON blocks, CEL and
  JSONPath expressions, JSON pointers and values, the "How to fetch" URL and header snippets,
  webhook and fetch URLs, hashes, machine codes (problem slugs, rule keys, event types,
  permission ids) and the `SecretReveal` token.
- Every ID shown as data (object, tenant, principal, app, record, request, event, run and version
  IDs, the ODCS id), plus semvers, folder slugs and paths, reads in the normal Inter font. Use the
  `Identifier` component or the module's `.ident` class (`styles.ident`), never
  `<code className={styles.mono}>` (the global `code` rule is monospace, so use a `span`).
- No tabular figures on ids: `tabular-nums` widens a UUID's hyphens from 6px to 9px, so it looks
  monospaced. `Identifier` and each `.ident` class set `font-variant-numeric: normal` to opt out
  of the `DataTable` cell default.
- Use `Identifier` (one-line id, ellipsis and `title`), `Breakable` (wraps at `. _ : /`) and
  `ButtonLink` (a link sized like a Button) instead of ad-hoc monospace cells or icon links in
  toolbars.

## Controls

Covered by `src/components/controls.test.tsx`.

- `Button` and `IconButton`. A busy `Button` is not `disabled`: it keeps focus, sets `aria-busy`
  and swallows the click (and a submit). `IconButton` requires `aria-label` by type.
- `src/components/form`: `FormField`, `TextField`, `PasswordField`, `useFormFieldControl`,
  `Checkbox`, `SelectField` (`options`, optional `placeholder`) and `TextareaField`
  (`monospace`). `labelHidden` keeps a label for assistive technology only, for a compact header
  control.
- `TokenListField` (`src/components/form`, covered by `tokenListField.test.tsx`): a text input that
  turns Enter, a comma, a pasted list or leaving the input into removable chips below it (the
  term form's synonyms, examples and allowed values). Backspace in the empty input removes the
  last chip; each chip has an `IconButton` "Remove {value}". The chips are a `ul` named by the
  label, and every change is announced in a polite live region ("Added synonym client"). Props:
  `values`, `onChange`, `itemLabel` (the noun of the announcement), `monospace` (real values
  only), `max`, `maxLength`, `validate` and `messages` (duplicate, too many); a refused value
  stays typed with its message. Leaving the input with a pointer adds the typed value only
  after the press ends (the new chip row must not move the control under the pointer before the
  click); Tab adds it at once. `TokenChips` is the chip list alone, for a picker that adds chips
  its own way (the related-terms `Combobox`).
- `Card`, `VisuallyHidden`, `Stat` and `StatGrid` (KPI tiles).
- `TextLink` takes `to` (router `Link`) or `href`. `external` adds `target=_blank`,
  `rel="noopener noreferrer"` and a visually hidden "(opens in a new tab)".
- `SegmentedControl`: a `role=group` of toggle Buttons with `aria-pressed` on the current one
  (`button-group.md`: wrapper shadow, 1px overlap). Used for the Source filter of the admin lists.
- `IconButtonLink`: a router link drawn like an `IconButton` (row quick actions that navigate).
- `Combobox` (covered by `Combobox/Combobox.test.tsx`): the searchable dropdown, a WAI-ARIA
  combobox (input `role="combobox"`, `aria-expanded`, `aria-controls`, `aria-activedescendant`,
  `aria-autocomplete="list"`) over a `role="listbox"` attached under the input while typing.
  - Props: `id`, `label`, `helper`, `error`, `value` and `onValueChange` (typing and the clear
    button only), `options: { key, label, detail?, meta?, note?, disabled? }[]`, `selectedKey`,
    `onSelect`, `status`, `listLabel`, `controlSize`, `optional` (the "Optional" label marker).
  - An option shows the name on line 1 and the secondary text and object ID in the normal font on
    line 2. A disabled option carries a `note` such as "Already registered".
  - `onSelect`: the caller puts the display name in the box and keeps the record; the list
    closes. `status` is a line in the popup: searching, no matches, "Type more to narrow the
    list".
  - Keys: arrows skip disabled options, Enter picks without submitting the form, Escape closes
    the list only (a window capture listener runs before the Dialog's own Escape, so the dialog
    stays open). Blur closes, typing reopens, the clear button resets.
  - The popup is `position: fixed` from the input's box, in a portal into
    `useDialogContainer()` (the document body outside a dialog), so a Dialog's scrolling body
    never clips it. On a page, a field with no room for its list below moves up to the top of the
    visible area once as the list opens (`scrollIntoView({ block: "start" })`, kept clear of the
    sticky top bar by the page's `scroll-padding-top`), so the list drops down under it instead of
    covering the fields above. In a Dialog or Drawer the list flips above the input when there is
    no room below.
  - It is the one search control of `EntraDirectorySearch` and `PrincipalPicker`. Never put a
    radio list under a search box.

## Feedback

Covered by `src/components/feedback.test.tsx`.

- `Alert`: five intents, `role="alert"` only for danger, a hidden intent prefix, optional
  `Dismiss alert`.
- `Badge` (Large only) with `Badge/status.ts`: the shared `statusBadges` map and `StatusBadge`.
  Add rows there, never styling. The glossary rows are `term-<state>` (with `term-superseded`),
  `classification-<level>`, `pii`, `review-overdue`, `change-breaking`, `change-minor`,
  `change-new`, `self-approved`, `classification-lowered`, `diff-added` and `diff-removed`.
- `Avatar` (`initialsOf`).
- `CopyButton`: a 3 s confirmation in a polite live region that never holds the copied value,
  `onError` when the clipboard rejects, `variant` and `announcement`.
- `src/components/states`: `EmptyState`, `Skeleton`, `Spinner` (reads `prefers-reduced-motion`
  through `matchMedia`), `NotAvailable` ("Not available at your access level").
- `Toast` (`ToastProvider`, mounted in `__root.tsx`; `useToast()({ title, description?, intent? })`):
  Radix Toast at the top right, region "Notifications", 6 s and paused on hover or focus, at most
  three (the oldest leaves first). Success and neutral confirmations only; errors stay in the flow
  as Alerts. `useToast` is a no-op outside the provider.

## Overlays

Covered by `ConfirmDialog.test.tsx` and `SecretRevealDialog.test.tsx`.

- `Dialog` (`Dialog`, `useDialogContainer`) is controlled with no Radix Trigger, so any button
  opens it. The element focused at open is remembered and focused again on close. Sizes 448, 512,
  896 and 1280. `dismissible={false}` drops the close button and ignores Esc, the backdrop and
  outside focus. A popper opened inside a dialog portals into `useDialogContainer()`.
- `ConfirmDialog` is the destructive confirmation pattern: Radix AlertDialog, focus on
  "Keep {object}" or "Go back", a Danger confirm, optional `typeToConfirm`, a busy label. It stays
  open with a `ProblemAlert` when `onConfirm` rejects, and closing is inert while it runs.
- `SecretRevealDialog` (`kind`: token, key or webhook secret) renders nothing after
  "Close after storing {kind}". It keeps no copy of the secret, and the caller must clear its own
  in `onClosed`.
- `Menu` (Radix dropdown): `trigger`, `items: { label, icon?, onSelect? | to?, danger?, disabled?,
unavailableReason? }[]`, optional `header`. `unavailableReason` keeps the item focusable but
  `aria-disabled`, with the reason in a tooltip below the item and `aria-describedby`; selecting
  it does nothing and keeps the menu open. `disabled` items are skipped by Radix.
- `Drawer` (`side` start or end, `width` default or wide) and `Tooltip` (the shell renders the
  provider). Like `Dialog`, `Drawer` hands its content node to poppers (`DialogContentNode`), so a
  `Combobox` or `Menu` inside it opens above the modal layer.

## Page frame and lists

- **One page frame.** Every route renders `PageHeader`: `title`, optional `documentTitle`,
  `crumbLabel`, `description`, `breadcrumbs: Crumb[]`, `badges`, and `actions` on the right.
  - The breadcrumb always starts at Home and ends at the current page. `frameCrumbs` adds both;
    pages pass only the trail between, with a section crumb such as "Administration" or
    "Governance".
  - It sets `document.title` to "{title} · Contractum" and marks the h1 for route focus.
  - Tabs (`TabNav`) follow the header directly. The shell owns the width: content is 80% of the
    main area, `padding-inline: max(32px, 4%)`, no cap.
  - `NotFound` renders the same frame (`nested` gives an h2 inside a page that already has one)
    and takes an optional `back: { label, to, crumb? }` ("Back to {label}"; the breadcrumb reads
    `crumb`, else `label` capitalized). It covers a detail 404 and unknown URLs.
  - `features/shell/pageFrame.test.tsx` renders every leaf route under `/_app` and asserts a Home
    breadcrumb and exactly one frame h1.
  - `Breadcrumb` takes `items: { label, to? }[]`; the last is the current page.
- `Tabs` (Radix, in-page panels) and `TabNav` (route links, `aria-current` from the router).
  A `TabNav` list that scrolls sideways (a phone) scrolls itself, never the page, so the current
  tab is fully visible after every navigation.
- `DataTable<T>`: `caption`, `captionHidden`, `columns: Column<T>[]` (with `cell`, `rowHeader`,
  `align`, optional `sortValue` for client sorting, optional `hideBelow: 768 | 1280` that drops a
  secondary column with `display: none` on its header and cells below that width), `rows`,
  `getRowId`, `compact`, and
  `loadMore: { hasMore, isLoadingMore, onLoadMore, error, label?, busyLabel? }` (`label`
  names the rows, "Load more terms"; default "Load more results"), plus `orNotSet(value)`.
- Pair it with `useCursorList` (`src/lib/useCursorList.ts`): `{ queryKey, fetchPage(cursor) }`
  over `{ items, next_cursor }` pages, returning `rows`, `isPending`, `error`, `pageError`,
  `hasMore`, `isLoadingMore`, `loadMore` and `refetch`. The footer, the "N more loaded"
  announcement and the focus on the first new row are built in.
- `src/lib/fetchAllPages.ts` (`PAGE_LIMIT` 100, `MAX_PAGES` 50) follows `next_cursor` for lookups
  that need every record (the identity lists have no server search). `PrincipalPicker`,
  `usePrincipalNames` and the template list on `/contracts/new` use it. Past 5,000 records they
  say the list could not be fully loaded.
- `src/lib/limiter.ts` (`createLimiter`): a four-at-a-time limiter shared by the folder
  navigator's contract counts, the tree's per-folder pages and the group member counts, so a page
  with many rows never queues the services into a 503.

## API problems

- `src/api/problem.ts`, `src/api/fieldErrors.ts`, `src/components/ProblemAlert`.
  `createApiClient` throws an `ApiError` (`isApiError`) for every non-2xx and for a rejected fetch
  (`networkProblem()`; an `AbortError` is left alone).
- `parseProblem` builds a `Problem`: the slug only from `urn:dc:problem:<slug>`, title, detail,
  `errors[{pointer, detail}]` and `X-Request-ID`. No other body text is ever copied.
- `HttpProblem.extensions` carries the allow-list of problem members screens may read: `report`,
  `run_id`, `referrers`, `hidden_referrer_count`, `deleted_target_count`, `reasons`,
  `highest_semver`, `existing_semver`, `blockers` (the `folder-not-empty` list
  `[{kind, count}]`), `expected_odcs_id` and `found_odcs_id`. Add a member there before reading
  it; never render the object raw.
- `copyFor(problem, context)` gives the fixed wording for a sign-in 401, 429, 503, a network
  failure and a 403 on an action, or null.
- `mapFieldErrors(problem, { "/pointer": "fieldName" })` returns per-field messages plus the
  unmapped rest for the alert list.
- `ProblemAlert` is danger, or warning for 503, 429 and network. `context`, `onRetry`
  ("Retry loading") and `fieldLabels` are optional. Tests: `problem.test.ts`,
  `ProblemAlert.test.tsx`.
- `src/lib/unexpected.ts`: `problemOf(error)` (the Problem for any error, generic for non-API
  errors) and `isNotFound(error)`.
- `src/api/types.ts`: short aliases of generated schema types (`Me`, `Folder`, `Capabilities`,
  `ContractSummary`). Add aliases there rather than hand-writing shapes.

## Editor

- `src/features/editor/`: `CodeEditor` and `DiffView` (a lazy Monaco chunk) and `pointerMap.ts`
  (`locatePointer(text, pointer, "yaml" | "json")` to a line range, nearest-ancestor fallback,
  null when the buffer does not parse). Reuse them for templates and rule checks.
- `DiffView` takes `originalLabel` and `modifiedLabel`, which `MonacoDiff` passes as the editors'
  aria labels at construction.
- The editor follows the color scheme: `useColorScheme.ts` and `editorTheme(scheme)` in
  `monacoSetup.ts` define `dc-light` and `dc-dark` from the live tokens.

## Brand, boot and versions

- `src/components/Logo`: `LogoMark` (`size`) and `Logo` with the one-word "Contractum" wordmark;
  the glyph is in `LogoGlyph.tsx`. The brand tile (control radius, button glint) holds the
  contract-sheet glyph (folded corner, two schema rows, a check). The sidebar, the top bar, the
  sign-in panel (with the tagline "Data contract governance") and the boot screen use it.
  `public/favicon.svg` is the same mark with hex colors (linked from `index.html` and
  `redirect.html`). Never draw a text "DC" tile.
- `src/components/BootScreen/index.tsx`: the logo mark plus a `Loading` status, or the
  "Can't reach the server" state with a reload button, styled from tokens.
- Versions (`features/shell/VersionsDialog.tsx`, `src/buildInfo.ts`):
  - The UI build: the commit and build time from `__DC_BUILD__`, defined in `vite.config.ts`
    from the `GIT_SHA` and `BUILD_TIME` build args of `ui.Dockerfile` (never `package.json`). The
    platform version comes from `config.version`, which the nginx entrypoint writes from
    `DC_UI_VERSION`. Both read "dev" when absent, under Vitest and in `pnpm dev`. Read them
    through `useUiBuild()`. `scripts/e2e-ui.sh` exports `GIT_SHA` (12-character HEAD).
  - The services: `GET /api/v1/{identity,contracts,validation,audit}/version` (public,
    `ServiceVersionOut`) and `GET /api/v1/docs/version` (the api-docs container, same shape,
    typed locally because it is not in the merged document).
  - The dialog (title "Versions") leads with "Contractum <UI version>". A row whose version
    differs from the UI's carries a warning Badge "Different version" (text, not color only). A
    failed component reads "Unavailable", never an alert. Settings > Platform > About does the
    same.
