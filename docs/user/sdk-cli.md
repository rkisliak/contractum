# Contractum SDK and CLI for data engineers

This guide is for data engineers and pipeline owners who fetch published Contractum contracts and
test their own data against them. It covers the command line, Python, pytest and CI. The client is
read-only: it never writes to Contractum. The SDK and CLI read glossary terms only to show what
each bound column means (see [Column meanings](#column-meanings)). To browse the glossary, use the
[web UI](ui-guide.md#glossary) or the [glossary API](api-guide.md#use-the-business-glossary).

The package is `contractum`, licensed under the Apache License 2.0 (see `clients/python/LICENSE`).
The Contractum server keeps its own license. For every command and option, see the generated
[CLI reference](reference/cli.md). For every public Python name, see the
[SDK API reference](reference/sdk-api.md).

## Install

You need Python 3.11 or newer. `contractum` is not on a package index: every Contractum release
attaches it to its entry on the GitHub Releases page. The examples on this page pin release
`v1.5.0`. Testing a live database table needs release `v1.4.0` or later, and column
meanings and `catalog export` need `v1.5.0`. To pick a release, see
[Contractum releases on GitHub](https://github.com/rkisliak/contractum/releases).

Set the wheel URL once. The version in the URL is the pin:

```bash
WHEEL=https://github.com/rkisliak/contractum/releases/download/v1.5.0/contractum-1.5.0-py3-none-any.whl
```

Then install it with the tool you use, and check the version:

```bash
uv tool install "$WHEEL"                  # a global command
pip install "$WHEEL"                      # into the active environment
pipx install "$WHEEL"                     # a global command, with pipx
uvx --from "$WHEEL" contractum --help     # run once, nothing installed
uv add "contractum @ $WHEEL"              # as a library in a project
contractum --version
```

`contractum --version` prints the client version on its first line, such as `contractum 1.5.0`.
When a server is configured (a profile, `--url` or `CONTRACTUM_URL`), a second line shows the
server's version, such as `server: 1.5.0`. The client reads it from the public
`GET /api/v1/identity/version` and waits at most 3 seconds. A server that does not answer shows
`server: unavailable`, and the command still exits 0. The client and the server are released
together with one version, so a client from release `v1.5.0` matches a server that runs `1.5.0`.

### Check the download

To verify the files before you install them, download the wheel and `SHA256SUMS` from the same
release and compare them. With the GitHub CLI on Linux:

```bash
gh release download v1.5.0 --pattern '*.whl' --pattern SHA256SUMS --repo rkisliak/contractum
sha256sum -c SHA256SUMS --ignore-missing
uv tool install ./contractum-1.5.0-py3-none-any.whl
```

On macOS, run `shasum -a 256 -c SHA256SUMS --ignore-missing` in place of the `sha256sum` line.

- Without the GitHub CLI, `curl -fsSLO "$WHEEL"` and
  `curl -fsSLO https://github.com/rkisliak/contractum/releases/download/v1.5.0/SHA256SUMS` fetch
  the same two files.
- Every release also carries GitHub artifact attestations. This command proves that the
  repository's release workflow built the file:

  ```bash
  gh attestation verify contractum-1.5.0-py3-none-any.whl -R rkisliak/contractum
  ```

### Add an extra

Features that need a third-party package are extras. Install an extra from the same wheel URL:

```bash
uv tool install "contractum[delta] @ $WHEEL"
```

Contractum is not on PyPI, so never install an extra by its name alone. Without the extra, the
feature stops with an error that names the extra and shows how to reinstall from the release wheel.

| Extra | Adds |
|-------|------|
| `pandas` | testing pandas DataFrames |
| `polars` | testing polars DataFrames |
| `delta` | testing Delta Lake tables |
| `sql` | schema-only checks of SQL DDL files |
| `all` | `pandas`, `polars`, `delta` and `sql` |
| `postgres` | testing a live PostgreSQL table, see [Test a live table](live-sources.md#postgresql) (not part of `all`) |
| `sqlserver` | testing a live SQL Server, Azure SQL or Fabric table, see [Test a live table](live-sources.md#sql-server-azure-sql-and-fabric) (not part of `all`) |
| `snowflake` | testing a live Snowflake table, see [Test a live table](live-sources.md#snowflake) (not part of `all`) |
| `databricks` | testing a live Databricks table, see [Test a live table](live-sources.md#databricks) (not part of `all`) |
| `live` | `postgres`, `sqlserver`, `snowflake` and `databricks` |

The database extras (`postgres` to `live`) are in release `v1.4.0` and later.
[Install a database extra](live-sources.md#install-a-database-extra) shows how to install one.

### Run the CLI image

Every release also pushes a hardened image of the CLI to `ghcr.io/rkisliak/contractum-cli`. It
runs as a non-root user, with `contractum` as the entry point and `/work` as the working directory:

```bash
docker run --rm ghcr.io/rkisliak/contractum-cli:1.5.0 --version
docker run --rm -v "$PWD:/work:ro" ghcr.io/rkisliak/contractum-cli:1.5.0 test data/orders.parquet --contract payments.orders --frozen --offline
```

- The tag is the platform version, such as `1.5.0`, or `1.5.0-rc.1` for a release candidate. A
  stable release also moves `latest`. Pin a version in pipelines.
- The image carries the `delta` and `sql` extras. It has no pandas, polars or database driver.
- The image holds no credential. Pass `CONTRACTUM_URL` and `CONTRACTUM_TOKEN` when you run it,
  unless the run is `--offline`.
- If the image is not public, run `docker login ghcr.io` first.

### Release files and versions

Next to the Helm chart of the Contractum server, each release `vX.Y.Z` attaches these files:

- the wheel, such as `contractum-1.5.0-py3-none-any.whl`
- the source archive, such as `contractum-1.5.0.tar.gz`
- `SHA256SUMS`, with the checksum of each attached file

The package version is the platform version in PEP 440 form. Release `v1.5.0` carries
`contractum-1.5.0-py3-none-any.whl`. The release candidate `v1.5.0-rc.1` carries
`contractum-1.5.0rc1-py3-none-any.whl`.

### Install from a checkout

To try a change that is not in a release, install from a clone of the repository. The client then
reports the placeholder version `0.0.0.dev0`:

```bash
uv tool install ./clients/python
```

To build the CLI image from a clone, run `docker build -t contractum:test clients/python`.

## Sign in

Store a token once per machine. Point the client at your server, then pass the token on stdin:

```bash
contractum config set url https://contractum.example.com
printf '%s' "$TOKEN" | contractum login --token -
contractum whoami          # who the token belongs to, never the token itself
contractum logout          # forget the stored token of this profile
```

Pipelines do not run `contractum login`: they set `CONTRACTUM_URL` and `CONTRACTUM_TOKEN`
instead. Any token from the following table works in `CONTRACTUM_TOKEN`. A pipeline usually
uses a service-account key or an Entra service principal token. The CLI and the library sign in
with a token only. They have no password, browser or device code sign-in.

| Who | Token |
|-----|-------|
| Local user | A personal access token (`dcp_<public_id>_<secret>`). Create it in the web UI under the account menu (your initials) > Access tokens. A read-only token is enough. |
| Entra user | The same: a personal access token from the account menu (your initials) > Access tokens. |
| Local service account | Its service-account key (`dcp_<public_id>_<secret>`), from an administrator. |
| Entra service principal | Its own Entra access token for the Contractum API app, in `CONTRACTUM_TOKEN`. Or a local service account key. |

- On a terminal, `contractum login` with no option asks for the token without echo. Without a
  terminal, it stops and tells you to use `--token -` or `CONTRACTUM_TOKEN`.
- `login` checks the token with the server (`GET /api/v1/identity/me`) before it stores it.
- `logout` only forgets the stored token and makes no network call. The token stays valid until
  it expires or is revoked. Revoke a personal access token in the web UI.
- The client never takes a token as a command-line argument, where it would land in shell
  history and process lists. `--token` takes only `-` and reads stdin.
- Token examples in this guide are placeholders of the form `dcp_<public_id>_<secret>`.

### Sign in from GitHub Actions as an Entra service principal

Use this when a GitHub Actions job runs as an Entra service principal. An administrator must
register the service principal in Contractum first (see the admission section of
[Entra setup](../admin/entra-setup.md)). Sign in with `azure/login` and workload identity
federation, then fetch an access token for the Contractum API app in the same job:

```yaml
permissions:
  id-token: write
  contents: read
steps:
  - uses: azure/login@v3
    with:
      client-id: ${{ vars.AZURE_CLIENT_ID }}
      tenant-id: ${{ vars.AZURE_TENANT_ID }}
      allow-no-subscriptions: true
  - name: Test data against the contract
    env:
      CONTRACTUM_URL: https://contractum.example.com
    run: |
      CONTRACTUM_TOKEN=$(az account get-access-token --scope api://<api-app-id>/.default --query accessToken -o tsv)
      export CONTRACTUM_TOKEN
      contractum test data/orders.parquet --contract payments.orders
```

The token does not refresh. It lasts about 60 to 90 minutes, so fetch it in the job that uses
it.

### Where the token is kept

- `contractum login` stores the token in the OS keyring when one is usable. Otherwise it writes
  a credentials file with mode `0600` in the data directory.
- `CONTRACTUM_KEYRING=0` forces the file. `CONTRACTUM_KEYRING=1` requires the keyring and stops
  with an error when no keyring is available.
- The client sends a stored token only to the server you signed in to.
- `CONTRACTUM_TOKEN` comes first. The client uses the stored token only when that variable is
  not set.

## Configure

Keep connection settings in named profiles in one TOML file. Credentials never go into it:

```bash
contractum config set url https://contractum.example.com
contractum config set ca_bundle /etc/ssl/company-ca.pem
contractum --profile prod config set url https://contractum.example.com
contractum config use prod       # make prod the default profile
contractum config list
contractum config get url
contractum config unset ca_bundle
contractum config path           # where the profiles file is
```

A profile takes the keys `url`, `ca_bundle` and `allow_insecure_http`. The same file can also
hold saved database connections for live tables; see
[Test a live table](live-sources.md#connect-with-a-url-or-a-saved-profile).

A server behind a private certificate authority (CA) needs the CA file once. Set it with
`contractum config set ca_bundle /etc/ssl/company-ca.pem`, with `--ca-bundle` or with
`CONTRACTUM_CA_BUNDLE` in a pipeline. The file replaces the system's trusted certificates for
the Contractum server, so it must hold every CA that the server's certificate needs. Live
database connections have their own TLS settings, described per database in
[Test a live table](live-sources.md).

### Settings and environment variables

A flag wins over an environment variable, and an environment variable wins over the profile.

| Setting | Flag | Environment variable |
|---------|------|----------------------|
| Profile | `--profile NAME` | `CONTRACTUM_PROFILE` |
| API base URL | `--url URL` | `CONTRACTUM_URL` |
| CA certificates (PEM) | `--ca-bundle FILE` | `CONTRACTUM_CA_BUNDLE`, or `SSL_CERT_FILE` |
| Plain http (local development only) | `--allow-insecure-http` | `CONTRACTUM_ALLOW_INSECURE_HTTP` |
| Token | `login --token -` | `CONTRACTUM_TOKEN` |

| Other variable | What it does |
|----------------|--------------|
| `CONTRACTUM_CONFIG` | the path of the profiles file |
| `CONTRACTUM_DATA_DIR` | the directory of the credentials file |
| `CONTRACTUM_CACHE_DIR` | the directory of the contract cache |
| `CONTRACTUM_FROZEN=1` | pytest plugin only: reads the pinned versions from the lock, see [Use the pytest plugin](#use-the-pytest-plugin) |
| `CONTRACTUM_DEBUG=1` | prints a traceback on an unexpected error |

Global flags go before the command: `--no-color` and `-q` or `--quiet` (only results and
errors).

## Find contracts

List the contracts you can read, their versions and their content:

```bash
contractum list                          # contracts you can read
contractum list orders --domain payments --status active --tag pii
contractum list --folder acme/payments --all --json
contractum versions payments.orders      # Latest, Preview, older; deprecation and sunset
contractum show payments.orders          # the stored bytes of the latest version
contractum show payments.orders@1.4.0 --format yaml
contractum show payments.orders --metadata
contractum show payments.orders --report # the stored publish report
contractum show payments.orders --version preview -o orders-preview.yaml
```

The Preview is the upcoming version of a contract, before it becomes Latest. You can
fetch and test it like any other version (see [Preview and compare](#preview-and-compare)).

### Contract references

Wherever a command names a contract, it takes this form:

```text
[FOLDER-PATH:]ODCS-ID-OR-UUID[@latest|@preview|@X.Y.Z]
```

- `payments.orders` is an ODCS id.
- `acme/payments:payments.orders` adds a folder path, to tell apart contracts that share an
  ODCS id.
- A contract UUID works in place of the ODCS id.
- The version suffix is `@latest` (the default), `@preview` or an exact SemVer such as `@1.4.0`.

An ambiguous reference stops with exit code 2 and lists the candidates. Add the folder path.

## Pull and lock

Pin the contracts your repository depends on. `pull` writes the contract files and
`contractum.lock`, which records the version and the content hash of every pulled contract.
Commit both, with the `.gitattributes` lines that `pull` adds (see
[Line endings on Windows](#line-endings-on-windows)):

```bash
contractum pull payments.orders@1.4.0 payments.customers@latest
contractum pull                        # resolve the lock's own references again
contractum pull --dir contracts --lock contractum.lock payments.orders
contractum pull --frozen               # only the pinned versions; fail on any drift
contractum pull --offline              # only lock, files and cache; no URL, no network
contractum pull --fail-on-deprecated --sunset-within 30 payments.orders
```

- The files go to `contracts/` and the lock to `contractum.lock`. Change them with `--dir` and
  `--lock`.
- `--frozen` never resolves `latest` or `preview`. It reads the versions the lock pins, and it
  fails when the server's content hash or the file on disk differs from the lock. It still asks
  the server, so it needs a URL and a token. Use it for reproducible CI.
- `--offline` needs neither a URL nor a credential. It reads the lock, the pulled files and the
  cache, and verifies each hash.
- A deprecated version warns. `--fail-on-deprecated` and `--sunset-within DAYS` turn that into
  exit code 1, after the files and the lock are written.
- `--json` prints a JSON summary.
- When a pulled version binds columns to glossary terms, its lock entry gets a `terms` list. Each
  item names a term id, the major and the exact term version the binding resolved to at publish.
  Such a lock has `lock_version` 2. A lock with no bound contract keeps `lock_version` 1 and the
  same bytes as before. The client reads both.

Every fetched document is cached, so repeated runs and `--offline` runs need no network. The
cache lives in the user cache directory (`contractum`), or in `CONTRACTUM_CACHE_DIR`. You can
delete it safely. `pull` also caches the meanings of each bound version there, so a later
`--frozen` or `--offline` test shows them without a network call.

### Line endings on Windows

The lock hashes the exact bytes of each pulled file. Git for Windows converts line endings on
checkout by default (`core.autocrlf=true`). The files would then no longer match the lock, and
`--frozen` or `--offline` would stop with `does not match the lock`. To prevent this, `pull` also
writes `.gitattributes` lines that turn off the line-ending conversion for those files. Commit
them with the contracts:

- `contracts/.gitattributes` gets `* -text`, which covers every file in the contracts folder.
  When that folder is not a subfolder of the lock's folder, or is a repository root, it gets one
  line per pulled file instead (`/<file> -text`).
- The `.gitattributes` next to the lock gets `/contractum.lock -text` (the lock's own name). A
  lock name with spaces or other special characters gets a warning instead, and you add the line
  yourself.

`pull` only adds missing lines: your own lines stay as they are, in their order. It writes
`-text` and not `eol=lf`, because `eol=lf` would let Git change a CRLF in the server's own bytes.
`--frozen` and `--offline` never touch `.gitattributes`.

To opt out, pass `--no-gitattributes`, set `CONTRACTUM_GITATTRIBUTES=0` or call
`pull(..., gitattributes=False)` from Python. Then keep the bytes exact yourself, with the same
lines.

Every other text file that `contractum` writes uses LF on every operating system. That covers
the lock, `.gitattributes`, the JSON, JUnit and Markdown reports, `show -o` output in `yaml` or
`json` and the profiles file. Pulled contract files and `show -o` in the `original` format keep
the server's exact bytes.

## Test data

Test a local file against a published contract:

```bash
contractum test data/orders.parquet --contract payments.orders
contractum test data/orders.csv --contract payments.orders@1.4.0 --object orders
contractum test data/orders.parquet --contract-file contracts/orders.yaml   # no server needed
contractum test data/orders.parquet --contract payments.orders --frozen
contractum test warehouse/orders_delta --contract payments.orders --format delta
contractum test schema/orders.sql --contract payments.orders --dialect snowflake
contractum test data/orders.parquet --contract payments.orders --schema-only
contractum test --source postgresql://analyst@db.example.com:5432/shop --contract payments.orders
```

**What you can test:**

- A file: `parquet`, `csv`, `tsv`, `json` or `ndjson`. The suffix decides, or `--format`.
- A Delta table directory (`delta`, extra `delta`).
- A SQL `CREATE TABLE` file (`ddl`, extra `sql`). `--dialect` names the SQL dialect. The client
  never runs a DDL file: it reads only its column names, types and NOT NULL markers.
- From Python, also pandas, polars and Arrow objects.
- A live PostgreSQL, SQL Server, Snowflake or Databricks table, with `--source` in place of
  `DATA`. Live tables need release `v1.4.0` or later and the extra `postgres`, `sqlserver`,
  `snowflake` or `databricks` (see [Test a live table](live-sources.md)). Give `DATA` or
  `--source`, never both.

**Which contract:** `--contract REF` fetches the contract, or reads the lock with `--frozen` or
`--offline`. `--contract-file FILE` reads a local ODCS file instead. `--version VERSION`
overrides the version in `--contract`. A contract with more than one schema object needs
`--object NAME`.

Before the first live test, check that the database answers, accepts the sign-in and lets you
read the table structure:

```bash
contractum source test postgresql://analyst@db.example.com:5432/shop --table public.orders
```

It prints one line per step (`connect`, `sign-in`, `structure`), each `ok`, `failed` or
`not run`, and reads no table row. It exits 0 when every step passed and 2 when one failed. See
[Check the connection](live-sources.md#check-the-connection).

### Common test options

All options of `contractum test` are in the [CLI reference](reference/cli.md#contractum-test).
These change the result most often:

| Option | Meaning |
|--------|---------|
| `--schema-only` | check column names and types only, without reading rows |
| `--extra allow\|warn\|fail` | what to do with columns the contract does not list (default `warn`) |
| `--ignore-case` | match column names without regard to case |
| `--strict-types` | require float or decimal columns for number, and fail (not warn) on values outside a format width |
| `--sample N\|FRACTION` | test N random rows, or a fraction of them; `--seed` makes it repeatable (not for a live source) |
| `--limit N` | test only the first N rows (a live table: 10,000 by default, at most 1,000,000) |
| `--timeout SECONDS` | stop reading a live table after SECONDS and test the rows read so far; a catalog lookup that takes longer stops the run (default 60, at most 600; `--source` only) |
| `--max-failures N` | failing values shown per check (default 5) |
| `--mask auto\|all\|none` | hide failing values: by classification (default), always, or never |
| `--samples` / `--no-samples` | show or hide failing values |
| `--strict` | exit 1 on warnings too |
| `--fail-on-skipped` | exit 1 when a check was skipped |
| `--fail-on-deprecated`, `--sunset-within DAYS` | fail when the contract version is deprecated or about to sunset |

### What is checked

The client checks column presence, types and logical types, required and unique columns,
enumerations, ranges, patterns, lengths and formats. It also runs the ODCS library quality rules:
the eight operators, in rows or in percent.

- Nested properties (objects and array items) are checked through Arrow structs and lists, to
  ten levels.
- Common vendor physical types (`VARCHAR(20)`, `DECIMAL(12,2)`, `TIMESTAMP_NTZ`, `NUMBER`,
  `BIGINT` and similar) are mapped to Arrow types.
- Quality rules with severity `warning`, `warn` or `info` are warnings. Every other severity is
  an error.

Some checks only warn by default, and a warning never fails the run on its own:

- A quality rule with severity `warning`, `warn` or `info` warns.
- A `number` column also accepts whole-number columns.
- An integer `format` (`i8` to `i128`, `u8` to `u128`) or the number format `f32` is a value
  range. A value outside it warns. `f64` needs no check, and an unknown format is skipped with a
  reason.

`--strict-types` makes the last two strict: `number` needs a float or decimal column, and a value
outside a format width fails. A gate that must also fail on contract warnings runs
`contractum test --strict`.

### Samples and limited reads

Some checks need every row: unique columns, the primary key, the `duplicateValues` quality rule
and the `rowCount` quality rule. On a random sample, or a `--limit` that cuts rows, these checks
never pass:

- A unique, primary-key or duplicate check fails when the rows read already contain a violation.
  The message ends with "in the first N rows" or "in the sample".
- Without a violation in the rows read, the check is skipped with the reason "whole-table check:
  not evaluable on a sample".
- A row-count check is always skipped. So is a duplicate check in percent, or with a lower bound
  or a range. Only `mustBe`, `mustBeLessThan` and `mustBeLessOrEqualTo` in rows can fail.

A `--limit` at or above the row count reads the whole file, so every check runs normally and can
pass. Value checks, such as required, ranges and `nullValues`, are judged on the rows read.
Random sampling is not available for a live source. Add `--fail-on-skipped` to fail a run that
skipped a check.

### Failing values and masking

A failure shows at most `--max-failures` values. Each value is cut to 80 characters, with control
characters escaped.

- Under `--mask auto`, a column with a sensitive classification shows only the type and length
  of its failing values. A column counts as sensitive when its `classification` in the contract
  is `pii`, `restricted`, `confidential`, `sensitive`, `secret` or a level from 3 to 5.
- `--mask all` hides every value.
- `--no-samples` shows no values at all.

## Reports and exit codes

A run prints a table: a rich table on a terminal, aligned text in logs. Write machine-readable
reports at the same time, in any combination:

```bash
contractum test data/orders.parquet --contract payments.orders --json report.json
contractum test data/orders.parquet --contract payments.orders --junit report.xml
contractum test data/orders.parquet --contract payments.orders --markdown summary.md
contractum test data/orders.parquet --contract payments.orders --json - | jq .summary
```

- `--json PATH|-` writes the full report: schema version 2, with a JSON Schema in the package.
  With `-`, stdout carries only JSON and no table is printed. Version 2 added the `meanings`
  list. A CI script that checks `schema_version` must accept `"2"`.
- `--junit PATH` writes JUnit XML, one test suite per tested object. Every CI system reads it.
- `--markdown PATH` writes a summary sized for a pull-request comment.
  Column names, messages and term meanings appear as plain text there: they make no link, image
  or mention.

The client writes report files atomically. Sample values in a report are bounded and follow the
`--mask` setting, as in the table.

### Column meanings

When a contract binds a column to a glossary term, every report shows what the column means:

- The table footer and the Markdown summary list each bound column with the term name, the term
  version and its meaning, for example `order_id: Order ID v1.4: The order's business key.`
- A failed check on a bound column adds `should mean: Order ID v1.4: ...` to its details. In
  JUnit that text is part of the failure message, and each bound column adds a
  `contractum.meaning.<column>` property.
- The JSON report carries the same rows in `meanings`: the column, term id, major, version,
  state, name, meaning and classification.
- A term you cannot read, or a lookup that fails, shows `meaning not available`. A meaning never
  changes a check result or the exit code.

Where the meaning comes from depends on the contract source:

| Source | Meaning |
|--------|---------|
| `--contract` | one request to your configured server for the whole version |
| `--frozen`, `--offline` | the meanings `pull` cached; else one request, or offline the term versions in the lock without text |
| `--contract-file` | one request per term and major to your configured server; with no server configured, `meaning not available` |

The version shown is the exact term version the binding resolved to when the contract version
was published. The client reads only the term id and the major from a binding URL and never
requests the host written in it.

In Python, `Client.meanings(contract_id, ref)` and `Client.document_meanings(document)` return
the same rows as `ColumnMeaning` objects. Pass them to a test with
`dataclasses.replace(version, meanings=tuple(rows))` or `run_test(..., meanings=rows)`.

### Exit codes

| Exit code | Meaning |
|-----------|---------|
| 0 | every check passed (warnings and skipped checks do not fail unless `--strict` or `--fail-on-skipped` is set) |
| 1 | the data does not match the contract: a check failed. `--strict`, `--fail-on-skipped`, `--fail-on-deprecated` and `--sunset-within` also exit 1 when their condition is met |
| 2 | a usage or other error, such as bad flags, no credentials, an unreachable server, an unknown contract or a frozen lock mismatch. A check that hits an error while it runs also exits 2; a skipped check does not. An unexpected internal error exits 2 and prints only the type name |
| 130 | the run was interrupted with Ctrl+C |

A pipeline can tell a data problem (1) from a broken pipeline (2).

### Which rows a report covers

A live table, or a run that did not see every row, gets extra lines in every report. They say
which rows were tested and the number of whole-table checks that were not evaluated:

- The table and the Markdown summary add a line such as
  `first 10000 rows (not random, not reproducible); 2 whole-table checks not evaluated`.
- A live read has no ordering, so the next run can see other rows. A live table that fits inside
  the limit shows `all N rows of the table`.
- A live read that hit the size or time limit shows `stopped at N rows: 256 MiB limit (requested M)`
  or `stopped at N rows: time limit (requested M)`. The command also prints a warning on stderr.
- A local `--limit` that cuts rows shows `first N rows`, and a random sample shows
  `a random sample of N rows`. The count of checks not evaluated appears only above zero.
- The Markdown summary also names the live source: kind, host, port, database, schema, table,
  sign-in method, TLS mode and, for Databricks, the catalog read that answered the columns.
- JUnit adds a `<properties>` element to the test suite. It holds `contractum.sampling`,
  `contractum.rows_tested`, `contractum.requested_limit`, `contractum.stop_reason`,
  `contractum.partial`, `contractum.whole_table_not_evaluated` and `contractum.source`, each only
  when it has a value.
- The JSON `dataset` block adds the keys in the following table.

| JSON key | Meaning |
|----------|---------|
| `partial` | `true` when the checks did not see every row, `false` when a live read got the whole table |
| `whole_table_not_evaluated` | the number of whole-table checks (unique, primary key, `duplicateValues`, `rowCount`) the rows read could not judge |
| `sampling` | how a live read picked its rows: `first-N (not random)` |
| `requested_limit` | the row limit of a live read: 10,000, or the `--limit` value |
| `stop_reason` | why a live read stopped before the end of the table: `rows` when it reached the row limit, `bytes` at 256 MiB of data, `timeout` at the `--timeout` limit |
| `source` | the live database: `kind`, `host`, `port`, `database`, `schema`, `object` (the table), `auth`, `tls` and, for Databricks, `columns_from` (the catalog read that answered the columns). It never holds a password, a token, a user name or a URL |

Each key appears only when set. The JSON of a run that read every row of a file or DataFrame has
none of them. The schema version stays 1, so a reader should ignore keys it does not know.

## Preview and compare

Test your data against the Preview before it becomes Latest:

```bash
contractum test data/orders.parquet --contract payments.orders --version preview
contractum test data/orders.parquet --contract payments.orders@preview
contractum compare data/orders.parquet --contract payments.orders
contractum compare data/orders.parquet --contract payments.orders --from 1.4.0 --to preview
contractum compare data/orders.parquet --contract payments.orders --json compare.json --markdown compare.md
```

`compare` tests the same data against two versions, by default from `latest` to `preview`:

- It prints which checks changed and which of them newly fail in the target version.
- For context, it also prints the server's classified diff of the two versions.
- It takes the dataset and check options of `test`, plus `--json` and `--markdown`.
- It exits 1 when the target version has a failed check, 2 on any error and 0 otherwise.
- It works on files and DataFrames only. It refuses `--source`, because it would read a live
  table once per version. Test a live table with `contractum test`.

## Export a catalog for the glossary

`contractum catalog export` writes the column inventory of a live database to a local JSON file.
Upload that file to the glossary to seed candidate terms. The CLI never sends it anywhere:

```bash
contractum catalog export postgresql://reader@db.example.com:5432/shop --schema sales -o sales-catalog.json
contractum catalog export warehouse -o catalog.json --force
```

- SOURCE is a source URL or a saved source profile, as for `contractum source test`. The
  password comes from the environment or the OS keyring.
- The file holds, for each table, the column names, types, nullability and comments.
  It also holds the export time and the adapter kind, such as `postgres`.
- The file never holds a value from a table row. It also never names the host, the user, the
  database or a credential. The export runs catalog statements only and reads no table row.
- Comments longer than 1,000 characters are cut.
- `--schema NAME` exports one schema. Without it, every user schema is exported.
- `-o PATH` is required. An existing file is kept unless you add `--force`. The file is
  replaced in one step, so a reader never sees half a file.
- `--timeout SECONDS` bounds the catalog read (default 60, at most 600).
- `--max-columns N` stops the export when the catalog holds more than N columns (default 5,000).
  Export one schema at a time when you reach it.
- The command prints the column and table counts and the path. It exits 0 on success and 2 on
  any error.

Upload the file in the web UI or through the API. The server refuses an upload larger than its
cap, which is 1 MiB by default. Split a large export with `--schema`.

## Use the pytest plugin

Installing the package registers a pytest plugin, which costs nothing until a test uses it. Add
the release wheel as a test dependency of the project, pinned by its URL. Name the extra your
data needs, here `pandas` for a pandas DataFrame:

```bash
uv add --dev "contractum[pandas] @ https://github.com/rkisliak/contractum/releases/download/v1.5.0/contractum-1.5.0-py3-none-any.whl"
```

Then ask the `contractum_contract` fixture for a contract:

```python
from contractum import assert_conforms


def test_orders(contractum_contract):
    assert_conforms(load_orders(), contractum_contract("payments.orders"))
```

To test a live table, ask the `contractum_source` fixture for the source. It needs the extra
`postgres`, `sqlserver`, `snowflake` or `databricks`, from release `v1.4.0` or later:

```python
def test_orders_table(contractum_source, contractum_contract):
    live = contractum_source("postgresql://analyst@db.example.com:5432/shop")
    assert_conforms(live, contractum_contract("payments.orders"), table="public.orders")
```

Read the pinned versions from the lock in CI:

```bash
pytest --contractum-frozen                       # read the pinned versions from contractum.lock
pytest --contractum-frozen --contractum-offline  # no network at all
pytest --contractum-lock ci/contractum.lock --contractum-frozen
CONTRACTUM_FROZEN=1 pytest
```

`contractum_lock` in `pytest.ini` or `pyproject.toml` sets the lock path for the project.
`-p no:contractum` switches the plugin off.

### Fixtures and `assert_conforms`

- `contractum_contract("REF")` returns the contract version. It fetches each reference once per
  session. `contractum_client` is the session's client.
- `contractum_source("SOURCE")` returns the open live source for a URL or a saved source profile
  name. Each source connects once per session, and every connection closes when the session
  ends.
- A source whose connection a timeout dropped (its cancel failed or hung) connects again on the
  next request. Under pytest-xdist, each worker process opens its own connection.
- When a source cannot be opened, the test fails with the error and its hint, without a
  traceback and with secrets removed. The fixture does not try that source again in the same
  session, so a wrong password costs one refused sign-in.
- `assert_conforms(data, contract, *, object=None, max_failures=5, mask="auto", strict=False, table=None, timeout=None, **options)`
  returns the report when the data conforms and raises `AssertionError` otherwise. Every argument
  after `contract` is keyword-only. The message
  names the contract version, each failed check, the counts and masked, bounded sample values.
  For a live source, it also says which rows were tested.
- `table` and `timeout` apply to a live source only. `table` names the table and `timeout` limits
  the read in seconds, like `--table` and `--timeout`.
- The contract argument can be a contract version or an ODCS document (a mapping, text or a file
  path). Only `contractum_contract` resolves references.

## Use the library

Fetch a contract and test a DataFrame or a file:

```python
from contractum import Client

with Client.from_env() as client:  # CONTRACTUM_* variables and the profile file
    contract = client.get("payments.orders")  # Latest
    preview = client.get("payments.orders@preview")
    report = contract.test(df)  # pandas, polars, Arrow or a path
    assert report.ok, report.summary_text()
    schema = contract.to_arrow_schema()  # the contract as a pyarrow Schema
```

Test a live table the same way. The password comes from `CONTRACTUM_SOURCE_PASSWORD` or the OS
keyring, never from the URL:

```python
from contractum import Client, connect

with Client.from_env() as client, connect("postgresql://analyst@db.example.com:5432/shop") as live:
    report = client.get("payments.orders").test(live, table="public.orders", limit=50_000)
    assert report.ok, report.summary_text()
```

- `Client.from_env()` builds a client from arguments, `CONTRACTUM_*` variables and the profile.
  `Client(url, token=...)` builds one explicitly.
- `client.get(ref)` fetches a version and caches it. `client.list_contracts()`,
  `client.versions(ref)` and `client.pull(refs)` mirror the CLI.
- `ContractVersion.test(data, **overrides)` returns the same `Report` as the CLI. The overrides
  are `TestOptions` fields, such as `strict=True`, `limit=1000` or `schema_only=True`.
- `run_test(contract, data, options=TestOptions(...))` tests against a contract document, file or
  text without a server.
- `connect(source)` opens a live source from a URL or a saved source profile name. It needs
  release `v1.4.0` or later and the extra `postgres`, `sqlserver`, `snowflake` or `databricks`. Pass the source as `data` to
  `run_test` or `ContractVersion.test`, with `table` and, if needed, `limit` and `timeout`. The
  report is the one `contractum test --source` prints. Use it in a `with` block so the connection
  closes.
- `live.probe(table=None)` runs the connection check of `contractum source test` and reads no
  row. Each step in `probe().stages` has `name`, `ok`, `detail` and, for a failed step with a
  known fix, `hint`.
- `ContractVersion.to_arrow_schema(object_name=None)` returns the contract as a pyarrow `Schema`,
  for creating or checking tables.
- Errors derive from `contractum.ContractumError` (`AuthError`, `NotFoundError`, `NetworkError`,
  `FrozenLockError` and others). Each carries a `hint`.

## Run in CI

Each recipe runs the same `contractum test` call and uses its exit code. Set `CONTRACTUM_URL` and
`CONTRACTUM_TOKEN` from your CI system's secret store, and never write them into the file. These
are examples to copy, not packaged integrations.

**GitHub Actions, with `uvx`:**

```yaml
jobs:
  contract-test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: astral-sh/setup-uv@v10
      - name: Test data against the contract
        env:
          CONTRACTUM_URL: ${{ vars.CONTRACTUM_URL }}
          CONTRACTUM_TOKEN: ${{ secrets.CONTRACTUM_TOKEN }}
          WHEEL: https://github.com/rkisliak/contractum/releases/download/v1.5.0/contractum-1.5.0-py3-none-any.whl
        run: uvx --from "$WHEEL" contractum test data/orders.parquet --contract payments.orders --junit report.xml --markdown summary.md
      - name: Show the summary
        if: always() && hashFiles('summary.md') != ''
        run: cat summary.md >> "$GITHUB_STEP_SUMMARY"
```

**GitHub Actions, with the image** (reproducible and offline). Run this step after
`actions/checkout`, with `contracts/` and `contractum.lock` committed:

```yaml
      - name: Test data against the pinned contract
        run: docker run --rm -v "$PWD:/work:ro" ghcr.io/rkisliak/contractum-cli:1.5.0 test data/orders.parquet --contract payments.orders --frozen --offline
```

**GitLab CI:**

```yaml
contract-test:
  image: python:3.14-slim
  variables:
    WHEEL: https://github.com/rkisliak/contractum/releases/download/v1.5.0/contractum-1.5.0-py3-none-any.whl
  script:
    - pip install "$WHEEL"
    - contractum test data/orders.parquet --contract payments.orders --junit report.xml
  artifacts:
    when: always
    reports:
      junit: report.xml
```

**Airflow** (a `BashOperator` is enough):

```python
from airflow.providers.standard.operators.bash import BashOperator

check_orders = BashOperator(
    task_id="check_orders_contract",
    bash_command="contractum test /data/orders.parquet --contract payments.orders --frozen",
)
```

**dbt** (a CI step after `dbt run` tests an export of the model, such as a Parquet file):

```bash
dbt run --select orders
contractum test target/orders.parquet --contract payments.orders --frozen --fail-on-skipped
```

**Dagster** (an asset check that calls the library):

```python
import dagster as dg
from contractum import Client


@dg.asset_check(asset="orders")
def orders_conform_to_contract(orders):
    with Client.from_env() as client:
        report = client.get("payments.orders").test(orders)
    return dg.AssetCheckResult(passed=report.ok, description=report.summary_text())
```

For reproducible CI, follow these steps:

1. Run `contractum pull payments.orders@1.4.0` once.
2. Commit `contracts/`, `contractum.lock` and the `.gitattributes` lines that `pull` wrote.
3. Test with `--frozen`, such as
   `contractum test data/orders.parquet --contract payments.orders --frozen`. The reference then
   resolves to the version the lock pins.

A change of the pinned contract is then a reviewed commit. Add `--offline` to test without a
URL, a credential or the network.

The Airflow, dbt and Dagster recipes run on a worker that has `contractum` installed and
`CONTRACTUM_URL` and `CONTRACTUM_TOKEN` set.

## Security

- **Read-only.** The client sends only GET and HEAD requests, never a POST. The client refuses
  any other request before it leaves.
- **Secrets.** Tokens come from the environment or the credential store, never from arguments.
  They are not printed, logged or written into reports, errors or the cache. Use a read-only
  personal access token, a service-account key or an Entra service principal token with the
  narrowest folder access that works.
- **Masking.** Failing values of classified columns are masked by default, and every value is
  bounded and escaped (see [Failing values and masking](#failing-values-and-masking)).
- **Integrity.** `pull` records a SHA-256 of each contract. `--frozen` and `--offline` verify it
  and stop on any difference, so a tampered file or cache entry is never used.
- **TLS.** An `https` URL is required. A plain `http` URL needs `--allow-insecure-http` and is
  for local development only.
- **Live tables.** A live test only reads, through fixed and checked statements. Database
  passwords, keys and tokens come from the environment or the OS keyring, never from the URL.
  They never appear in output or reports. See [Read-only by design](live-sources.md#read-only-by-design).
- **Glossary links.** A binding URL in a contract is read only for its term id and major. The
  client asks its configured Contractum server for the meaning and never requests the host
  written in the URL, so a contract author cannot send your token anywhere.
- **Catalog export.** `catalog export` reads catalog metadata only and writes a local file. It
  sends nothing to Contractum (see [Export a catalog for the glossary](#export-a-catalog-for-the-glossary)).

## Troubleshooting

| Message or symptom | Cause and fix |
|--------------------|---------------|
| exit 2, `no token is configured` | Run `contractum login --token -`, or set `CONTRACTUM_TOKEN` in the pipeline |
| exit 2, the stored credential `cannot be used` | The stored entry is damaged, or this client version does not know its kind; run `contractum logout`, then `contractum login --token -` |
| exit 2, `principal-not-registered` | The Entra user or group is not registered in Contractum; ask an administrator (see the admission section of [Entra setup](../admin/entra-setup.md)) |
| exit 2, ambiguous reference | More than one contract has this ODCS id; add the folder path: `acme/payments:payments.orders` |
| exit 2, `does not match the lock (content hash differs)` | A pulled file or the cache differs from the lock; run `contractum pull` again and review the diff before committing. On Windows, check that Git does not rewrite the line endings of the pulled files (see [Line endings on Windows](#line-endings-on-windows)) |
| exit 2, reference missing from the lock | The reference was never pulled; run `contractum pull REF` and commit the lock |
| exit 2, `the server certificate could not be verified` | Pass `--ca-bundle`, or set `CONTRACTUM_CA_BUNDLE`, to your CA file |
| exit 2, the stored token `belongs to` another server | Run `contractum login --token -` for this URL |
| exit 2, an extra is not installed | Reinstall from the release wheel with the extra named in the message, for example `uv tool install "contractum[delta] @ $WHEEL"` |
| exit 2 with no clear cause | `CONTRACTUM_DEBUG=1 contractum ...` prints a traceback |
| exit 1 | The data does not match the contract; read the failed checks in the table or the report |

## Limits

- Quality rules of type `sql` and `custom` are skipped, each with its reason in the report. The
  client never runs SQL from a contract, or user code. Use `--fail-on-skipped` to make a skip
  fail the run.
- A `physicalType` that has no Arrow mapping, nesting deeper than ten levels and unsupported
  formats are skipped with a reason. A skipped check is never reported as passed.
- Local governance rules (the Policy Manager rule sets) are not evaluated. A published version
  has already passed every mandatory rule of its folder, and `contractum show --report` displays
  the stored publish report.
- The client tests data it can read locally (files, Delta tables, DDL, DataFrames). It also tests
  live PostgreSQL, SQL Server, Azure SQL, Snowflake and Databricks tables (see
  [Test a live table](live-sources.md)). It does not connect to other databases or query engines,
  generate synthetic data or report results back to Contractum.
- Contracts are ODCS. The client reads versions through the consumer API, so a draft is never
  testable.
