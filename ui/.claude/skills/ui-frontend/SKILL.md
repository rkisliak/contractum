---
name: ui-frontend
description: Add a screen to the ui module the platform way, with a TanStack file route under the fixed URL scheme, data-contracts-enterprise tokens and CSS Modules, ProblemAlert for API problems, a NotFound for 404, capability gating that only hides or disables, Vitest and Playwright plus axe coverage, and a regenerated API client after any backend change.
---

# ui-frontend

Use for any new screen, route or component in `ui/`. Read `ui/CLAUDE.md` first (rules, pins,
exceptions, URL scheme). The per-area detail is in `reference/` next to this file:
`components.md`, `auth-shell-access.md`, `screens.md`, `settings.md` and `testing.md`.

1. **Route file.** Add it under `ui/src/routes/` at the path the URL scheme in `ui/CLAUDE.md`
   gives. Signed-in screens sit under the pathless layout `_app/`, nested by URL segment: for
   example `/folders/$folderId/contracts` is `src/routes/_app/folders/$folderId/contracts.tsx`.
   Never invent a URL outside that scheme; add a new one to the list in `ui/CLAUDE.md`.
   - Run `pnpm dev` or `pnpm build` so the plugin regenerates `src/routeTree.gen.ts`, and commit
     it.
   - Filters and cursors are typed search params.
   - The root context is `{ config, queryClient, api, session }` (`RouterContext` in
     `src/routes/__root.tsx`). Read the runtime config from the router context, never from
     `window`.
   - Put the screen component in `src/features/<area>/`; the route file owns the search schema and
     `beforeLoad`.
   - Register the route in `e2e/layout-coverage.ts` (and `VOLUME_ROUTES`), and a new tab in
     `FOLDER_TABS` or a new nav entry in `NAV_SECTIONS`.
2. **Design.** The design system is **data-contracts-enterprise**
   (`.claude/skills/typeui-design-system/` at the repository root). Read its file for every
   component you touch, and all of `.claude/skills/typeui-fundamentals/` (the fundamentals win on
   conflicts).
   - Style with `src/styles/tokens.css` and a CSS Module per component only: no hard-coded color,
     spacing, font size or shadow.
   - Radii from `--radius-control` (6px), `--radius-card` (8px) and `--radius-overlay` (12px),
     with concentric inner radii (`--radius-overlay-inner`, `--radius-card-inner`).
   - Elevation from `--shadow-*` only: cards `xs`, menus `lg`, dialogs `xl`, buttons
     `--shadow-button`.
   - Every color must work in light and dark (automatic through `prefers-color-scheme`). A new
     text and background pairing goes into `tokens.test.ts` with both measured ratios.
   - Pages read as dashboard panels: content in cards or `DataTable` wrappers on the page surface,
     KPIs with `Stat`. Every page renders `PageHeader` (see `reference/components.md`).
3. **Problems.** Every non-2xx is parsed into a typed `Problem` and rendered through
   `ProblemAlert` (title, detail, slug, `X-Request-ID`, field errors). Never render raw JSON or a
   stack trace. Read a problem member only after adding it to the allow-list in
   `src/api/problem.ts`.
4. **404.** A 404 on a detail route renders the one `NotFound` page ("This item does not exist, or
   you do not have access to it."). Branch on `isNotFound(error)` from `@/lib/unexpected`, as
   `VersionDetail` and `ContractLayout` do. Never say forbidden and never leak whether the item
   exists.
5. **Capabilities.** Gating from `/me/capabilities` (`useCapabilities(folderId).can(permission)`,
   `hasGlobal(me, ...)` from `src/features/access/`) only hides or disables a control.
   - Never request what the capabilities rule out. A read refused by design renders
     `NotAvailable`, never a red `ProblemAlert`.
   - The UI makes no authorization decision and holds no secret; the API checks every write
     again.
   - Destructive actions confirm through `ConfirmDialog`.
6. **Tests.** Vitest and Testing Library for logic and components (`src/**/*.test.{ts,tsx}`),
   holding the `test:coverage` thresholds; use `renderApp` for screens. Playwright plus
   `@axe-core/playwright` for each user journey in `ui/e2e/`, walked as a non-admin persona too
   (`e2e/personas.ts`).
   - A screen with a mutation also tests the pending, success and error states.
   - Demo records a journey reads go into `e2e/demo-seed.ts`, never onto the live stack by hand.
   - Run a spec with `bash scripts/e2e-ui.sh e2e/<spec>.ts`. Details: `reference/testing.md`.
7. **Client.** After any backend API change, run `uv run python scripts/export_openapi.py` and
   `pnpm --dir ui gen:api`, and commit both `openapi/openapi.json` and `src/api/schema.gen.ts`.
   The build must still type-check; `gen:api:check` and `tests/repo/test_ui_openapi_snapshot.py`
   fail on drift.
   - Call the API only through the generated client with a literal path: that is how
     `scripts/operation_coverage.py --gate` (full gate) finds the operation's `ui_client` cell.
   - An operation deliberately left off every screen needs a `ui_client` exemption with a reason
     in `tests/repo/operation_coverage_exemptions.json`.
8. **Prove it.** Run `pnpm --dir ui test`, `typecheck`, `lint`, `build` and `format` (inside a
   Node container on the development host). Dependencies stay exact-pinned and pass the release
   age gate; add none without the legitimacy check.
