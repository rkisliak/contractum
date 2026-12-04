# ui (React single-page app, no Python package)

The browser UI for the platform: a single-page app styled with the data-contracts-enterprise
design system, served by its own `ui` container behind the gateway. It is not a uv workspace
member; it is a pnpm project with its own lockfile.

## What this module owns

- The SPA under `src/` (React 19, TypeScript 6 strict, Vite 8, TanStack Router file routes,
  TanStack Query), its design tokens and CSS Modules, and its unit tests (Vitest, Testing
  Library, jsdom).
- The runtime-config boot path. `src/config.ts` fetches `/config.json` (`no-store`) and
  validates every key and type before anything else renders; `src/main.tsx` shows `BootScreen`
  until it resolves. In `pnpm dev` a serve-only Vite middleware in `vite.config.ts` answers it
  from `dev/config.json`. There is no `public/config.json`, and none ships in `dist`. In the
  container the nginx entrypoint writes it from `DC_UI_*` variables.
- The nginx runtime image configuration (`nginx/`), the generated API client snapshot
  (`openapi/`, `src/api/schema.gen.ts`) and the Playwright specs (`e2e/`).
- Generated files that are committed and never edited by hand: `src/routeTree.gen.ts` (written by
  the TanStack Router plugin on `pnpm dev` and `pnpm build`) and `src/api/schema.gen.ts`. ESLint
  and Prettier ignore both.

## What it must never import

No Python and no `dc_*` library. The UI talks to the platform only over HTTP, through the
generated client.

## Rules

- **No authorization decision and no secret.** `config.json` carries public identifiers only.
  Capabilities from `/me/capabilities` only hide or disable controls, and the API checks every
  write again. Never request what the capabilities rule out; a read refused by design renders
  `NotAvailable`, never a red `ProblemAlert`.
- **404 is "not found", never "forbidden".** A 404 on a detail route renders the one `NotFound`
  page ("This item does not exist, or you do not have access to it.").
- **Every non-2xx is a typed `Problem`** rendered through `ProblemAlert`. Never render raw JSON or
  a stack trace.
- **The access token lives in memory only** (`src/auth/tokenStore.ts`): never Web Storage, a
  cookie or the URL. The refresh token is the HttpOnly `__Secure-dc_refresh` cookie.
- **Call the API only through the generated client**, with a literal `/api/v1/...` path.
- **Style from tokens.** `src/styles/tokens.css` and a CSS Module per component only; no
  hard-coded color, spacing, font size or shadow. Every color works in light and dark.
- **Monospace is only for real code.** IDs, semvers, slugs and paths read in the normal font
  (`Identifier`, `.ident`).
- **No raw HTML.** `dangerouslySetInnerHTML` is not used anywhere under `src/`; keep it that way.
- **Destructive actions confirm** through `ConfirmDialog`.
- The design system is binding: read the component files you touch in
  `.claude/skills/typeui-design-system/` and all of `.claude/skills/typeui-fundamentals/` at the
  repository root. The fundamentals win on conflicts.

## Key files and entry points

- `src/main.tsx`: boot (loading, config, router, or the failed boot screen with a reload
  button). `src/config.ts`: `RuntimeConfig`, `loadRuntimeConfig(fetchImpl?)`,
  `RuntimeConfigError`.
- `src/router.ts`: `createAppRouter(context)` and the router `Register` declaration. The root
  context is `{ config, queryClient, api, session }` (`RouterContext` in `src/routes/__root.tsx`),
  built once in `main.tsx`, with `QueryClientProvider` around the `RouterProvider`. Read the
  runtime config from the router context, never from `window`.
- Routes in `src/routes/`:
  - `__root.tsx` (`createRootRouteWithContext<RouterContext>()`, mounts `ToastProvider`).
  - `signin.tsx` (typed search `{ redirect?, notice? }`, renders `features/signin/SignInPage`),
    `signin_.rotate.tsx` and `auth.callback.tsx`.
  - The pathless authenticated layout `_app.tsx`: its `beforeLoad` awaits `session.restore()` and
    otherwise throws a redirect to `/signin?redirect=<location>`; a skeleton
    `pendingComponent`. Every signed-in screen is a file under `_app/`, nested by URL segment, for
    example `_app/folders/$folderId/contracts.tsx`.
  - Screen components live in `src/features/<area>/`, so their tests never sit in the file-route
    directory. Route files own the search schema and `beforeLoad`.
    `@typescript-eslint/only-throw-error` allows throwing TanStack's `Redirect`.
