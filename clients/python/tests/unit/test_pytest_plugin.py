"""The pytest plugin: fixtures and ``assert_conforms`` in a real pytest session (pytester)."""

from __future__ import annotations

import importlib.metadata
import re
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from support.drivers import require_driver
from support.fake_server import FakeContractum
from support.live_fakes import CANARY_PASSWORD, CONNECTOR, FakeLiveSource, NoOpenSource
from support.pytest_project import project_server, write_project
from support.runs import BASE, orders_server

from contractum.errors import SourceError
from contractum.pytest_support import SourceConnections, redacted
from contractum.sources.live import CONNECTORS


def _frozen_args(lock: Path) -> list[str]:
    return ["--contractum-frozen", "--contractum-offline", "--contractum-lock", str(lock)]


def test_the_entry_point_registers_the_plugin_module() -> None:
    found = [
        entry.value
        for entry in importlib.metadata.entry_points(group="pytest11")
        if entry.name == "contractum"
    ]

    assert found == ["contractum.pytest_plugin"]


def test_a_conforming_dataset_passes_through_the_fixtures_offline_from_the_lock(
    pytester: pytest.Pytester, tmp_path: Path
) -> None:
    project = write_project(tmp_path / "project")
    pytester.makepyfile(
        f"""
        from contractum.pytest_support import assert_conforms

        def test_orders_conform(contractum_contract):
            contract = contractum_contract("payments.orders")
            report = assert_conforms({str(project.good)!r}, contract)
            assert report.summary.failed == 0
            assert contract.semver == "1.0.0"
        """
    )

    result = pytester.runpytest(*_frozen_args(project.lock))

    result.assert_outcomes(passed=1)


def test_a_non_conforming_dataset_fails_with_the_report_summary(
    pytester: pytest.Pytester, tmp_path: Path
) -> None:
    project = write_project(tmp_path / "project")
    pytester.makepyfile(
        f"""
        from contractum import assert_conforms

        def test_orders_conform(contractum_contract):
            assert_conforms({str(project.bad)!r}, contractum_contract("payments.orders"))
        """
    )

    result = pytester.runpytest(*_frozen_args(project.lock))

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*AssertionError: contract payments.orders@1.0.0 object orders*"])
    result.stdout.fnmatch_lines(["*failed orders.order_id.pattern*", "*row 2: BAD-1*"])


def test_the_plugin_imports_no_heavy_module_in_a_session_that_does_not_use_it(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    pytester.makepyfile(
        """
        import sys

        def test_nothing_heavy_was_imported():
            assert "contractum.pytest_plugin" in sys.modules
            for name in ("pyarrow", "httpx", "contractum.client", "contractum.testing"):
                assert name not in sys.modules, name

        def test_still_plain():
            assert 1 + 1 == 2
        """
    )

    result = pytester.runpytest_subprocess("-p", "contractum.pytest_plugin")

    result.assert_outcomes(passed=2)


def test_the_plugin_can_be_switched_off_and_other_tests_still_run(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        """
        def test_uses_the_fixture(contractum_contract):
            pass

        def test_plain():
            assert True
        """
    )

    result = pytester.runpytest("-p", "no:contractum")

    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*fixture 'contractum_contract' not found*"])


def test_the_lock_comes_from_the_ini_value_relative_to_the_rootdir(
    pytester: pytest.Pytester,
) -> None:
    project = write_project(pytester.path / "pins")
    pytester.makeini("[pytest]\ncontractum_lock = pins/contractum.lock\n")
    pytester.makepyfile(
        f"""
        from contractum import assert_conforms

        def test_conforms(contractum_contract):
            assert_conforms({str(project.good)!r}, contractum_contract("payments.orders"))
        """
    )

    result = pytester.runpytest("--contractum-frozen", "--contractum-offline")

    result.assert_outcomes(passed=1)


def test_frozen_mode_can_be_switched_on_by_the_environment(
    pytester: pytest.Pytester, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "project")
    monkeypatch.setenv("CONTRACTUM_FROZEN", "1")
    pytester.makepyfile(
        """
        def test_missing_reference(contractum_contract):
            contractum_contract("payments.missing")
        """
    )

    result = pytester.runpytest("--contractum-offline", "--contractum-lock", str(project.lock))

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*'payments.missing' is not pinned in contractum.lock*"])
    assert "offline mode cannot resolve" not in result.stdout.str()


def test_a_tampered_pulled_file_fails_with_the_lock_error(
    pytester: pytest.Pytester, tmp_path: Path
) -> None:
    project = write_project(tmp_path / "project", tamper=True)
    pytester.makepyfile(
        """
        def test_tampered(contractum_contract):
            contractum_contract("payments.orders")
        """
    )

    result = pytester.runpytest(*_frozen_args(project.lock))

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*cannot get contract 'payments.orders'*does not match the lock*"])


def test_an_offline_run_names_a_reference_missing_from_the_lock(
    pytester: pytest.Pytester, tmp_path: Path
) -> None:
    project = write_project(tmp_path / "project")
    pytester.makepyfile(
        """
        def test_missing(contractum_contract):
            contractum_contract("payments.missing")
        """
    )

    result = pytester.runpytest("--contractum-offline", "--contractum-lock", str(project.lock))

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        ["*'payments.missing' is not pinned in contractum.lock, and offline mode cannot resolve*"]
    )
    result.stdout.fnmatch_lines(["*pin it first: contractum pull payments.missing*"])


