"""Database containers for the live tests (tests/live, marker ``live`` by path).

Each fixture starts its own container through testcontainers and removes it at the end of the
module; it touches no other container, image, network or volume. Without Docker the tests skip,
unless ``CONTRACTUM_REQUIRE_DOCKER=1`` asks for a failure instead. A missing driver skips too,
unless ``CONTRACTUM_REQUIRE_ALL_EXTRAS=1`` (see ``support.drivers``).
"""

from __future__ import annotations

import os
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

import pytest
from support.drivers import require_driver

REQUIRE_DOCKER = "CONTRACTUM_REQUIRE_DOCKER"

POSTGRES_ROWS = [
    (1, "10.50", "new"),
    (2, "20.00", "paid"),
    (3, "0.99", "paid"),
]
_POSTGRES_SETUP = [
    "CREATE TABLE public.orders (id integer NOT NULL, amount numeric(12,2) NOT NULL, "
    "status varchar(20) NOT NULL, created_at timestamptz)",
    "CREATE TABLE public.orders_bad (LIKE public.orders)",
]
_CONNECT_DEADLINE = 90.0


def _docker_answers() -> bool:
    try:
        import docker

        docker.from_env().ping()
    except Exception:
        return False
    return True


def require_docker() -> None:
    """Skip without Docker, or fail when ``CONTRACTUM_REQUIRE_DOCKER=1``."""
    if _docker_answers():
        return
    if os.environ.get(REQUIRE_DOCKER) == "1":
        pytest.fail(f"Docker is not available and {REQUIRE_DOCKER}=1")
    pytest.skip("Docker is not available")


@contextmanager
def postgres_container(image: str) -> Iterator[dict[str, Any]]:
    """A fresh container of ``image``, removed at the end; yields host, port and password."""
    psycopg = require_driver("psycopg")
    require_docker()
    from testcontainers.core.container import DockerContainer

    password = secrets.token_hex(8)
    container = (
        DockerContainer(image).with_env("POSTGRES_PASSWORD", password).with_exposed_ports(5432)
    )
    with container:
        host = container.get_container_host_ip()
        port = int(container.get_exposed_port(5432))
        with _wait_for_postgres(psycopg, host, port, password):
            pass
        yield {"host": host, "port": port, "password": password}


@pytest.fixture(scope="session")
def start_postgres() -> Callable[[str], AbstractContextManager[dict[str, Any]]]:
    """``postgres_container`` for test modules that start their own images."""
    return postgres_container


@pytest.fixture(scope="module")
def postgres() -> Iterator[dict[str, Any]]:
    """A fresh postgres:18 with public.orders (conforming) and public.orders_bad (one bad row)."""
    psycopg = require_driver("psycopg")
    with postgres_container("postgres:18") as server:
        host, port, password = server["host"], server["port"], server["password"]
        with _wait_for_postgres(psycopg, host, port, password) as conn:
            for statement in _POSTGRES_SETUP:
                conn.execute(statement)
            for table, rows in (
                ("orders", POSTGRES_ROWS),
                ("orders_bad", [*POSTGRES_ROWS, (4, "-5.00", "new")]),
            ):
                for row in rows:
                    conn.execute(
                        psycopg.sql.SQL("INSERT INTO public.{} VALUES (%s, %s, %s, now())").format(
                            psycopg.sql.Identifier(table)
                        ),
                        row,
                    )
            conn.commit()
        yield server


def _wait_for_postgres(psycopg: Any, host: str, port: int, password: str) -> Any:
    deadline = time.monotonic() + _CONNECT_DEADLINE
    while True:
        try:
            conn = psycopg.connect(
                host=host, port=port, dbname="postgres", user="postgres", password=password
            )
            conn.execute("SELECT 1")
            return conn
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


# --- SQL Server -----------------------------------------------------------------------------------

