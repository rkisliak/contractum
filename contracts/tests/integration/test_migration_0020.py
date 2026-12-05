"""Migration 0020 creates the glossary schema and the database rules that protect it.

The tests run the migrations the way a real deployment does: the contracts database is owned by a
login role that is not a superuser, and ``REVOKE ALL ON DATABASE ... FROM PUBLIC`` is applied, as
in ``infra/postgres/init/10-service-databases.sh``. That role must be able to create ``pg_trgm``
(a trusted extension) itself, because a managed Postgres has no superuser for the application.

The database refuses on its own, whatever the application does:

* any change of a version's content columns, in every state;
* deleting an approved or superseded version, or a term that has one, even under the
  transaction-local ``dc.folder_purge`` setting;
* deleting a never-approved term or version without that setting;
* a second approved-or-superseded row with the same number, or a second pending proposal;
* unknown states, logical types, classifications, owner types and change types.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from dc_contracts.migrate import SCRIPT_LOCATION, VERSION_TABLE
from dc_core.migrations import Command, run_alembic
from psycopg import sql as pgsql
from psycopg.rows import dict_row
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.integration

BEFORE = "0019_contract_folder_id_index"
AFTER = "0020_glossary"
TABLES = (
    "glossary_term",
    "glossary_term_version",
    "glossary_term_key",
    "glossary_abbreviation",
    "glossary_notice_dismissal",
)


def _run(url: str, command: Command, revision: str = "head") -> None:
    run_alembic(
        script_location=SCRIPT_LOCATION,
        version_table=VERSION_TABLE,
        url=url,
        command=command,
        revision=revision,
    )


@pytest.fixture
def owner_db_url(pg_admin_url: str) -> Iterator[str]:
    """A database owned by a non-superuser login role, closed to PUBLIC, as the init script does.

    The role's password is random per test and only ever travels inside the URL; it is never
    printed or asserted on.
    """
    suffix = uuid.uuid4().hex
    role = f"own_{suffix}"
    name = f"t_{suffix}"
    password = secrets.token_urlsafe(24)
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute(
            pgsql.SQL(
                "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
            ).format(pgsql.Identifier(role), pgsql.Literal(password))
        )
        admin.execute(
            pgsql.SQL("CREATE DATABASE {} OWNER {}").format(
                pgsql.Identifier(name), pgsql.Identifier(role)
            )
        )
        admin.execute(
            pgsql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(pgsql.Identifier(name))
        )
    url = make_url(pg_admin_url).set(
        drivername="postgresql+psycopg", database=name, username=role, password=password
    )
    try:
        yield url.render_as_string(hide_password=False)
    finally:
        with psycopg.connect(pg_admin_url, autocommit=True) as admin:
            admin.execute(
                pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(name))
            )
            admin.execute(pgsql.SQL("DROP ROLE IF EXISTS {}").format(pgsql.Identifier(role)))


@pytest.fixture
def glossary_db(owner_db_url: str) -> Iterator[psycopg.Connection[dict[str, Any]]]:
    """An autocommit connection, as the owner role, to a database migrated to head."""
    _run(owner_db_url, "upgrade", "head")
    libpq = owner_db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(libpq, row_factory=dict_row, autocommit=True) as conn:
        yield conn


def _connect(url: str) -> psycopg.Connection[dict[str, Any]]:
    libpq = url.replace("postgresql+psycopg://", "postgresql://")
    return psycopg.connect(libpq, row_factory=dict_row, autocommit=True)


def _tables(conn: psycopg.Connection[dict[str, Any]]) -> set[str]:
    rows = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename LIKE 'glossary%'"
    ).fetchall()
    return {str(row["tablename"]) for row in rows}


def _has_pg_trgm(conn: psycopg.Connection[dict[str, Any]]) -> bool:
    return bool(conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'").fetchall())


def _term(conn: psycopg.Connection[dict[str, Any]], state: str = "proposed") -> uuid.UUID:
    folder = uuid.uuid4()
    row = conn.execute(
        """
        INSERT INTO glossary_term (folder_id, ancestor_ids, organization_id, state, name, name_key,
                                   initial, created_by, updated_by)
        VALUES (%s, ARRAY[%s]::uuid[], NULL, %s, 'Customer ID', 'customer id', 'C', 'u1', 'u1')
        RETURNING id
        """,
        (folder, folder, state),
    ).fetchone()
    assert row is not None
    return uuid.UUID(str(row["id"]))


def _version(
    conn: psycopg.Connection[dict[str, Any]],
    term_id: uuid.UUID,
    *,
    state: str = "proposed",
    major: int = 1,
    minor: int = 0,
    meaning: str = "The identifier of a customer.",
    overrides: dict[str, object] | None = None,
) -> uuid.UUID:
    values: dict[str, object] = {
        "term_id": term_id,
        "name": "Customer ID",
        "meaning": meaning,
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner_type": "user",
        "owner_id": "u1",
        "synonyms": ["client id"],
        "examples": ["C-1001"],
        "major": major,
        "minor": minor,
        "state": state,
        "content_sha256": "abc",
        "change_type": "new",
        "computed_change": "new",
        "proposed_by": "u1",
        "created_by": "u1",
        "updated_by": "u1",
        **(overrides or {}),
    }
    statement = pgsql.SQL("INSERT INTO glossary_term_version ({}) VALUES ({}) RETURNING id").format(
        pgsql.SQL(", ").join(pgsql.Identifier(name) for name in values),
        pgsql.SQL(", ").join(pgsql.Placeholder() for _ in values),
    )
    row = conn.execute(statement, tuple(values.values())).fetchone()
    assert row is not None
    return uuid.UUID(str(row["id"]))


def _approved_term(conn: psycopg.Connection[dict[str, Any]]) -> tuple[uuid.UUID, uuid.UUID]:
    term_id = _term(conn, "approved")
    version_id = _version(conn, term_id, state="approved")
    conn.execute(
        "UPDATE glossary_term SET current_version_id = %s, latest_version_id = %s WHERE id = %s",
        (version_id, version_id, term_id),
    )
    return term_id, version_id


def test_a_non_superuser_owner_migrates_up_and_down_and_creates_pg_trgm(
    owner_db_url: str,
) -> None:
    _run(owner_db_url, "upgrade", BEFORE)
    with _connect(owner_db_url) as conn:
        who = conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()
        assert who is not None
        assert who["rolsuper"] is False
        assert _tables(conn) == set()
        assert not _has_pg_trgm(conn)

    _run(owner_db_url, "upgrade", AFTER)
    with _connect(owner_db_url) as conn:
        assert _tables(conn) == set(TABLES)
        assert _has_pg_trgm(conn)
    # Later revisions add indexes, so the models only match the database at head.
    _run(owner_db_url, "upgrade", "head")
    _run(owner_db_url, "check", "head")

    _run(owner_db_url, "downgrade", BEFORE)
    with _connect(owner_db_url) as conn:
        assert _tables(conn) == set()
        # The extension stays: dropping it could break objects outside this migration.
        assert _has_pg_trgm(conn)

    _run(owner_db_url, "upgrade", "head")
    _run(owner_db_url, "check", "head")


def test_the_search_indexes_use_trigrams_and_the_meaning_vector_is_filled(
    glossary_db: psycopg.Connection[dict[str, Any]],
) -> None:
    rows = glossary_db.execute(
        "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'glossary_term_key'"
    ).fetchall()
    definitions = {str(row["indexname"]): str(row["indexdef"]) for row in rows}
    assert "gin_trgm_ops" in definitions["ix_glossary_term_key_key_trgm"]
    assert "btree (key)" in definitions["ix_glossary_term_key_key"]

    term_id = _term(glossary_db)
    version_id = _version(glossary_db, term_id, meaning="Customers buy products.")
    row = glossary_db.execute(
        """
        SELECT meaning_tsv IS NOT NULL AS filled,
               meaning_tsv @@ websearch_to_tsquery('english', 'customer') AS matches
        FROM glossary_term_version WHERE id = %s
        """,
        (version_id,),
    ).fetchone()
    assert row == {"filled": True, "matches": True}


@pytest.mark.parametrize("state", ["proposed", "approved", "superseded", "rejected", "withdrawn"])
@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("meaning", "'Changed meaning'"),
        ("name", "'Other name'"),
        ("logical_type", "'integer'"),
        ("classification", "'restricted'"),
        ("pii", "true"),
        ("owner_id", "'u2'"),
        ("examples", "ARRAY['x']"),
        ("synonyms", "ARRAY['y']"),
        ("allowed_values", "ARRAY['z']"),
        ("content_sha256", "'def'"),
        ("term_id", "term_id"),
    ],
)
def test_version_content_never_changes_in_any_state(
    glossary_db: psycopg.Connection[dict[str, Any]], state: str, column: str, value: str
) -> None:
    term_id = _term(glossary_db)
    version_id = _version(glossary_db, term_id, state=state)
    statement = pgsql.SQL("UPDATE glossary_term_version SET {} = {} WHERE id = %s").format(
        pgsql.Identifier(column), pgsql.SQL(value)
    )
    with pytest.raises(psycopg.errors.RaiseException, match="content is immutable"):
        glossary_db.execute(statement, (version_id,))


def test_decision_columns_of_a_version_stay_writable(
    glossary_db: psycopg.Connection[dict[str, Any]],
) -> None:
    term_id = _term(glossary_db)
    version_id = _version(glossary_db, term_id)
    glossary_db.execute(
        """
        UPDATE glossary_term_version
        SET state = 'approved', major = 1, minor = 0, change_type = 'new', decided_by = 'u2',
            decided_at = now(), self_approved = true, classification_lowered = false
        WHERE id = %s
        """,
        (version_id,),
    )
    row = glossary_db.execute(
        "SELECT state, decided_by FROM glossary_term_version WHERE id = %s", (version_id,)
    ).fetchone()
    assert row == {"state": "approved", "decided_by": "u2"}


@pytest.mark.parametrize("purge", [False, True])
def test_an_approved_version_and_its_term_are_never_deleted(
    glossary_db: psycopg.Connection[dict[str, Any]], purge: bool
) -> None:
    term_id, version_id = _approved_term(glossary_db)
    for statement, params in (
        ("DELETE FROM glossary_term_version WHERE id = %s", (version_id,)),
        ("DELETE FROM glossary_term WHERE id = %s", (term_id,)),
    ):
        with glossary_db.transaction():
            if purge:
                glossary_db.execute("SELECT set_config('dc.folder_purge', 'on', true)")
            with (
                pytest.raises(psycopg.errors.RaiseException, match="cannot be deleted"),
                glossary_db.transaction(),
            ):
                glossary_db.execute(statement, params)


def test_a_rejected_proposal_of_a_released_term_is_never_purged(
    glossary_db: psycopg.Connection[dict[str, Any]],
) -> None:
    term_id, current_id = _approved_term(glossary_db)
    glossary_db.execute(
        "UPDATE glossary_term_version SET state = 'superseded' WHERE id = %s", (current_id,)
    )
    rejected = _version(glossary_db, term_id, state="rejected", minor=1)
    with glossary_db.transaction():
        glossary_db.execute("SELECT set_config('dc.folder_purge', 'on', true)")
        with (
            pytest.raises(psycopg.errors.RaiseException, match="cannot be deleted"),
            glossary_db.transaction(),
        ):
            glossary_db.execute("DELETE FROM glossary_term_version WHERE id = %s", (rejected,))


def test_a_never_approved_term_is_purged_only_under_the_transaction_local_setting(
    glossary_db: psycopg.Connection[dict[str, Any]],
) -> None:
    term_id = _term(glossary_db, "withdrawn")
    first = _version(glossary_db, term_id, state="rejected")
    second = _version(glossary_db, term_id, state="withdrawn")
    glossary_db.execute(
        "UPDATE glossary_term SET latest_version_id = %s WHERE id = %s", (second, term_id)
    )

    with pytest.raises(psycopg.errors.RaiseException, match="cannot be deleted"):
        glossary_db.execute("DELETE FROM glossary_term_version WHERE term_id = %s", (term_id,))
    with pytest.raises(psycopg.errors.RaiseException, match="cannot be deleted"):
        glossary_db.execute("DELETE FROM glossary_term WHERE id = %s", (term_id,))

    # A setting from an earlier transaction does not leak: set_config(..., true) is local.
    with glossary_db.transaction():
        glossary_db.execute("SELECT set_config('dc.folder_purge', 'on', true)")
    with pytest.raises(psycopg.errors.RaiseException, match="cannot be deleted"):
        glossary_db.execute("DELETE FROM glossary_term WHERE id = %s", (term_id,))

    with glossary_db.transaction():
        glossary_db.execute("SELECT set_config('dc.folder_purge', 'on', true)")
        glossary_db.execute("DELETE FROM glossary_term_version WHERE term_id = %s", (term_id,))
        glossary_db.execute("DELETE FROM glossary_term WHERE id = %s", (term_id,))

    left = glossary_db.execute(
        "SELECT count(*) AS n FROM glossary_term_version WHERE id IN (%s, %s)", (first, second)
    ).fetchone()
    assert left == {"n": 0}
    assert (
        glossary_db.execute("SELECT 1 FROM glossary_term WHERE id = %s", (term_id,)).fetchall()
        == []
    )


def test_one_released_row_per_number_and_one_pending_proposal_per_term(
    glossary_db: psycopg.Connection[dict[str, Any]],
) -> None:
    term_id, _ = _approved_term(glossary_db)
    with pytest.raises(psycopg.errors.UniqueViolation, match="uq_glossary_term_version_number"):
        _version(glossary_db, term_id, state="superseded")
    # A rejected or withdrawn proposal may keep a provisional number that is taken.
    _version(glossary_db, term_id, state="rejected")
    _version(glossary_db, term_id, state="withdrawn")

    _version(glossary_db, term_id, state="proposed", minor=1)
    with pytest.raises(psycopg.errors.UniqueViolation, match="uq_glossary_term_version_pending"):
        _version(glossary_db, term_id, state="proposed", minor=2)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("state", "deprecated"),
        ("logical_type", "decimal"),
        ("classification", "secret"),
        ("owner_type", "service"),
        ("change_type", "patch"),
        ("computed_change", "patch"),
    ],
)
def test_check_constraints_refuse_unknown_version_values(
    glossary_db: psycopg.Connection[dict[str, Any]], column: str, value: str
) -> None:
    term_id = _term(glossary_db)
    with pytest.raises(psycopg.errors.CheckViolation):
        _version(glossary_db, term_id, state="rejected", overrides={column: value})


def test_check_constraints_refuse_an_unknown_term_state_and_abbreviation(
    glossary_db: psycopg.Connection[dict[str, Any]],
) -> None:
    term_id = _term(glossary_db)
    with pytest.raises(psycopg.errors.CheckViolation):
        glossary_db.execute(
            "UPDATE glossary_term SET state = 'superseded' WHERE id = %s", (term_id,)
        )
    for abbr in ("Cust", "with space", "toolongabbreviation", ""):
        with pytest.raises(psycopg.errors.CheckViolation):
            glossary_db.execute(
                """
                INSERT INTO glossary_abbreviation (organization_id, abbr, expansion,
                                                   created_by, updated_by)
                VALUES (%s, %s, 'customer', 'u1', 'u1')
                """,
                (uuid.uuid4(), abbr),
            )
