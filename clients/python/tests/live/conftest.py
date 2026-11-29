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
