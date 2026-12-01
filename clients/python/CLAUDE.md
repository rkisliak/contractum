# clients/python (contractum SDK and CLI)

The read-only data-engineer client for Contractum: a Python library and a `contractum` command
line that fetch published contracts, pin and cache them, and test local data against them.

It is **not** a member of the server uv workspace. It has its own `pyproject.toml` and `uv.lock`;
run every command from `clients/python`. The root `pyproject.toml` excludes `clients/*` from the
workspace and root ruff, so the server gates (lock, lint, coverage) never see these files.

## What this module owns

- The `contractum` distribution (`src/contractum/`): the closed error taxonomy (`errors.py`), the
  lazy click CLI (`cli/`), the HTTP transport, auth and token handling, the profile/config store,
  lock and cache, the fetch client, and the local test engine, source readers and report writers.
- `src/contractum/_generated/`: vendored output of the API client generator.
- Its own tests (`tests/unit`, `tests/integration`, `tests/live`), its own CI
  (`.github/workflows/sdk.yml`) and its own coverage figure.

## What it must never import

- No server code: `dc_core`, `dc_auth`, `dc_odcs`, `dc_rules`, `dc_identity`, `dc_contracts`,
  `dc_validation`, `dc_audit`, `dc_mail`, nor `fastapi`, `sqlalchemy`, `alembic`. Enforced by
  import-linter with a planted-violation test.
- The engine and report modules stay free of `click`, `rich` and any network code; only the CLI
  layer touches click and rich, only the transport and auth layer touches the network.
- `_generated/` is imported only by `_api.py`.
- Database drivers (`psycopg`, `mssql_python`, `snowflake`, `databricks`, `pyspark`, `azure`) and
  `sqlglot` are optional extras, imported lazily: `import contractum`, `contractum.cli` and
  `contractum.sources` load none of them (`tests/unit/test_live_imports.py`). Each driver is
  imported only by its own adapter module under `contractum.sources.live` (import-linter
  "database drivers only in their adapter"; add the driver and its `ignore_imports` line with
  each new adapter). `contractum.sources.live` stays free of click, rich, httpx and the CLI,
  transport and auth layers; engine, odcs and report import neither it nor any driver.
- Only `sources/live/gate.py` executes a statement (`execute_readonly`, fixed templates checked
  with sqlglot before sending). No other module calls `execute` on a driver
  (`tests/unit/test_execute_choke_point.py`); a new adapter adds its templates to the gate.
- `contractum catalog export` (`cli/catalog.py` over `sources/live/catalog.py`) reads column
  names, types, nullability and comments through each adapter's `*.catalog` template and writes
  only a local `contractum-catalog` v1 file: no row read, no request to Contractum, and no host,
  user, database or value field in the file (`tests/unit/sources/live/test_catalog.py`).

## Rules

- Licence: Apache-2.0 (`LICENSE` is the unmodified official text, the copyright line is in
  `NOTICE`). Never copy the repository's noncommercial server licence into this package.
- Dependencies use version ranges, never exact pins. `ruff` is the one dev exception and
  stays pinned so formatting is stable.
- Read-only towards Contractum: GET (and HEAD) only, no POST at all. Enforced in `_transport.py`
  and by tests (`tests/unit/test_write_fence_cli.py` asserts zero POSTs across every command).
- Sign-in is a token only: `contractum login --token -` (or a hidden prompt on a terminal)
  verifies the token with `GET /api/v1/identity/me` and stores it; `CONTRACTUM_TOKEN` is used as
  is. No password, browser, device-code or client-credentials sign-in, no Entra public client.
- `_generated/` is vendored generator output pinned to openapi-python-client 0.30.0. Its
  `httpx2` references are rewritten to `httpx` by the generator script (the SDK keeps one HTTP
  stack). Never edit it by hand; regenerate it and commit the result.
- Secrets are never printed, logged or written into reports. Token examples use only the shape
  `dcp_<public_id>_<secret>`, never a value. Tests use the canary token and `assert_no_secret`.
- Exit codes are 0 (success), 1 (data does not match the contract) and 2 (usage or internal
  error, every `ContractumError`). Unexpected exceptions exit 2 and print only the type name.
- Python 3.11 floor: stdlib `tomllib`, `datetime.UTC` and `typing.Self` are fine; nothing
  newer than 3.11 (no `type` statements, no PEP 695 generics). CI runs 3.11 to 3.14, plus Windows,
  macOS, lowest-direct dependencies on 3.11 and the newest allowed releases on 3.14.
- Coverage floor is 98 percent, measured on the unit, integration and live runs combined:
  `scripts/combined_coverage.sh` labels its figure `unit+integration+live` (or `unit+integration`,
  `unit+live`, `unit only` when the stack or Docker is missing; `--require-integration` refuses
  to measure without both). The unit-only CI job is an extra next to it; never present a
  unit-only figure as the SDK figure.
- Tests are marked by directory in `tests/conftest.py`: `tests/unit` is `unit` (no network, no
  server), `tests/integration` is `integration` (needs the stack) and `tests/live` is `live`
  (starts its own database containers; the fixtures are in `tests/live/conftest.py`).
