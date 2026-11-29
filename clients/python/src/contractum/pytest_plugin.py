"""The pytest plugin: ``contractum_contract``, ``contractum_client`` and ``contractum_source``.

It is registered through the ``pytest11`` entry point and costs nothing unless a fixture is
requested: this module imports only the standard library and pytest, and registers no hooks that
run per test. ``-p no:contractum`` switches it off.

Options: ``--contractum-frozen`` (or ``CONTRACTUM_FROZEN=1``) reads the versions pinned in the
lock, ``--contractum-lock PATH`` (ini ``contractum_lock``) names the lock file and
``--contractum-offline`` never touches the network.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

import pytest

from contractum.pytest_support import (
    DEFAULT_LOCK_NAME,
    ContractResolver,
    SourceConnections,
    assert_conforms,
    error_text,
)

if TYPE_CHECKING:
    from contractum.client import Client
    from contractum.contracts import ContractVersion
    from contractum.sources.live import LiveSource

__all__ = [
    "assert_conforms",
    "contractum_client",
    "contractum_contract",
    "contractum_source",
    "pytest_addoption",
]


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("contractum", "Contractum data contracts")
    group.addoption(
        "--contractum-frozen",
        action="store_true",
        default=False,
        help="Read contract versions from the lock file instead of resolving latest or preview.",
    )
    group.addoption(
        "--contractum-lock",
        action="store",
        default=None,
        metavar="PATH",
        help=f"The lock file read by --contractum-frozen (default {DEFAULT_LOCK_NAME}).",
    )
    group.addoption(
        "--contractum-offline",
        action="store_true",
        default=False,
        help="Use only the lock, the pulled files and the cache; never touch the network.",
    )
    parser.addini(
        "contractum_lock",
        help=f"Contractum lock file, relative to the rootdir (default {DEFAULT_LOCK_NAME}).",
        default=DEFAULT_LOCK_NAME,
    )


@pytest.fixture(scope="session")
def _contractum_resolver(pytestconfig: pytest.Config) -> Iterator[ContractResolver]:
    resolver = ContractResolver(pytestconfig)
    yield resolver
    resolver.close()


@pytest.fixture(scope="session")
def contractum_client(_contractum_resolver: ContractResolver) -> Client:
    """The session's Contractum client, built from ``CONTRACTUM_*`` and the profile file."""
    return _contractum_resolver.client()


@pytest.fixture(scope="session")
def contractum_contract(
    _contractum_resolver: ContractResolver,
) -> Callable[[str], ContractVersion]:
    """A function that returns the ``ContractVersion`` for a reference, fetched once per session.

    Example: ``contract = contractum_contract("payments.orders")``.
    """

    def get(ref: str) -> ContractVersion:
        from contractum.errors import ContractumError

        try:
            return _contractum_resolver.get(ref)
        except ContractumError as exc:
            pytest.fail(
                f"contractum: cannot get contract {ref!r}: {error_text(exc)}", pytrace=False
            )

    return get


@pytest.fixture(scope="session")
def contractum_source() -> Iterator[Callable[[str], LiveSource]]:
    """A function that returns the open live source for a URL or a saved source profile name.

    Each source connects once per session (once per worker process under pytest-xdist) and every
    connection is closed when the session ends. A source that cannot be opened fails the test
    with the redacted error and its hint, and is not tried again in the same session.

    Example: ``assert_conforms(contractum_source("prod-pg"), contract, table="public.orders")``.
    """
    connections = SourceConnections()

    def get(source: str) -> LiveSource:
        from contractum.errors import ContractumError

        try:
            return connections.get(source)
        except ContractumError as exc:
            pytest.fail(f"contractum: cannot connect to source: {error_text(exc)}", pytrace=False)

    yield get
    errors = connections.close()
    if errors:
        reasons = "; ".join(error_text(exc) for exc in errors)
        pytest.fail(f"contractum: cannot close a source: {reasons}", pytrace=False)