- `src/auth/`: `tokenStore.ts`, `session.ts` (`createSession`), `msal.ts` (Entra), `locks.ts`,
  `notices.ts`, `redirect.ts` (`safeRedirect`), `cacheReset.ts`.
- `src/api/`: `client.ts` (`createApiClient`, `installAuthRetry`), `problem.ts`,
  `fieldErrors.ts`, `types.ts`, `schema.gen.ts`.
- The generated-client chain: `uv run python scripts/export_openapi.py` builds the apps
  in-process (no stack), merges the four routed documents and writes the byte-stable
  `openapi/openapi.json`. `pnpm gen:api` turns it into `src/api/schema.gen.ts`.
  `createApiClient(config, { fetch? })` is openapi-fetch typed with `paths`; its base URL is
  `apiBase` minus a trailing `/api/v1`. Two drift checks fail CI after a backend route change
  without regeneration: `tests/repo/test_ui_openapi_snapshot.py` (Python unit step) and
  `pnpm gen:api:check` (`scripts/gen-api-check.mjs`, run by `pnpm ci:static`).
- `src/components/`: the shared controls, feedback, overlays and page frame.
  `src/features/shell/`: the app shell and the navigation registry `nav.ts`.
  `src/features/access/`: `useMe`, `useCapabilities`, `useHeldAccess`.
- `src/styles/`: `tokens.css`, `global.css`, `fonts.css`; `.stylelintrc.json` enforces the token
  rules.
- `vite.config.ts`: the router plugin (before `react()`), the dev `/config.json` middleware, the
  `@` alias, the dev server and its `/api` proxy. `dev/config.json`: the development runtime
  config (local login on, Entra off, `apiBase` `/api/v1`).
- The `ui` container: `nginx/default.conf`, `nginx/40-ui-config.sh`, `public/healthz.txt` and
  `../infra/docker/ui.Dockerfile` (stages `deps`, `build`, `ci`, `ci-full`, `runtime`;
  unprivileged nginx on 8080, read-only root with a tmpfs `/tmp`, no secret).
  - The entrypoint validates every `DC_UI_*` value against an allow-list and exits 1 on a bad one,
    so the container does not start. It then writes `config.json` (scopes as one space-separated
    string), `headers.conf` (CSP with `frame-ancestors 'none'`, nosniff, Referrer-Policy,
    Permissions-Policy, COOP) and `headers-bridge.conf` (for `/redirect.html`:
    `frame-ancestors 'self'`, no COOP).
  - Every nginx location includes a header file, because any `add_header` in a location drops
    the server-level ones. The immutable asset `Cache-Control` has no `always`.
  - `tests/repo/test_ui_entrypoint.py` runs the script without Docker;
    `tests/e2e/test_gateway.py -k ui` checks it through Traefik.
- `src/features/editor/monacoSetup.ts` calls `loader.config({ monaco })` and sets
  `MonacoEnvironment.getWorker` to the Vite `?worker` bundles (editor and JSON), so the editor is
  bundled and no CDN script loads (CSP `script-src 'self'`, `worker-src 'self' blob:`; checked by
  `e2e/contracts.spec.ts` under the CSP fixture).
- `src/features/glossary/picker/` is the glossary picker's client-side engine: `documentModel.ts`
  maps the ODCS schema to source ranges, `columnEdit.ts` turns "insert a term's column" and "bind
  this column" into one byte-faithful `TextEdit` (it never re-serialises the buffer and refuses an
  unsafe edit with a reason), and `termBindings.ts` is the `dc_odcs` binding rule, kept equal by a
  byte copy of its golden corpus (`tests/repo/test_term_binding_corpus_sync.py`). The editor
  applies an edit through `CodeEditorHandle.applyEdit` as one undo step. `optOut.ts` builds the
  "Mark intentionally not bound" edit (one `customProperties` entry through
  `appendCustomPropertyEdit`) for a `glossary-binding-required` or `-suggested` finding.

## Reference notes

Per-area detail lives next to the ui-frontend skill, in `.claude/skills/ui-frontend/reference/`:

- `components.md`: tokens, monospace rule, controls, feedback, overlays, the page frame,
  `DataTable`, API problems, the editor, brand and versions.
- `auth-shell-access.md`: session and tokens, Entra sign-in, the forced rotation, the app shell
  and navigation registry, the access hooks, Home and the account pages.
