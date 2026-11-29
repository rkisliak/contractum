# CI and GitHub

This page covers the GitHub Actions workflows, the security scanners and their ignore lists, and
every repository setting to configure once after the repository exists and the first push has
happened.

What the workflows publish:

- `release.yml` publishes the seven server images, the Helm chart and the CLI image to GitHub
  Container Registry and creates the platform's tag and GitHub Release with the Python SDK wheel
  and sdist attached, but only when run by hand on `main` (see [Releasing](#releasing)). It
  builds the server images once, runs the full end-to-end and DAST tests on those exact images and
  promotes the same digests to the stable version. It is the only workflow that releases anything.
- `docs.yml` deploys the docs site to GitHub Pages, but only on a push to `main` when the
  repository variable `DOCS_PAGES_ENABLED` is `true`.
- Every other workflow only builds, tests and scans. Pull requests and pushes to `main` build the
  server images but never push them, and nothing is deployed.

The only repository secret any workflow reads is `SONAR_TOKEN`, in the inactive `sonarqube` job.
A few jobs use the automatic `GITHUB_TOKEN`: the server release (to read the gate's workflow
runs, push and retag the images, push the chart, attest, and create the tag and release), the
weekly link check (to raise GitHub's rate limit), the `gate` jobs of `e2e-nightly` and
`dast-nightly` (to find the last green run and skip a nightly run when nothing changed), and the
test jobs of those two workflows when the release calls them (to pull the release images, read
only).

## The workflows

| Workflow | Trigger | Jobs | What it checks or publishes |
|----------|---------|------|-----------------------------|
| Continuous Integration (`ci.yml`) | pull request, push to `main`, manual | `changes`, `docs-repo-tests`, `python-lint`, `python-unit`, `python-integration`, `ui`, `docker-build (<image>)`, `ci-ok` | The job-level mirror of `scripts/ci.sh` without the end-to-end step: lock check, ruff, mypy and import rules; unit tests; integration tests against the runner's Docker; the UI static checks (`pnpm ci:static`); every image builds (identity, contracts, validation, audit, mail, api-docs, ui), never pushed. A docs-only change skips the code jobs (see [The docs-only skip](#the-docs-only-skip)). `ci-ok` is one aggregate result |
| Security (`security.yml`) | pull request, push to `main`, daily 04:23 UTC, manual | `trivy-fs-report`, `trivy-fs-gate`, `trivy-image (<image>)`, `dependency-review`, `codeql (<language>)`, `gitleaks`, `pip-audit`, `pnpm-audit`, `sonarqube` | The scanners in [Security scanners](#security-scanners). `dependency-review` runs on pull requests only. `sonarqube` is inactive until `SONAR_ENABLED` is `true` |
| E2E Nightly (`e2e-nightly.yml`) | nightly 01:41 UTC, manual (input `full`), called by Release | `gate`, `checks`, `ui-static`, `ui-e2e (<part>)`, `py-e2e`, `operation-coverage` | `CI_E2E=1 bash scripts/ci.sh`, or the full gate when `full` is ticked, as parallel jobs, one per part of the script (`CI_PART`): the checks, the UI static checks, the Playwright UI tests on one cold stack per shard or volume project, and the Python end-to-end tests on their own cold stack. `operation-coverage` runs under the full gate only |
| DAST Nightly (`dast-nightly.yml`) | nightly 03:17 UTC, manual, called by Release | `gate`, `dast` | Starts the compose test stack, runs Schemathesis over the merged OpenAPI document and OWASP ZAP (baseline and API scan). Fails on a Schemathesis failure or an unignored High alert |
| SDK (`sdk.yml`) | pull request and push to `main` that touch `clients/python/**`, `ui/openapi/**`, the SDK docs or the workflow; nightly 02:47 UTC; manual | `sdk-lint`, `sdk-unit (python <version>)`, `sdk-os (<os>)`, `sdk-lowest`, `sdk-latest`, `sdk-extras`, `sdk-extra-only (<extra>, python <version>)`, `sdk-unit-coverage`, `sdk-integration`, `sdk-live (python <version>)`, `sdk-package`, `sdk-ok` | The SDK and CLI in `clients/python`. Lint jobs check the lock, ruff, mypy, the import rules, the generated client and the reference pages. Unit tests run on Python 3.11 to 3.14, on Windows and macOS, and with the lowest and the newest allowed dependencies. Each database extra is checked on its own, and the live database tests run on every supported Python (see [SDK database extras](#sdk-database-extras)). `sdk-unit-coverage` holds a 98 percent unit-only floor. `sdk-integration` runs the integration suite against the real compose stack and the live tests, with a 98 percent combined floor. `sdk-package` is the dry run of the SDK release: `clients/python/scripts/build_release.sh 0.0.0rc1` builds the wheel and sdist, installs each on Python 3.11 and 3.14, checks the Apache-2.0 licence files and writes `SHA256SUMS`. It then builds the CLI image and runs an offline smoke. Nothing is published. `sdk-ok` is the single result of all these jobs |
| Release (`release.yml`) | manual on `main` only (input `mode`: `pre-release` or `promote`) | `plan`, `image (<image>)`, `images-manifest`, `e2e`, `dast`, `tested`, `verify-candidate`, `promote-images`, `images-ready`, `sdk`, `cli-image`, `chart`, `release`, `latest` | Computes the next platform version from the commits and checks that the commit passed CI, E2E Nightly and DAST Nightly. A pre-release builds the seven server images once, runs the full E2E and DAST tests on exactly those digests and records them as tested. A promote builds no server image: it verifies that record and adds the stable tag to the same digests. Both build the SDK wheel and sdist and the CLI image, package the Helm chart pinned to the tested digests, then create the tag and the GitHub Release. See [Releasing](#releasing) |
| Documentation (`docs.yml`) | pull request (also when its description is edited), push to `main`, manual | `docs-lint`, `docs-build`, `docs-gate`, `pages-deploy` | markdownlint, typos and an offline lychee check of local links, images and heading anchors; the HTTP API reference drift check; `zensical build --strict`; the [docs gate](#the-docs-gate). `pages-deploy` deploys the site only from `main` (a push, or a manual run on `main`) with `DOCS_PAGES_ENABLED` set to `true` |
| Docs Links Weekly (`docs-links-weekly.yml`) | Mondays 05:17 UTC, manual | `external-links` | lychee over the external links of every Markdown file. It never runs on pull requests, so a remote site that is down never blocks a merge |

The nightly `e2e-nightly` and `dast-nightly` runs skip a scheduled run when the head of `main`
equals the head of the last green run. A manual run, and a run the release calls, always runs.

### The docs-only skip

- The `changes` job lists the changed paths with plain `git diff --name-only` (the pull request's
  base and head, or the push's before and after commits) and `scripts/ci_changes.py classify`
  decides. No third-party paths-filter action is used.
- A change is docs-only when every changed path matches one of these: `docs/**` (pages, diagrams
  and their images), `*.md` at any depth, `mkdocs.yml`, `.markdownlint-cli2.jsonc`, `_typos.toml`
  and `lychee.toml`. The list is `DOCS_PATTERNS` in `scripts/ci_changes.py`.
- On a docs-only change `python-lint`, `python-unit`, `python-integration`, `ui` and every
  `docker-build` job are skipped, and `docs-repo-tests` runs the repository tests (`tests/repo`)
  instead, because several of them check the docs. Any other change runs everything and skips
  `docs-repo-tests` (`python-unit` runs those tests anyway).
- When the paths cannot be listed (a manual run, a new branch, a force push, a failed `git diff`)
  or the diff is empty, the change counts as not docs-only and everything runs.
- `ci-ok` (`scripts/ci_changes.py verdict`) passes only when every job that should have run
  succeeded. A code job may be skipped only on a docs-only change and `docs-repo-tests` only on any
  other change. A failed, cancelled or unexpectedly skipped job, or a failed `changes` job, fails
  `ci-ok`, so it stays a safe required check.
- The Documentation and Security workflows always run.
- `tests/repo/test_ci_changes.py` checks the filter list, the classification, the `ci-ok` rules
  and the workflow wiring.

### Releasing

The platform has one version for all seven server images (identity, contracts, validation,
audit, mail, api-docs, ui), the Helm chart and the Python SDK and CLI (`clients/python`, package
`contractum`: the wheel, the sdist and the CLI image). Nobody types a version and no commit bumps
one: the Release workflow computes it. The committed versions are placeholders (`0.0.0.dev0` in
`clients/python/pyproject.toml`, like the chart's). The SDK takes the PEP 440 form of the version:
`1.1.0rc1` for `v1.1.0-rc.1`, `1.1.0` for `v1.1.0`. There is no other release path: no tag push,
no separate SDK release.

**The server images hold no version.** They are built once and then released unchanged, so the
version cannot be part of them. The services and api-docs report the `DC_VERSION` they are started
with, and the UI reports `DC_UI_VERSION` (written into its `config.json`); both read `dev` when
none is given. The images do carry the commit and the commit time (`GIT_SHA`, `BUILD_TIME`, and the
OCI labels `revision` and `created`). Compose passes `DC_VERSION` (default `dev`) to every
component, and the chart passes the chart's `appVersion`, or the `global.imageTag` an operator set.

**Run a release.** Open Actions, **Release**, **Run workflow**, keep the branch `main` and pick a
mode:

- `pre-release` releases the current head of `main` as a release candidate `vX.Y.Z-rc.N`. It
  builds the server images, tests them and records the result. It creates no tag, GitHub Release,
  chart or CLI image unless the full E2E and DAST tests both passed on those images.
- `promote` takes the newest release candidate and releases the same commit as `vX.Y.Z`. It builds
  no server image: the stable images are the candidate's tested images with a new tag, so the
  images that were tested are the images that ship.

**Version rules.** `scripts/release/next_version.py` reads the commit subjects since the last
stable tag `vX.Y.Z` as [Conventional Commits](https://www.conventionalcommits.org/):

| Commits since the last stable tag | Next version |
|-----------------------------------|--------------|
| a breaking change: `!` after the type or scope (`feat(api)!: ...`), or a `BREAKING CHANGE:` footer | major |
| `feat` | minor |
| `fix`, `perf`, `security`, `refactor`, `revert`, or a dependency update (`build(deps)`, `chore(deps)`) | patch |
| only `docs`, `test`, `ci`, `chore`, `style`, `build`, or subjects that are not Conventional Commits | nothing to release: the run stops |

The largest bump wins. Without any stable tag, the first release is `1.0.0`. A release candidate
number is one above the highest existing candidate of that version (`v1.3.0-rc.1`, then
`v1.3.0-rc.2`). A pre-release stops when the head is already the candidate of that version. A
promote stops when there is no release candidate, or when the newest one is not newer than the
last stable release (it was already promoted).

**Gate.** The released commit must have a successful run of Continuous Integration (`ci.yml`),
E2E Nightly (`e2e-nightly.yml`) and DAST Nightly (`dast-nightly.yml`) for that exact commit, or
the run stops and names the missing ones. Run a missing one by hand on `main` (Actions, the
workflow, **Run workflow**) and start the release again. A commit pushed with `[skip ci]` gets its
CI run this way.

**What a release publishes.** Pre-release and promote run different jobs. In both, `plan` runs
first and nothing is tagged until everything else is published.

`plan` computes the version, checks the gate and writes the release notes with
`scripts/release/changelog.py`. The notes cover every change since the previous stable tag.
`main` is squash-merged, so the script reads each pull request's own commits from the GitHub API
(the job's `GITHUB_TOKEN`, with `pull-requests: read`). The script never prints the token and
never sends it on to a redirected request. Each pull request then shows every user-facing change,
not only its title. The notes have three parts:

- **Highlights**: the titles of the feature, security and breaking pull requests.
- **Changes**: the commits grouped as Breaking changes, Features, Fixes, Security, Performance and
  Other changes, sorted by scope, each line linking its pull request. `docs`, `test`, `ci`,
  `style`, `build` and `chore` commits are left out, and identical lines appear once. A pull
  request whose own commits are all left out keeps its title line when the title is user-facing.
- **Install and verify**: the images, the Helm chart, the Python SDK and CLI and the verify
  commands, in a collapsed section at the end.

When the API does not list a pull request's commits, the notes show its title instead. A note
under Changes says so, and the run log shows a warning. A promotion keeps the change list of its
candidate and names that candidate in its first line. For a promote, `plan` also outputs the
candidate and the version its images were built under.

*Pre-release: build once and test by digest.*

1. `image (<image>)` builds each of the seven images once, from scratch (no build cache), with the
   build arguments `GIT_SHA` (12 characters) and `BUILD_TIME` (the commit time), and pushes
   `ghcr.io/<owner>/contractum/<image>:<version>`, where the version is the candidate's
   `X.Y.Z-rc.N`. BuildKit attaches an SBOM and SLSA provenance (`mode=max`), and `actions/attest`
   pushes a GitHub build provenance attestation next to it. Each job uploads the image digest.
2. `images-manifest` collects the seven digests into `release-images.json` (written by
   `scripts/release/release_images.py`) and checks that every candidate tag in the registry resolves
   to its digest.
3. `e2e` and `dast` call `e2e-nightly.yml` (with `full: true`) and `dast-nightly.yml` on exactly
   those images. Their test jobs download the manifest, pull every image by digest, tag it as the
   image compose runs (`contractum/<name>:dev`) and start the stack with `--no-build`.
   `scripts/release/tested_images.sh verify-stack` checks that every container runs one of those
   image IDs and that each service, api-docs, the UI and mail report the candidate's version, before
   the tests and again after them. The scope is the same as a manual full run: every part of the
   full gate, every Playwright project and shard, Schemathesis and ZAP.
4. `tested` runs only when both passed. It adds the run id and the two results to the manifest
   (`tested-images.json`; the tool refuses anything but `success`) and attests the file. This
   attestation exists only after both suites passed.
5. `images-ready` marks the images as tested. The chart and the CLI image start only from there.

*Promote: tag the tested digests.*

1. `verify-candidate` stops the run before anything is published unless all of this holds: the
   candidate's GitHub Release exists, is a pre-release and is not a draft; it carries
   `tested-images.json`; the file passes the strict check (every key, digest, commit and repository)
   and names the candidate's version, the released commit and this registry, with both results
   `success`; the file and every image digest have a valid attestation from this repository's
   Release workflow, built from that commit on `main` on a GitHub-hosted runner; and every
   candidate tag still points at its recorded digest. The release asset is editable, so the file is
   trusted only after its attestation verifies.
2. `promote-images` runs `docker buildx imagetools create` for each image with the source
   `<repository>@<digest>` and the new tag `<version>`, then reads every new tag back and compares
   it with the digest. It has no build step, so the SBOM, the provenance and the attestations of
   the candidate stay valid for the stable image.
3. `images-ready` marks the images as released. The chart and the CLI image start only from there.

*Both modes.*

1. `chart` checks the record again, writes the seven tested digests into the chart's
   `global.imageDigests` (on the runner's copy only), runs `helm lint`, packages it with
   `helm package --version <version> --app-version <version>` using a pinned Helm release (checked
   against its sha256), renders the packaged archive and checks that every platform image is
   exactly `<repository>:<version>@<digest>`, and only then pushes it to
   `oci://ghcr.io/<owner>/charts/contractum`. The chart archive gets an attestation too.
2. `sdk` (in parallel with the image jobs) runs `clients/python/scripts/build_release.sh
   <python-version>` on the released commit: it sets the version with `uv version` (never
   committed), checks that the lock changed only the project's own version line, builds the wheel
   and the sdist, installs each on Python 3.11 and 3.14 and checks that `contractum --version`
   prints `contractum <python-version>`, checks the Apache-2.0 licence files and writes
   `SHA256SUMS`. `actions/attest` attests both files. No Actions cache is used. The SDK and the CLI
   image are still rebuilt on a promote, with these same install and smoke tests.
3. `cli-image` sets the same version, builds the CLI image (`clients/python/Dockerfile`, build
   argument `VERSION`) without cache, checks `contractum --version` and the offline fixture smoke
   in it, then pushes `ghcr.io/<owner>/contractum-cli:<version>` with an SBOM, SLSA provenance and
   an attestation. A stable release also tags it `latest`; a release candidate never does.
4. `release` creates the tag `v<version>` on the released commit and its GitHub Release with the
   GitHub CLI: the notes, the chart archive, the wheel, the sdist, `tested-images.json` and
   `SHA256SUMS` of those files, marked as a pre-release for `-rc.N` and as Latest for a stable
   version. The notes say how to install the CLI from the wheel's release URL (`uv tool install`,
   `pip install`) and name the CLI image. `tested-images.json` records which images were tested, in
   which run, and is attached to the candidate and to the stable release alike.
5. `latest` (promote only) runs after the release exists and adds `latest` to the tested digests,
   so `latest` never points at a version that was not released.

Permissions are per job: `plan` reads the repository and the workflow runs. `image`, `chart` and
`cli-image` hold `packages: write`, `id-token: write` and `attestations: write`. `promote-images`
and `latest` hold only `packages: write`. `images-manifest` and the two test jobs hold
`packages: read`, and the registry login of a test job is removed before the test stack starts,
because the end-to-end runner holds the Docker socket. `tested` and `sdk` hold only
`id-token: write` and `attestations: write`, `verify-candidate` holds `attestations: read`, and only
`release` holds `contents: write`. The tag the workflow creates triggers no other workflow.

**What stops a promote.** `verify-candidate` fails, and nothing is published, when the candidate
release or its `tested-images.json` is missing, when the file or an image attestation does not
verify, when the file names another version, commit or registry, when a result is not `success`,
or when a candidate tag points at another digest. `images-ready`, the chart, the CLI image, the
release and `latest` each run only when the jobs before them succeeded.

**Verify a release.**

```bash
gh attestation verify oci://ghcr.io/<owner>/contractum/identity:<version> --repo <owner>/contractum
gh release download v<version> --repo <owner>/contractum --pattern 'contractum-*.tgz'
gh attestation verify contractum-<version>.tgz --repo <owner>/contractum
gh release download v<version> --repo <owner>/contractum --pattern '*.whl'
gh attestation verify contractum-<python-version>-py3-none-any.whl --repo <owner>/contractum
gh attestation verify oci://ghcr.io/<owner>/contractum-cli:<version> --repo <owner>/contractum
```

To verify which images were tested, download `tested-images.json` from the release and check it
and one of its digests (the digest of each image is in the file):

```bash
gh release download v<version> --repo <owner>/contractum --pattern tested-images.json
gh attestation verify tested-images.json --repo <owner>/contractum
gh attestation verify oci://ghcr.io/<owner>/contractum/identity@<digest> --repo <owner>/contractum
```

The stable image tag and the candidate tag name the same digest. The attestation of a stable image
is the one the candidate got when it was built.

A container package that GitHub creates on the first push is private. Make each
`contractum/<image>` package, the `contractum-cli` package and the `charts/contractum` package public (or give the cluster a
pull Secret) under the package's settings, and check that it is linked to this repository.

### The nightly end-to-end run

- Run it by hand from Actions, e2e-nightly, Run workflow, on `main`. Tick `full` for the full gate,
  or use `gh workflow run e2e-nightly.yml -f full=true`.
- It needs no secrets. Each stack job needs Docker on `ubuntu-latest`, a free port 8443 and the
  disk space its first step frees.
- The Release workflow calls it with `full: true` and the manifest of the images it just built.
  The `ui-e2e` and `py-e2e` jobs then pull exactly those digests and start the stack with
  `--no-build` (`DC_RELEASE_IMAGES` names the manifest, `DC_VERSION` the version the images must
  report); see [Releasing](#releasing). A release call uses its own concurrency group, so a queued
  nightly never cancels it. Without those inputs the stack is built from source, as above.
- The jobs run in parallel after `gate`:
  - `checks`: lock check, lint, format, types, import rules, unit and integration tests (with
    coverage and the coverage floors under the full gate).
  - `ui-static`: the UI static checks (`pnpm ci:static`, or `pnpm ci:full` under the full gate).
  - `ui-e2e (<part>)`: one cold stack each. `chromium-1` to `chromium-4` run the `chromium` and
    `chromium-dark` Playwright projects in four shards. `volume` and `volume-dark` each run their
    project after the `volume-setup` seed.
  - `py-e2e`: the whole `tests/e2e` suite on its own cold stack.
  - `operation-coverage` (full gate only): the operation coverage gate, over the coverage data of
    `checks`, the API calls of `ui-e2e` and the end-to-end operation report of `py-e2e`.
- `tests/repo/test_ci_parts.py` checks that the jobs together run every step of `scripts/ci.sh`
  and every Playwright project and shard.
- On failure, each stack job uploads its own `e2e-failure-<run id>-<job>` artifact with the compose
  logs and, for `ui-e2e`, the Playwright traces and reports. It is kept for 7 days. `.dev` is never
  uploaded.
- Artifacts of a public repository can be downloaded by any signed-in GitHub user. This one holds
  only throwaway values of a stack that has been destroyed.

### The nightly DAST run

- Run it by hand from Actions, dast-nightly, Run workflow. It needs no secrets and the same runner
  resources as the nightly end-to-end run.
- The Release workflow calls it with the manifest of the images it just built; the stack then
  starts from exactly those digests (`--no-build`) and is checked before and after the scans, as in
  the nightly end-to-end run. Schemathesis and ZAP are the same in both cases.
- It fails on a Schemathesis failure and on any High ZAP alert that `.zap/rules.tsv` does not
  ignore with a reason. ZAP still runs after a Schemathesis failure, so one night reports both.
- The `dast-reports-<run id>` artifact (14 days) holds the Schemathesis log and the ZAP HTML and
  JSON reports.

### SDK database extras

The SDK's database extras (`postgres`, `databricks`, `snowflake`, `sqlserver`, and `live` for all
four) each install a third-party driver. Four jobs in `sdk.yml` keep them working:

- `sdk-extras` runs `clients/python/scripts/check_extras.sh`. It resolves each extra with
  `uv pip compile --no-build` on Python 3.11 to 3.14, so no extra ever needs a compiler. It checks
  that the pyarrow version in `uv.lock` satisfies all four extras, then runs `uv lock --check`.
  Python 3.15 is outside the supported range: there the script expects only `databricks` to fail,
  because its `lz4` dependency has no 3.15 wheel yet. Once `databricks` resolves on 3.15, the
  script fails on purpose, so the 3.15 block is lifted by a deliberate change.
- `sdk-extra-only` installs the file extras plus exactly one database extra. It does this for
  each extra on each Python from 3.11 to 3.14. A step checks with `uv pip list` that the other three drivers
  are absent, then the unit tests run. Tests for the absent drivers skip in this job only.
- `sdk-live` runs the live database tests (`pytest -m live`) on Python 3.11 to 3.14. Each test
  starts and removes its own containers on the runner's Docker: PostgreSQL, SQL Server 2022, and
  a clean `python:3.14-slim-trixie` that installs the built wheel to check the SQL Server
  library hint. The job does not measure coverage: `sdk-integration` runs the live tests inside
  the combined coverage script.
- `sdk-latest` installs `.[all,live]`, so the newest allowed driver releases are tested too.

Two environment variables turn a quiet skip into a failure:

- `CONTRACTUM_REQUIRE_ALL_EXTRAS=1` makes a test that needs a missing driver fail. Every job that
  installs all the extras sets it, and so does `combined_coverage.sh`.
- `CONTRACTUM_REQUIRE_DOCKER=1` makes a live test fail when Docker does not answer. `sdk-live`
  sets it.

On Linux, mssql-python ships its own ODBC driver but needs three system libraries when it
connects. `sdk-live`, `sdk-integration`, the `sqlserver` legs of `sdk-extra-only` and the SDK
coverage step of the `sonarqube` job install them first:

```sh
sudo apt-get install -y --no-install-recommends libltdl7 libkrb5-3 libgssapi-krb5-2
```

To run the same checks locally, from `clients/python`:

```sh
bash scripts/check_extras.sh
CONTRACTUM_REQUIRE_DOCKER=1 CONTRACTUM_REQUIRE_ALL_EXTRAS=1 uv run --all-extras pytest -m live -q
```

`check_extras.sh` resolves for the platform it runs on, so on a Mac it checks the macOS wheels.
On macOS, mssql-python needs OpenSSL 3, and Homebrew's plain `openssl` link may point to a newer
major version that the driver cannot load. Install `openssl@3` and set
`DYLD_LIBRARY_PATH="$(brew --prefix openssl@3)/lib"` for the test run only. Never set it in a
script or a profile that the product uses.

## Repository settings and variables

| Name | Kind | Used by | Effect |
|------|------|---------|--------|
| `SONAR_ENABLED` | variable | `security.yml` `sonarqube` | `true` turns the SonarQube Cloud job on. Unset: the job is skipped |
| `SONAR_ORGANIZATION`, `SONAR_PROJECT_KEY` | variables | `security.yml` `sonarqube` | The SonarQube Cloud organization and project keys |
| `SONAR_TOKEN` | secret | `security.yml` `sonarqube` | The SonarQube Cloud token. The only repository secret any workflow reads |
| `DOCS_PAGES_ENABLED` | variable | `docs.yml` `pages-deploy` | `true` deploys the docs site to GitHub Pages on every push to `main` and on a manual run of `docs` on `main` |

### Docs site and GitHub Pages

1. Settings, Pages: set the source to **GitHub Actions**.
2. Set the repository variable `DOCS_PAGES_ENABLED` to `true`.
3. The next push to `main` builds and deploys the site from the `pages-deploy` job, in the
   `github-pages` environment. That job is the only one that holds `pages: write` and
   `id-token: write`.

`site_url` in `mkdocs.yml` defaults to the GitHub Pages address
(`https://rkisliak.github.io/contractum/`). It reads the environment variable `DOCS_SITE_URL` first. The deploy job sets that
variable from the Pages URL that `actions/configure-pages` returns, so a deployed site always has
the right URL. For a local build with a real URL, set `DOCS_SITE_URL` yourself.

## Branch protection on `main`

Settings, Rules, Rulesets (or classic branch protection):

- Require a pull request before merging. Block force pushes. Block deletion.
- Require these status checks: `ci-ok`, `trivy-fs-gate` and `dependency-review`. `ci-ok` rolls up
  `changes`, `docs-repo-tests`, `python-lint`, `python-unit`, `python-integration`, `ui` and every
  `docker-build` job, so a change to the image matrix never orphans a required check, and a
  docs-only change that skips the code jobs still reports a result.
- `docs-lint` and `docs-build` run on every pull request and are good candidates to require.
  `docs-gate` is a good candidate too, once it has run on `main`.
- `sdk-ok` rolls up every `sdk.yml` job. `sdk.yml` runs only when its paths change, so a required
  `sdk-ok` would wait forever on a pull request that does not touch them. Require it only together
  with a rule that handles skipped workflows.
- Add the rule "Require code scanning results" for CodeQL, with security alerts of High or higher
  and alerts of Errors. Trivy may be added as optional.
- `gitleaks`, `pip-audit` and `pnpm-audit` are good candidates to require once they have run green
  on `main`.
- Check names appear in the picker only after each workflow has run once.

### Code owners and the pull request template

- `.github/CODEOWNERS` makes the repository owner (see `.github/CODEOWNERS`) the owner of every
  file, with explicit lines kept for every Markdown file, `docs/`, `mkdocs.yml`, the three docs
  lint configs and the docs workflows. With "Require review from Code Owners" on, every change
  needs that review.
- `.github/pull_request_template.md` asks for a summary, whether the docs were updated (or why they
  are not needed), and which checks were run. It also shows where a pull request with no docs
  impact puts its `Docs-Impact: none — <reason>` line (see [The docs gate](#the-docs-gate)).

## Code security settings

Settings, Advanced Security (Code security):

- Dependency graph: on. Check that both `uv.lock` and `ui/pnpm-lock.yaml` appear in the graph,
  because dependency review only sees what the graph parses.
- Dependabot alerts: on. Dependabot security updates: on.
- Grouped security updates: leave it **off**, so security fixes stay one pull request each. This
  matches `.github/dependabot.yml`, which groups only version updates.
- Secret scanning: on. Push protection: on.
- Code scanning uses the advanced setup through `security.yml`. Do **not** also enable the default
  setup: GitHub rejects advanced CodeQL uploads while the default setup is on.
- Private vulnerability reporting: on.
- Copilot Autofix may stay on.

The repository is public, so it needs no paid GitHub Advanced Security: code scanning, CodeQL,
secret scanning, push protection and dependency review are free.

## Actions settings

Settings, Actions, General:

- Workflow permissions: read repository contents. Do not allow Actions to create or approve pull
  requests. Jobs that need more (the release jobs, the Pages deploy) ask for it in
  their own `permissions:` block.
- Fork pull requests: require approval for first-time contributors.
- Allowed actions: GitHub-owned actions, plus exactly `astral-sh/setup-uv`, `pnpm/action-setup`,
  `docker/setup-buildx-action`, `docker/build-push-action` and `SonarSource/sonarqube-scan-action`
  (the last one only matters once SonarQube Cloud is activated).
- Enable "Require actions to be pinned to a full-length commit SHA". Every `uses:` in the
  workflows is already pinned this way, with the version as a comment.
- Artifact and log retention: short, for example 14 days.

## Dependabot

- Cooldown: 3 days for uv, docker, docker-compose, helm and github-actions. 14 days for npm,
  because `ui/pnpm-workspace.yaml` sets `minimumReleaseAge: 20160` (14 days) and pnpm refuses
  anything younger. The cooldown never applies to security updates.
- Grouping: one weekly pull request per ecosystem for minor and patch version updates. No group
  applies to security updates. `fastapi`, `jsonschema-rs` and `cel-expr-python` are exact pins and
  always get their own pull request.
- Paired pins that need a hand-made companion change:
  - the `mcr.microsoft.com/playwright` image must equal `@playwright/test`
    (`tests/repo/test_compose_topology.py` enforces it),
  - the `node` image must equal `ui/.nvmrc` and `engines.node` in `ui/package.json`.
- Python minor versions of the `python` base image are ignored for `/clients/python` (the SDK
  tests Python 3.11 to 3.14) and `/infra/docker` (the server workspace requires Python below
  3.15). Patch updates still come. A new Python minor is a deliberate upgrade made by hand.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/): every
  package ecosystem opens `build(deps): ...` pull requests and GitHub Actions updates open
  `ci(deps): ...`. `tests/repo/test_dependabot.py` checks the prefixes.
- Nothing merges automatically.

## Repository tests

`tests/repo` holds the checks on the repository itself: workflows, Dockerfiles, the Helm chart,
the docs site, the OpenAPI documents and the authorization matrix. They run in `python-unit`, and
in `docs-repo-tests` on a docs-only change. Run them with `uv run pytest tests/repo -q`.

- `test_no_personal_data.py` is the leak guard. It scans every tracked text file
  (`git ls-files`, binary files skipped) and fails on a home-directory path (`/Users/<name>/`,
  `/home/<name>/`, `C:\Users\<name>\`) and on any author or committer email from the git
  history (`git log --format='%ae%n%ce'`, GitHub `noreply` and bot addresses excluded). Each hit is
  reported as `file:line`, and an email hit never prints the address. The test holds no personal
  data, only the mechanism. Write `$HOME`, `~` or a placeholder such as `/Users/you` or
  `/home/<user>` instead of a real path; the allowed placeholder names are `PLACEHOLDER_USERS` in
  the test. A real hit is fixed in the file, never added to that list. CI checks out the whole
  history for this test.
- `test_ci_changes.py` covers the [docs-only skip](#the-docs-only-skip) and `test_dependabot.py`
  the Dependabot commit prefixes.
- `test_docs_gate.py` covers [the docs gate](#the-docs-gate). It scans every doc for stale release
  claims and tests the phrase matcher, the trailer rules and the surface list (every pattern must
  still match a file). It also checks the Vale pins and the hooks.

## Security scanners

Every scanner is an official CLI or image, run directly, pinned and verified. No third-party
wrapper action wraps a scanner.

| Tool | What it covers | Workflow and job | Gate | Results |
|------|----------------|------------------|------|---------|
| Trivy filesystem (report) | Vulnerabilities in `uv.lock` and `ui/pnpm-lock.yaml`, secrets, misconfiguration in Dockerfiles, compose and Helm (the check data in `infra/trivy`, see below) | `security.yml`, `trivy-fs-report` | none (report) | code scanning, category `trivy-fs` |
| Trivy filesystem (gate) | Fixable CRITICAL and HIGH vulnerabilities, secrets | `security.yml`, `trivy-fs-gate` | fails on any finding | job log |
| Trivy image | Vulnerabilities and secrets in the 7 service images and the `contractum-cli` image | `security.yml`, `trivy-image (<image>)` | none (report) | code scanning, category `trivy-image-<image>` |
| dependency review | New dependencies with advisories | `security.yml`, `dependency-review` (pull requests) | fails on high or above | job log |
| CodeQL | Python and JavaScript/TypeScript, `security-extended` queries | `security.yml`, `codeql (<language>)` | code scanning rule | code scanning |
| gitleaks | Secrets in the full git history | `security.yml`, `gitleaks` | fails on any finding | code scanning, category `gitleaks` (redacted) |
| pip-audit | Known vulnerabilities in the locked Python dependencies: the server workspace `uv.lock` and the `contractum` package's `clients/python/uv.lock` with all its optional extras, each audited separately | `security.yml`, `pip-audit` | fails on any vulnerability not in `.pip-audit-ignore` | job log |
| pnpm audit | Known vulnerabilities in the UI production dependencies | `security.yml`, `pnpm-audit` | fails on high or critical | job log |
| SonarQube Cloud | Code quality, security hotspots, coverage | `security.yml`, `sonarqube`, **only when `SONAR_ENABLED` is `true`** | the SonarQube quality gate (optional required check) | SonarQube Cloud |
| Schemathesis | Every operation of the merged OpenAPI document, fuzzed as the Global admin: server errors and response conformance | `dast-nightly.yml`, `dast` | fails on any failing check | `schemathesis.log` in the artifact |
| OWASP ZAP baseline | Passive scan of the UI | `dast-nightly.yml`, `dast` | `scripts/zap_gate.py`: any High alert not ignored | `zap-baseline.html` and `.json` in the artifact |
| OWASP ZAP API scan | Active scan of the merged OpenAPI document with the admin token | `dast-nightly.yml`, `dast` | same | `zap-api.html` and `.json` in the artifact |
| ruff `S` rules | Bandit checks on every Python file | `ci.yml`, `python-lint` | fails on any finding | job log |

Trivy misconfiguration findings are reported but not gated. Fix each one at its root; never
dismiss or ignore it.

The image builds upgrade the OS packages of each base image (`apt-get upgrade`, or `apk upgrade`
for the UI). The build cache must never supply that step, or a new Debian or Alpine security fix
would only reach the scanned images when a Dockerfile or base image changes. So the Dockerfiles
declare `ARG OS_PACKAGES_REFRESH`, and every cached build in `ci.yml`, `security.yml` and
`sdk.yml` passes the run id as its value. The release builds use no cache at all. Local builds
leave it empty and may reuse the cached step.

`infra/trivy` holds data for Trivy's misconfiguration checks, passed with `--config-data
infra/trivy`. It is configuration, not an ignore list: `ksv0125.trusted_registries` names the
registry hosts that KSV-0125 trusts, `ghcr.io`, where the release images live. The check matches
the registry host only (the first part of the image name), and the list replaces Trivy's default
one. Images without a registry host, such as `postgres:18`, are not judged by it.

### Ignore lists

Every ignore list follows one policy: **a reason for every entry**, and an expiry wherever the
format allows one. An ignore is for a false positive, or for a finding that is provably not
exploitable here, never for "fix later". Prefer fixing over ignoring.

| File | Used by | Entry format | Policy |
|------|---------|--------------|--------|
| `.trivyignore` | Trivy | `CVE-... exp:YYYY-MM-DD`, with a comment above giving the reason, the owner, the advisory link and why it is not exploitable | ships empty |
| `.pip-audit-ignore` | pip-audit | `GHSA-... exp:YYYY-MM-DD`, with the same comment block. The job fails on an entry without an expiry and on an expired entry | ships empty |
| `.gitleaks.toml` | gitleaks | One `[[allowlists]]` entry per proven test fixture or documentation sample, with a `# reason:` comment, a `description`, a path (and the line shape where the file has real code) and one rule. Never a secret value | fake values only. A real secret is rotated, never allowlisted |
| `.zap/rules.tsv` | ZAP and `scripts/zap_gate.py` | `<plugin id> <TAB> IGNORE <TAB> (<reason>)` for a whole alert id, or `<plugin id> <TAB> OUTOFSCOPE <TAB> <URL regex>` per URL. A `# reason:` comment covers the OUTOFSCOPE rows after it in the paragraph, and a `# params: a, b` comment directly above a row lists the parameter names ZAP reports. `zap_gate.py` exits 2 on a row without a reason | false positives only, narrowed to the proven URLs and parameters |

`scripts/zap_gate.py` is the authoritative decision: ZAP's JSON report keeps every alert, so the
gate re-applies the rows per instance (plugin, URL and parameter), and one instance outside them
fails the run. A real finding stays visible until it is fixed, or the maintainer agrees on a
decision for it and the [ASVS review](../admin/security/asvs-l2.md) records the gap.

### Upgrading the pins

| Pin | Where | How to upgrade |
|-----|-------|----------------|
| Trivy | `TRIVY_VERSION`, `TRIVY_SHA256` in `security.yml` | Take both from the release's `trivy_<version>_checksums.txt` (the `Linux-64bit.tar.gz` line) and change them together. Never use 0.69.4, 0.69.5 or 0.69.6, the builds compromised in the March 2026 supply-chain incident |
| gitleaks | `GITLEAKS_VERSION`, `GITLEAKS_SHA256` in `security.yml` | Take both from the release's `gitleaks_<version>_checksums.txt` (the `linux_x64.tar.gz` line). Re-run the full-history scan locally: new default rules can raise new findings |
| pip-audit | `PIP_AUDIT_VERSION` in `security.yml` | The latest release on PyPI. It runs through `uvx`, outside the workspace lock |
| ZAP image | `ZAP_IMAGE` in `scripts/zap-scan.sh` | `docker buildx imagetools inspect ghcr.io/zaproxy/zaproxy:stable`, copy the top-level digest, then run the scan locally and review the new alerts |
| lychee | `LYCHEE_VERSION`, `LYCHEE_SHA256` in `docs.yml` and `docs-links-weekly.yml`; the image digest in the `lychee.toml` header | Take both from the `lychee-v<version>` release and keep the two workflows equal |
| markdownlint-cli2 | the image tag and digest in `docs.yml` | Pick the new tag and its index digest (`docker buildx imagetools inspect`) and change them together |
| Vale | `VALE_VERSION`, `VALE_SHA256` in `docs.yml`; `VALE_VERSION` and `VALE_IMAGE` in `scripts/docs_gate.py` | Take the SHA-256 from the release's `vale_<version>_checksums.txt` (the `Linux_64-bit.tar.gz` line) and the image's index digest (`docker buildx imagetools inspect jdkato/vale:v<version>`), and change all four together |
| Vale packages | `Packages` in `.vale.ini` | Take the new release asset URL and its digest (`gh release view <tag> --repo vale-cli/<package> --json assets`), change both together and run `python3 scripts/docs_gate.py --sync` |
| Actions | `uses:` lines | Pin the full 40-character commit SHA with the version as a comment. For an annotated tag, `gh api repos/OWNER/REPO/commits/TAG --jq .sha` |
| Schemathesis, zensical, typos | `pyproject.toml` (exact pins) | With the rest of the lock, through Dependabot or by hand |

### Running the scanners locally

Run from the repository root. Scan outputs go to `.security-reports/`, which is git-ignored: never
commit a report, and never paste a secret from one. The stack-based scans (Schemathesis, ZAP) run
**only against the compose test stack**, never against a Kubernetes deployment. The compose stack
and a Kubernetes gateway cannot hold host port 8443 at the same time.

| Tool | Command |
|------|---------|
| gitleaks (full history) | `gitleaks git --config .gitleaks.toml --redact --no-banner --log-opts="--all" --report-format sarif --report-path .security-reports/gitleaks.sarif .` |
| pip-audit | `uv export --frozen --all-packages --all-groups --no-hashes --no-emit-workspace -o .security-reports/requirements-audit.txt`, then `uvx pip-audit==<PIP_AUDIT_VERSION> -r .security-reports/requirements-audit.txt --strict --no-deps --disable-pip --desc`. Repeat for the package: `cd clients/python && uv export --frozen --all-extras --all-groups --no-hashes --no-emit-project -o ../../.security-reports/requirements-audit-cli.txt` (every optional extra, so the database drivers are audited too) and audit that file the same way |
| pnpm audit | `pnpm --dir ui audit --prod --audit-level high` |
| Trivy filesystem | Scan a clean export so `.venv` and `node_modules` are skipped: `git archive HEAD \| tar -x -C <empty dir>`, then `trivy fs --scanners vuln,secret,misconfig --config-data <dir>/infra/trivy --ignorefile .trivyignore <dir>` and the gate command from `security.yml` |
| Trivy image | `trivy image --scanners vuln,secret --ignore-unfixed contractum/<service>:dev`; for the CLI, build `docker build -t contractum-cli:scan clients/python` and scan `contractum-cli:scan` |
| CodeQL | The official CodeQL bundle: `codeql database create <db> --language=<python\|javascript-typescript> --build-mode=none --source-root <clean export>`, then `codeql database analyze <db> <language>-security-extended.qls --format=sarif-latest --output=<file>.sarif` |
| Schemathesis | `docker compose up -d --build --wait` and `bash scripts/skeleton-smoke.sh`, then `bash scripts/e2e.sh tests/e2e/test_phase7_schemathesis.py` |
| ZAP | With the same stack up: `bash scripts/zap-scan.sh .security-reports/zap` (reports and the High gate) |
| ZAP gate only | `python3 scripts/zap_gate.py .security-reports/zap/zap-baseline.json .security-reports/zap/zap-api.json --rules .zap/rules.tsv` |

Tear the stack down afterwards:
`docker compose -f compose.yaml -f compose.test.yaml --profile test down -v`.

The ZAP API scan is an active scan. It sends attack traffic carrying the admin token to the test
stack and creates and deletes data there. The scans are paced with a ZAP rate limit rule below the
gateway's limits, so every probe reaches a service: a probe answered 429 tests nothing, and a 429
on one probe of a pair makes the boolean SQL injection rule (40018) report a false High. The API
scan runs in two passes over a split copy of the merged OpenAPI document: every route outside
`/api/v1/identity/auth/` at 40 requests per second (`ZAP_REQUESTS_PER_SECOND`, limit 50), then the
credential routes at 4 per second (`ZAP_AUTH_REQUESTS_PER_SECOND`, limit 5), each with its own
access token. The active scan is capped below
the 15 minute lifetime of the access token. ZAP runs last on purpose, because the scan feeds the
login throttle.

## The docs gate

`scripts/docs_gate.py` makes "the docs change with the code" a check instead of a habit. It runs in
two git hooks, in the `docs-gate` job of `docs.yml` and in `tests/repo`. It needs only `python3`
and git, plus Vale for the prose check.

It checks three things:

- **No stale release claims.** Once a `v*` tag exists, no doc may contain a phrase such as
  `no release has been published` or `in a future release`. The phrases are the `tokens:` list in
  `.vale/styles/Contractum/StaleRelease.yml`, which Vale reads too. The check scans every doc on
  every pull request, so a release makes an untouched page fail as well.
- **Docs impact.** A change to a documented surface must also change a doc under `docs/`, a
  `README.md` or `mkdocs.yml`. Surfaces are API routes, settings, roles, problems, the SDK and CLI,
  UI screens, the Helm chart, the release workflow, the local stack, the gateway and the gate
  itself. The list is `SURFACES` in the script; the failure names the pages that usually need a
  word. Tests
  and changes that only move version pins (action SHAs, image tags and digests) do not count.
- **Vale on the changed docs.** An error anywhere in a changed doc blocks: a stale release claim,
  an internal planning id or the old product name. Warnings are printed only for the lines the
  change adds or edits, and never block.

"Docs" here means every page under `docs/` and every `README.md`. Agent notes (`.claude/`,
`CLAUDE.md` files) are not checked.

**Turn on the hooks** once per clone:

```bash
sh scripts/setup-hooks.sh
```

It sets `git config core.hooksPath .githooks` and downloads the Vale packages pinned in
`.vale.ini`, checking each SHA-256. The pre-commit hook checks the staged docs, and the commit-msg
hook checks docs impact. CI runs the same checks for a clone without hooks.

**Vale** must be version 3.29.0. One way is the release binary as `vale` on your `PATH`: download
it from the [Vale 3.29.0 release](https://github.com/vale-cli/vale/releases/tag/v3.29.0) and check
it against `vale_3.29.0_checksums.txt`. The other is a running Docker: the gate then runs the
official image, pinned by digest. Without either, a commit that stages a doc stops with the setup steps (exit 2).
Commits that stage no doc do not need Vale.

**When a change has no docs impact**, say so in the last paragraph of the commit message, with a
real reason:

```text
Docs-Impact: none — internal refactor of the retention job, no behaviour change
```

- In a pull request, put that line at the end of the description: the check re-runs when the
  description is edited, and the squash commit on `main` keeps it.
- An en dash, a hyphen or `--` after `none` works too. The reason needs at least 10 characters.
- "n/a", "later", "TBD", "docs in a follow-up" and similar are refused: docs that are due belong in
  the change.
- The line only skips the docs-impact check. Stale claims and Vale errors still block.

Never bypass the hooks with `--no-verify`, and never shorten the phrase list or the surface list to
make a change pass. A Vale error on a correct term is fixed by adding the term to
`.vale/styles/config/vocabularies/Contractum/accept.txt`.

Exit codes: 0 pass, 1 a finding, 2 a setup problem (no git, no Vale, packages not synced).

## Docs checks locally

The same checks as `docs.yml`, from the repository root:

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
| Site build | `uv run --group docs zensical build --strict`, or `uv run --group docs zensical serve` to preview |

Use `uv run --group docs ...` locally. `uv sync --only-group docs` would remove the development
packages from your environment.

## SonarQube Cloud activation

The `sonarqube` job and `sonar-project.properties` are prepared and inactive. After buying
SonarQube Cloud:

1. Create the organization on <https://sonarcloud.io> by importing the GitHub organization or
   account that owns the repository.
2. Create the project from the repository, choose **GitHub Actions** as the analysis method and
   turn **Automatic Analysis off** (the job already scans, and both together are rejected).
3. Generate a token (My Account, Security) and add it as the repository secret `SONAR_TOKEN`
   (Settings, Secrets and variables, Actions, Secrets).
4. Add the repository variables `SONAR_ORGANIZATION` (the organization key) and
   `SONAR_PROJECT_KEY` (the project key) on the same page, under Variables.
5. Set the repository variable `SONAR_ENABLED` to `true`. The job then runs on pull requests (not
   from forks), on `main` and nightly. Check the first run: the coverage paths in
   `sonar-project.properties` must resolve to source files, or the coverage column stays empty.
6. Optionally add the SonarQube quality gate as a required status check in the `main` ruleset.

The job reads `SONAR_TOKEN` and nothing else. Until step 5, it is skipped on every run.

### Coverage reports for SonarQube

The job produces three coverage reports before the scan, and a local scan needs the same files
first. None of them is committed.

- **Server (Python):** unit plus integration tests under coverage, from the repository root. The
  integration tests need a Docker daemon for testcontainers.

  ```sh
  uv run pytest -m "unit and not timing and not performance" --cov --cov-report=
  uv run pytest -m "integration and not timing and not performance" --cov --cov-append --cov-report=
  uv run coverage xml -o coverage.xml
  ```

  This is the release coverage. The unit run alone leaves routes, units of work and repositories
  (exercised by the integration tests) uncovered. `timing` tests assert CPU or wall-clock budgets
  and run untraced, as in the full gate. Two autouse fixtures in the root `conftest.py` keep the
  pytest process's heap out of the measurements. After every test, `_release_library_caches`
  empties the FastAPI and SQLAlchemy caches that would otherwise keep that test's apps, engines
  and compiled statements alive: about 14,000 objects for each test that starts the services. The
  process then held 3.7 million objects halfway through the integration run, and a full garbage
  collection of them took up to 3.7 s on a GitHub runner, longer than contracts' 3 s deadline for
  a call to validation.
  Before every `timing` test, `_timing_test_gc_isolation` collects the earlier tests' garbage and
  freezes the survivors out of the garbage collector. The integration test
  `contracts/tests/integration/test_session_heap.py` fails when a closed stack still leaves an
  engine or a dialect alive. `[tool.coverage.run]` in `pyproject.toml` names the packages and sets
  `relative_files = true`, so the XML holds paths such as `identity/src/dc_identity/app.py` that
  resolve from the scanner's base directory.
- **SDK (Python):** with the compose test stack up and smoke-tested,
  `bash clients/python/scripts/combined_coverage.sh --require-integration` writes
  `clients/python/coverage.xml` (unit, integration and live tests, combined). It installs every
  optional extra first, and the live tests start their own database containers, so Docker must be
  running. On Linux, install the mssql-python libraries first (see
  [SDK database extras](#sdk-database-extras)). Without the stack or Docker the flag stops the script with exit 2. Without the flag, the
  script measures what it can and labels the figure, for example `unit+live`.
- **UI:** `pnpm --dir ui exec vitest run --coverage`. `ui/vitest.config.ts` adds an `lcovonly`
  reporter with the repository root as `projectRoot`, so `ui/coverage/lcov.info` names files as
  `ui/src/...`. In a container, mount the whole repository (not only `ui/`), or the paths are
  written relative to the container root. With the repository mounted, keep the pnpm store out of
  the checkout (`pnpm install --store-dir <path inside the node_modules volume>`), or pnpm creates
  `.pnpm-store/` at the repository root.

The project's quality gate "Contractum release" fails below 98 percent overall coverage.

## Security standard and reports

- The [OWASP ASVS 5.0 Level 2 review](../admin/security/asvs-l2.md) lists every level 1 and 2
  requirement with a status and evidence.
- The raw scan outputs of a run stay in the git-ignored `.security-reports/` and are never
  committed.
