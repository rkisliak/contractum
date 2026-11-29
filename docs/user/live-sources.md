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

The result is the same report as for a file. The exit codes are the same too: 0 when every check
passed, 1 when the data does not match, 2 on any error.

- The URL has the form `postgresql://USER@HOST:PORT/DATABASE`. `postgres://` works too, and the
  port defaults to 5432. `--source` also takes the name of a saved `[sources.NAME]` profile.
- The password comes only from `CONTRACTUM_SOURCE_PASSWORD`. A URL that carries a password, or a
  query option other than `sslmode` and `sslrootcert`, is refused with exit 2 before the client
  connects.
- Give either a `DATA` file or `--source`, not both.

## Choose the table

The client takes the table name from the first of these that is set:

1. `--table NAME`
2. the `physicalName` of the contract's schema object
3. the `name` of the schema object

A name is `TABLE` or `SCHEMA.TABLE`. `DATABASE.SCHEMA.TABLE` also works when `DATABASE` is the
one in `--source`. Put a part that holds a dot in double quotes: `"sales.eu".orders`. Each part
has at most 128 characters. The client looks the name up in the database catalog: the exact spelling first,
then a single match that differs only in case. Without a schema it searches every schema except
the system schemas. When more than one schema holds a table of that name, the run stops and lists
the schemas: add the schema to the name. Tables, views, materialized views, partitioned tables and
foreign tables can be tested.

## Schema only or a sample

With `--schema-only`, the client reads the column names, types and NOT NULL markers from the
catalog and compares them with the contract. It reads no row of the table.

Without it, the client reads the first 10,000 rows of the columns the contract uses, or the first
`--limit N` rows, and runs the checks on them. The first rows are the rows PostgreSQL returns
first, not a random sample, and `--sample` is refused. The client asks for one row more than the
limit: a table that fits inside the limit is read whole, and the report shows its row count.

When the table has more rows than were read, checks that need every row never pass. Unique,
primary-key and duplicate checks fail on a violation in the rows read and are skipped otherwise.
Row-count checks are skipped. See "Samples and limited reads" in
[SDK and CLI](sdk-cli.md#test-data).

The client maps these column types: `smallint`, `integer`, `bigint`, `numeric`, `real`,
`double precision`, `char`, `varchar`, `text`, `boolean`, `date`, `time`, `timestamp`,
`timestamptz`, `bytea` and arrays of them. A column of another type, such as `jsonb`, `uuid` or an
enum, stops the run with exit 2 and names the column.

## What the client sends to the database

- **Read-only.** The session runs every statement in a read-only transaction. The client sends
  only fixed catalog queries and one `SELECT` of named columns with a `LIMIT`. It never runs SQL
  from the contract or the command line.
- **Names stay data.** Table and column names from the contract are looked up in the catalog as
  values. Only the names the catalog returns are quoted into the `SELECT`.
- **Credentials.** The password is passed to the driver on its own, never inside a connection
  string. The client does not read `~/.pgpass`, and error messages show only the kind of error.
- **Timeouts.** Connecting gives up after 30 seconds, and each statement after 60 seconds.

Use a database login that can only read the tables you test.