SQLSERVER_IMAGE = "mcr.microsoft.com/mssql/server:2022-latest"
# The read-only login's password holds every ODBC special character and a space.
SQLSERVER_READER_PASSWORD = "Rd1;b}c{=d e"
_SQLSERVER_DEADLINE = 180.0
_SQLSERVER_SETUP = [
    "CREATE TABLE dbo.typed (a tinyint, b smallint, c int NOT NULL, d bigint, e bit, f float, "
    "g real, h decimal(12,2), i decimal(10,0), j money, k smallmoney, l nvarchar(max), "
    "m varchar(40), n uniqueidentifier, o datetime2(7), p datetime, q datetimeoffset(7), r date, "
    "s time(7), t varbinary(max), u xml)",
    "INSERT INTO dbo.typed VALUES (255, -3, 7, 9000000000, 1, 1.5, 2.5, 1234.56, 9999999999, "
    "12.3456, 1.25, N'héllo', 'abc', '0B6C1F3E-6F8A-4C7B-9A51-2D4E8F9A7C10', "
    "'2024-01-02 03:04:05.1234567', '2024-01-02 03:04:05.123', "
    "'2024-01-02 03:04:05.1234567 +02:00', '2024-01-02', '03:04:05.1234567', 0x0102, '<a/>')",
    "INSERT INTO dbo.typed (c) VALUES (8)",
    "CREATE TABLE dbo.orders (id int NOT NULL, amount decimal(12,2) NOT NULL, "
    "status varchar(20) NOT NULL)",
    "INSERT INTO dbo.orders VALUES (1, 10.50, 'new'), (2, 20.00, 'paid'), (3, 0.99, 'paid')",
    "CREATE TABLE dbo.t25 (id int NOT NULL)",
    "INSERT INTO dbo.t25 SELECT TOP 25 ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) "
    "FROM sys.all_columns",
    "CREATE TABLE dbo.nums (id int NOT NULL)",
    "INSERT INTO dbo.nums SELECT TOP 20000 ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) "
    "FROM sys.all_columns AS a CROSS JOIN sys.all_columns AS b",
    # Rows arrive at once for a while, then never again (a scan whose filter never matches).
    "CREATE VIEW dbo.slow AS SELECT id FROM dbo.nums UNION ALL SELECT a.object_id "
    "FROM sys.all_columns AS a CROSS JOIN sys.all_columns AS b CROSS JOIN sys.all_columns AS c "
    "WHERE a.column_id + b.column_id * 7 + c.column_id * 13 = -1",
    # No row ever arrives.
    "CREATE VIEW dbo.stuck AS SELECT a.object_id AS id "
    "FROM sys.all_columns AS a CROSS JOIN sys.all_columns AS b CROSS JOIN sys.all_columns AS c "
    "WHERE a.column_id + b.column_id * 7 + c.column_id * 13 = -1",
]


def sqlserver_connection_string(server: dict[str, Any], user: str, password: str) -> str:
    """An ODBC connection string for the test container (self-signed certificate trusted)."""

    def braced(value: str) -> str:
        return "{" + value.replace("}", "}}") + "}"

    host, port = server["host"], server["port"]
    return (
        f"Server={braced(f'tcp:{host},{port}')};Database={{shop}};"
        f"Encrypt=yes;TrustServerCertificate=yes;UID={braced(user)};PWD={braced(password)}"
    )


@pytest.fixture(scope="session")
def sqlserver() -> Iterator[dict[str, Any]]:
    """A fresh SQL Server 2022 with database ``shop`` and its test tables, removed at the end.

    Logins: ``sa`` (setup only), ``reader`` (``db_datareader``, password
    ``SQLSERVER_READER_PASSWORD``) and ``nobody`` (a database user with no permission).
    """
    mssql_python = require_driver("mssql_python")
    require_docker()
    from testcontainers.core.container import DockerContainer

    sa_password = f"Sa{secrets.token_hex(12)}!1"
    nobody_password = f"Nb{secrets.token_hex(12)}!1"
    container = (
        DockerContainer(SQLSERVER_IMAGE)
        .with_env("ACCEPT_EULA", "Y")
        .with_env("MSSQL_SA_PASSWORD", sa_password)
        .with_exposed_ports(1433)
    )
    with container:
        server: dict[str, Any] = {
            "host": container.get_container_host_ip(),
            "port": int(container.get_exposed_port(1433)),
            "sa_password": sa_password,
            "reader_password": SQLSERVER_READER_PASSWORD,
            "nobody_password": nobody_password,
        }
        master = sqlserver_connection_string(server, "sa", sa_password).replace(
            "Database={shop}", "Database={master}"
        )
        conn = _wait_for_sqlserver(mssql_python, master)
        cursor = conn.cursor()
        cursor.execute("CREATE DATABASE shop")
        for login, password in (("reader", SQLSERVER_READER_PASSWORD), ("nobody", nobody_password)):
            cursor.execute(f"CREATE LOGIN {login} WITH PASSWORD = '{password}', CHECK_POLICY = OFF")
        conn.close()
        conn = mssql_python.connect(
            sqlserver_connection_string(server, "sa", sa_password), autocommit=True
        )
        cursor = conn.cursor()
        for statement in _SQLSERVER_SETUP:
            cursor.execute(statement)
        cursor.execute("CREATE USER reader FOR LOGIN reader")
        cursor.execute("ALTER ROLE db_datareader ADD MEMBER reader")
        cursor.execute("CREATE USER nobody FOR LOGIN nobody")
        conn.close()
        yield server


def _wait_for_sqlserver(mssql_python: Any, connection_string: str) -> Any:
    deadline = time.monotonic() + _SQLSERVER_DEADLINE
    while True:
        try:
            conn = mssql_python.connect(connection_string, timeout=5, autocommit=True)
            conn.cursor().execute("SELECT 1")
            return conn
        except mssql_python.Error:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)
