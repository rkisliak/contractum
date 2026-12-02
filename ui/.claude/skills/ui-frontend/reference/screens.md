# Feature screens

Each area lives in `src/features/<area>/`; its route files are under `src/routes/_app/`.

## Folder explorer

`src/features/folders/`:

- `api.ts`:
  - `useFolderList(includeArchived)` pages `GET /folders` up to 2,000 and is shared by the
    folders page, the header picker and the breadcrumbs.
  - `useContractCount(folderId)`: one cached contract list page per visible navigator row,
    through the shared limiter (`lib/limiter.ts`).
  - `useFolder(id)`, and `useFolderWrites()`: create, rename, archive and unarchive, each
    invalidating `["folders"]` and `["capabilities"]`.
- `tree.ts` builds the tree from `parent_id`. A readable ROOT is the single top node "Root", open
  by default, holding organizations, then projects, then teams; `folderName` gives "Root".
- `FolderTree`: a WAI-ARIA tree with roving tabindex, arrows, Home, End, type-ahead, and Enter
  to open. Row hooks: `renderActions` (a folder row's actions), `contractLabel`,
  `renderContractMeta` and `renderContractActions`.
- `FoldersPage` (`/folders`, `?archived=true`, `?contracts=true`): the primary navigator.
  - Rows show a kind badge and subfolder and contract counts in fixed columns (Kind 7rem, each
    count 6rem, so the Name track keeps room in a 1024px window), plus "Create {child}" and open
    quick actions.
  - The view options and the **Expand all** and **Collapse all** buttons share one bar above the
    tree. The buttons call the tree's `FolderTreeHandle` through a `ref`. Each is `disabled` while
    it would change nothing on screen, from the tree's
    `onExpansionChange({ canExpandAll, canCollapseAll })` (a layout effect judged on the visible
    rows).
  - Tree rows have no delete action on purpose: a per-row state would need one deletion check per
    visible row, each fanning out to identity, contracts and validation.
- **Show contracts in tree** (`?contracts=true`, off by default; the `showContracts` FolderTree
  prop): `folderContractsOptions(api, folderId)` (key `["contracts","folder-tree",id]`,
  `include_subtree=false`, `sort=name`, `limit` 100, `staleTime` 30 s) and
  `useFolderContractQueries` make one list call per visible expanded folder and none per
  contract.
  - `tree.ts` `visibleRows` emits the `TreeRow` union (`folder`, `contract`, `overflow`,
    `loading`, `error`) with key prefixes `f:`, `c:`, `o:`, `l:`, `e:`. Subfolders come first,
    then the contracts in the server's order (never re-sorted), then one state row. A folder with
    no contracts gets no row, and a leaf folder whose list came back empty loses its arrow
    (`isExpandableFolder`).
  - `renderContractMeta` shows the badges and version right after the name at every width, and
    wraps them under it in the narrow container query. The contract row's name cell spans the
    folder columns up to the actions column (`aria-colspan`). `renderContractActions` is the
    actions cell, tabbable like a folder row's; `FoldersPage` puts the same open
    `IconButtonLink` there.
  - The overflow row reads "More contracts — open folder" (no count: the list API has no total)
    and links to `/folders/{id}/contracts?subtree=false`.
  - **Recorded exception:** a per-folder tree error is an inline row with **Retry loading**, not a
    `ProblemAlert`, so one failing folder does not replace the whole tree.
- `FolderHeader`: every ancestor crumb a link, a compact "Switch folder" `FolderSelect` that
  keeps the tab, the kind and Archived badges, "Create {kind}", the actions menu, the archived
  banner and the tab nav.
  - **Delete folder…** is a danger menu item, shown only to `folder:delete` holders on non-ROOT
    folders. `useFolderDeletionCheck` (key `folderKeys.deletionCheck(id)` under `["folders"]`,
    enabled only for those holders, 30 s stale) feeds it. Deletable opens a destructive
    `ConfirmDialog` (the title names the folder; the body shows the path and "Also permanently
    removes ..." from `purges`). Blocked or failed turns it into an `unavailableReason` listing
    the blockers (`copy.ts` `blockerPhrase`, `deleteUnavailable`).
  - `useFolderWrites().remove` does not invalidate: the header navigates to the parent
    (`/folders` for a ROOT parent) first and then calls `settle`.
- `FolderOverview`, `FolderContracts` (`/folders/$folderId/contracts`, `?q=&subtree=`),
  `FolderChildren` (`/folders/$folderId/folders`), `CreateFolderDialog`, `RenameFolderDialog`.
- **Folder tabs registry:** `tabs.ts` `FOLDER_TABS` (`{ id, label, segment, visible?(folder),
requires? }`; `tabVisible(tab, folder, caps)`: `requires` is any-of at the folder and hides the
  tab once capabilities are known). A new tab adds its route file under
  `routes/_app/folders/$folderId/` and one entry here.
- `OwningFolder.tsx` renders an owning folder in body text ("Platform", the path, or a muted
  `HIDDEN_FOLDER_LABEL` "Folder you cannot see"). Use it instead of a monospace cell.
- `FolderSelect.tsx` (`FolderSelect`, `useFolderPathLabel`, `useRootFolder`) is the folder picker
  for any screen. `rootLabel` renames the ROOT option (the Glossary Scope filter reads
  "Company-wide").

## Contracts

`src/features/contracts/`, routes under `routes/_app/contracts/`:

- `/contracts`: the global list (`q`, `status`, `domain`, plus `deleted*` params for the restore
  notice).
- `/contracts/new?folder=`: five sources. The Folder select lists every non-archived folder, Root
  first, with the helper "You cannot create contracts in this folder." where `contract:create`
  is not held. New contract and Use in new contract show on any non-archived folder where it is
  held.
- `/contracts/$contractId`: a layout with the Overview, `document`, `drafts`, `drafts/$draftId`
  (editor, conflict dialog, publish gate), `versions`, `versions/$ref`, `diff?from=&to=`,
  `rule-sets` and `subscribers` children.
- A metadata-only contract (`content_redacted`, for the Policy Manager) opens the normal page with
  an info notice and only the Overview and Rule sets tabs (`contractAccess` in
  `ContractLayout.tsx`).
- `api.ts` holds the query keys (`["contracts", ...]` for lists, `["contract", id, ...]` per
  contract), raw-text document fetches with `Accept` (`parseAs: "text"`) and raw-body writes
  (`bodySerializer`).
- `report.ts` reads the untyped validation report into one finding list (`flattenReport`,
  grouped by the server's `blocking` flag); `FindingsPanel` renders it.
- `versionStatus.tsx` maps a version to text-plus-icon badges. `headBadges(row)` is the only
  lifecycle mapping of a list row (Draft, Preview, Latest, Unpublished, Deprecated).
  `contractVersionSlot` and `contractRowLabel` (`versionSlot.ts`) build the version text and the
  row's accessible name: the bare Latest semver after a Latest badge, "Latest x.y.z" after any
  other head's badge, so a Draft badge is never followed by a semver that is not the draft's.
- Publish dialog (`PublishDialog.tsx`):
  - It leads with a warning Alert when `documentStatus(saved)` (the saved bytes, exactly what
    publish sends) is not `active`. The Alert is the first block of the dialog description, so
    it is also first in `aria-describedby`.
  - A released version (`isPrerelease(declared)` false, no `-` part) keeps Publish disabled ("A
    released version needs status: active"). A prerelease (a Preview) enables it only after the
    "Publish with status: … anyway" Checkbox, which resets each time the dialog opens.
  - The footer reads Keep editing, **Change status to active**, Publish. Change status shows when
    `replaceTopLevelStatus` (`idEdit.ts`) can rewrite an existing top-level `status` and the
    caller may edit. It never inserts a missing one, closes the dialog and never saves. The draft
    editor then shows an info Alert ("Status changed to active. Review the change, save the draft,
    then publish.") under its toolbar and in the full-screen editor's notices, while the buffer is
    dirty and until the next successful save or reload.
  - The server gate still decides.
- A publish of a non-active document adds `documentStatus` to the Versions search (allow-list
  `PUBLISHED_DOCUMENT_STATUSES` in `ContractVersions.tsx`: proposed, draft, deprecated, retired,
  none, other), which turns the "Published x as Latest" notice into a warning. The component
  checks the allow-list again, because the router also hands down raw parent search keys.
- The contract header shows a warning Badge "Status: draft" (or "No status") beside
  "Latest x.y.z" when a Latest exists and `ContractSummary.status` is not `active`; the Overview's
  ODCS status badge turns warning too. Strings live in `copy.ts` (`publishStatusCopy`,
  `publishedStatusCopy`, `latestStatusBadge`).
- A draft save refused with `odcs-id-mismatch` shows "This contract's id is X. The document says
  Y." (ids in the normal font). When the buffer allows it, a "Put the contract's id back" button
  rewrites only the top-level `id` (`idEdit.ts` `replaceTopLevelId`, YAML and JSON) and never
  saves.
- Findings computed for text that has changed since render as stale: a warning Alert ("These
  findings are for revision N. Save and validate to check the current text.") with the page's
  save-and-validate action, the list collapsed behind "Show previous findings", headings
  "Earlier errors", "Earlier warnings" and "Earlier info" (never "Blocking"), and no locations.
- A 412 on a contract draft shows the server copy beside the unsaved edits (`DiffView`).
- The Subscribers tab removes a pin through
  `POST .../subscriptions/{subscription_id}/remove`, with the `subscription_id` from
  `GET /contracts/{id}/subscribers`, shown only with `contract:publish`.

## Governance

- `src/features/templates/`: `api.ts` keys under `["templates"]`, raw YAML and JSON bodies via
  `bodySerializer` and `parseAs: "text"`. `TemplatesPage` (`/templates?folder_id=`),
  `TemplatePage` (`/templates/$templateId`, Draft and Versions tabs), the `FolderTemplates` tab.
- `src/features/rule-sets/`:
  - `api.ts` keys under `["rule-sets"]`. Draft writes send `If-Match: "r<draft_revision>"`; a 412
    shows "Reload draft" and the server's rule or draft beside the refused change.
  - `check.ts` parses the untyped check report, `rollout.ts` formats the server mode (never the
    clock), and `ruleValues.ts` converts forms, with fixtures as JSON arrays.
  - `RuleSetLists` (Defined here and Available here, also the folder tab).
  - `RuleSetPage` (`/rule-sets/$ruleSetId?via=&tab=`) with Draft, Versions, Rollout and Impact.
    Platform and inherited sets fall back to the read-only `available-rule-sets` views through
    `via` or ROOT. Rollout offers Pause and Resume for platform sets (ROOT `ruleset:mandate`) and
    Change date… for any resolved version, gated by capabilities.
- `src/features/governance/`: `DryRunPage` (`/governance/dry-run?rule_set_id=&version=&folder_id=`),
  `DriftPage` (`/governance/drift?folder_id=`), `DryRunResults`, client-side `filters.ts`, shared
  `gov.module.css`.

## Glossary

- `src/features/glossary/`: `api.ts` keys under `["glossary"]`: `useTermList(params)` (keyset
  pages through `useCursorList`, the filters of `GET /glossary/terms` minus `limit` and
  `cursor`), `useTerm(id)`, `useTermVersion(id, ref)`, `useTermVersions(id)` (100 per page) and
  `useTermHistory(id, enabled)`; the form adds `useSimilarTerms(name, folderId, excludeTermId)`
  (from 3 characters), `useRelatedTermOptions(q)` (from 2), `useChangeCheck(termId, body)` (a
  no-write `POST`, asked only with a complete changed body) and the mutations `useProposeTerm`
  and `useProposeChange`. `copy.ts` holds every Glossary string (`glossaryCopy`,
  `termStateLabel`, `CLASSIFICATION_MEANINGS`, `termFieldLabel`, `historyActionLabel`,
  `formatDay` for "30 Nov 2026" in UTC).
- `search.ts` owns the list's typed search params (`q`, `letter`, `state`, `classification`,
  `pii` as `yes` or `no`, `folder`, `owner` as `<type>:<id>`): `validateGlossarySearch` drops
  anything invalid, `termListParams` sends only the set filters (Approved, the default state, is
  never sent), `filterCount` counts the five filters for "Filters (n)".
- `GlossaryPage` (`/glossary/terms`) is a search-first dictionary table. The toolbar is one
  `role="search"` form named "Search and filter terms": the search box (300 ms debounce, Enter
  applies at once, at most 200 characters), State (only the states the caller reads: Proposed and
  Rejected need `glossary:read` somewhere), Classification, PII, Scope (`FolderSelect`,
  `rootLabel` "Company-wide") and Owner (`PrincipalPicker` `compact`, users and groups), then a
  ghost "Clear filters" only while something is set. Container queries on the toolbar frame
  put the search box on its own row when the six do not fit (below 66.5rem, which includes 1440px
  with the sidebar open) and the filters three to a row below 52rem, so a wrap never leaves one
  control alone. Below 768px the
  five filters move into a `Drawer` ("Filters", end side, applied on "Show results") opened by a
  "Filters (n)" button beside the search box.
- `AlphabetFilter` (under the toolbar) is a filter nav, never in-page anchors: All, A to Z and #
  as links that set `?letter=` and keep the other params. Letters missing from the response's
  `letters` render as `aria-disabled` spans (not focusable, no hover); without `letters` every
  letter links. The router marks the current one `aria-current="page"` (`activeOptions`
  `includeSearch` and `explicitUndefined`, so All is current only without a letter). One row,
  `overflow-x: auto` with `scroll-snap-type: x proximity`, 28px items, 44px under a coarse pointer
  or below 768px; the strip, never the page, scrolls the current letter into view.
- `TermTable` keeps the server order (no client sorting on a keyset page): the merged Term cell
  (the name link, the meaning clamped to one line, two on phones, the synonym or abbreviation that
  matched, and on phones the classification badges), Type ("string · email", from 1280px),
  Classification (from 768px), State and Scope (`Breakable` path, Root reads "Company-wide", from
  1280px), with "Load more terms" (`DataTable` `loadMore.label`) and no total. The scope comes
  from `useScopeLabel()(folderId, organizationId)`: an `organization_id` of null is Root, so a
  Team member, whose folder list leaves Root out, still reads "Company-wide" (the list item, the
  term page fact row and the Overview's Governance card pass it).
- `TermBadges` renders state, "Version x.y", classification, PII (only when yes) and Review
  overdue (only when overdue) in that order from the `statusBadges` rows; pass only the facts a
  place shows. There is no "No PII" badge.
- `TermPage` (`/glossary/terms/$termId`) is the layout route of the term tabs: the name as the
  h1 under Home > Glossary with `TermBadges`, the fact row "Owner · Scope · Review by", notices
  only when they apply (a waiting change with "Open proposal" to the review page for a holder
  of `glossary:approve` in the folder, else to the Versions comparison, Review overdue for an
  approved term, Deprecated), and a `TabNav` Overview, Versions, History (History
  only with `glossary:read` in the term's folder). `useTermFolderCapabilities` asks
  `/me/capabilities` for that folder only when it is in the caller's folder list: a term read from
  a folder above the caller's own would answer 404, and no role there gives `glossary:read`. 404 renders `NotFound` with "Back to the
  glossary". Folder pages have no Terms tab: scope is a filter.
- Bound meaning (Phase 22): `meaningApi.ts` (keys under `["glossary"]`) and `meaningCopy.ts`.
  The folder tab `glossary` (`/folders/$folderId/glossary`, `policy/GlossaryPolicyPanel`, tab
  hidden without `glossary:read-approved`) shows the effective switch and, with
  `glossary:mandate`, the level choice; levels weaker than the inherited one are disabled and a
  409 `glossary-policy-weaker` shows in `ProblemAlert`. `TermUsage` is the term page's Where used
  tab (`/glossary/terms/$termId/usage`, keyset, no count). `ImpactPreview` renders in the Approve
  dialog and never disables Approve. `MeaningChips` and `GlossaryUpdatesNotice` (only with
  `contract:update`) sit above the version tabs of `VersionDetail`; Home's
  `GlossaryUpdatesCard` asks `GET /contracts/glossary-updates` only when the caller holds
  `contract:update` somewhere. `picker/OptOutAction` adds "Mark intentionally not bound" to
  report rows through `FindingsPanel`'s `rowAction`; a server binding finding hides the local
  look-alike hint on the same column (`withoutDuplicateHints`).
- "Propose term" (primary, `Plus`) sits on the `GlossaryPage` header and in the no-terms empty
  state for callers who hold `glossary:propose` anywhere; it passes the Scope filter's folder as
  `?folder=`. "Propose change" sits on the `TermPage` header for an approved term, with
  `glossary:propose` in its folder.
- `TermForm` (`/glossary/terms/new` with `?folder=`, `NewTermPage`; `/glossary/terms/$termId/edit`,
  `ChangeTermPage`, which the `$termId` layout renders without the term header and tabs): three
  `Card` sections (Meaning, Technical spec, Governance) and the `OdcsColumnPreview` card fed by
  the form state, sticky in its own column from 1280px and after Governance below. Required:
  name, meaning, logical type, scope (new only), `ClassificationField` and `PiiField` (fieldsets,
  no default) and the owner (`PrincipalPicker` `compact` with a `helper`, defaulting to the caller
  or the current owner). `proposableFolders` narrows the Scope options to the folders below a
  `glossary:propose` grant, up to a folder that blocks inheritance (a Global admin gets all); the
  only option, or `?folder=` when it is one, is preselected. The four classification cards sit in
  one row only in a group at least 44rem wide (a container query), else two by two. Errors show on
  submit: a danger Alert "Fix {n} fields to submit" whose links focus each field (focus moves to
  it once per failed submit), and server 422 pointers
  (`/body/<field>/...`) map onto their fields with the rest in the `ProblemAlert`. The Name field
  runs the similar check 400 ms after typing: a blocking approved match is the field error, the
  rest `NearDuplicates` (warning Alert, links open in a new tab). A change shows the change check
  as a neutral hint ("Expected: breaking change, new version 3.0, because the logical type
  changed.") and links the preview to the provisional major. `useBlocker` asks "Leave without
  submitting?" while the form differs from its start; success toasts "{name} submitted for
  review" and opens the term page. Without `glossary:propose` the page renders `NotAvailable`.
- `TermOverview` (index route): Meaning (Lead 70ch, synonyms, "Examples (made-up values)"),
  Technical spec, Governance (classification with its meaning, PII, owner, scope, review by,
  approved by with Self-approved), Related terms (left out when empty) and ODCS column. DOM order
  is the phone order; at 1024px and up a `2fr 1fr` grid of two rows puts Meaning beside Technical
  spec and the ODCS column beside Governance and Related terms. The cells of a row stretch to one
  height and the last card in each grows, so cards side by side end level (layout audit R8).
  Empty optional fields are left out, never "None".
- `odcs.ts`: `termToOdcsProperty(term, apiVersion, { origin })` is the one term-to-ODCS mapping
  (the form preview and the contract field picker reuse it): `name` = `snakeCaseColumnName`,
  `logicalType`, `logicalTypeOptions.format` (only types whose options define it), `description`,
  `classification`, `examples`, `enum` on 3.2.0 or an `invalidValues` quality check with
  `mustBe: 0` on 3.1.0, `synonyms` objects on 3.2.0 only, the unit as a custom property (`vendor`
  on 3.2.0), and the glossary `authoritativeDefinitions` link (`UNSAVED_TERM_ID` and major 1
  before the term exists). Never the physical type or name, never PII. `odcsPropertyYaml` writes
  one `properties` item with the column-name comment; `OdcsColumnPreview` shows it in a `pre`,
  one block per YAML line with a hanging indent, so a long meaning wraps under its key.
- `TermVersions` (`versions`, `?from=&to=` version ids): Version (rejected and withdrawn read
  "Based on x.y", the reason on line 2), Change and State (from 768px), Proposed by (from
  1280px), Decided by with `DecisionFlags` (from 768px) and Date; below 768px the State, Change
  and flag badges follow in the Version cell. The compare bar renders with two or more versions
  and writes the URL on "Compare versions"; `TermDiff` compares two version rows (changed fields
  in form order, list values marked Added or Removed, a table from 768px, Before and After blocks
  below).
- `TermHistory` (`history`): When, Who, Action, Details from the allow-listed history (the review
  date only on approvals and confirmations, which set it); a caller without `glossary:read` gets
  `NotAvailable` and no request.
- `ReviewQueuePage` (`/glossary/review`, `useReviewQueue`, "Load more proposals", no total):
  Proposal (name link to the review page, line 2 "New term" or "Change to version x.y"), Change
  (empty for a new term), Flags (`ProposalFlags`: "Your proposal", "Classification lowered"; an
  empty cell otherwise), Scope, Proposed by and Waiting since (`waitedFor`, the full date as
  `title`); below 768px Proposal and Waiting since, the badges in the Proposal cell. Empty state
  "Nothing to review".
- `ReviewPage` (`/glossary/review/$versionId`, `useProposal`): "Review {name}" with the change,
  flag and state badges. The actions follow the detail's hints only: "Approve version" ("Approve
  and flag" when `flags.own` or `flags.classification_lowered`) with `can_approve`, "Reject
  proposal" with `can_reject`; `approve_blocked_reason` "downgrade" shows Approve with
  `aria-disabled` (focusable, so its Tooltip and `aria-describedby` reason show), "own" a neutral
  notice and no actions. A decided proposal shows "This proposal was {approved|rejected} by
  {name} on {date}." and the reason. The body is a `2fr 1fr` grid from 1024px (cells stretch, the
  last card grows): Changes (`TermDiff captionHidden`, base vs proposal) or Proposed term,
  beside Proposal (`computedChangeText`) and Similar terms (`NearDuplicates bare`, rows 16px
  apart, left out when empty). 404 is `NotFound`.
- `ApproveDialog` (Dialog 512, "Approve {name} {x.y}"): Change type through the shared
  `ChoiceFieldset` (`layout="split"`: one option per row below a 36rem group, minor disabled
  when the server classed breaking, with `breakingNote`), none for a new term; Review by (`inTwelveMonths`, not in the past); the flag
  notice; `useApproveProposal`. `RejectDialog` (Dialog 512, "Reject {name} {x.y}"): a required
  reason (max 1,000) focused on open through `Dialog initialFocus`; `useRejectProposal`. Both stay
  open on failure: `decision.tsx` maps `interactive-session-required`, `term-proposal-decided`
  ("Reload proposal"), `self-approval-refused` and `classification-downgrade-refused` to the fixed
  copy, anything else to `ProblemAlert`; success toasts and returns to the queue. Every decision
  invalidates the `glossary` keys (queue, count, proposal, term).
- `GlossaryListHeader` (exported from `GlossaryPage.tsx`) is the shared head of the list tabs:
  the "Glossary" `PageHeader` with "Propose term" (`ProposeTermLink`) and "Import terms"
  (`ImportTermsAction`, `glossary:curate` anywhere: a secondary `Upload` button, below 768px the
  IconButton `Menu` "More actions"), a `TabNav` "Glossary sections" from
  `glossaryTabs({ propose, approve })` (Terms always, My proposals with `glossary:propose`
  anywhere, Review overdue with propose or approve, Abbreviations always) and an optional tab
  description under it. A tab may pass its own `actions` instead of Propose term and Import terms
  (Abbreviations does). The nav entry Terms stays current through its `activeFor`.
- `ImportDialog` (Dialog 896, "Import terms", `useImportTerms`): the Choose state has the Scope
  folder (`FolderSelect` narrowed by `useCuratableFolderIds`, `foldersHolding(..., CURATE)`), a
  native file input in a field frame (`accept=".csv,.json"`) and the two `data:` template links
  (`importTemplates.ts`: `csvTemplate(owner)`, `jsonTemplate(owner)`, the caller's username as the
  example owner, no cell starting with `= + - @`). "Check file" reads the file once into bytes and
  posts them with `importMediaType(file)` and `dry_run=true`; the import posts the same bytes with
  `dry_run=false`. The Checked state shows the summary in a live region, "Rows with errors" (Term
  name from `rowNames(bytes, mediaType)`, because row problems never repeat file values) and "Rows
  with warnings". With errors the footer offers "Choose another file"; without, "Import {a}
  terms", whose success toasts and navigates to `/glossary/proposals`. 422 `import-unreadable`
  shows the fixed copy with the server's detail; 422 `import-invalid` reads `row_errors` (an
  allow-listed problem member, `rowErrorsOf`) back into the table. The empty terms list offers
  `ImportTermsButton` next to "Propose term".
- `AbbreviationsPage` (`/glossary/abbreviations`, `?org=&q=` through `validateAbbreviationSearch`,
  `useAbbreviations(organizationId, q)`, "Load more abbreviations"): the selected Organization is
  `selectedOrganization` (the URL's, else the first the caller curates, else the first by name);
  the "Organization" `SelectField` shows only with more than one Organization, otherwise the tab
  description names it. Columns: Abbreviation (monospace row header), Stands for, Source
  ("Built-in" or the Organization badge with `Building2`), Added by (`PrincipalName`, hidden below
  768px) and, only with `glossary:curate` at the selected Organization (`useCapabilities`), the
  ghost "Remove abbreviation {abbr}" on that Organization's rows. Remove confirms through
  `ConfirmDialog` ("Remove abbreviation “{abbr}”?", the Organization named in the body). The tab's
  header action is "Add abbreviation" (`AddAbbreviationDialog`, Dialog 448: `abbreviationErrors`
  checks `^[a-z0-9]{1,12}$` and one word of letters or digits; 409 `abbreviation-exists` lands on
  the Abbreviation field, a refused field gets the dialog's own words). The demo seed adds Acme's
  `rmt` so the layout audit opens the remove confirmation.
- `MyProposalsPage` (`/glossary/proposals`, `useMyProposals`, "Load more proposals"): Term (link
  to the term page, line 2 "New term" or "Change to version x.y"), Change, Scope, State
  (`TermBadges`, a rejected row adds "Reason: {text}") and Updated (decision, else submission
  date); the row `Menu` "Actions for {name}" holds "Propose again" for a rejected row and
  "Withdraw proposal" (danger) while `withdrawable`, and is left out when empty. `WithdrawDialog`
  ("Withdraw the proposal for {name}?", `useWithdrawProposal`) is shared with the term page.
  "Propose again" navigates with `?again=<versionId>`: `/glossary/terms/$termId/edit` for a
  rejected change to an approved term, else `/glossary/terms/new?folder=`. The form reads the
  rejected version through `useProposal` and the related term names through `useTermNames` (a
  hidden one is left out); a change measures the change hint against the approved values
  (`TermForm baseline`).
- `OverduePage` (`/glossary/overdue`, `useOverdue`, "Load more terms"): Term, Scope, Owner
  (`OwnerName`), Review by (`OverdueBy`: the date, then "{n} days overdue" in `fg-warning` with
  `CalendarClock`) and the action cell: a secondary "Confirm still valid" and, only where
  `proposableFolders` allows, the row `Menu` with "Propose change". A live stack cannot hold a
  past review date, so `e2e/layout.spec.ts` answers overdue rows in the browser to measure it.
- `ConfirmValidDialog` (Dialog 448, `useConfirmTerm`): "Confirm {name} is still valid?", "No new
  version is created. The next review date becomes {date}." (`inTwelveMonths`), "Confirm still
  valid" and "Keep current date"; it stays open on failure and toasts the date the server stored.
  The term page, the Overdue list and Home share it.
- `TermActions` on the `TermPage` header, after "Propose change": an IconButton `Menu` "More
  actions" (`Ellipsis`) with Confirm still valid (approved term; `ownsTerm`: the owner user or a
  member of the owner group from `useMe`, or `glossary:approve` in the folder), Copy term link
  (`stable_url` made absolute; a refused clipboard shows the link in a dismissable notice),
  Withdraw proposal (danger, when `pendingOf(term)` was proposed by the caller) and Deprecate term
  (danger, `glossary:deprecate`, approved only; ConfirmDialog "Deprecate {name}?", "Keep term",
  `useDeprecateTerm`). Unusable items are hidden and an empty menu is not rendered. The overdue
  notice offers "Confirm still valid" to the same callers.
- The draft editor's Glossary panel (`picker/GlossaryPanel.tsx`, Phase 21): a "Glossary" toggle
  (`aria-expanded`, `aria-controls`) in the draft toolbar and the full-screen toolbar, hidden on a
  read-only draft. `GlossaryWorkspace` keeps the editor at one tree position (opening the panel
  never remounts Monaco) and puts the panel beside it from 1024px (22rem, content scrolls inside)
  or in an end `Drawer` below. Search and an Approved | Proposed `SegmentedControl` drive
  `useTermList`; `PickerTermDetail` reads `useTerm` and links `linkableVersion(term)` (the approved
  version, else the proposal). Insert and Link come from `columnEdit.ts`; a refusal disables the
  button and names the reason (`glossaryCopy.picker.refusals`, linked by `aria-describedby`). The
  panel reads the cursor when the pointer or focus enters it and again on click; Escape inside it
  closes it and focus returns to the toggle. "Propose missing term" (hidden without a proposable
  folder) opens `ProposeTermDialog`: `TermForm` in embedded mode (`onDone`, `onCancel`: no
  navigation and no router guard), then selects the new term under Proposed.

## Subscriber cards

`src/features/cards/`:

- `api.ts`: `cardKeys`, `useCard`, `usePublishedVersions(contractId)`, and `useCardWrites()`
  (create, update, archive, members, subscribe, move, unsubscribe, rotateSecret), each
  invalidating `["cards"]`.
- `CardIndex`: the shared all-cards list over `GET /contracts/cards` (scope slot, search, archived
  and active filters, "N cards in M folders", a folder path column, pin chips; `folderLabel`).
- `CardsPage` (`/cards?folder=&subtree=&q=&archived=&active=`): scope "All folders (Root)" first,
  "Include subfolders" on by default.
- `FolderCards`: the folder tab `/folders/$folderId/cards` ("Subscribers"), scoped to the folder
  with subtree on.
- `CardPage` (`/cards/$cardId?tab=`): tabs Overview, Members, Subscriptions, Notices, Webhook.
  Card members are picked with `PrincipalPicker` (local group, Entra group, service account as
  `sa:<uuid>`).
- `CardFormDialog`: create from any folder kind. The Folder select lists every non-archived folder
  in scope, Root first, preselects the scope, and shows "You cannot create cards in this folder."
  without `card:create`.
- `SubscribeDialog` (`VersionSelect`) and `MoveDialog`.
- The rotated webhook secret lives only in component state until `SecretRevealDialog` closes.

## Audit explorer

`src/features/audit/`:

- `query.ts` (`AuditSearch`, `validateAuditSearch`, `toApiQuery` with RFC 3339 UTC times, local
  `datetime-local` helpers, presets) and `changes.ts` (the RFC 6902 renderer: `resolvePointer`,
  `describeChanges`).
- `AuditFilters`, `AuditPage` (a keyset table) and `AuditEventDrawer` (`?event=<id>`: envelope,
  change list, before and after, detail).
- The drawer offers "Restore contract" on `contract.deleted` events (`RestoreContract.tsx`,
  `contract:restore` at the folder). `entra_registration` events link to the Entra group or
  service-principal page, and `grant` events to the folder's Access tab.
- Deep link from other screens with `<Link to="/audit" search={{ aggregate_type, aggregate_id }}>`.

## Access administration and identities

`src/features/admin/`:

- `shared.tsx`: `idKeys` under `["identity", ...]`, `useSettle(...keys)` (which also invalidates
  `/me` and the capabilities), `ActiveBadge`, `CredentialStatus`, `useFolderLookup().ownerLabel`,
  `ownerOptions(me, folders, permission)`, `useRowFilter` and `RowFilter` ("Filter loaded rows",
  "Hide deactivated"; used by `TokensPages`), and `dateInDays`, `expiresAtFor` and `daysUntil`
  with the 365-day cap.
- `principal.ts`: `PRINCIPAL_ID_PATTERNS`, `principalIdOf`, and
  `principalTypeLabel(type, principalId?)`, the one plain-word label helper ("Local user", "Entra
  user", "Service account", "Entra service principal", "Local group", "Entra group"; never a raw
  id such as `entra_user`).
- `idKeys.principalName` and `idKeys.principalNames` are the prefixes of the `PrincipalName` and
  `usePrincipalNames` query keys. Invalidate them after any rename, so "by whom" cells refresh.
- `CreateCredentialDialog` creates a PAT or key without `useMutation`, so the token never enters a
  TanStack cache. Pair it with `SecretRevealDialog`.

Merged lists: `UsersPage` (`/admin/users`), `GroupsPage` (`/admin/groups`) and
`ServiceAccountsPage` (`/admin/service-accounts`):

- Each shows the local and the Microsoft Entra records in one `DataTable` with a Source column
  (`StatusBadge` rows `source-local` and `source-entra`).
- The segmented All, Local, Entra filter is stored in the typed search param `source` (absent =
  All), and the search box in `q` (`validateSourceSearch`: source allow-listed, `q` trimmed and
  capped at 200).
- One **New** menu (`NewMenu`) reuses the existing dialogs: Users "Create local user" and
  "Register Entra user", Groups "Create local group" and "Register Entra group", Service accounts
  "Create service account" and "Register Entra service principal". `EntraRegisterDialog kind=...`
  also exports `EntraProblem` and `ENTRA_UNREACHABLE`; titles and submit labels equal the menu
  labels. The header **New** is the only entry, also when the list is empty (`MergedListView`'s
  `empty.action` is optional and the three pages pass none). Elsewhere, an `EmptyState` action
  stays only when its screen has no header action of its own.
- Columns: Users Name, Username/email, Source, Status; Groups Name, Source, Owner, Members;
  Service accounts Name, Source, Owner, Status.
- `SourceList.tsx` holds the shared parts: `SourceToolbar` (SegmentedControl, search, optional
  "Hide deactivated"; stays mounted while a source loads), `MergedListView` (skeleton, empty
  state, toolbar, table), `useMergedCursorLists`, `sourcesShown`, `sourceColumn<T>()`,
  `ownerColumn<T>(lookup)` and `localEntraMenuItems({...})`. The local create dialogs of Groups
  and Service accounts are one `CreateOwnedDialog.tsx`, parameterised by title, copy, id prefix
  and the create call.
- `useMergedCursorLists` runs the two `useCursorList` queries under their own keys, sorts rows by
  name and has one "Load more" that loads each list that has more. When only one source fails,
  the loaded rows stay and `PartialFailure` names it ("Entra groups could not be loaded", with
  Retry loading).
- Member counts (`useMemberCount`, key `[...idKeys.members(id), "count"]`) page
  `GET /groups/{id}/members` at 100 per page, stop after 10 pages and show "1,000+". Every request
  goes through the shared limiter, because the gateway's default limit is 50 per second. Counts
  are requested only for loaded local rows, never for `source=entra`. A failed count reads
  "Not available", never an alert.
- Gating (never request what the capabilities rule out): the Entra filter, rows and menu entries
  need `config.entraEnabled` and the caller's right.
  - Users need the root-level `user:read` for both lists (without it the page is `NotAvailable`
    and nothing is requested), and `user:create` for both menu entries.
  - Groups and Service accounts need `entra:read` or `entra:manage` held anywhere
    (`useHeldAccess` and `holdsAny`) for the list, and an `entra:manage` owner option
    (`ownerOptions`) for the register entry.
  - Nothing is requested until the caller's access is known. Without Entra the Source filter is
    not drawn, the Source column still reads "Local", and a `source=entra` URL is treated as All.

Entra registration search (`EntraRegisterDialog`, `EntraDirectorySearch.tsx`):

- The dialog opens in search mode. For groups and service principals the Owner select comes
  first.
- The search is debounced 300 ms and needs 2 or more characters after the same stripping the
  server applies. It calls `GET /api/v1/identity/entra/directory/search` through `useQuery`, keyed
  `[...idKeys.entraDirectory, kind, owner, tenant, q]`.
- A `Combobox` dropdown shows the display name, then the secondary line and object ID in the
  normal font. Already-registered options are disabled with "Already registered". A pick puts the
  display name in the box, and the secondary text and object ID in the helper line. The empty,
  truncated and "Searching…" states show in the popup.
- A warning Alert with "Retry search" shows when the directory is unreachable or not configured
  (503).
- The "Enter an object ID instead" and "Search the directory instead" toggle switches to a GUID
  field, which works without a directory.
- Submitting posts the picked `object_id` and `tenant_id` to the register routes and settles
  `idKeys.entraDirectory`.

Live Entra group members (`EntraGroupMembers.tsx`, on the Entra group detail page):

- Read live from `GET /api/v1/identity/entra/groups/{registration_id}/members`, because
  Contractum never stores Entra membership (key `[...idKeys.entraGroups, registrationId,
"members"]`).
- A `DataTable` of Name, Email or app ID (normal font), Type (User, Group, Service principal) and
  Status (Enabled, Disabled, Not applicable for a group), under the note "Live from Microsoft
  Entra ID; nested members included." Name links to `/admin/entra/users/$entraUserId` or
  `/admin/entra/service-principals/$registrationId` only when the response carries `registered`
  and a `record_id` (the caller may open that record); nested groups and unknown users are plain
  text.
- States: skeleton, "This group has no members", "Showing the first N of M members." (200 at
  most), a warning Alert with "Retry loading" for 503 (never a red ProblemAlert), a warning for
  404 (Entra no longer has the group), and a ProblemAlert for anything else.
- Covered by `entraAccess.test.tsx` ("Entra group members") and `e2e/entra-search.spec.ts`.

Routes and details:

- `routes/_app/admin/entra/index.tsx` only redirects in `beforeLoad`: `?tab=groups` to
  `/admin/groups?source=entra`, `?tab=service-principals` to
  `/admin/service-accounts?source=entra`, anything else to `/admin/users?source=entra`. The
  targets are fixed, so there is no open redirect.
- Every detail header shows a Source badge and the breadcrumb Home > Administration > Users |
  Groups | Service accounts > name.
- `UserDetailPage` (an "Edit name" button and "Edit display name" dialog for `user:update`
  holders, the Global admins; the Sessions card), `GroupDetailPage` (members), `EntraDetailPages`
  (the Entra user detail explains the name comes from Microsoft), `ServiceAccountDetailPage`
  (keys).
- `FolderAccess`, the folder `access` tab: grants, `GrantDialog` fed by `grantable_roles`, block
  inheritance through the parent's capabilities, effective access.

`PrincipalPicker` (a type select and a `Combobox` search; used by the grant dialog, group members
and card members) is search-only:

- Until two characters are typed it shows "Type at least 2 characters: name, username, email or
  object ID" and requests nothing.
- It then matches display name, username, email, preferred username, object ID and record id
  client-side over the type's list (one request per type, query key
  `["identity","picker",type,folderId]`, all pages through `fetchAllPages`). It shows at most 20
  matches, then the status line "Showing N of M matches. Type more to narrow the list." A pasted
  full object ID shows exactly that item.
- The user type needs the root-level `user:read`; without it no user list is requested. For such
  a caller, `allowUsername` offers one option `Use local username “{typed}”` ("The server checks
  that this username exists") that yields `{ username }`, so an Org admin can still name a local
  user by exact username.
- There is no free-text username or group object ID field: an unregistered Entra group is
  registered first on Groups > New > Register Entra group.
- `compact={{ label, placeholder?, helper? }}` is the one-combobox form (the Glossary Owner filter
  and the term form's Owner): one `Combobox` named `label` that searches every type in `types` at
  once (`useQueries`, one list per type, option keys `type|id`), with no fieldset or type select;
  only the term form passes a `helper` line. The hint and the
  notices (unavailable, could not be loaded, some directories not listed, truncated) are the
  popup's status line. Its text follows `value.label`, so a filter restored from the URL shows its
  principal, and clearing the value from outside empties it.
