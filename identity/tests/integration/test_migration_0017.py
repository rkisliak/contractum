"""Migration 0017 adds the ``data_steward`` role; the downgrade refuses while one is granted."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from dc_core.migrations import run_alembic
from dc_identity.migrate import SCRIPT_LOCATION, VERSION_TABLE

pytestmark = pytest.mark.integration

Sql = Callable[..., list[dict[str, Any]]]
BEFORE = "0016_mail_step_up"
STEWARD = "0017_data_steward_role"


def _run(url: str, command: str, revision: str = "head") -> None:
    run_alembic(
        script_location=SCRIPT_LOCATION,
        version_table=VERSION_TABLE,
        url=url,
        command=command,  # type: ignore[arg-type]
        revision=revision,
    )


def _version(url: str, sql: Sql) -> str:
    rows = sql(url, "SELECT version_num FROM alembic_version_identity")
    return str(rows[0]["version_num"])


def _plant_root(url: str, sql: Sql) -> Any:
    # Bootstrap (not a migration) creates ROOT, so the test plants one.
    return sql(
        url,
        "INSERT INTO folder (kind, slug, display_name, path, parent_id, created_by, updated_by) "
        "VALUES ('root', 'root', 'Root', 'root', NULL, 'test', 'test') RETURNING id",
    )[0]["id"]


def _grant_steward(url: str, sql: Sql, folder: Any) -> Any:
    return sql(
        url,
        "INSERT INTO role_assignments (folder_id, principal_type, principal_id, role, "
        "created_by, updated_by) VALUES (%s, 'user', %s, 'data_steward', 'test', 'test') "
        "RETURNING id",
        folder,
        f"local:{uuid.uuid4()}",
    )[0]["id"]


def _role_check(url: str, sql: Sql) -> str:
    return str(
        sql(
            url,
            "SELECT pg_get_constraintdef(oid) AS def FROM pg_constraint "
            "WHERE conrelid = 'role_assignments'::regclass AND conname LIKE %s",
            "%role_values",
        )[0]["def"]
    )


def test_the_role_check_admits_a_data_steward_grant_only_from_0017(
    fresh_db_url: str, sql: Sql
) -> None:
    _run(fresh_db_url, "upgrade", BEFORE)
    root = _plant_root(fresh_db_url, sql)
    with pytest.raises(psycopg.errors.CheckViolation, match="role_values"):
        _grant_steward(fresh_db_url, sql, root)

    _run(fresh_db_url, "upgrade", "head")
    _grant_steward(fresh_db_url, sql, root)
    check = _role_check(fresh_db_url, sql)
    assert "'data_steward'" in check
    # The earlier roles stay admitted.
    for role in ("notifier", "policy_manager", "consumer", "global_admin"):
        assert f"'{role}'" in check
    # The models still match the migrated schema at head.
    _run(fresh_db_url, "check")


def test_a_data_steward_grant_blocks_the_downgrade_until_it_is_removed(
    fresh_db_url: str, sql: Sql
) -> None:
    _run(fresh_db_url, "upgrade", STEWARD)
    root = _plant_root(fresh_db_url, sql)
    grant = _grant_steward(fresh_db_url, sql, root)

    with pytest.raises(RuntimeError, match="remove data_steward grants before downgrading"):
        _run(fresh_db_url, "downgrade", BEFORE)
    assert _version(fresh_db_url, sql) == STEWARD

    sql(fresh_db_url, "DELETE FROM role_assignments WHERE id = %s", grant)
    _run(fresh_db_url, "downgrade", BEFORE)
    assert _version(fresh_db_url, sql) == BEFORE
    # Back at 0016 the role check no longer admits the role, and still admits the notifier.
    check = _role_check(fresh_db_url, sql)
    assert "'data_steward'" not in check
    assert "'notifier'" in check