def _online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTRACTUM_URL", BASE)
    monkeypatch.setenv("CONTRACTUM_TOKEN", "dcp_0123456789abcdef_" + "T" * 43)


def _document_fetches(server: FakeContractum) -> list[str]:
    return [path for path in server.paths() if re.fullmatch(r".*/versions/[^/]+", path)]


def test_online_mode_fetches_a_reference_once_per_session(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _online(monkeypatch)
    server = orders_server()
    pytester.makepyfile(
        """
        def test_first(contractum_contract):
            assert contractum_contract("payments.orders").semver == "1.1.0"

        def test_second(contractum_contract):
            assert contractum_contract("payments.orders").semver == "1.1.0"
        """
    )

    with server:
        result = pytester.runpytest()

    result.assert_outcomes(passed=2)
    assert len(_document_fetches(server)) == 1


def test_the_client_fixture_is_the_one_the_contracts_come_from(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _online(monkeypatch)
    pytester.makepyfile(
        f"""
        def test_client(contractum_client, contractum_contract):
            assert contractum_client.url == {BASE!r}
            assert contractum_contract("payments.orders").semver == "1.1.0"
        """
    )

    with orders_server():
        result = pytester.runpytest()

    result.assert_outcomes(passed=1)


def test_online_mode_without_a_server_url_fails_with_the_configuration_error(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        """
        def test_no_url(contractum_contract):
            contractum_contract("payments.orders")
        """
    )

    result = pytester.runpytest()

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*cannot get contract 'payments.orders'*"])


def test_frozen_online_mode_verifies_the_pin_with_the_servers_hash_and_warns_when_deprecated(
    pytester: pytest.Pytester, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "project")
    monkeypatch.setenv("CONTRACTUM_TOKEN", "dcp_0123456789abcdef_" + "T" * 43)
    pytester.makepyfile(
        """
        import pytest
        from contractum.contracts import ContractDeprecationWarning

        def test_pinned(contractum_contract):
            with pytest.warns(ContractDeprecationWarning, match="deprecated"):
                assert contractum_contract("payments.orders").semver == "1.0.0"
        """
    )
    server = project_server(deprecated=True)

    with server:
        result = pytester.runpytest("--contractum-frozen", "--contractum-lock", str(project.lock))

    result.assert_outcomes(passed=1)
    assert any(path.endswith("/versions/1.0.0/metadata") for path in server.paths())
    assert not any(path.endswith("/contracts") for path in server.paths())


@pytest.fixture
def fake_sources(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``postgresql://`` sources open ``FakeLiveSource``; returns its open and close log."""
    log: list[str] = []
    monkeypatch.setitem(CONNECTORS, "postgres", CONNECTOR)
    monkeypatch.setattr(FakeLiveSource, "log", log)
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", CANARY_PASSWORD)
    return log


def test_a_source_is_opened_once_per_session_and_closed_at_the_end(
    pytester: pytest.Pytester, fake_sources: list[str]
) -> None:
    pytester.makepyfile(
        """
        def test_first(contractum_source):
            assert contractum_source("postgresql://u@db.example/shop").database == "shop"

        def test_second(contractum_source):
            first = contractum_source("postgresql://u@db.example/shop")
            assert first is contractum_source("postgresql://u@db.example/shop")
            assert contractum_source("postgresql://u@db.example/other").database == "other"
        """
    )

    result = pytester.runpytest()

    result.assert_outcomes(passed=2)
    assert sorted(fake_sources) == ["close other", "close shop", "open other", "open shop"]
    assert fake_sources.index("close shop") > fake_sources.index("open other")


def test_assert_conforms_tests_a_table_of_a_source_from_the_fixture(
    pytester: pytest.Pytester, tmp_path: Path, fake_sources: list[str]
) -> None:
    project = write_project(tmp_path / "project")
    pytester.makepyfile(
        f"""
        from contractum import assert_conforms

        def test_good(contractum_source):
            live = contractum_source("postgresql://u@db.example/shop")
            report = assert_conforms(live, {str(project.contract_file)!r}, table="public.orders")
            assert report.dataset.source.object == "public.orders"

        def test_bad(contractum_source):
            live = contractum_source("postgresql://u@db.example/bad")
            assert_conforms(live, {str(project.contract_file)!r}, table="public.orders")
        """
    )

    result = pytester.runpytest()

    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        [
            "*AssertionError: contract payments.orders@1.0.0 object orders*",
            "*all 4 rows of the table*",
            "*failed orders.order_id.required*",
        ]
    )


def test_a_refused_sign_in_fails_each_test_with_the_redacted_error_and_is_tried_once(
    pytester: pytest.Pytester, fake_sources: list[str], assert_no_secret: Callable[..., None]
) -> None:
    pytester.makepyfile(
        """
        def test_first(contractum_source):
            contractum_source("postgresql://u@db.example/refused")

        def test_second(contractum_source):
            contractum_source("postgresql://u@db.example/refused")
        """
    )

    # -rN: no short test summary, whose lines are cut to the terminal width, so the message
    # count below depends only on the two failure sections, not on how wide the terminal is.
    result = pytester.runpytest("-rN")

    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(
        [
            "*contractum: cannot connect to source: cannot sign in to PostgreSQL: the server "
            "rejected *** (set CONTRACTUM_SOURCE_PASSWORD)*"
        ]
    )
    output = result.stdout.str() + result.stderr.str()
    assert output.count("cannot connect to source") == 2
    assert "Traceback" not in output
    assert_no_secret(output, CANARY_PASSWORD)
    assert fake_sources == []


def test_a_source_that_cannot_be_closed_errors_at_session_teardown(
    pytester: pytest.Pytester, fake_sources: list[str]
) -> None:
    pytester.makepyfile(
        """
        def test_uses_it(contractum_source):
            contractum_source("postgresql://u@db.example/stuck")
        """
    )

    result = pytester.runpytest()

    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(
        ["*contractum: cannot close a source: cannot close the PostgreSQL connection: gone*"]
    )
    assert fake_sources == ["open stuck", "close stuck"]


def test_a_closed_port_fails_with_the_connect_error_and_hint_and_no_secret(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    assert_no_secret: Callable[..., None],
) -> None:
    require_driver("psycopg")
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", CANARY_PASSWORD)
    pytester.makepyfile(
        """
        def test_closed(contractum_source):
            contractum_source("postgresql://u@127.0.0.1:1/db")
        """
    )

    result = pytester.runpytest()

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        ["*contractum: cannot connect to source: cannot connect to PostgreSQL*(check the host*"]
    )
    output = result.stdout.str() + result.stderr.str()
    assert "Traceback" not in output
    assert_no_secret(output, CANARY_PASSWORD)


def test_a_malformed_source_fails_before_any_connection(
    pytester: pytest.Pytester, fake_sources: list[str]
) -> None:
    pytester.makepyfile(
        """
        def test_malformed(contractum_source):
            contractum_source("postgresql://u:inline-secret@db.example/shop")
        """
    )

    result = pytester.runpytest()

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        ["*contractum: cannot connect to source: a password in --source is refused*"]
    )
    assert "inline-secret" not in result.stdout.str()
    assert fake_sources == []


