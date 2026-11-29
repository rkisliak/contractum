# Test a live table

For data engineers who want to check a database table against a contract where the table lives,
without exporting it to a file first. This page covers PostgreSQL. For files, DataFrames, reports
and exit codes, see [SDK and CLI](sdk-cli.md).

## Install the PostgreSQL extra

The base package installs no database driver. Install the `postgres` extra, with `WHEEL` set to
the release URL as shown in [Install](sdk-cli.md#install):

```bash
uv tool install "contractum[postgres] @ $WHEEL"
```

Without the extra, `--source` stops with exit 2 and names the extra to install.

## Run a first test

Put the database password in `CONTRACTUM_SOURCE_PASSWORD`, then point `--source` at the
database:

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

- `connect` opens the connection, `sign-in` signs in with the password, and `structure` reads the
  catalog. With `--table` it reads the columns of that table; without it, it lists the tables of
  the schema.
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
the end. See [Library use](sdk-cli.md#library-use) and [pytest plugin](sdk-cli.md#pytest-plugin).

## Connect with a URL or a saved profile

`--source` takes a database URL or the name of a saved source profile.

The URL has the form `postgresql://USER@HOST:PORT/DATABASE`. `postgres://` works too, and the
port defaults to 5432. Two query options are accepted:

- `sslmode`: `verify-full`, `verify-ca` or `require`. A local host also takes `disable`, `allow`
  and `prefer`.
- `sslrootcert`: the path of the CA certificate file that signs the server certificate

See [Connection security](#connection-security) for what the client does when you leave them out.

```bash
contractum test --contract-file contracts/orders.yaml \
  --source "postgresql://analyst@db.example.com/shop?sslmode=verify-full" --table public.orders
```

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

A profile has its own password variable: `prod-pg` uses `CONTRACTUM_SOURCE_PROD_PG_PASSWORD`.

A PostgreSQL profile takes the keys `kind`, `host`, `port`, `database`, `username`, `sslmode` and
`sslrootcert`. The `contractum config` commands manage server profiles only and keep these tables
as they are.

The client refuses these with exit 2 before it connects, and never repeats the value:

- a password in the URL, such as `postgresql://analyst:PASSWORD@...`
- a query option or profile key whose name contains `password`, `passwd`, `pwd`, `secret`,
  `token`, `key` or `passphrase`. The message names the environment variable and the OS keyring
  entry to use instead.
- any other query option or profile key that PostgreSQL does not take, so a typo cannot drop a
  setting silently
- an empty `--source`, a port outside 1 to 65535, and control characters

## Where the password comes from

The client takes the password from the first of these that holds one, and reads no file:

1. An environment variable: `CONTRACTUM_SOURCE_PASSWORD` for a URL, or
   `CONTRACTUM_SOURCE_<NAME>_PASSWORD` for a saved profile. `NAME` is the profile name in upper
   case, with `-` written as `_`.
2. The OS keyring, service `contractum-source`. The user name is the profile name, or
   `postgres://USER@HOST:PORT/DATABASE` for a URL, such as
   `postgres://analyst@db.example.com:5432/shop`.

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

The password never appears in the output, the reports or the logs. The client masks it as `***`
in every message, including database errors and the `CONTRACTUM_DEBUG=1` traceback. It does not
read `PGPASSWORD`, `~/.pgpass` or a PostgreSQL service file.

## Connection security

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
| `sslmode=disable`, `allow` or `prefer` | no connection: exit 2, because these modes can send the password unprotected |

A local host (`localhost`, `127.0.0.1` or `::1`) keeps the PostgreSQL defaults, so a database in a
local container works without TLS. The report shows the TLS mode in its source block.

The client ignores the PostgreSQL client files and variables that could change where it connects
or how it signs in:

- It reads no `~/.pgpass` file and never uses `PGPASSWORD`.
- It reads no service file. It stops with exit 2 while `PGSERVICE` is set.
- Host, port, database, password and session settings are always passed explicitly, so `PGHOST`,
  `PGPORT` and `PGOPTIONS` change nothing.

The system trusted certificates need libpq 16 or newer. The PostgreSQL extra installs psycopg
with its own libpq, which is new enough. With an older system libpq, set `sslrootcert` to a CA
file.

## Choose the table

The client takes the table name from the first of these that is set:

1. `--table NAME`
2. the `physicalName` of the contract's schema object
3. the `name` of the schema object

A name is `TABLE` or `SCHEMA.TABLE`. `DATABASE.SCHEMA.TABLE` also works when `DATABASE` is the
one in `--source`. Put a part that holds a dot in double quotes: `"sales.eu".orders`. Each part
has at most 128 characters. A name with more than three parts, an empty part, or a control or
invisible formatting character is refused before any statement is sent.

The client looks the name up in the database catalog: the exact spelling first, then a single
table name that differs only in case. The schema name must match exactly. When two tables differ
only in case and neither matches exactly, the run stops and names both. Without a schema it
searches every schema except the system schemas. When more than one schema holds a table of that name, the run stops and lists
the schemas: add the schema to the name. Tables, views, materialized views, partitioned tables and
foreign tables can be tested.

## Schema only or a sample

With `--schema-only`, the client reads the column names, types and NOT NULL markers from the
catalog and compares them with the contract. It reads no row of the table.

Without it, the client reads the first 10,000 rows of the columns the contract uses, or the first
`--limit N` rows, and runs the checks on them. See [Limits and timeouts](#limits-and-timeouts). A contract that uses no column reads only the
table's first column, to count the rows. The first rows are the rows PostgreSQL returns
first, not a random sample, and `--sample` is refused. The client asks for one row more than the
limit: a table that fits inside the limit is read whole, and the report shows its row count.

When the table has more rows than were read, checks that need every row never pass. Unique,
primary-key and duplicate checks fail on a violation in the rows read and are skipped otherwise.
Row-count checks are skipped. See "Samples and limited reads" in
[SDK and CLI](sdk-cli.md#test-data).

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

The client reads these PostgreSQL types as text, so a contract `string` matches them:

| Type | Text the checks see |
|------|---------------------|
| `uuid` | `0b6c1f3e-6f8a-4c7b-9a51-2d4e8f9a7c10` |
| `json`, `jsonb` | the JSON with sorted keys |
| `inet` | `10.1.2.3/24` |
| enum types | the label, such as `paid` |
| `money` | the amount as PostgreSQL prints it, such as `$12.50` |
| `interval` | the length, such as `1 day, 2:00:00` |

Arrays map to lists of their element type, such as `integer[]` to a list of integers.

Some types cannot be compared, such as `xml`, `point`, `time with time zone` or a `numeric` with
more than 38 digits. The report marks such a column as "type not comparable" and names its type.
Every check on that column is skipped, and the client does not read its values. The rest of the
table is still tested, and a column the contract does not use never stops the run. A skipped
check is never a pass: add `--fail-on-skipped` to make skipped checks fail the run.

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
it for you. When the time is up, the client cancels the running query on the server.

When the size or time limit stops the read, the client tests the rows it already read. The
report shows the number of rows read and why the read stopped, and the command prints a warning.
When the time is up before the first row arrives, the run stops with exit 2.

The size limit stops a wide table long before 1,000,000 rows. A table of 50 columns reaches
256 MiB after about 250,000 rows. A narrow table of 5 columns reads 1,000,000 rows in about 5
seconds on a laptop. On a slow network or a busy server, a large `--limit` may need a larger `--timeout`.

## Read-only by design

The client only reads. It sends fixed catalog queries and one `SELECT` that lists the columns by
name and ends with a `LIMIT`. There is no option for your own SQL, and nothing from the contract
or the command line is run as SQL.

- **Every statement is checked.** The client parses each statement and compares it with the fixed
  query it must match before sending it. A second statement, a write, a lock, `SELECT ... INTO` or
  any function call stops the run.
- **The session is read-only.** PostgreSQL runs every statement in a read-only transaction, so a
  write would fail on the server too.
- **Names stay data.** Table and column names from the contract are looked up in the catalog as
  values, never pasted into SQL. Only the names the catalog returns are quoted into the `SELECT`.
- **A wrong name stops the run first.** A name that matches no table, or more than one, stops
  the run before any query reads the table.
- **Schema only reads no row.** With `--schema-only`, the client reads only the catalog.
- **Credentials.** The password is passed to the driver on its own, never inside a connection
  string. The client stops with exit 2 while `PGSERVICE` is set, because libpq would then read
  a service file.
- **Error messages.** They show what the database reported, with every password masked as `***`.
- **Timeouts.** Connecting gives up after 30 seconds, and reading the rows after the
  `--timeout` limit. See [Limits and timeouts](#limits-and-timeouts).

### Use a read-only login

A login that can only read is your main safeguard. The checks in the client are a second layer.
Create a login for testing and grant it read access to the schemas you test:

```sql
CREATE ROLE contract_tests LOGIN PASSWORD '<password>';
GRANT CONNECT ON DATABASE shop TO contract_tests;
GRANT USAGE ON SCHEMA sales TO contract_tests;
GRANT SELECT ON ALL TABLES IN SCHEMA sales TO contract_tests;
```

`GRANT SELECT ON ALL TABLES` covers the tables that exist now. Repeat it after you add tables, or
run `ALTER DEFAULT PRIVILEGES IN SCHEMA sales GRANT SELECT ON TABLES TO contract_tests` as the
owner of the new tables.
