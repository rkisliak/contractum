# Test a live table

This guide is for data engineers who check a database table against a contract where the table
lives, without exporting it to a file first. It covers PostgreSQL, SQL Server (with Azure SQL and
Fabric), Snowflake and Databricks. For files, DataFrames, reports and exit codes, see
[SDK and CLI](sdk-cli.md).

## Install a database extra

The base package installs no database driver. Install the extra of your database from the wheel
of release `v1.4.0` or later: older wheels have no database extras. The examples on this page
pin `v1.4.0`, and the
[GitHub Releases page](https://github.com/rkisliak/contractum/releases) lists every release:

```bash
WHEEL=https://github.com/rkisliak/contractum/releases/download/v1.4.0/contractum-1.4.0-py3-none-any.whl
uv tool install "contractum[postgres] @ $WHEEL"
```

| Database | Extra |
|----------|-------|
| PostgreSQL | `contractum[postgres]`, see [PostgreSQL](#postgresql) |
| SQL Server, Azure SQL and Fabric | `contractum[sqlserver]`, see [SQL Server, Azure SQL and Fabric](#sql-server-azure-sql-and-fabric) |
| Snowflake | `contractum[snowflake]`, see [Snowflake](#snowflake) |
| Databricks | `contractum[databricks]`, see [Databricks](#databricks) |
| all four | `contractum[live]` |

For other ways to install the wheel, such as `pip` or a project dependency, see
[Install](sdk-cli.md#install). Contractum is not on a package index, so never install an extra by
its name alone: a package of that name on PyPI would not be Contractum.

Without the extra, `--source` stops with exit 2 and names the extra to install. Each database
names its own:

```text
error: reading a live PostgreSQL table needs the optional extra contractum[postgres]
error: reading a live SQL Server table needs the optional extra contractum[sqlserver]
error: reading a live Snowflake table needs the optional extra contractum[snowflake]
error: reading a live Databricks table needs the optional extra contractum[databricks]
```

A hint follows that installs the extra from the release wheel, here for PostgreSQL:

```text
hint: reinstall from the release wheel with the extra: uv tool install "contractum[postgres] @ $WHEEL" (pip install for a library), with WHEEL the release wheel URL; Contractum is not on PyPI
```

Each extra installs third-party drivers from PyPI under their own licenses. The SQL Server extra
installs Microsoft's ODBC driver under Microsoft's license terms, and the PostgreSQL extra
installs psycopg under the LGPL. The
[third-party notices](https://github.com/rkisliak/contractum/blob/main/THIRD_PARTY_NOTICES.md)
list every driver and its license.

## Run a first test

Put the database password in `CONTRACTUM_SOURCE_PASSWORD`, then point `--source` at the
database. `read -rs` asks for the password without echo, so it stays out of your shell history:

```bash
read -rs CONTRACTUM_SOURCE_PASSWORD && export CONTRACTUM_SOURCE_PASSWORD
contractum test --contract-file contracts/orders.yaml \
  --source postgresql://analyst@db.example.com:5432/shop --table public.orders
```

The result is the same report as for a file, plus the source and which rows were read (see
[Reports and exit codes](sdk-cli.md#reports-and-exit-codes)). The exit codes are the same too: 0
when every check passed, 1 when the data does not match, 2 on any error.

- The password comes from the environment or the OS keyring, never from the URL. See
  [Where the password comes from](#where-the-password-comes-from).
- Give either a `DATA` file or `--source`, not both.
- To test a published contract instead of a local file, use `--contract REF` as for a file.

## Schema only or a sample

A run either compares only the table structure or also reads rows:

| | `--schema-only` | A sample (the default) |
|---|---|---|
| Reads | the catalog: column names and types | the catalog, then the first rows of the columns the contract uses |
| Checks | the columns: names, extra columns and types; other checks are skipped | the same, plus required columns and the value checks on the rows read |
| Snowflake | needs no running warehouse | needs a named warehouse |
| Databricks | runs on the warehouse or cluster of `http_path`, or in the notebook's Spark session | the same |

With `--schema-only`, the client compares the catalog with the contract and reads no row of the
table:

```bash
contractum test --contract-file contracts/orders.yaml --schema-only \
  --source postgresql://analyst@db.example.com:5432/shop --table public.orders
```

Without it, the client reads the first 10,000 rows of the columns the contract uses, or the first
`--limit N` rows, and runs the checks on them. See [Limits and timeouts](#limits-and-timeouts). A
contract that uses no column reads only the table's first column, to count the rows. The first
rows are the rows the database returns first, not a random sample, and `--sample` is refused. The
client asks for one row more than the limit: a table that fits inside the limit is read whole, and
the report shows its row count.

When the table has more rows than were read, checks that need every row never pass, also when the
size or time limit stopped the read early. Unique, primary-key and duplicate
checks fail on a violation in the rows read and are skipped otherwise. Row-count checks are
skipped. Add `--fail-on-skipped` to make such a skip fail the run. See
[Samples and limited reads](sdk-cli.md#samples-and-limited-reads).

## Check the connection

Check a source before you test with it:

```bash
contractum source test postgresql://analyst@db.example.com:5432/shop
contractum source test postgresql://analyst@db.example.com:5432/shop --table public.orders
```

The command runs three steps and prints one line for each:

```text
connect: ok (db.example.com:5432)
sign-in: ok (analyst)
structure: ok (table public.orders, 4 columns)
```

- `connect` opens the connection, `sign-in` signs in with the password, key or token, and
  `structure` reads the catalog. With `--table` it reads the columns of that table; without it,
  it lists the tables of the schema.
- A step after a failed one shows `not run`. The command then exits 2 and prints a hint, such as
  where the password comes from.
- It reads no table row. `--timeout SECONDS` bounds the structure read (default 60, at most 600).
- The source takes the same URL or profile name as `--source`, and the password comes from the
  same place.

## Test from Python or pytest

The library and the pytest plugin run the same checks and give the same report:

```python
from contractum import connect, run_test, TestOptions

with connect("postgresql://analyst@db.example.com:5432/shop") as live:
    report = run_test("contracts/orders.yaml", live, options=TestOptions(table="public.orders"))
```

In pytest, the `contractum_source` fixture opens each source once per session and closes it at
the end. After a timeout that dropped the connection, the next test opens a new one. See
[Use the library](sdk-cli.md#use-the-library) and
[Use the pytest plugin](sdk-cli.md#use-the-pytest-plugin).

## Connect with a URL or a saved profile

`--source` takes a database URL or the name of a saved source profile. Each database has its own
URL form and profile keys:

- [PostgreSQL URL and profile](#postgresql-url-and-profile)
- [SQL Server URL and profile](#sql-server-url-and-profile)
- [Snowflake URL and profile](#snowflake-url-and-profile)
- [Databricks URL and profile](#databricks-url-and-profile)

To save the settings, add a `[sources.NAME]` table to the profiles file that
`contractum config path` prints. Then pass the name instead of the URL:

```toml
[sources.prod-pg]
kind = "postgres"
host = "db.example.com"
port = 5432
database = "shop"
username = "analyst"
sslmode = "verify-full"
```

```bash
contractum test --contract-file contracts/orders.yaml --source prod-pg --table public.orders
```

A profile has its own password variable: `prod-pg` uses `CONTRACTUM_SOURCE_PROD_PG_PASSWORD`. The
`contractum config` commands manage server profiles only, and they keep these tables as they are.

The client refuses these with exit 2 before it connects, and never repeats the value:

- a password in the URL, such as `postgresql://analyst:PASSWORD@...`
- a query option or profile key whose name contains `password`, `passwd`, `pwd`, `secret`,
  `token`, `key` or `passphrase`. The message names the environment variable and the OS keyring
  entry to use instead. The Snowflake key file path, `private_key_file`, is allowed because it
  holds a path and not the key.
- any other query option or profile key that the database does not take, so a typo cannot drop a
  setting silently
- an empty `--source`, a port outside 1 to 65535, and control characters

## Where the password comes from

The client takes the password from the first of these that holds one, and reads no file:

1. An environment variable: `CONTRACTUM_SOURCE_PASSWORD` for a URL, or
   `CONTRACTUM_SOURCE_<NAME>_PASSWORD` for a saved profile. `NAME` is the profile name in upper
   case, with `-` written as `_`.
2. The OS keyring, service `contractum-source`. The user name is the profile name, or
   `KIND://USER@HOST:PORT/DATABASE` for a URL, such as
   `postgres://analyst@db.example.com:5432/shop` or `sqlserver://analyst@sql.example.com:1433/shop`.
   `KIND` is `postgres` for both URL forms, and `PORT` is the default port when the URL leaves it
   out.

A profile never uses `CONTRACTUM_SOURCE_PASSWORD`, so a password meant for one database is not
sent to another. To keep the password of `prod-pg` in the OS keyring, store it once with the
`keyring` tool, which asks for the password:

```bash
uvx keyring set contractum-source prod-pg
```

The client only reads the keyring and never stores anything in it. `CONTRACTUM_KEYRING=0` turns
the keyring off. Without a usable keyring, the client uses the environment only and never falls
back to a file. When the database refuses the sign-in, the hint names the variable to set, and
the keyring entry when a keyring is usable.

Key-pair passphrases, tokens and client secrets follow the same order, with their own variable
names. The sign-in section of each database lists them.

The password never appears in the output, the reports or the logs. The client masks it as `***`
in every message, including database errors, the `CONTRACTUM_DEBUG=1` traceback and the log
records of the database drivers, whatever logger level you set. It does not read `PGPASSWORD`,
`~/.pgpass` or a PostgreSQL service file.

## Choose the table

The client takes the table name from `--table NAME`. Without it, the client looks up the
`physicalName` of the contract's schema object, then its `name`, and takes the first that names a
table.

A name is `TABLE` or `SCHEMA.TABLE`. `DATABASE.SCHEMA.TABLE` also works when `DATABASE` is the
one in `--source`. Put a part that holds a dot in double quotes: `"sales.eu".orders`. Each part
has at most 128 characters. A name with more than three parts, an empty part, or a control or
invisible formatting character is refused before any statement is sent.

The client looks the name up in the database catalog: the exact spelling first, then a single
table name that differs only in case. The schema name must match exactly. When two tables differ
only in case and neither matches exactly, the run stops and names both.

Without a schema, the client searches every schema except the system schemas. When more than one
schema holds a table of that name, the run stops and lists the schemas: add the schema to the
name.

Which objects you can test, and how names match, depends on the database:

- PostgreSQL: tables, views, materialized views, partitioned tables and foreign tables.
- SQL Server: tables and views. Names match as the database collation says, which by default
  ignores case.
- Snowflake: tables but not views, and the schema name may also differ in case. See
  [Snowflake table names](#snowflake-table-names).
- Databricks: tables and views of Unity Catalog. See
  [Databricks table names](#databricks-table-names).

## How column types are compared

The client takes each column's type from the database catalog, not from the rows, so a
schema-only run and a sample judge the same types.

Whole numbers stored as a decimal with no fraction digits count as integers. A
`numeric(p,0)` of up to 18 digits is a 64-bit integer. A wider one still passes a contract
`integer`, and the report adds a note such as "integer accepted as numeric(30,0)".

A `numeric` column without precision and scale can hold fractions. It passes a contract `number`,
but a contract `integer` fails with "numeric without scale accepts fractions". The client compares
its values as exact decimals and never turns them into floats. To fix a failure, declare the
precision and scale on the column, or use `number` in the contract.

Some types cannot be compared, such as `xml`, `point`, `time with time zone` or a `numeric` with
more than 38 digits. The report marks such a column as "type not comparable" and names its type.
Every check on that column is skipped, and the client does not read its values. The rest of the
table is still tested, and a column the contract does not use never stops the run. A skipped
check is never a pass: add `--fail-on-skipped` to make skipped checks fail the run.

Each database section lists its own type mapping: [PostgreSQL](#postgresql-column-types),
[SQL Server](#sql-server-column-types), [Snowflake](#snowflake-column-types) and
[Databricks](#databricks-column-types).

## Limits and timeouts

A live read is bounded three ways, so a large or slow table cannot fill your memory or hang a
pipeline:

| Limit | Default | Largest value | Option |
|-------|---------|---------|--------|
| Rows read | 10,000 | 1,000,000 | `--limit N` |
| Data read | 256 MiB | 256 MiB | none |
| Time to read the rows | 60 seconds | 600 seconds | `--timeout SECONDS` |
| Time to connect and sign in | 30 seconds | 30 seconds | none |

```bash
contractum test --contract-file contracts/orders.yaml \
  --source prod-pg --table public.orders --limit 200000 --timeout 300
```

A value above the largest value, or below 1, is an error with exit 2. The client never lowers
it for you.

When the time is up, the client cancels the running query on the server. On SQL
Server, a query that has not sent its first row cannot be cancelled: the server stops it 2
seconds after the time limit. On Snowflake, the client aborts the query, or closes the session
while the query is still starting. On Databricks, the client cancels the statement, or interrupts
its Spark operation inside a notebook or job.

The client waits at most 5 seconds for the cancel to finish. If the cancel fails or takes
longer, the run still ends, and the client drops the connection and never uses it again.

When the size or time limit stops the read, the client tests the rows it already read. The
report shows the number of rows read and why the read stopped, and the command prints a warning.
The exit code then comes from the checks on those rows, as for any other run.

When the time is up before the first row arrives, the run stops with exit 2. The same time limit
applies to each catalog lookup that finds the table and its columns. A lookup that takes longer
is cancelled, and the run stops with exit 2.

The size limit stops a wide table long before 1,000,000 rows. A table of 50 columns reaches
256 MiB after about 250,000 rows. A narrow table of 5 columns reads 1,000,000 rows in about 5
seconds on a laptop. On a slow network or a busy server, a large `--limit` may need a larger
`--timeout`.

## Read-only by design

The client only reads. It sends fixed catalog queries and one `SELECT` that lists the columns by
name. The `SELECT` is limited to the rows it reads, with `LIMIT` in PostgreSQL, Snowflake and
Databricks and `TOP` in SQL Server. No option takes your own SQL, and nothing from the contract or the command line
is run as SQL.

![Flowchart of a live test: take the password from the environment or the OS keyring, connect and sign in within 30 seconds, find the table and its column types in the catalog, then either compare only the structure or read one bounded SELECT and run the checks, and end with the report and exit code; every statement passes the read-only gate first](../images/diagrams/live-sources-1.png)

- **Every statement is checked.** The client parses each statement and compares it with the fixed
  query it must match before sending it. A second statement, a write, a lock, `SELECT ... INTO` or
  any function call stops the run. The one exception is the SQL Server catalog export, which
  may turn the column comment into text with `CAST`.
- **The session is read-only.** PostgreSQL runs every statement in a read-only transaction, so a
  write would fail on the server too. SQL Server has no read-only session, so there the login
  must be read-only. The client never commits on SQL Server, and rolls back after each query.
  On Snowflake, use a read-only role, and on Databricks a principal that can only read.
- **Names stay data.** Table and column names from the contract are looked up in the catalog as
  values, never pasted into SQL. Only the names the catalog returns are quoted into the `SELECT`.
- **A wrong name stops the run first.** A name that matches no table, or more than one, stops
  the run before any query reads the table.
- **Schema only reads no row.** With `--schema-only`, the client reads only the catalog.
- **Credentials.** PostgreSQL gets the password on its own, never inside a connection string.
  The client stops with exit 2 while `PGSERVICE` is set, because libpq would then read a
  service file. SQL Server needs a SQL login's password in the connection string: the client
  quotes it, so no character in it can change another setting. Snowflake gets the key
  passphrase or token as a setting of its own, and Databricks the token or the service
  principal's secret.
- **Error messages.** They show what the database reported, with every password masked as `***`.
- **Timeouts.** Connecting gives up after 30 seconds, and reading the rows after the
  `--timeout` limit. See [Limits and timeouts](#limits-and-timeouts).

The checks in the client are a second layer. Your main safeguard is a login that can only read.
Each database section shows how to create one:
[PostgreSQL](#use-a-read-only-postgresql-login),
[SQL Server](#use-a-read-only-sql-server-login),
[Snowflake](#use-a-read-only-snowflake-role) and
[Databricks](#use-a-read-only-databricks-principal).

## Export the catalog

`contractum catalog export SOURCE -o FILE` writes the column names, types, nullability and
comments of every table to a local file, for the glossary. It reads no table row, starts no
sample and sends nothing to Contractum. See
[Export a catalog for the glossary](sdk-cli.md#export-a-catalog-for-the-glossary) for the flags
and the file.

Each database answers with one fixed catalog query, checked like every other statement:

| Database | What the export reads | Rights it needs |
|----------|-----------------------|-----------------|
| PostgreSQL | `pg_attribute`, `pg_class`, `pg_namespace` and `pg_type`, with comments from `pg_description` | Connect to the database. The catalog is readable by every login. |
| SQL Server | `sys.columns`, `sys.objects`, `sys.schemas` and `sys.types`, with the `MS_Description` extended property as the comment | `VIEW DEFINITION` on the schema, or a read-only login such as `db_datareader` |
| Snowflake | `SHOW COLUMNS IN SCHEMA` (or `IN DATABASE` when the source names no schema), with the `comment` column. It runs without a warehouse. | `USAGE` on the database and schema, and any privilege on each table |
| Databricks | `information_schema.columns` of the catalog, with the `comment` column. In a notebook or job, the session's table schemas and their comments, with no SQL. | `USE CATALOG`, `USE SCHEMA` and `SELECT` or `BROWSE` on the tables |

- The schema is a bound value in PostgreSQL, SQL Server and Databricks, and a quoted name in
  Snowflake. Spell a Snowflake schema as the catalog does, usually in upper case.
- Without `--schema`, PostgreSQL and SQL Server export every user schema. Snowflake and
  Databricks export the schema of the source, or the whole database or catalog when the source
  names none. Inside a Databricks notebook or job, name the schema.
- A table or column name is written as plain text. A name with quotes, semicolons or formula
  characters never changes a query.

## PostgreSQL

The `postgres` extra tests PostgreSQL tables, views, materialized views, partitioned tables and
foreign tables. It installs the `psycopg` driver with its own libpq.

### PostgreSQL URL and profile

A PostgreSQL URL has the form `postgresql://USER@HOST:PORT/DATABASE`. `postgres://` works too,
and the port defaults to 5432. The user name is required. Two query options are accepted:

- `sslmode`: `verify-full`, `verify-ca` or `require`. A local host also takes `disable`, `allow`
  and `prefer`.
- `sslrootcert`: the path of the CA certificate file that signs the server certificate

See [PostgreSQL connection security](#postgresql-connection-security) for what the client does
when you leave them out.

```bash
contractum test --contract-file contracts/orders.yaml \
  --source "postgresql://analyst@db.example.com/shop?sslmode=verify-full" --table public.orders
```

A PostgreSQL profile takes the keys `kind = "postgres"`, `host`, `port`, `database`, `username`,
`sslmode` and `sslrootcert`, and needs `username`. The `prod-pg` profile in
[Connect with a URL or a saved profile](#connect-with-a-url-or-a-saved-profile) is an example.

### PostgreSQL connection security

The client protects the connection to a remote server with verified TLS. When the URL or profile
sets no TLS option, the client asks for `sslmode=verify-full` and checks the server certificate
against your operating system's trusted certificates. The connection fails if the server has no
TLS or its certificate does not match the host name.

| You set | The client uses |
|---------|-----------------|
| nothing | `verify-full` with the system's trusted certificates |
| `sslrootcert=/path/ca.pem` | `verify-full` with that CA file |
| `sslmode=verify-full` | `verify-full`, with `sslrootcert` or the system's trusted certificates |
| `sslmode=verify-ca` or `sslmode=require` | that mode, as given |
| `sslmode=disable`, `allow` or `prefer` | on a remote host, no connection: exit 2, because these modes can send the password unprotected |

A local host (`localhost` or a loopback address, such as `127.0.0.1` or `::1`) keeps the
PostgreSQL defaults, so a database in a local container works without TLS. The report shows the
TLS mode in its source block.

For any other host, the client also turns off GSSAPI encryption. Otherwise libpq would use it
instead of TLS whenever you hold a Kerberos ticket, and the report would show the wrong mode.
Signing in with GSSAPI over TLS still works.

The client ignores these PostgreSQL client files and variables, which could change where it
connects or how it signs in:

- It reads no `~/.pgpass` file and never uses `PGPASSWORD`.
- It reads no service file. It stops with exit 2 while `PGSERVICE` is set.
- Host, port, database, user name, password and session settings are always passed explicitly.
  `PGHOST`, `PGPORT`, `PGUSER` and `PGOPTIONS` change nothing.
- A PostgreSQL source needs a user name in the URL or profile. Without one, the client stops with
  exit 2. It never signs in as `PGUSER` or your operating system user.
- It sends no client certificate. A certificate in `~/.postgresql` or in `PGSSLCERT` is never
  used, even when the server asks for one.

The system trusted certificates need libpq 16 or newer. The PostgreSQL extra installs psycopg
with its own libpq, which is new enough. With an older system libpq, set `sslrootcert` to a CA
file.

### Use a read-only PostgreSQL login

Create a login for testing and grant it read access to each schema you test. In this example,
`shop` is the database and `public` the schema of `public.orders`:

```sql
CREATE ROLE contract_tests LOGIN PASSWORD '<password>';
GRANT CONNECT ON DATABASE shop TO contract_tests;
GRANT USAGE ON SCHEMA public TO contract_tests;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO contract_tests;
```

`GRANT SELECT ON ALL TABLES` covers the tables that exist when you run it. Repeat it after you add
tables, or run `ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO contract_tests`
as the owner of the new tables.

On PostgreSQL 14 and older, every role may create tables in the `public` schema by default. Run
`REVOKE CREATE ON SCHEMA public FROM PUBLIC` once, so the test login cannot create tables there.

### PostgreSQL column types

The client reads these PostgreSQL types as text, so a contract `string` matches them:

| Type | Text the checks see |
|------|---------------------|
| `uuid` | `0b6c1f3e-6f8a-4c7b-9a51-2d4e8f9a7c10` |
| `json`, `jsonb` | the JSON with sorted keys |
| `inet` | `10.1.2.3/24` |
| enum types | the label, such as `paid` |
| `money` | the amount as PostgreSQL prints it, such as `$12.50` |
| `interval` | the length, such as `1 day, 2:00:00` |

Arrays map to lists of their element type, such as `integer[]` to a list of integers. Types that
cannot be compared, such as `xml`, `point` and `time with time zone`, are described in
[How column types are compared](#how-column-types-are-compared).

## SQL Server, Azure SQL and Fabric

The `sqlserver` extra tests tables and views in SQL Server and Azure SQL. It installs the
`mssql-python` driver, which brings its own Microsoft ODBC driver, so you set up no ODBC driver.
SQL Server support is tested against SQL Server 2022. The Microsoft Entra sign-in for Azure SQL is
tested against a simulation of the Azure identity library, not against a live Azure tenant.

With `WHEEL` set as in [Install a database extra](#install-a-database-extra):

```bash
uv tool install "contractum[sqlserver] @ $WHEEL"
read -rs CONTRACTUM_SOURCE_PASSWORD && export CONTRACTUM_SOURCE_PASSWORD
contractum test --contract-file contracts/orders.yaml \
  --source sqlserver://analyst@sql.example.com:1433/shop --table dbo.orders
```

Without a schema in the table name, the client searches every schema. `contractum source test`
lists the tables of the `dbo` schema.

### System libraries for SQL Server

The driver needs three system libraries on Linux. Without them, the run stops with exit 2 and
prints the following commands. Install them once:

- Debian, Ubuntu: `apt-get install libltdl7 libkrb5-3 libgssapi-krb5-2`
- Fedora, RHEL: `dnf install libtool-ltdl krb5-libs`
- Alpine: `apk add libtool krb5-libs`

On macOS the driver needs macOS 15 or newer and OpenSSL 3. Run `brew install openssl@3`. If the
driver still cannot load OpenSSL, set `DYLD_LIBRARY_PATH="$(brew --prefix openssl@3)/lib"` for
the command.

### SQL Server URL and profile

The URL has the form `sqlserver://USER@HOST:PORT/DATABASE`, and the port defaults to 1433. It
takes these query options:

- `auth`: how to sign in: `sql` (the default), `entra-sp` or `entra-default`. See
  [Sign in to SQL Server](#sign-in-to-sql-server).
- `tenant_id` and `client_id`: the Microsoft Entra tenant and the application (client) ID, for
  `auth=entra-sp` only
- `trust_server_certificate`: `true` turns off the server certificate check. See
  [SQL Server connection security](#sql-server-connection-security).

A SQL Server profile takes the keys `kind = "sqlserver"`, `host`, `port`, `database`,
`username`, `auth`, `tenant_id`, `client_id` and `trust_server_certificate`:

```toml
[sources.prod-sql]
kind = "sqlserver"
host = "sql.example.com"
database = "shop"
auth = "entra-sp"
tenant_id = "<tenant-id>"
client_id = "<client-id>"
```

### Sign in to SQL Server

| `auth` | Sign-in | Where the secret comes from |
|--------|---------|-----------------------------|
| `sql` | a SQL login, with the user name in the URL or profile | the password: `CONTRACTUM_SOURCE_PASSWORD`, the profile variable or the OS keyring |
| `entra-sp` | a Microsoft Entra service principal, with `tenant_id` and `client_id` | the client secret: `CONTRACTUM_SOURCE_CLIENT_SECRET`, `CONTRACTUM_SOURCE_<NAME>_CLIENT_SECRET` or the OS keyring |
| `entra-default` | the default Azure credential: the Azure CLI sign-in (`az login`), a managed identity or the `AZURE_*` variables | the Azure tools themselves |

An Entra sign-in takes no user name. The client secret never goes into a connection string: the
client hands it to the Azure identity library, which asks Entra for a token. With
`auth=entra-default`, the values of `AZURE_CLIENT_SECRET` and the other `AZURE_*` secret
variables are masked in every message.

Fabric warehouses take the same driver and Entra sign-in, so the client works with them where
supported. It has not been checked against a Fabric endpoint.

### SQL Server connection security

The client always encrypts the connection and checks the server certificate
(`Encrypt=yes`, `TrustServerCertificate=no`). The connection fails when the certificate is not
signed by a CA that your operating system trusts, or does not match the host name.

A test server with a self-signed certificate needs `trust_server_certificate=true`. The traffic
stays encrypted, but the client no longer checks who the server is. The report's source block
then says "encrypted, server certificate not verified (opt-in)". Use it only for a server you
control.

### Use a read-only SQL Server login

SQL Server has no read-only session: `ApplicationIntent=ReadOnly`, which the client sends, only
routes the connection to a readable copy where there is one. Use a login that can only read.
The `db_datareader` role can read every table of a database:

```sql
CREATE LOGIN contract_tests WITH PASSWORD = '<password>';
USE shop;
CREATE USER contract_tests FOR LOGIN contract_tests;
ALTER ROLE db_datareader ADD MEMBER contract_tests;
```

To limit it to one schema, grant `SELECT ON SCHEMA::sales` instead of the role.

SQL Server shows a login only the tables it may read. `contractum source test --table` checks
that the login can read the table's columns. When it cannot see the table, the step fails as if
the table did not exist, and the hint asks you to grant `SELECT`.

### SQL Server column types

The client reads the column types from `INFORMATION_SCHEMA.COLUMNS`:

- `uniqueidentifier` is read as text, such as `0B6C1F3E-6F8A-4C7B-9A51-2D4E8F9A7C10`.
- `float` is a 64-bit float and `real` a 32-bit float. `money` and `smallmoney` are exact
  decimals.
- `datetimeoffset` values are compared in UTC. `datetime2`, `datetimeoffset` and `time` keep
  6 fraction digits: the seventh digit (100 nanoseconds) is dropped.
- `decimal(p,0)` follows the same integer rule as PostgreSQL `numeric(p,0)`.
- `xml`, `sql_variant`, `hierarchyid`, `geography` and `geometry` cannot be compared. The
  report marks such a column as "type not comparable", as described in
  [How column types are compared](#how-column-types-are-compared).

## Snowflake

The `snowflake` extra tests Snowflake tables. It installs the official
`snowflake-connector-python` driver. Snowflake support is tested against a faithful simulation of
the official connector, not against a live Snowflake account.

With `WHEEL` set as in [Install a database extra](#install-a-database-extra):

```bash
uv tool install "contractum[snowflake] @ $WHEEL"
read -rs CONTRACTUM_SOURCE_KEY_PASSPHRASE && export CONTRACTUM_SOURCE_KEY_PASSPHRASE
contractum test --contract-file contracts/orders.yaml --ignore-case \
  --source "snowflake://ANALYST@myorg-myaccount/SHOP/SALES?warehouse=TESTING&auth=keypair&private_key_file=$HOME/.snowflake/rsa_key.p8" \
  --table orders
```

Snowflake stores unquoted names in upper case. `--ignore-case` lets the lower-case column names
of a contract match upper-case columns such as `ORDER_ID`.

### Snowflake URL and profile

The URL has the form `snowflake://USER@ACCOUNT/DATABASE/SCHEMA`. `ACCOUNT` is the account
identifier, such as `myorg-myaccount`. The schema is optional, and the URL takes no port. It
takes these query options:

- `warehouse`: the warehouse that runs the sample. A sample needs it, `--schema-only` does not.
  See [Warehouses and billing](#warehouses-and-billing).
- `role`: the role to use. Without it, Snowflake uses the user's default role.
- `auth`: how to sign in: `keypair` or `pat`. A `private_key_file` without `auth` means `keypair`.
- `private_key_file`: the path of the private key file, for `auth=keypair` only

A Snowflake profile takes the keys `kind = "snowflake"`, `account`, `database`, `schema`,
`username`, `warehouse`, `role`, `auth` and `private_key_file`:

```toml
[sources.prod-sf]
kind = "snowflake"
account = "myorg-myaccount"
database = "SHOP"
schema = "SALES"
username = "ANALYST"
warehouse = "TESTING"
auth = "keypair"
private_key_file = "~/.snowflake/rsa_key.p8"
```

### Sign in to Snowflake

The client signs in with a key pair or a programmatic access token. It never uses a password or a
browser.

| `auth` | Sign-in | Where the secret comes from |
|--------|---------|-----------------------------|
| `keypair` | the private key file in `private_key_file` | the key passphrase, if the key has one: `CONTRACTUM_SOURCE_KEY_PASSPHRASE`, `CONTRACTUM_SOURCE_<NAME>_KEY_PASSPHRASE` or the OS keyring |
| `pat` | a programmatic access token | the token: `CONTRACTUM_SOURCE_TOKEN`, `CONTRACTUM_SOURCE_<NAME>_TOKEN` or the OS keyring |

To set up a key pair:

1. Create an encrypted private key and its public key. `openssl` asks for the passphrase:

   ```bash
   openssl genrsa 2048 | openssl pkcs8 -topk8 -v2 aes256 -inform PEM -out rsa_key.p8
   openssl rsa -in rsa_key.p8 -pubout -out rsa_key.pub
   ```

2. Assign the public key to the Snowflake user. Paste the key from `rsa_key.pub` without its
   `BEGIN` and `END` lines. This needs a role that may change the user, such as the user's owner
   or a Snowflake administrator:

   ```sql
   ALTER USER analyst SET RSA_PUBLIC_KEY = 'MIIBIjANBgkqh...';
   ```

3. Move `rsa_key.p8` to a folder that only you can read, such as `~/.snowflake/`. A leading `~`
   in `private_key_file` means your home folder.
4. Put the path of `rsa_key.p8` in `private_key_file`, and the passphrase in
   `CONTRACTUM_SOURCE_KEY_PASSPHRASE`.

The URL or profile holds the path of the key file, never the key: a value that holds a key is
refused. For a token, create a programmatic access token for the user in Snowflake, then put it in
`CONTRACTUM_SOURCE_TOKEN`. In the OS keyring, the user name of a URL source has the form
`snowflake://ANALYST@myorg-myaccount/SHOP`.

The client passes every setting to the driver itself and names no saved connection, so the
driver loads no profile from `connections.toml`. The client never lets the driver store
temporary credentials in the OS credential store. The connection uses the driver's default
transport security, which is HTTPS with a verified server certificate.

### Warehouses and billing

- **Schema-only runs need no running warehouse.** The client reads the catalog with
  `SHOW TABLES` and `SHOW COLUMNS`, which Snowflake documents as needing no running warehouse.
  When `SHOW COLUMNS` fails, the client reads `DESCRIBE TABLE` instead. `contractum source test`
  uses the same commands.
- **A sample needs a named warehouse.** Without `warehouse`, a run that reads rows stops with
  exit 2 before it reads any row.
- **One notice before a sample.** Right before the `SELECT`, the client prints one line on stderr
  that names the warehouse. A suspended warehouse starts for the query, and Snowflake may bill
  for it.
- **No retries.** When the time limit stops a query, the client does not run it again. Every
  query also stops on the server after 600 seconds.

### Snowflake table names

The client lists the tables with `SHOW TABLES` and matches the name itself, so the contract's
name never goes into SQL. It takes the exact spelling first, then one table that differs only in
case: `orders` finds `ORDERS`. The schema name matches the same way.

- Without a schema in the name, the client looks in the schema of `--source`. When the source
  names no schema, it looks in every schema of the database.
- `SHOW TABLES` lists tables, not views, so a view cannot be tested.
- Snowflake lists only the tables that the role may see. When a table is missing, check the
  role's grants.
- Snowflake returns at most 10,000 rows for these commands. A list of exactly 10,000 tables or
  columns may be cut short, so the run stops with exit 2. Name the schema in `--source` to list
  fewer tables.

### Use a read-only Snowflake role

A role that can only read is your main safeguard. Grant it the warehouse, the database, the
schema and read access to its tables, then give it to the user:

```sql
CREATE ROLE contract_tests;
GRANT USAGE ON WAREHOUSE testing TO ROLE contract_tests;
GRANT USAGE ON DATABASE shop TO ROLE contract_tests;
GRANT USAGE ON SCHEMA shop.sales TO ROLE contract_tests;
GRANT SELECT ON ALL TABLES IN SCHEMA shop.sales TO ROLE contract_tests;
GRANT SELECT ON FUTURE TABLES IN SCHEMA shop.sales TO ROLE contract_tests;
GRANT ROLE contract_tests TO USER analyst;
```

Then add `role=CONTRACT_TESTS` to the URL, or `role` to the profile.

### Snowflake column types

The client reads the column types from `SHOW COLUMNS`:

- `NUMBER(p,0)` follows the same integer rule as PostgreSQL `numeric(p,0)`. `INT` and `BIGINT`
  are `NUMBER(38,0)`, so a contract `integer` passes with a note.
- `TIMESTAMP_LTZ` and `TIMESTAMP_TZ` values are compared in UTC, `TIMESTAMP_NTZ` values as
  they are. Timestamps and times keep 6 fraction digits.
- `FLOAT`, `DOUBLE` and `REAL` are 64-bit floats.
- `VARIANT`, `OBJECT`, `ARRAY`, `GEOGRAPHY`, `GEOMETRY` and `VECTOR` cannot be compared. The
  report marks such a column as "type not comparable", as described in
  [How column types are compared](#how-column-types-are-compared).

## Databricks

The `databricks` extra tests tables and views of Databricks Unity Catalog. Outside Databricks,
it reads through the official `databricks-sql-connector` on a SQL warehouse or cluster. Inside a
Databricks notebook or job, it uses the running Spark session. The extra works on Python 3.11 to
3.14. Databricks support is tested against a faithful simulation of the official connector and
of a Spark session, not against a live workspace.

With `WHEEL` set as in [Install a database extra](#install-a-database-extra):

```bash
uv tool install "contractum[databricks] @ $WHEEL"
read -rs CONTRACTUM_SOURCE_TOKEN && export CONTRACTUM_SOURCE_TOKEN
contractum test --contract-file contracts/orders.yaml \
  --source "databricks://adb-1234567890123456.7.azuredatabricks.net/main/sales?http_path=/sql/1.0/warehouses/abc123def456" \
  --table orders
```

### Databricks URL and profile

The URL has the form `databricks://HOST/CATALOG/SCHEMA`. `HOST` is the workspace host name, such
as `adb-1234567890123456.7.azuredatabricks.net`. The schema is optional, and the URL takes no port
and no user name. It takes these query options:

- `http_path`: the SQL warehouse or cluster that runs the statements, as shown in its connection
  details, such as `/sql/1.0/warehouses/abc123def456`. Every URL with a host needs it.
- `auth`: how to sign in: `pat` or `m2m`. Without it, the client uses `m2m` when `client_id` is
  set, and `pat` otherwise.
- `client_id`: the application ID of the service principal, for `auth=m2m` only

A Databricks profile takes the keys `kind = "databricks"`, `host`, `catalog`, `schema`,
`http_path`, `auth` and `client_id`:

```toml
[sources.prod-dbx]
kind = "databricks"
host = "adb-1234567890123456.7.azuredatabricks.net"
catalog = "main"
schema = "sales"
http_path = "/sql/1.0/warehouses/abc123def456"
auth = "m2m"
client_id = "6a1c0d2e-0000-4000-8000-000000000000"
```

`databricks:///CATALOG/SCHEMA`, with no host, means the Spark session of the notebook or job the
code runs in. See [Inside a Databricks notebook or job](#inside-a-databricks-notebook-or-job).

### Sign in to Databricks

The client signs in with a personal access token or an OAuth service principal. It never opens a
browser: without the token or the secret, the run stops with exit 2 before it connects.

| `auth` | Sign-in | Where the secret comes from |
|--------|---------|-----------------------------|
| `pat` | a personal access token | `CONTRACTUM_SOURCE_TOKEN`, `CONTRACTUM_SOURCE_<NAME>_TOKEN` or the OS keyring |
| `m2m` | an OAuth service principal: `client_id` and its OAuth secret | `CONTRACTUM_SOURCE_CLIENT_SECRET`, `CONTRACTUM_SOURCE_<NAME>_CLIENT_SECRET` or the OS keyring |

In the OS keyring, the user name of a URL source has the form
`databricks://adb-1234567890123456.7.azuredatabricks.net/main`.

The client passes every setting to the connector itself. No `~/.databrickscfg` file and no
`DATABRICKS_*` variable, such as `DATABRICKS_TOKEN` or `DATABRICKS_HOST`, takes part in the
sign-in. The connector's telemetry is turned off. The connection uses the connector's default
transport security, which is HTTPS with a verified server certificate.

### Databricks compute and billing

- **One notice before connecting.** Every statement runs on the SQL warehouse or cluster of
  `http_path`, catalog reads included. Before it connects, the client prints one line on stderr
  that names it. A stopped warehouse starts, and Databricks may bill for it.
- **Short retries.** The client gives up on a warehouse that does not answer after about 60
  seconds, not after the connector's default of 15 minutes. If a stopped warehouse takes longer
  to start, start it first or run the test again.
- **No retries after a timeout.** When the time limit stops a statement, the client cancels it
  and does not run it again. Every statement also stops on the server after 600 seconds.

### Inside a Databricks notebook or job

In a notebook or job, give the source without a host. The client then uses the running Spark
session and needs no token or secret. It reads with the Unity Catalog rights of whoever runs the
notebook or job.

Install the extra from the wheel of release `v1.4.0` or later, in its own cell at the top of the
notebook. The cluster must be able to download from `github.com`. Databricks resets the
notebook's Python state after the install:

```python
%pip install "contractum[databricks] @ https://github.com/rkisliak/contractum/releases/download/v1.4.0/contractum-1.4.0-py3-none-any.whl"
```

Then test the table in the next cell:

```python
from contractum import connect, run_test, TestOptions

with connect("databricks:///main/sales") as live:
    report = run_test("/Workspace/contracts/orders.yaml", live, options=TestOptions(table="orders"))
print(report.summary_text())
```

- The client finds the session through `DATABRICKS_RUNTIME_VERSION`, which Databricks sets on its
  clusters, or through an active Spark session. Outside Databricks, a source without a host stops
  with exit 2.
- Inside a notebook or job, name the schema in the source or in the table name:
  `databricks:///main/sales`, or `--table sales.orders`.
- The client installs no Spark package. It uses the one of the runtime.
- When the time limit is up, the client interrupts its own Spark operation. A session that
  cannot interrupt one keeps reading until the rows arrive, which the row limit bounds.

### Databricks table names

The client lists the tables of the schema from `CATALOG.information_schema.tables` and matches the
name itself: the exact spelling first, then one table that differs only in case. Inside a notebook
or job, it lists them with the Spark catalog instead.

- Without a schema in the name, the client looks in the schema of `--source`. Outside a notebook
  or job, a source that names no schema makes it look in every schema of the catalog.
- Only Unity Catalog has an information schema, so the `hive_metastore` catalog cannot be read
  from outside Databricks.
- Databricks lists only the tables that the principal may see. When a table is missing, check its
  grants.

### Databricks column types

Outside Databricks, the client reads the columns with `DESCRIBE TABLE EXTENDED ... AS JSON`, which
has each column's NOT NULL marker. It needs Databricks SQL or Databricks Runtime 16.2 or newer.
When that statement fails, the client reads `CATALOG.information_schema.columns` instead. The
report names the one that answered, as `columns_from` in the JSON source block. Inside a notebook
or job, the columns come from the Spark table schema.

- `decimal(p,0)` follows the same integer rule as PostgreSQL `numeric(p,0)`.
- `TIMESTAMP` values are compared in UTC, `TIMESTAMP_NTZ` values as they are.
- Arrays, maps and structs map to lists, maps and structs of their element types.
- `VARIANT`, `INTERVAL` and `VOID` cannot be compared. The report marks such a column as "type not
  comparable", as described in [How column types are compared](#how-column-types-are-compared).

### Use a read-only Databricks principal

A principal that can only read is your main safeguard. Grant it the catalog, the schema and read
access to its tables, and let it use the warehouse:

```sql
GRANT USE CATALOG ON CATALOG main TO `contract-tests`;
GRANT USE SCHEMA ON SCHEMA main.sales TO `contract-tests`;
GRANT SELECT ON SCHEMA main.sales TO `contract-tests`;
```

`contract-tests` is the service principal or group that runs the tests. Give it the **Can use**
permission on the SQL warehouse in the warehouse's permission settings. `SELECT` on the schema
also covers tables you add later.