- `screens.md`: folders, contracts, governance, the glossary, subscriber cards, audit and access
  administration.
- `settings.md`: the settings tabs, including the Mail tab and the Microsoft re-authentication.
- `testing.md`: msw and `renderApp`, Playwright setup and projects, personas, the layout and
  volume audits.

## Pins

- Every dependency in `package.json` is an exact `x.y.z` (no `^` or `~`); `src/test/pins.test.ts`
  checks it offline. Read the versions in `package.json` and `pnpm-lock.yaml`.
- `pnpm-workspace.yaml` enforces `minimumReleaseAge` (the wait before a new release may be
  installed), `blockExoticSubdeps` and `strictDepBuilds`. Never add a package without a
  legitimacy check and the pin-age check (`node scripts/check-pin-age.mjs`).
- The Node version is in `.nvmrc`, `engines.node` and the `FROM node:` line of
  `infra/docker/ui.Dockerfile`; keep all three equal. Node ships no corepack, so pnpm comes from
  `packageManager` and is installed with `npm i -g pnpm@<version>` inside a container.
- The Playwright runner image (`infra/docker/playwright.Dockerfile`) must equal the
  `@playwright/test` version (`tests/repo/test_compose_topology.py` checks it). The nginx runtime
  image is the `runtime` stage of `infra/docker/ui.Dockerfile`.

`pnpm-workspace.yaml` holds `dompurify` at 3.5.1 over `monaco-editor`'s own pin, and a plugin in
`vite.config.ts` replaces the copy Monaco ships in its sources. Drop both once Monaco requires a
patched DOMPurify.

## Known exceptions

- **CSP `style-src 'unsafe-inline'`.** Radix primitives and Monaco set inline `style`
  attributes, so the nginx CSP keeps `style-src 'self' 'unsafe-inline'`. It is the only
  relaxation: `script-src` is `'self'` with no inline script and no `unsafe-eval`, and the build
  emits one external module script and no inline script or style.
- **Expected peer warnings.** `pnpm peers check` lists two unmet peers: `eslint` for
  `eslint-plugin-jsx-a11y` (its range stops at ESLint 9; it runs correctly under 10) and
  `typescript` for `openapi-typescript` (its range stops before 6). Both are verified. Never
  enable strict peer dependencies; upgrade them deliberately.
- **TypeScript stays on 6.x.** 7.x ships no JavaScript compiler API, so `openapi-typescript` (and
  `typescript-eslint`, peer `<6.1.0`) cannot run on it.
- **Node tooling runs in a container on the development host**, which has no pnpm, and none may
  be installed globally. Use `node:<.nvmrc version>-trixie-slim` with `npm i -g pnpm@<version>`
  and named volumes for `node_modules` and the pnpm store, or the Docker `ci` stage of
  `infra/docker/ui.Dockerfile`.
- **A per-folder tree error** is an inline row with Retry loading, not a `ProblemAlert` (see
  `screens.md`).

## URL scheme

Every route file lives under `src/routes/`. Never invent a URL outside this list; a new screen
adds its route here and its file at the matching path.

- Sign-in: `/signin`, `/signin/rotate`, `/auth/callback`.
- Home: `/`.
- Account: `/account/profile`, `/account/password`, `/account/tokens`.
- Folders: `/folders` (`?archived=&contracts=`), `/folders/$folderId` with the tab child routes
  `folders`, `contracts`, `templates`, `rule-sets`, `glossary` (`/folders/$folderId/glossary`, the
  mandatory binding switch), `cards` and `access`.
- Contracts: `/contracts` (`?q=&status=&domain=`), `/contracts/new`, and `/contracts/$contractId`
  with the child routes `document`, `drafts`, `drafts/$draftId`, `versions`, `versions/$ref`,
  `diff`, `rule-sets` and `subscribers`.
- Governance: `/templates`, `/templates/$templateId`, `/rule-sets`, `/rule-sets/$ruleSetId`,
  `/governance/dry-run`, `/governance/drift`.
- Glossary: `/glossary` (redirects to `/glossary/terms`), `/glossary/terms`
  (`?q=&letter=&state=&classification=&pii=&folder=&owner=`), `/glossary/terms/new`
  (`?folder=&again=`), `/glossary/terms/$termId` with the child routes `overview` (index),
  `versions` (`?from=&to=`), `usage` (`/glossary/terms/$termId/usage`, Where used), `history` and
  `edit` (`?again=`), `/glossary/proposals`,
  `/glossary/overdue`, `/glossary/abbreviations` (`?org=&q=`), `/glossary/review` and
  `/glossary/review/$versionId`.
