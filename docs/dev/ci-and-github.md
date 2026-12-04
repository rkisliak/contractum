# CI and GitHub

This page is for contributors and maintainers. It covers the GitHub Actions workflows, releases,
the security scanners and their ignore lists, and the repository settings to configure once on a
new repository. It ends with the docs gate and the docs checks.

What the workflows publish:

- `release.yml` is the only workflow that releases anything, and only when you run it by hand on
  `main` (see [Run a release](#run-a-release)). It publishes the seven server images, the Helm
  chart and the CLI image to GitHub Container Registry. It creates the platform tag and the GitHub
  Release, with the Python SDK wheel and sdist attached. It builds the server images once, tests
  those exact images and promotes the same digests to the stable version.
- `docs.yml` deploys the docs site to GitHub Pages. It does so only from `main`, and only when the
  repository variable `DOCS_PAGES_ENABLED` is `true`.
- Every other workflow only builds, tests and scans. Pull requests and pushes to `main` build the
  server images but never push them, and nothing is deployed.

The only repository secret any workflow reads is `SONAR_TOKEN`, in the `sonarqube` job.
These jobs use the automatic `GITHUB_TOKEN`:

- the release jobs, to read the gate's workflow runs, push and retag the images, push the chart,
  attest, and create the tag and the release;
- the weekly link check, to raise GitHub's rate limit;
- the `gate` jobs of `e2e-nightly` and `dast-nightly`, to find the last green run and skip a
  nightly run when nothing changed;
- the test jobs of those two workflows when the release calls them, to pull the release images
  (read only).

## The workflows

| Workflow | Trigger | Jobs | What it checks or publishes |
|----------|---------|------|-----------------------------|
| Continuous Integration (`ci.yml`) | pull request, push to `main`, manual | `changes`, `docs-repo-tests`, `python-lint`, `python-unit`, `python-integration`, `ui`, `docker-build (<image>)`, `ci-ok`, `sdk-coverage`, `sonarqube` | The jobs of `scripts/ci.sh` without the end-to-end step. Lock check, ruff, mypy and import rules; unit tests; integration tests on the runner's Docker, in three parallel groups (`contracts`, `identity` and the rest); the UI checks with coverage floors (`pnpm ci:full`). `sdk-coverage` and `sonarqube` run when `SONAR_ENABLED` is `true`: `sonarqube` scans with the coverage the test jobs measured. Every image builds and none is pushed. A docs-only change skips the code jobs (see [The docs-only skip](#the-docs-only-skip)). `ci-ok` is the single combined result |
| Security (`security.yml`) | pull request, push to `main`, daily 04:23 UTC, manual | `trivy-fs-report`, `trivy-fs-gate`, `trivy-image (<image>)`, `trivy-image-ok`, `dependency-review`, `codeql (<language>)`, `gitleaks`, `pip-audit`, `pnpm-audit` | The scanners in [Security scanners](#security-scanners). `dependency-review` runs on pull requests only. |
| E2E Nightly (`e2e-nightly.yml`) | nightly 01:41 UTC, manual (input `full`), called by Release | `gate`, `checks`, `ui-static`, `ui-e2e (<part>)`, `py-e2e`, `operation-coverage` | `CI_E2E=1 bash scripts/ci.sh`, or the full gate when `full` is ticked. Each part of the script (`CI_PART`) is its own parallel job (see [Run the nightly end-to-end tests](#run-the-nightly-end-to-end-tests)) |
| DAST Nightly (`dast-nightly.yml`) | nightly 03:17 UTC, manual, called by Release | `gate`, `dast` | Starts the Compose test stack, then runs Schemathesis over the merged OpenAPI document and OWASP ZAP (baseline and API scan). Fails on a Schemathesis failure or a High alert that is not ignored |
| SDK (`sdk.yml`) | pull request and push to `main` that touch `clients/python/**`, `ui/openapi/**`, `docs/user/reference/**`, `docs/user/sdk-cli.md` or the workflow; nightly 02:47 UTC; manual | `sdk-lint`, `sdk-unit (python <version>)`, `sdk-os (<os>)`, `sdk-lowest`, `sdk-latest`, `sdk-extras`, `sdk-extra-only (<extra>, python <version>)`, `sdk-unit-coverage`, `sdk-integration`, `sdk-live (python <version>)`, `sdk-package`, `sdk-ok` | The SDK and CLI in `clients/python`. See [The SDK jobs](#the-sdk-jobs) |
| Release (`release.yml`) | manual on `main` only (input `mode`: `pre-release` or `promote`) | `plan`, `image (<image>)`, `images-manifest`, `e2e`, `dast`, `tested`, `verify-candidate`, `promote-images`, `images-ready`, `sdk`, `cli-image`, `chart`, `release`, `latest` | Computes the next version, checks the gate, then builds and tests (pre-release) or retags (promote). See [Run a release](#run-a-release) |
| Documentation (`docs.yml`) | pull request (also when its description is edited), push to `main`, manual | `docs-lint`, `docs-build`, `docs-gate`, `pages-deploy` | markdownlint, typos and an offline lychee check of local links, images and heading anchors. The HTTP API reference drift check and `zensical build --strict`. The [docs gate](#the-docs-gate). `pages-deploy` runs only on `main` with `DOCS_PAGES_ENABLED` set to `true` |
| Docs Links Weekly (`docs-links-weekly.yml`) | Mondays 05:17 UTC, manual | `external-links` | lychee over the external links of every Markdown file. It never runs on pull requests, so a remote site that is down never blocks a merge |

A scheduled `e2e-nightly` or `dast-nightly` run skips itself when the head of `main` equals the
head of the last green run. A manual run, and a run the release calls, always runs.

### The SDK jobs

- **Lint:** `sdk-lint` checks the lock, ruff, mypy, the import rules, the generated client and the
  reference pages.
- **Unit tests:** they run on Python 3.11 to 3.14, on Windows and macOS, and with the lowest and
  the newest allowed dependencies.
- **Database extras:** each extra is checked on its own, and the live database tests run on every
  supported Python (see [SDK database extras](#sdk-database-extras)).
- **Coverage:** `sdk-unit-coverage` holds a 98 percent floor for the unit tests alone.
  `sdk-integration` runs the integration suite against the real Compose stack and the live tests,
  with a 98 percent combined floor.
- **Package:** `sdk-package` is the dry run of the SDK release. It runs
  `clients/python/scripts/build_release.sh 0.0.0rc1`, which builds the wheel and sdist, installs
  each on Python 3.11 and 3.14, checks the Apache-2.0 licence files and writes `SHA256SUMS`. It
  then builds the CLI image and runs an offline smoke test. Nothing is published.
- **Result:** `sdk-ok` is the single result of all these jobs.

### The docs-only skip

- The `changes` job lists the changed paths with plain `git diff --name-only`, then
  `scripts/ci_changes.py classify` decides. For a pull request, the diff runs between its base and
  head; for a push, between the commits before and after. No third-party paths-filter action is
  used.
- A change is docs-only when every changed path matches one of these: `docs/**` (pages, diagrams
  and their images), `*.md` at any depth, `mkdocs.yml`, `.markdownlint-cli2.jsonc`, `_typos.toml`
  and `lychee.toml`. The list is `DOCS_PATTERNS` in `scripts/ci_changes.py`.
- A docs-only change skips `python-lint`, `python-unit`, `python-integration`, `ui` and every
  `docker-build` job. `docs-repo-tests` runs the repository tests (`tests/repo`) instead, because
  a large part of them check the docs. Any other change runs everything and skips `docs-repo-tests`, since
  `python-unit` runs those tests anyway.
- Sometimes the paths cannot be listed: a manual run, a new branch, a force push or a failed
  `git diff`. Then, or when the diff is empty, the change counts as not docs-only and everything
  runs.
- `ci-ok` (`scripts/ci_changes.py verdict`) passes only when every job that should have run
  succeeded. A code job may skip only on a docs-only change, and `docs-repo-tests` only on any
  other change. A failed, cancelled or unexpectedly skipped job fails `ci-ok`, and so does a
  failed `changes` job. This keeps `ci-ok` a safe required check.
- The Documentation and Security workflows always run.
- `tests/repo/test_ci_changes.py` checks the pattern list, the classification, the `ci-ok` rules
  and the workflow wiring.

## Run a release

The platform has one version for everything it ships:

- the seven server images: identity, contracts, validation, audit, mail, api-docs and ui;
- the Helm chart;
- the Python SDK and CLI in `clients/python`, package `contractum`: the wheel, the sdist and the
  CLI image.

The Release workflow computes the version. Nobody types it, and no commit bumps it.

To release:

1. In GitHub, open **Actions > Release > Run workflow** and keep the branch `main`.
2. Pick a mode:
   - `pre-release` releases the head of `main` as a release candidate `vX.Y.Z-rc.N`. It builds the
     server images, tests them and records the result. It creates the tag, the GitHub Release, the
     chart and the CLI image only when the full end-to-end and DAST tests both passed on those
     images.
   - `promote` takes the newest release candidate and releases the same commit as `vX.Y.Z`. It
     builds no server image. The stable images are the candidate's tested images with a new tag,
     and the images that were tested are the images that ship.
3. Start the run. If it stops, the log says why: nothing to release, or a missing gate run (see
   [The release gate](#the-release-gate)).

No other release path exists: no tag push and no separate SDK release.

### Version rules

`scripts/release/next_version.py` reads the commit subjects since the last stable tag `vX.Y.Z` as
[Conventional Commits](https://www.conventionalcommits.org/):

| Commits since the last stable tag | Next version |
|-----------------------------------|--------------|
| a breaking change: `!` after the type or scope (`feat(api)!: ...`), or a `BREAKING CHANGE:` footer | major |
| `feat` | minor |
| `fix`, `perf`, `security`, `refactor`, `revert`, or a dependency update (`build(deps)`, `chore(deps)`) | patch |
| only `docs`, `test`, `ci`, `chore`, `style`, `build`, or subjects that are not Conventional Commits | nothing to release: the run stops |

- The largest bump wins. Without any stable tag, the first release is `1.0.0`.
- A release candidate number is one above the highest existing candidate of that version:
  `v1.3.0-rc.1`, then `v1.3.0-rc.2`.
- A pre-release stops when the head is already the candidate of that version.
- A promote stops when no release candidate exists. It also stops when the newest candidate is not
  newer than the last stable release, because that candidate was already promoted.

The committed versions are placeholders, such as `0.0.0.dev0` in `clients/python/pyproject.toml`
and the chart's own placeholder. The SDK takes the PEP 440 form of the version: `1.1.0rc1` for
`v1.1.0-rc.1`, and `1.1.0` for `v1.1.0`.

**The server images hold no version.** They are built once and then released unchanged, so the
version cannot be part of them. The services and api-docs report the `DC_VERSION` they start
with. The UI reports `DC_UI_VERSION`, written into its `config.json`. Both read `dev` when none is
given. The images do carry the commit and the commit time: `GIT_SHA`, `BUILD_TIME` and the OCI
labels `revision` and `created`. Compose passes `DC_VERSION` (default `dev`) to every component.
The chart passes its `appVersion`, or the `global.imageTag` an operator set.

### The release gate

The released commit needs a successful run of three workflows for that exact commit:

- Continuous Integration (`ci.yml`);
- E2E Nightly (`e2e-nightly.yml`);
- DAST Nightly (`dast-nightly.yml`).

Otherwise the run stops and names the missing ones. Run a missing one by hand on `main`
(**Actions**, the workflow, **Run workflow**), then start the release again. A commit pushed with
`[skip ci]` gets its CI run this way.

### What a release publishes

Pre-release and promote run different jobs. In both, `plan` runs first, and nothing is tagged
until everything else is published.

`plan` computes the version, checks the gate and writes the release notes with
`scripts/release/changelog.py`. The notes cover every change since the previous stable tag.
`main` is squash-merged, so the script reads each pull request's own commits from the GitHub API.
It uses the job's `GITHUB_TOKEN` with `pull-requests: read`. The script never prints the token
and never sends it on to a redirected request. The notes have three parts:

- **Highlights:** the titles of the feature, security and breaking pull requests.
- **Changes:** the commits grouped as Breaking changes, Features, Fixes, Security, Performance and
  Other changes. Lines are sorted by scope, and each links its pull request. `docs`, `test`, `ci`,
  `style`, `build` and `chore` commits are left out, and identical lines appear once. A pull
  request whose own commits are all left out keeps its title line when the title is user-facing.
- **Install and verify:** the images, the Helm chart, the Python SDK and CLI and the verify
  commands, in a collapsed section at the end.

When the API does not list a pull request's commits, the notes show its title instead. A note
under Changes says so, and the run log shows a warning. A promotion keeps the change list of its
candidate and names that candidate in its first line. For a promote, `plan` also outputs the
candidate and the version its images were built under.

**Pre-release: build once and test by digest.**

1. `image (<image>)` builds each of the seven images once, from scratch, with no build cache. The
   build arguments are `GIT_SHA` (12 characters) and `BUILD_TIME` (the commit time). It pushes
   `ghcr.io/<owner>/contractum/<image>:<version>`, where the version is the candidate's
   `X.Y.Z-rc.N`. BuildKit attaches an SBOM and SLSA provenance (`mode=max`), and `actions/attest`
   pushes a GitHub build provenance attestation next to it. Each job uploads the image digest.
2. `images-manifest` collects the seven digests into `release-images.json`, written by
   `scripts/release/release_images.py`. It checks that every candidate tag in the registry
   resolves to its digest.
3. `e2e` and `dast` call `e2e-nightly.yml` (with `full: true`) and `dast-nightly.yml` on exactly
   those images. Their test jobs download the manifest and pull every image by digest. They tag
   each image as the name Compose runs (`contractum/<name>:dev`) and start the stack with
   `--no-build`. `scripts/release/tested_images.sh verify-stack` runs before the tests and again
   after them. It checks that every container runs one of those image IDs, and that each service,
   api-docs, the UI and mail report the candidate's version. The test scope equals a manual full
   run: every part of the full gate, every Playwright project and shard, Schemathesis and ZAP.
4. `tested` runs only when both passed. It adds the run ID and the two results to the manifest
   (`tested-images.json`) and attests the file. The tool refuses any result but `success`, so this
   attestation exists only after both suites passed.
5. `images-ready` marks the images as tested. The chart and the CLI image start only from there.

**Promote: tag the tested digests.**

1. `verify-candidate` stops the run before anything is published unless every check holds:
   - The candidate's GitHub Release exists, is a pre-release and is not a draft.
   - It carries `tested-images.json`, and the file passes the strict check: every key, digest,
     commit and repository.
   - The file names the candidate's version, the released commit and this registry, with both
     results `success`.
   - The file and every image digest have a valid attestation from this repository's Release
     workflow, built from that commit on `main` on a GitHub-hosted runner.
   - Every candidate tag still points at its recorded digest.

   The release asset is editable, so the workflow trusts the file only after its attestation
   verifies.
2. `promote-images` runs `docker buildx imagetools create` for each image, with the source
   `<repository>@<digest>` and the new tag `<version>`. It then reads every new tag back and
   compares it with the digest. It has no build step, so the SBOM, the provenance and the
   attestations of the candidate stay valid for the stable image.
3. `images-ready` marks the images as released. The chart and the CLI image start only from there.

**Both modes.**

1. `chart` checks the record again and writes the seven tested digests into the chart's
   `global.imageDigests`, on the runner's copy only. It runs `helm lint`, then
   `helm package --version <version> --app-version <version>` with a pinned Helm release, checked
   against its SHA-256. It renders the packaged archive and checks that every platform image is
   exactly `<repository>:<version>@<digest>`. Only then does it push the chart to
   `oci://ghcr.io/<owner>/charts/contractum`. The chart archive gets an attestation too.
2. `sdk` runs in parallel with the image jobs. It runs
   `clients/python/scripts/build_release.sh <python-version>` on the released commit, which does
   the following:
   - sets the version with `uv version`, never committed;
   - checks that the lock changed only the project's own version line;
   - builds the wheel and the sdist and installs each on Python 3.11 and 3.14;
   - checks that `contractum --version` prints `contractum <python-version>`;
   - checks the Apache-2.0 licence files and writes `SHA256SUMS`.

   `actions/attest` attests both files. No Actions cache is used. A promote also rebuilds the SDK
   and the CLI image, with these same install and smoke tests.
3. `cli-image` sets the same version and builds the CLI image (`clients/python/Dockerfile`, build
   argument `VERSION`) without cache. It checks `contractum --version` and the offline fixture
   smoke test in it. Then it pushes `ghcr.io/<owner>/contractum-cli:<version>` with an SBOM, SLSA
   provenance and an attestation. A stable release also tags it `latest`; a release candidate
   never does.
4. `release` creates the tag `v<version>` on the released commit and its GitHub Release with the
   GitHub CLI. The release holds the notes, the chart archive, the wheel, the sdist,
   `tested-images.json` and `SHA256SUMS` of those files. A `-rc.N` version is marked as a
   pre-release, and a stable version as Latest. The notes say how to install the CLI from the
   wheel's release URL (`uv tool install`, `pip install`) and name the CLI image.
   `tested-images.json` records which images were tested and in which run. Both the candidate and
   the stable release carry it.
5. `latest` (promote only) runs after the release exists and adds `latest` to the tested digests.
   This way `latest` never points at a version that was not released.

**Permissions** are set for each job:

| Job | Permissions beyond reading the repository |
|-----|-------------------------------------------|
| `plan` | `actions: read`, `pull-requests: read` |
| `image`, `chart`, `cli-image` | `packages: write`, `id-token: write`, `attestations: write` |
| `promote-images`, `latest` | `packages: write` |
| `images-manifest`, `e2e`, `dast` | `packages: read` (the test jobs also `actions: read`) |
| `tested`, `sdk` | `id-token: write`, `attestations: write` |
| `verify-candidate` | `packages: read`, `attestations: read` |
| `release` | `contents: write` (the only job with it) |

A test job removes its registry login before the test stack starts, because the end-to-end runner
holds the Docker socket. The tag the workflow creates triggers no other workflow.

**What stops a promote.** `verify-candidate` fails, and nothing is published, in any of these
cases:

- the candidate release or its `tested-images.json` is missing;
- the file or an image attestation does not verify;
- the file names another version, commit or registry;
- a result is not `success`;
- a candidate tag points at another digest.

`images-ready`, the chart, the CLI image, the release and `latest` each run only when the jobs
before them succeeded.

### Verify a release

Check the attestations of an image, the chart, the wheel and the CLI image:

```bash
gh attestation verify oci://ghcr.io/<owner>/contractum/identity:<version> --repo <owner>/contractum
gh release download v<version> --repo <owner>/contractum --pattern 'contractum-*.tgz'
gh attestation verify contractum-<version>.tgz --repo <owner>/contractum
gh release download v<version> --repo <owner>/contractum --pattern '*.whl'
gh attestation verify contractum-<python-version>-py3-none-any.whl --repo <owner>/contractum
gh attestation verify oci://ghcr.io/<owner>/contractum-cli:<version> --repo <owner>/contractum
```

To check which images were tested, download `tested-images.json` from the release. Verify the
file and one of the digests it lists:

```bash
gh release download v<version> --repo <owner>/contractum --pattern tested-images.json
gh attestation verify tested-images.json --repo <owner>/contractum
gh attestation verify oci://ghcr.io/<owner>/contractum/identity@<digest> --repo <owner>/contractum
```

The stable image tag and the candidate tag name the same digest. A stable image keeps the
attestation that its candidate got at build time.

### Make the packages public

GitHub creates each container package as private on the first push. Under each package's
settings, make it public, or give the cluster a pull Secret. Do this for every
`contractum/<image>` package, the `contractum-cli` package and the `charts/contractum` package.
Check that each package links to this repository.

## Run the nightly end-to-end tests

Run E2E Nightly by hand on `main` from **Actions > E2E Nightly > Run workflow**. Tick `full` for
the full gate, or run:

```bash
gh workflow run e2e-nightly.yml -f full=true
```

- It needs no secrets. Each stack job needs Docker on `ubuntu-latest`, a free port 8443 and the
  disk space its first step frees.
- The jobs run in parallel after `gate`:
  - `checks`: lock check, lint, format, types, import rules, unit and integration tests. Under the
    full gate, also coverage and the coverage floors.
  - `ui-static`: the UI static checks (`pnpm ci:static`, or `pnpm ci:full` under the full gate).
  - `ui-e2e (<part>)`: one cold stack each. `chromium-1` to `chromium-4` run the `chromium` and
    `chromium-dark` Playwright projects in four shards. `volume` and `volume-dark` each run their
    project after the `volume-setup` seed.
  - `py-e2e`: the whole `tests/e2e` suite on its own cold stack.
  - `operation-coverage` (full gate only): the operation coverage gate, over the coverage data of
    `checks`, the API calls of `ui-e2e` and the end-to-end operation report of `py-e2e`.
- `tests/repo/test_ci_parts.py` checks that the jobs together run every step of `scripts/ci.sh`
  and every Playwright project and shard.
- The Release workflow calls it with `full: true` and the manifest of the images it built. The
  `ui-e2e` and `py-e2e` jobs then pull exactly those digests and start the stack with
  `--no-build`. `DC_RELEASE_IMAGES` names the manifest, and `DC_VERSION` the version the images
  must report (see [Run a release](#run-a-release)). A release call uses its own concurrency
  group, so a queued nightly run never cancels it. Without those inputs, the jobs build the stack
  from source.
- On failure, each stack job uploads its own `e2e-failure-<run id>-<job>` artifact for 7 days. The
  artifact holds the Compose logs and, for `ui-e2e`, the Playwright traces and reports. `.dev` is
  never uploaded.
- Any signed-in GitHub user can download the artifacts of a public repository. These artifacts
  hold only throwaway values of a stack that no longer exists.

## Run the nightly DAST scan

Run DAST Nightly by hand from **Actions > DAST Nightly > Run workflow**. It needs no secrets and
the same runner resources as the nightly end-to-end run.

- It fails on a Schemathesis failure and on any High ZAP alert that `.zap/rules.tsv` does not
  ignore with a reason. ZAP still runs after a Schemathesis failure, so one night reports both.
- The `dast-reports-<run id>` artifact (14 days) holds the Schemathesis log and the ZAP HTML and
  JSON reports.
- The Release workflow calls it with the manifest of the images it built. The stack then starts
  from exactly those digests (`--no-build`), and the workflow checks it before and after the
  scans, as in the nightly end-to-end run. Schemathesis and ZAP run the same way in both cases.

## SDK database extras

The SDK's database extras (`postgres`, `databricks`, `snowflake`, `sqlserver`, and `live` for all
four) each install a third-party driver. Four jobs in `sdk.yml` keep them working:

- `sdk-extras` runs `clients/python/scripts/check_extras.sh`. It resolves each extra with
  `uv pip compile --no-build` on Python 3.11 to 3.14, so no extra ever needs a compiler. It checks
  that the pyarrow version in `uv.lock` satisfies all four extras, then runs `uv lock --check`.
  Python 3.15 is outside the supported range. On 3.15 the script expects only `databricks` to
  fail, because its `lz4` dependency has no 3.15 wheel. Once `databricks` resolves on 3.15, the
  script fails on purpose, so lifting the 3.15 block is a deliberate change.
- `sdk-extra-only` installs the file extras plus exactly one database extra. It does this for each
  extra on each Python from 3.11 to 3.14. A step checks with `uv pip list` that the other three
  drivers are absent, then the unit tests run. Tests for the absent drivers skip in this job only.
- `sdk-live` runs the live database tests (`pytest -m live`) on Python 3.11 to 3.14. Each test
  starts and removes its own containers on the runner's Docker: PostgreSQL and SQL Server 2022. A
  clean `python:3.14-slim-trixie` container installs the built wheel to check the SQL Server
  library hint. The job does not measure coverage: `sdk-integration` runs the live tests inside the
  combined coverage script.
- `sdk-latest` installs `.[all,live]`, so the newest allowed driver releases are tested too.

Two environment variables turn a quiet skip into a failure:

- `CONTRACTUM_REQUIRE_ALL_EXTRAS=1` makes a test that needs a missing driver fail. Every job that
  installs all the extras sets it, and so does `combined_coverage.sh`.
- `CONTRACTUM_REQUIRE_DOCKER=1` makes a live test fail when Docker does not answer. `sdk-live`
  sets it.

On Linux, mssql-python ships its own ODBC driver but needs three system libraries when it
connects. These jobs install them first: `sdk-live`, `sdk-integration`, the `sqlserver` jobs of
`sdk-extra-only` and the `sdk-coverage` job of `ci.yml`.

```sh
sudo apt-get install -y --no-install-recommends libltdl7 libkrb5-3 libgssapi-krb5-2
```

To run the same checks locally, run these commands from `clients/python`:

```sh
bash scripts/check_extras.sh
CONTRACTUM_REQUIRE_DOCKER=1 CONTRACTUM_REQUIRE_ALL_EXTRAS=1 uv run --all-extras pytest -m live -q
```

`check_extras.sh` resolves for the platform it runs on, so on a Mac it checks the macOS wheels.
On macOS, mssql-python needs OpenSSL 3. Homebrew's plain `openssl` link may point to a newer major
version that the driver cannot load. Install `openssl@3` and set
`DYLD_LIBRARY_PATH="$(brew --prefix openssl@3)/lib"` for the test run only. Never set it in a
script or a profile that the product uses.

## Repository settings and variables

| Name | Kind | Used by | Effect |
|------|------|---------|--------|
| `SONAR_ENABLED` | variable | `ci.yml` `sonarqube` | `true` turns the SonarQube Cloud job on. Unset: the job is skipped |
| `SONAR_ORGANIZATION`, `SONAR_PROJECT_KEY` | variables | `ci.yml` `sonarqube` | The SonarQube Cloud organization and project keys |
| `SONAR_TOKEN` | secret | `ci.yml` `sonarqube` | The SonarQube Cloud token. The only repository secret any workflow reads |
| `DOCS_PAGES_ENABLED` | variable | `docs.yml` `pages-deploy` | `true` deploys the docs site to GitHub Pages on every push to `main` and on a manual run of `docs` on `main` |

### Set up the docs site on GitHub Pages

1. In **Settings > Pages**, set the source to **GitHub Actions**.
2. Set the repository variable `DOCS_PAGES_ENABLED` to `true`.
3. Push to `main`. The `pages-deploy` job builds and deploys the site in the `github-pages`
   environment. That job is the only one that holds `pages: write` and `id-token: write`.

`site_url` in `mkdocs.yml` defaults to the GitHub Pages address
(`https://rkisliak.github.io/contractum/`). It reads the environment variable `DOCS_SITE_URL`
first. The deploy job sets that variable from the Pages URL that `actions/configure-pages`
returns, so a deployed site always has the right URL. For a local build with a real URL, set
`DOCS_SITE_URL` yourself.

## Protect the main branch

In **Settings > Rules > Rulesets**, the `main protection` ruleset targets the default branch with
these rules:

- Block deletion and force pushes, and require a linear history.
- Require a pull request before merging. Squash is the only merge method. Every review thread
  must be resolved, and a new push dismisses earlier approvals.
- Require these status checks: `ci-ok`, `trivy-fs-gate`, `trivy-image-ok`, `sonarqube`, `dependency-review`, `docs-lint`,
  `docs-build`, `gitleaks`, `pip-audit` and `pnpm-audit`.
- Require code scanning results from CodeQL: security alerts of High or higher, and alerts of
  Errors.
- Require code quality results of severity Errors, and request a Copilot code review on each push.

Notes on the required checks:

- `ci-ok` rolls up `changes`, `docs-repo-tests`, `python-lint`, `python-unit`,
  `python-integration`, `ui` and every `docker-build` job. So a change to the image matrix never
  orphans a required check. A docs-only change that skips the code jobs still reports a result.
- `docs-gate` is not a required check.
- `sdk-ok` rolls up every `sdk.yml` job. `sdk.yml` runs only when its paths change, so a required
  `sdk-ok` would wait forever on a pull request that does not touch them. Require it only together
  with a rule that handles skipped workflows.
- Check names appear in the picker only after each workflow has run once.

### Code owners and the pull request template

- `.github/CODEOWNERS` makes the repository owner the owner of every file. Explicit lines cover
  every Markdown file, `docs/`, `mkdocs.yml`, the three docs lint configs and the docs workflows.
  The ruleset does not turn on "Require review from Code Owners". With that rule on, every change
  needs the owner's review.
- `.github/pull_request_template.md` asks for a summary, whether the docs were updated (or why
  they are not needed), and which checks were run. It also shows where a pull request with no
  docs impact puts its `Docs-Impact: none — <reason>` line (see [The docs gate](#the-docs-gate)).

## Code security settings

In **Settings > Advanced Security**:

- Dependency graph: on. Check that both `uv.lock` and `ui/pnpm-lock.yaml` appear in the graph,
  because dependency review only sees what the graph parses.
- Dependabot alerts: on. Dependabot security updates: on.
- Grouped security updates: leave this **off**, so each security fix stays its own pull request.
  This matches `.github/dependabot.yml`, which groups only version updates.
- Secret scanning: on. Push protection: on.
- Code scanning uses the advanced setup through `security.yml`. Do **not** also turn on the default
  setup: GitHub rejects advanced CodeQL uploads while the default setup is on.
- Private vulnerability reporting: on.
- Copilot Autofix may stay on.

The repository is public, so it needs no paid GitHub Advanced Security. Code scanning, CodeQL,
secret scanning, push protection and dependency review are free for public repositories.

## Actions settings

In **Settings > Actions > General**:

- Workflow permissions: read repository contents. Do not allow Actions to create or approve pull
  requests. Jobs that need more, such as the release jobs and the Pages deploy, ask for it in
  their own `permissions:` block.
- Fork pull requests: require approval for first-time contributors.
- Allowed actions: actions created by GitHub, plus exactly `astral-sh/setup-uv`,
  `pnpm/action-setup`, `docker/setup-buildx-action`, `docker/build-push-action` and
  `SonarSource/sonarqube-scan-action`. The last one matters only once SonarQube Cloud is active.
- Turn on "Require actions to be pinned to a full-length commit SHA". Every `uses:` in the
  workflows is pinned this way, with the version as a comment.
- Artifact and log retention: 14 days.

## Dependabot

- **Cooldown:** 3 days for every ecosystem. For npm that is longer than `minimumReleaseAge: 120`
  (2 hours) in `ui/pnpm-workspace.yaml`, so every proposed version installs. The cooldown never
  applies to security updates.
- **Grouping:** one weekly pull request per ecosystem for minor and patch version updates. No group
  applies to security updates. `fastapi`, `jsonschema-rs` and `cel-expr-python` are exact pins and
  always get their own pull request.
- **Paired pins** need a companion change by hand:
  - the `mcr.microsoft.com/playwright` image must equal `@playwright/test`
    (`tests/repo/test_compose_topology.py` enforces it);
  - the `node` image must equal `ui/.nvmrc` and `engines.node` in `ui/package.json`.
- **Python minor versions** of the `python` base image are ignored for `/clients/python` and
  `/infra/docker`. The SDK tests Python 3.11 to 3.14, and the server workspace requires Python
  below 3.15. Patch updates still come. A new Python minor is a deliberate upgrade made by hand.
- **Postgres major versions** are ignored for Docker Compose and the Helm chart. A new major
  cannot open an older data folder, so moving the bundled Postgres needs a dump and restore on
  every install. Minor updates still come. A new major is a deliberate upgrade made by hand.
- **Commit messages** follow [Conventional Commits](https://www.conventionalcommits.org/). Every
  package ecosystem opens `build(deps): ...` pull requests, and GitHub Actions updates open
  `ci(deps): ...`. `tests/repo/test_dependabot.py` checks the prefixes.
- Nothing merges automatically.

## Repository tests

`tests/repo` holds the checks on the repository itself: workflows, Dockerfiles, the Helm chart,
the docs site, the OpenAPI documents and the authorization matrix. They run in `python-unit`, and
in `docs-repo-tests` on a docs-only change. Run them locally:

```bash
uv run pytest tests/repo -q
```

- `test_no_personal_data.py` is the leak guard. It scans every tracked text file (`git ls-files`,
  binary files skipped). It fails on a home-directory path (`/Users/<name>/`, `/home/<name>/`,
  `C:\Users\<name>\`). It also fails on any author or committer email from the git history
  (`git log --format='%ae%n%ce'`), except GitHub `noreply` and bot addresses. Each hit is reported
  as `file:line`, and an email hit never prints the address. The test holds no personal data,
  only the mechanism.
  - Write `$HOME`, `~` or a placeholder such as `/Users/you` or `/home/<user>` instead of a real
    path. The allowed placeholder names are `PLACEHOLDER_USERS` in the test.
  - Fix a real hit in the file; never add it to that list.
  - CI checks out the whole history for this test.
- `test_ci_changes.py` covers the [docs-only skip](#the-docs-only-skip), and `test_dependabot.py`
  the Dependabot commit prefixes.
- `test_docs_gate.py` covers [the docs gate](#the-docs-gate). It scans every doc for stale release
  claims and tests the phrase matcher, the trailer rules and the surface list (every pattern must
  still match a file). It also checks the Vale pins and the hooks.

## Security scanners

Every scanner is an official CLI or image, run directly, pinned and verified. No third-party
action wraps a scanner.

| Tool | What it covers | Workflow and job | Gate | Results |
|------|----------------|------------------|------|---------|
| Trivy filesystem (report) | Vulnerabilities in `uv.lock` and `ui/pnpm-lock.yaml`, secrets, misconfiguration in Dockerfiles, Compose and Helm (with the check data in `infra/trivy`) | `security.yml`, `trivy-fs-report` | none (report) | code scanning, category `trivy-fs` |
| Trivy filesystem (gate) | Fixable CRITICAL and HIGH vulnerabilities, secrets of any severity | `security.yml`, `trivy-fs-gate` | fails on any finding | job log |
| Trivy image | Vulnerabilities and secrets in the 7 service images and the `contractum-cli` image | `security.yml`, `trivy-image (<image>)`, combined in `trivy-image-ok` | fails on a fixable CRITICAL or HIGH vulnerability, or a secret of any severity of any severity | code scanning, category `trivy-image-<image>` |
| dependency review | New dependencies with advisories | `security.yml`, `dependency-review` (pull requests) | fails on high or above | job log |
| CodeQL | Python and JavaScript/TypeScript, `security-extended` queries | `security.yml`, `codeql (<language>)` | code scanning rule | code scanning |
| gitleaks | Secrets in the full git history | `security.yml`, `gitleaks` | fails on any finding | code scanning, category `gitleaks` (redacted) |
| pip-audit | Known vulnerabilities in the locked Python dependencies. The server workspace `uv.lock` and the `clients/python/uv.lock` of the `contractum` package, with all its optional extras, are audited separately | `security.yml`, `pip-audit` | fails on any vulnerability not in `.pip-audit-ignore` | job log |
| pnpm audit | Known vulnerabilities in the UI production dependencies | `security.yml`, `pnpm-audit` | fails on high or critical | job log |
| SonarQube Cloud | Code quality, security hotspots, coverage | `ci.yml`, `sonarqube`, **only when `SONAR_ENABLED` is `true`** | the SonarQube Cloud quality gate on new code; the job waits for it and fails with it | SonarQube Cloud |
| Schemathesis | Every operation of the merged OpenAPI document, fuzzed as the Global admin: server errors and response conformance | `dast-nightly.yml`, `dast` | fails on any failing check | `schemathesis.log` in the artifact |
| OWASP ZAP baseline | Passive scan of the UI | `dast-nightly.yml`, `dast` | `scripts/zap_gate.py`: any High alert not ignored | `zap-baseline.html` and `.json` in the artifact |
| OWASP ZAP API scan | Active scan of the merged OpenAPI document with the admin token | `dast-nightly.yml`, `dast` | same | `zap-api.html` and `.json` in the artifact |
| ruff `S` rules | Bandit checks on every Python file | `ci.yml`, `python-lint` | fails on any finding | job log |

Trivy reports misconfiguration findings but does not gate on them. Fix each one at its root;
never dismiss or ignore it.

The image builds upgrade the OS packages of each base image (`apt-get upgrade`, or `apk upgrade`
for the UI). The build cache must never supply that step. Otherwise a new Debian or Alpine
security fix would reach the scanned images only when a Dockerfile or base image changes. So the
Dockerfiles declare `ARG OS_PACKAGES_REFRESH`, and every cached build in `ci.yml`, `security.yml`
and `sdk.yml` passes the run ID as its value. The release builds use no cache at all. Local builds
leave it empty and may reuse the cached step.

`infra/trivy` holds data for Trivy's misconfiguration checks, passed with
`--config-data infra/trivy`. This folder is configuration, not an ignore list.
`ksv0125.trusted_registries` names the registry hosts that the check KSV-0125 trusts: `ghcr.io`,
where the release images live. The check matches the registry host only, that is the first part
of the image name, and the list replaces Trivy's default one. The check does not judge images
without a registry host, such as `postgres:18`.

### Ignore lists

Every ignore list follows one policy: **a reason for every entry**, and an expiry wherever the
format allows one. An ignore is for a false positive, or for a finding that is provably not
exploitable here, never for "fix later". Prefer fixing over ignoring.

| File | Used by | Entry format | Policy |
|------|---------|--------------|--------|
| `.trivyignore` | Trivy | `CVE-... exp:YYYY-MM-DD`, with a comment above giving the reason, the owner, the advisory link and why the finding is not exploitable | ships empty |
| `.pip-audit-ignore` | pip-audit | `GHSA-... exp:YYYY-MM-DD`, with the same comment block. The job fails on an entry without an expiry and on an expired entry | ships empty |
| `.gitleaks.toml` | gitleaks | One `[[allowlists]]` entry per proven test fixture or documentation sample. Each entry has a `# reason:` comment, a `description`, a path (and the line shape where the file has real code) and one rule. Never a secret value | fake values only. A real secret is rotated, never allowlisted |
| `.zap/rules.tsv` | ZAP and `scripts/zap_gate.py` | `<plugin id> <TAB> IGNORE <TAB> (<reason>)` for a whole alert ID, or `<plugin id> <TAB> OUTOFSCOPE <TAB> <URL regex>` per URL. A `# reason:` comment covers the OUTOFSCOPE rows after it in the paragraph. A `# params: a, b` comment directly above a row lists the parameter names ZAP reports. `zap_gate.py` exits 2 on a row without a reason | false positives only, narrowed to the proven URLs and parameters |

`scripts/zap_gate.py` makes the final decision. ZAP's JSON report keeps every alert, so the gate
applies the rows again for each instance (plugin, URL and parameter). One instance outside them
fails the run. A real finding stays visible until someone fixes it. The only other way out is a
decision the maintainer agrees to, with the gap recorded in the
[ASVS review](../admin/security/asvs-l2.md).

### Upgrading the pins

| Pin | Where | How to upgrade |
|-----|-------|----------------|
| Trivy | `TRIVY_VERSION`, `TRIVY_SHA256` in `security.yml` | Take both from the release's `trivy_<version>_checksums.txt` (the `Linux-64bit.tar.gz` line) and change them together. Never use 0.69.4, 0.69.5 or 0.69.6, the builds compromised in the March 2026 supply chain attack |
| gitleaks | `GITLEAKS_VERSION`, `GITLEAKS_SHA256` in `security.yml` | Take both from the release's `gitleaks_<version>_checksums.txt` (the `linux_x64.tar.gz` line). Run the full-history scan locally again: new default rules can raise new findings |
| pip-audit | `PIP_AUDIT_VERSION` in `security.yml` | The newest release on PyPI. It runs through `uvx`, outside the workspace lock |
| ZAP image | `ZAP_IMAGE` in `scripts/zap-scan.sh` | Run `docker buildx imagetools inspect ghcr.io/zaproxy/zaproxy:stable` and copy the top-level digest. Then run the scan locally and review the new alerts |
| lychee | `LYCHEE_VERSION`, `LYCHEE_SHA256` in `docs.yml` and `docs-links-weekly.yml`; the image digest in the `lychee.toml` header | Take both from the `lychee-v<version>` release and keep the two workflows equal |
| markdownlint-cli2 | the image tag and digest in `docs.yml` | Pick the new tag and its index digest (`docker buildx imagetools inspect`) and change them together |
| Vale | `VALE_VERSION`, `VALE_SHA256` in `docs.yml`; `VALE_VERSION` and `VALE_IMAGE` in `scripts/docs_gate.py` | Take the SHA-256 from the release's `vale_<version>_checksums.txt` (the `Linux_64-bit.tar.gz` line). Take the image's index digest from `docker buildx imagetools inspect jdkato/vale:v<version>`. Change all four together |
| Vale packages | `Packages` in `.vale.ini` | Take the new release asset URL and its digest (`gh release view <tag> --repo vale-cli/<package> --json assets`). Change both together and run `python3 scripts/docs_gate.py --sync` |
| Actions | `uses:` lines | Pin the full 40-character commit SHA with the version as a comment. For an annotated tag, run `gh api repos/OWNER/REPO/commits/TAG --jq .sha` |
| Schemathesis, Zensical, typos | `pyproject.toml` (exact pins) | With the rest of the lock, through Dependabot or by hand |

### Run the scanners locally

Run these commands from the repository root. Scan outputs go to `.security-reports/`, which is
git-ignored. Never commit a report, and never paste a secret from one. The stack-based scans
(Schemathesis, ZAP) run **only against the Compose test stack**, never against a Kubernetes
deployment. The Compose stack and a Kubernetes gateway cannot hold host port 8443 at the same
time.

| Tool | Command |
|------|---------|
| gitleaks (full history) | `gitleaks git --config .gitleaks.toml --redact --no-banner --log-opts="--all" --report-format sarif --report-path .security-reports/gitleaks.sarif .` |
| pip-audit | `uv export --frozen --all-packages --all-groups --no-hashes --no-emit-workspace -o .security-reports/requirements-audit.txt`, then `uvx pip-audit==<PIP_AUDIT_VERSION> -r .security-reports/requirements-audit.txt --strict --no-deps --disable-pip --desc`. Repeat for the package: `cd clients/python && uv export --frozen --all-extras --all-groups --no-hashes --no-emit-project -o ../../.security-reports/requirements-audit-cli.txt`, and audit that file the same way. Every optional extra is exported, so the database drivers are audited too |
| pnpm audit | `pnpm --dir ui audit --prod --audit-level high` |
| Trivy filesystem | Scan a clean export, so `.venv` and `node_modules` are skipped: `git archive HEAD \| tar -x -C <empty dir>`. Then run `trivy fs --scanners vuln,secret,misconfig --config-data <dir>/infra/trivy --ignorefile .trivyignore <dir>` and the gate command from `security.yml` |
| Trivy image | `trivy image --scanners vuln,secret --ignore-unfixed contractum/<service>:dev`. For the CLI, build it with `docker build -t contractum-cli:scan clients/python` and scan `contractum-cli:scan` |
| CodeQL | With the official CodeQL bundle: `codeql database create <db> --language=<python\|javascript-typescript> --build-mode=none --source-root <clean export>`, then `codeql database analyze <db> <language>-security-extended.qls --format=sarif-latest --output=<file>.sarif` |
| Schemathesis | `docker compose up -d --build --wait` and `bash scripts/skeleton-smoke.sh`, then `bash scripts/e2e.sh tests/e2e/test_phase7_schemathesis.py` |
| ZAP | With the same stack up: `bash scripts/zap-scan.sh .security-reports/zap` (reports and the High gate) |
| ZAP gate only | `python3 scripts/zap_gate.py .security-reports/zap/zap-baseline.json .security-reports/zap/zap-api.json --rules .zap/rules.tsv` |

Tear the stack down afterwards:

```bash
docker compose -f compose.yaml -f compose.test.yaml --profile test down -v
```

The ZAP API scan is an active scan. It sends attack traffic with the admin token to the test
stack, and it creates and deletes data there.

- A ZAP rate limit rule paces the scans below the gateway's limits, so every probe reaches a
  service. A probe answered with 429 tests nothing. A 429 on one probe of a pair also makes the
  boolean SQL injection rule (40018) report a false High.
- The API scan runs in two passes over a split copy of the merged OpenAPI document. First, every
  route outside `/api/v1/identity/auth/` at 40 requests per second (`ZAP_REQUESTS_PER_SECOND`,
  gateway limit 50). Then the credential routes at 4 per second (`ZAP_AUTH_REQUESTS_PER_SECOND`,
  gateway limit 5). Each pass has its own access token.
- The active scan is capped below the 15-minute lifetime of the access token.
- ZAP runs last on purpose, because the scan feeds the login throttle.

## The docs gate

`scripts/docs_gate.py` turns "the docs change with the code" into a check. It runs in two git
hooks, in the `docs-gate` job of `docs.yml` and in `tests/repo`. It needs only `python3` and git,
plus Vale for the prose check.

Turn on the hooks once per clone:

```bash
sh scripts/setup-hooks.sh
```

The script sets `git config core.hooksPath .githooks`. It downloads the Vale packages pinned in
`.vale.ini` and checks each SHA-256. The pre-commit hook checks the staged docs, and the
commit-msg hook checks docs impact. CI runs the same checks for a clone without hooks.

The gate checks three things:

- **No stale release claims.** Once a `v*` tag exists, no doc may contain a phrase such as
  `no release has been published` or `in a future release`. The phrases are the `tokens:` list in
  `.vale/styles/Contractum/StaleRelease.yml`, which Vale reads too. The check scans every doc on
  every pull request, so a release makes an untouched page fail as well.
- **Docs impact.** A change to a documented surface must also change a doc under `docs/`, a
  `README.md` or `mkdocs.yml`. Surfaces are API routes, settings, roles, problems, the SDK and CLI,
  UI screens, the Helm chart, the release workflow, the local stack, the gateway and the gate
  itself. The list is `SURFACES` in the script, and the failure names the pages that usually need
  a word. Tests do not count, and neither do changes that only move version pins (action SHAs,
  image tags and digests).
- **Vale on the changed docs.** An error anywhere in a changed doc blocks: a stale release claim,
  an internal planning ID or the old product name. Warnings are printed only for the lines the
  change adds or edits, and never block.

"Docs" here means every page under `docs/` and every `README.md`. The gate does not check agent
notes (`.claude/`, `CLAUDE.md` files).

**Vale** must be version 3.29.0. Install it in one of two ways:

- Put the release binary on your `PATH` as `vale`. Download it from the
  [Vale 3.29.0 release](https://github.com/vale-cli/vale/releases/tag/v3.29.0) and check it
  against `vale_3.29.0_checksums.txt`.
- Keep Docker running. The gate then runs the official image, pinned by digest.

Without either, a commit that stages a doc stops with the setup steps (exit 2). Commits that stage
no doc do not need Vale.

**When a change has no docs impact**, say so in the last paragraph of the commit message, with a
real reason:

```text
Docs-Impact: none — internal refactor of the retention job, no behaviour change
```

- In a pull request, put that line at the end of the description. The check runs again when the
  description is edited, and the squash commit on `main` keeps it.
- An en dash, a hyphen or `--` after `none` works too. The reason needs at least 10 characters.
- The gate refuses "n/a", "later", "TBD", "docs in a follow-up" and similar reasons. Docs that are
  due belong in the change.
- The line only skips the docs-impact check. Stale claims and Vale errors still block.

Never bypass the hooks with `--no-verify`. Never shorten the phrase list or the surface list to
make a change pass. For a Vale error on a correct term, add the term to
`.vale/styles/config/vocabularies/Contractum/accept.txt`.

Exit codes: 0 pass, 1 a finding, 2 a setup problem (no git, no Vale, packages not synced).

## Run the docs checks locally

These are the checks of `docs.yml`. Run them from the repository root:

| Check | Command |
|-------|---------|
| Docs gate (the staged docs, as the pre-commit hook does) | `python3 scripts/docs_gate.py --staged` |
| Docs gate (every doc, before a release) | `python3 scripts/docs_gate.py --all` |
| Docs gate (a branch, as CI does) | `python3 scripts/docs_gate.py --range origin/main HEAD` |
| markdownlint | `docker run --rm -v "$PWD:/workdir:ro" davidanson/markdownlint-cli2:v0.24.2@sha256:c768e94d8bb161c449bde28f60656929ca1f02c3010a405f65c9cac71563a889` (config `.markdownlint-cli2.jsonc`) |
| typos | `uv run --group docs typos` (config `_typos.toml`) |
| lychee (offline) | `docker run --rm -v "$PWD:/repo:ro" -w /repo lycheeverse/lychee:0.24.2@sha256:e2d19e57cf6ab037026f20b8e449a1f30d9d7f81eef4194763aab2eab20bd28d --offline --config lychee.toml --extensions md .` |
| HTTP API reference | `uv run --group docs python scripts/gen_http_reference.py --check` |
| CLI and SDK reference | `cd clients/python && uv run python scripts/gen_reference.py --check` |
| Site build | `uv run --group docs zensical build --strict && rm -rf site`, or `uv run --group docs zensical serve` to preview |
| Repository tests | `uv run pytest tests/repo -q` |

Use `uv run --group docs ...` locally. `uv sync --only-group docs` would remove the development
packages from your environment.

## SonarQube Cloud activation

The `sonarqube` job runs when the repository variable `SONAR_ENABLED` is `true`. To set it up for
a repository:

1. Create the organization on <https://sonarcloud.io> by importing the GitHub organization or
   account that owns the repository.
2. Create the project from the repository and choose **GitHub Actions** as the analysis method.
   Turn **Automatic Analysis** off: the job already scans, and SonarQube Cloud rejects both
   together.
3. Generate a token on your SonarQube Cloud account's **Security** page. Add it as the repository
   secret `SONAR_TOKEN` in **Settings > Secrets and variables > Actions > Secrets**.
4. On the same page, under **Variables**, add `SONAR_ORGANIZATION` (the organization key) and
   `SONAR_PROJECT_KEY` (the project key).
5. Set the repository variable `SONAR_ENABLED` to `true`. The jobs `sdk-coverage` and `sonarqube` then run on pull requests (not
   from forks) and on `main`, except for docs-only changes. Check the first run: the coverage paths in
   `sonar-project.properties` must resolve to source files, or the coverage column stays empty.
6. Add `sonarqube` as a required status check in the `main` ruleset.
7. Add `SONAR_TOKEN` under **Settings > Secrets and variables > Dependabot** too. Dependabot pull
   requests cannot read Actions secrets, so without it their `sonarqube` check fails.

The job reads `SONAR_TOKEN` and no other secret. Until step 5, every run skips the job.

### Coverage reports for SonarQube

CI produces three coverage reports before the scan, and a local scan needs the same files
first. None of them is committed.

- **Server (Python):** run the unit and integration tests under coverage, from the repository
  root. The integration tests need a Docker daemon for testcontainers.

  ```sh
  uv run pytest -m "unit and not timing and not performance" --cov --cov-report=
  uv run pytest -m "integration and not timing and not performance" --cov --cov-append --cov-report=
  uv run coverage xml -o coverage.xml
  ```

  This is the release coverage. The unit run alone leaves routes, units of work and repositories
  uncovered, because the integration tests exercise them. `timing` tests assert CPU or
  wall-clock budgets and run untraced, as in the full gate.

  Two autouse fixtures in the root `conftest.py` keep the heap of the pytest process out of the
  measurements. After every test, `_release_library_caches` empties the FastAPI and SQLAlchemy
  caches that would otherwise keep that test's apps, engines and compiled statements alive.
  Without it, the heap grows with every test. A full garbage collection can then pause the
  process longer than the 3-second timeout of the validation call that contracts makes on save. Before every `timing` test, `_timing_test_gc_isolation` collects
  the earlier tests' garbage and freezes the survivors out of the garbage collector. The
  integration test `contracts/tests/integration/test_session_heap.py` fails when a closed stack
  still leaves an engine or a dialect alive.

  `[tool.coverage.run]` in `pyproject.toml` names the packages and sets `relative_files = true`.
  So the XML holds paths such as `identity/src/dc_identity/app.py` that resolve from the scanner's
  base directory.
- **SDK (Python):** start the Compose test stack and run the smoke test. Then run
  `bash clients/python/scripts/combined_coverage.sh --require-integration`. It writes
  `clients/python/coverage.xml` from the unit, integration and live tests, combined. It installs
  every optional extra first. The live tests start their own database containers, so Docker must
  be running. On Linux, install the mssql-python libraries first (see
  [SDK database extras](#sdk-database-extras)). Without the stack or Docker, the flag stops the
  script with exit 2. Without the flag, the script measures what it can and labels the figure, for
  example `unit+live`.
- **UI:** run `pnpm --dir ui exec vitest run --coverage`. `ui/vitest.config.ts` adds an `lcovonly`
  reporter with the repository root as `projectRoot`, so `ui/coverage/lcov.info` names files as
  `ui/src/...`. In a container, mount the whole repository, not only `ui/`. Otherwise the paths are
  written relative to the container root. With the repository mounted, keep the pnpm store out of
  the checkout (`pnpm install --store-dir <path inside the node_modules volume>`). Otherwise pnpm
  creates `.pnpm-store/` at the repository root.

The Free plan of SonarQube Cloud uses the built-in **Sonar way** gate, which cannot be changed:
it asks for 80 percent coverage on new code. The 98 percent release floor of the platform is
enforced by the repository's own coverage gate.

## Security standard and reports

- The [OWASP ASVS 5.0 Level 2 review](../admin/security/asvs-l2.md) lists every level 1 and 2
  item of the standard, each with a status and evidence.
- The raw scan outputs of a run stay in the git-ignored `.security-reports/` and are never
  committed.