def test_a_source_without_open_is_returned_unopened_and_closed_at_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(CONNECTORS, "postgres", "support.live_fakes:NoOpenSource")
    connections = SourceConnections()

    live = connections.get("postgresql://u@db.example/shop")

    assert isinstance(live, NoOpenSource)
    assert not live.closed
    assert connections.close() == []
    assert live.closed
    assert connections.close() == []


def test_a_close_error_after_a_refused_sign_in_does_not_hide_the_sign_in_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(CONNECTORS, "postgres", "support.live_fakes:RefusedAndStuckSource")
    connections = SourceConnections()

    for _ in range(2):
        with pytest.raises(SourceError, match="cannot sign in") as raised:
            connections.get("postgresql://u@db.example/shop")
        assert raised.value.code == "sign-in"
    assert connections.close() == []


def test_redacted_uses_every_live_redactor_and_needs_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from contractum.sources.live.redact import Redactor

    redactor = Redactor()
    redactor.register(CANARY_PASSWORD)
    assert redacted(f"rejected {CANARY_PASSWORD}") == "rejected ***"

    monkeypatch.delitem(sys.modules, "contractum.sources.live.redact")
    assert redacted(f"rejected {CANARY_PASSWORD}") == f"rejected {CANARY_PASSWORD}"


def test_a_source_that_closed_itself_is_replaced_by_a_new_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(CONNECTORS, "postgres", "support.live_fakes:NoOpenSource")
    connections = SourceConnections()
    first = connections.get("postgresql://u@db.example/shop")
    # A read whose cancel failed or hung drops its connection and closes the source.
    first.close()

    second = connections.get("postgresql://u@db.example/shop")

    assert second is not first
    assert not second.closed
    assert connections.get("postgresql://u@db.example/shop") is second
    assert connections.close() == []
    assert second.closed