- Subscriptions and audit: `/cards`, `/cards/$cardId`, `/audit`.
- Admin: `/admin/users`, `/admin/groups` and `/admin/service-accounts` (each with
  `?source=local|entra&q=`; absent source means All), their details `/admin/users/$userId`,
  `/admin/groups/$groupId` and `/admin/service-accounts/$serviceAccountId`, the Entra
  registration details `/admin/entra/users/$entraUserId`, `/admin/entra/groups/$registrationId`
  and `/admin/entra/service-principals/$registrationId`, `/admin/pats` and `/admin/settings`
  (`?tab=`). `/admin/entra` itself only redirects to the merged page with `source=entra`.

Filters and cursors live in typed search params, so views can be bookmarked and shared.

## Local development

- `pnpm --dir ui dev` serves on **`http://127.0.0.1:5173`**. Never open it as `localhost`: HSTS
  is per host, not per port, so after the browser sees `Strict-Transport-Security` from
  `https://localhost:8443` it can upgrade `http://localhost:5173` to HTTPS, where Vite speaks
  plain HTTP. IP literals are not eligible for HSTS.
- The dev server forwards `/api` to `https://localhost:8443` (`secure: false`, self-signed
  certificate), so calls are same-origin from the browser's view.
- Safari refuses a `Secure` cookie from the plain-HTTP dev origin, so sign-in through the dev
  server does not work there. Playwright over HTTPS through the gateway is the reference.

## Commands and gates

| Command                                                                | What it does                                                                                               |
| ---------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| `pnpm --dir ui dev`                                                    | Vite dev server on `http://127.0.0.1:5173`                                                                 |
| `pnpm --dir ui test` / `typecheck` / `lint` / `format` / `build`       | Vitest, `tsc --noEmit`, ESLint plus Stylelint, Prettier check, production build                            |
| `pnpm --dir ui test:coverage`                                          | Vitest with V8 coverage and the `COVERAGE_THRESHOLDS` of `vitest.config.ts` (report in `ui/coverage/`)     |
| `uv run python scripts/export_openapi.py` then `pnpm --dir ui gen:api` | Export the merged OpenAPI snapshot and regenerate `src/api/schema.gen.ts` after a backend route change     |
| `pnpm --dir ui ci:static`                                              | `gen:api:check`, format, lint, typecheck, test, build: the UI step of `bash scripts/ci.sh`                 |
| `pnpm --dir ui ci:full`                                                | `ci:static` with `test:coverage` instead of `test`: the UI step of the full gate (`CI_FULL=1`)             |
| `bash scripts/e2e-ui.sh [spec] [playwright args]`                      | Playwright in the pinned `ui-e2e` container against the warm stack, for example `e2e/smoke.spec.ts -g axe` |

- `scripts/ci.sh` runs `pnpm ci:static` natively when Node and pnpm match the pins, otherwise in
  the Dockerfile `ci` stage (`CI_UI=0` skips it).
- **Operation coverage.** The full gate runs `uv run python scripts/operation_coverage.py --gate`.
  It fails when an operation of `openapi/openapi.json` lacks a backend 2xx test (`backend_ok`), a
  backend refusal test (`backend_refused`), a row in the authorization matrix (`authz_matrix`) or
  a UI call site (`ui_client`: a literal `/api/v1/...` path passed to the generated client in
  `src/`, tests excluded). It also reports, without gating, `e2e`, `ui_unit` (msw handlers) and
  `ui_e2e` (the `apiCalls` fixture of `e2e/fixtures.ts`). An operation deliberately left off every
  screen needs a `ui_client` exemption with a reason in
  `tests/repo/operation_coverage_exemptions.json`. There is no `pnpm coverage:ops`.
- **Demo data.** The UI e2e suite seeds what it reads through `e2e/demo-seed.ts`, so it runs on a
  cold stack. Never create demo records by hand.
- **Performance tests.** Tests marked `performance` are skipped by `scripts/ci.sh` and
  `scripts/e2e.sh` unless `DC_PERFORMANCE=1`.

## Skills

- `.claude/skills/ui-frontend/SKILL.md`: adding a screen the platform way, with the reference
  notes in `.claude/skills/ui-frontend/reference/`.
- The design system skills `typeui-design-system` and `typeui-fundamentals` live in the root
  `.claude/skills/`.
