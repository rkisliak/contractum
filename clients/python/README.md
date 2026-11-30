# `contractum`

`contractum` is the Python SDK and CLI for data engineers who use published Contractum data
contracts. It fetches the Latest, an older or the upcoming Preview version of a contract and pins
it in a lock file. Then it tests your own data against the contract: from the command line, from
Python, from pytest or from CI. The client is read-only and never writes to the server.

## Install

You need Python 3.11 or newer. `contractum` is not on a package index: every Contractum release
attaches the wheel to its entry on the
[GitHub Releases page](https://github.com/rkisliak/contractum/releases). This example pins
release `v1.4.0`:

```bash
WHEEL=https://github.com/rkisliak/contractum/releases/download/v1.4.0/contractum-1.4.0-py3-none-any.whl
uv tool install "$WHEEL"
contractum --version
```

`pip install "$WHEEL"` installs it into the active environment instead. Use the client of the
release your server runs: the two share one version number.

The base package installs no database driver. To test a live table, install the extra of its
database from the wheel of release `v1.4.0` or later, such as
`uv tool install "contractum[postgres] @ $WHEEL"`:

- `contractum[postgres]` for PostgreSQL
- `contractum[sqlserver]` for SQL Server, Azure SQL and Fabric
- `contractum[snowflake]` for Snowflake
- `contractum[databricks]` for Databricks
- `contractum[live]` for all four

## Quickstart

Point the client at your server, sign in with a personal access token, pin a contract and test a
file against it:

```bash
contractum config set url https://contractum.example.com
printf '%s' "$TOKEN" | contractum login --token -     # a personal access token
contractum pull payments.orders@1.4.0                 # writes contracts/ and contractum.lock
contractum test data/orders.parquet --contract payments.orders --frozen --junit report.xml
```

- Create the token in the web UI: open the account menu (your initials) and choose
  **Access tokens**.
- Pipelines set `CONTRACTUM_URL` and `CONTRACTUM_TOKEN` instead of signing in.
- The exit code is 0 when the data matches the contract, 1 when it does not and 2 on any other
  error.

The same checks run from Python:

```python
from contractum import Client, assert_conforms, connect

with Client.from_env() as client:
    contract = client.get("payments.orders")
    assert_conforms(load_orders(), contract)
    # A live table needs the postgres extra.
    with connect("postgresql://analyst@db.example.com:5432/shop") as live:
        assert_conforms(live, contract, table="public.orders")
```

## Documentation

- [SDK and CLI guide](https://github.com/rkisliak/contractum/blob/main/docs/user/sdk-cli.md)
  (`docs/user/sdk-cli.md`): install options, sign-in, every command, reports and exit codes, the
  pytest plugin, CI recipes and troubleshooting.
- [Test a live table](https://github.com/rkisliak/contractum/blob/main/docs/user/live-sources.md)
  (`docs/user/live-sources.md`): PostgreSQL, SQL Server, Snowflake and Databricks.

## License

`contractum` (this directory) is licensed under the Apache License 2.0: see `LICENSE` and
`NOTICE`. The Contractum server in the rest of the repository keeps its own license.