- Live tests skip without Docker unless `CONTRACTUM_REQUIRE_DOCKER=1`, which fails them instead.
  Tests get a driver with `support.drivers.require_driver(module)`: a skip without the extra, a
  failure when `CONTRACTUM_REQUIRE_ALL_EXTRAS=1` (the coverage script sets it after installing
  every extra). A live fixture touches only the containers it starts.

## Key files and entry points

- `pyproject.toml`: ranges, extras (`pandas`, `polars`, `delta`, `sql`, `all`, and the database
  extras `postgres`, `databricks`, `snowflake`, `sqlserver` and `live`, which stay out of `all`),
  ruff, mypy strict, pytest markers, coverage and import-linter config.
- `src/contractum/cli/__init__.py`: `LazyGroup`, the `COMMANDS` map (add a command by creating the
  module it names) and the `main()` exit-code wrapper.
- `src/contractum/errors.py`: the closed `ContractumError` hierarchy.
- `src/contractum/terms.py`: glossary bindings and meanings. Its own binding-path regex (no
  `dc_*`), checked against `tests/fixtures/term_bindings.golden.json`, a byte copy of the server
  corpus (`tests/repo/test_term_binding_corpus_sync.py`). It reads only the term id and major of a
  binding URL and calls the configured base through `_api` (`get_version_meanings`,
  `get_term_version`), never the host in the URL. A failed or refused lookup is an unavailable
  `ColumnMeaning`, never an exception or a verdict change.
- `src/contractum/lock.py`: `LockEntry.terms` (`LockTerm`: term id, major, resolved version) is
  left out while empty; `render_lock` writes `lock_version` 2 only when an entry has terms, so an
  unbound lock keeps its bytes. `load_lock` reads 1 and 2. `pull` caches the meanings answer next
  to the cached contract bytes (`Cache.put_meanings`); `pull.locked_meanings` reads it back.
- `src/contractum/report/model.py`: `Report.schema_version` is "2" (added `meanings`);
  `report.schema.json` is regenerated with `python -m contractum.report.json_out --write-schema`.
- `tests/conftest.py`: canary token, `assert_no_secret`, path-based markers, isolated
  config/data/cache environment.
- `../../.github/workflows/sdk.yml`: SDK CI, aggregated by the `sdk-ok` check.
- `scripts/build_release.sh`: builds and checks the wheel and sdist for a given PEP 440 version
  (sets it with `uv version`, never committed; the committed version is the placeholder
  `0.0.0.dev0`). The `sdk-package` job of `sdk.yml` dry-runs it with `0.0.0rc1` on pull requests
  and builds and smoke-tests the CLI image; nothing is published from there.
- `../../.github/workflows/release.yml`: the only release path. The platform release builds the
  wheel and sdist with the platform version (jobs `sdk` and `cli-image`), attests them, attaches
  them to the GitHub Release `vX.Y.Z[-rc.N]` and pushes `ghcr.io/<owner>/contractum-cli:<version>`
  (`latest` only for a stable release). No package index.

## Module skills

- `.claude/skills/add-check/SKILL.md`: teach the test engine a new ODCS check (a `CheckSpec` in
  `engine/checks.py`, planned in `engine/plan.py`, plus a kernel in `engine/kernels.py`, or a `Skipped` reason; never report an
  unevaluated rule as passed).
- `.claude/skills/regenerate-client/SKILL.md`: regenerate the vendored API client after an API change
  (`openapi/operations.txt`, `scripts/generate_client.py`, the fence test; never edit `_generated/`).

## Commands

Run from `clients/python`:

```bash
uv sync --all-extras                                   # install with the lock
uv run pytest -m unit -q                               # unit tests
bash scripts/combined_coverage.sh                      # coverage, labelled unit+integration+live
CONTRACTUM_REQUIRE_DOCKER=1 uv run pytest -m live -q   # live database tests (needs Docker)
CONTRACTUM_REQUIRE_DOCKER=1 CONTRACTUM_REQUIRE_ALL_EXTRAS=1 uv run pytest -m live -q  # fail, not skip
uv run pytest -m unit -q tests/unit/test_live_docs.py  # live-source docs equal the code
```

On macOS the SQL Server driver needs Homebrew's OpenSSL 3, and `uv run` drops
`DYLD_LIBRARY_PATH`, so run the SQL Server live tests with the venv's Python:

```bash
DYLD_LIBRARY_PATH="$(brew --prefix openssl@3)/lib" CONTRACTUM_REQUIRE_DOCKER=1 \
  .venv/bin/python -m pytest -m live -q tests/live/test_sqlserver.py
```

Snowflake and Databricks have no live container: their tests run against faithful fakes of the
official drivers (`tests/support/live_snowflake.py`, `tests/support/live_databricks.py`) in the
unit suite.

```bash
bash scripts/check_extras.sh                           # every database extra installs from wheels
uv run lint-imports --config pyproject.toml            # import fences (server code, layers, drivers)
uv run mypy                                            # strict typing
uv run ruff check . && uv run ruff format --check .    # lint and format
```
