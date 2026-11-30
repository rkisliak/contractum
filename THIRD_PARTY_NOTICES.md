# Third-party notices

This repository includes or bundles the following third-party components. They remain under
their own licenses, not under the [LICENSE](LICENSE) of this project.

| Component | Where | License |
|---|---|---|
| ODCS JSON Schemas v3.1.0 and v3.2.0 (Bitol, [open-data-contract-standard](https://github.com/bitol-io/open-data-contract-standard)), vendored unmodified at commit `04d1bfd2` | `shared/dc-odcs/src/dc_odcs/schemas/` | Apache License 2.0, full text in [`LICENSE-ODCS-Apache-2.0.txt`](shared/dc-odcs/src/dc_odcs/schemas/LICENSE-ODCS-Apache-2.0.txt) |
| Inter variable font (`@fontsource-variable/inter`) | bundled into the web UI | SIL Open Font License 1.1 |
| Saira font, weights 500 and 700 (`@fontsource/saira`), for the Contractum wordmark and the sign-in page | bundled into the web UI | SIL Open Font License 1.1 |
| Monaco Editor (`monaco-editor`) | bundled into the web UI | MIT |
| Swagger UI (`swagger-ui-dist` 5.35.0), downloaded from the npm registry with a pinned SHA-256 | the `api-docs` image | Apache License 2.0 |

The web UI also bundles its other npm dependencies, such as React. Every other dependency is
installed from PyPI or npm at build time, under its own license, at the exact versions pinned in
[`uv.lock`](uv.lock) and [`ui/pnpm-lock.yaml`](ui/pnpm-lock.yaml).

## Optional live-source extras

The database extras of the `contractum` Python package (`clients/python`) install the drivers in
the following table. You install them yourself from PyPI when you add an extra, such as `contractum[sqlserver]`;
`contractum[live]` installs all of them. The Contractum CLI image carries none of them, and no
Contractum image carries the SQL Server, Snowflake or Databricks drivers. The server images use
psycopg for their own databases, as listed in [`uv.lock`](uv.lock).

| Component | Where | License |
|---|---|---|
| psycopg and psycopg-binary | `clients/python` extra `postgres` | LGPL-3.0-only. The binary wheel bundles libpq (PostgreSQL License) and the libraries libpq uses, such as OpenSSL |
| mssql-python and mssql-python-rs (Microsoft) | `clients/python` extra `sqlserver` | MIT |
| Microsoft ODBC Driver 18 for SQL Server, in the `mssql-python-odbc` wheel that mssql-python installs | `clients/python` extra `sqlserver` | Microsoft Software License Terms for Microsoft ODBC Driver 18 for SQL Server, installed with the wheel as `MICROSOFT_ODBC_DRIVER_FOR_SQL_SERVER_LICENSE.txt`. By using the driver, you accept these terms. They allow use to develop and test your applications and set conditions on distribution. The wheel also carries the Microsoft Visual Studio 2017 tools license terms and unixODBC libraries (LGPL-2.1; on macOS also GNU libltdl, LGPL-2.0-or-later) |
| azure-identity (Microsoft), for Microsoft Entra sign-in | `clients/python` extra `sqlserver` | MIT |
| snowflake-connector-python | `clients/python` extra `snowflake` | Apache License 2.0 |
| databricks-sql-connector and databricks-sdk | `clients/python` extra `databricks` | Apache License 2.0; databricks-sdk also ships a `NOTICE` file |

Each package installs its license text with its metadata, except snowflake-connector-python and
mssql-python-rs, whose licenses are stated in their package metadata and on PyPI. An image or bundle that you build with the `sqlserver` extra
distributes the Microsoft ODBC driver, so read the distribution terms of its license first. One
built with the `postgres` extra distributes LGPL code.
