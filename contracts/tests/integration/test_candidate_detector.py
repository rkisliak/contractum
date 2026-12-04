"""The candidate detector against a real database: one replica, watermark, budgets, prune, purge.

- Two detectors on one database: only the advisory lock holder scans.
- A pass reads at most ``glossary_detect_batch_versions`` Latest versions; the next pass goes on
  with the rest, and an unchanged contract is never read again.
- A changed Latest replaces the contract's evidence; a deleted contract loses it.
- A partition above ``glossary_detect_max_keys`` keys is grouped on its first keys only.
- ``wake()`` starts a pass before the interval ends; with the loop off the detector still exists.
- A folder purge removes the folder's candidate data and never blocks.
- Look-alike spellings cluster per Organization; an Organization abbreviation joins more keys on
  the next pass, and another Organization's list has no effect.
- Keys of approved terms in the partition chain are skipped; a proposed term's key is not.
- A dismissed candidate stays dismissed over re-scans and takes its new look-alike keys.
- A generic name alone gives no candidate, and type families stay apart.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from typing import Any

import pytest
import structlog
from dc_contracts.glossary import candidates as candidates_module
from dc_contracts.glossary import clustering
from dc_contracts.glossary import detector as detector_module
from dc_contracts.glossary.detector import CandidateDetector
from dc_contracts.settings import ContractsSettings

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]
CANDIDATES = "/api/v1/glossary/candidates"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def document(table: str, columns: list[str] | list[tuple[str, str]]) -> bytes:
    lines = [
        "apiVersion: v3.2.0",
        "kind: DataContract",
        f"id: urn:det:{uuid.uuid4().hex}",
        'version: "1.0.0"',
        "status: active",
        f"name: {table}",
        "schema:",
        f"  - name: {table}",
        "    properties:",
    ]
    for column in columns:
        name, logical = column if isinstance(column, tuple) else (column, "string")
        lines += [f"      - name: {name}", f"        logicalType: {logical}"]
    return ("\n".join(lines) + "\n").encode()


async def published(
    stack: Any, folder: str, table: str, columns: list[str] | list[tuple[str, str]]
) -> str:
    contract_id, draft_id, etag = await stack.create_contract(folder, document(table, columns))
    response = await stack.publish(contract_id, draft_id, etag)
    assert response.status_code == 201, response.text
    return str(contract_id)


def detector(stack: Any, **overrides: Any) -> CandidateDetector:
    settings = ContractsSettings(database_url=stack.contracts_db_url, **overrides)
    return CandidateDetector(stack.contracts_app.state.session_factory, settings)


def evidence(stack: Any, sql: Sql, contract_id: str | None = None) -> list[dict[str, Any]]:
    if contract_id is None:
        return sql(stack.contracts_db_url, "SELECT * FROM glossary_candidate_evidence")
    return sql(
        stack.contracts_db_url,
        "SELECT * FROM glossary_candidate_evidence WHERE contract_id = %s",
        contract_id,
    )


def candidate_keys(stack: Any, sql: Sql) -> list[str]:
    rows = sql(stack.contracts_db_url, "SELECT key FROM glossary_candidate_key ORDER BY key")
    return [str(row["key"]) for row in rows]


async def test_only_the_lock_holder_scans(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        await published(stack, chain.team, "t", ["customer_email"])
        holder = detector(stack)
        other = detector(stack, glossary_detect_interval_s=1)
        lock = await holder._try_lock()
        assert lock is not None
        try:
            task = asyncio.create_task(other.run())
            await asyncio.sleep(1.5)
            assert evidence(stack, sql) == []  # the other replica only waited
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        finally:
            await CandidateDetector._close_lock(lock)
        # With the lock free, the waiting replica takes it on its next round.
        task = asyncio.create_task(other.run())
        for _ in range(50):
            if evidence(stack, sql):
                break
            await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert len(evidence(stack, sql)) == 1


async def test_the_batch_budget_and_the_watermark(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        first = await published(stack, chain.team, "a", ["customer_email", "order_id"])
        await published(stack, chain.team, "b", ["customer_email"])
        await published(stack, chain.team, "c", ["customer_email"])
        det = detector(stack, glossary_detect_batch_versions=2)
        assert await det.scan_once() == 2
        assert await det.scan_once() == 1
        assert await det.scan_once() == 0  # unchanged contracts are never read again

        # A changed Latest (here: a watermark that no longer matches) replaces the evidence.
        before = {row["id"] for row in evidence(stack, sql, first)}
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_detect_scan SET version_id = uuidv7() WHERE contract_id = %s",
            first,
        )
        assert await det.scan_once() == 1
        after = evidence(stack, sql, first)
        assert len(after) == 2
        assert before.isdisjoint({row["id"] for row in after})

        # A deleted contract loses its evidence and its partition is grouped again.
        await det.detect_once()
        response = await stack.client.delete(
            f"/api/v1/contracts/contracts/{first}", headers=bearer(stack.admin_token)
        )
        assert response.status_code == 204, response.text
        assert await det.scan_once() == 0
        assert evidence(stack, sql, first) == []
        dirty = sql(
            stack.contracts_db_url,
            "SELECT dirty FROM glossary_detect_partition WHERE partition_folder_id = %s",
            chain.org,
        )
        assert dirty == [{"dirty": True}]


def oversized_name() -> str:
    """A 512-character column name whose uncut key does not fit a btree index.

    380 varied four-byte letters and 132 characters that NFKC expands to several three-byte ones:
    a key of about 2900 bytes that does not compress below the index limit of about 2700 bytes.
    """

    def pick(index: int, count: int) -> int:
        return int.from_bytes(hashlib.sha256(str(index).encode()).digest()[:4]) % count

    wide = [chr(0x20000 + pick(i, 0xA000)) for i in range(380)]
    expanding = [chr(0x3300 + pick(i, 0x58)) for i in range(380, 512)]
    return "".join(wide + expanding)


async def test_a_very_long_column_name_does_not_stop_detection(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other = await stack.team_in_org(chain.org, "other")
        await published(stack, chain.team, "long", [oversized_name(), "customer_email"])
        await published(stack, other, "short", ["customer_email"])

        assert await detector(stack).pass_once() == (2, 1)

        keys = sorted(row["key"] for row in evidence(stack, sql))
        assert len(keys) == 3
        assert max(len(key) for key in keys) == 256


async def test_a_version_that_cannot_be_stored_is_skipped_and_the_rest_is_scanned(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = detector_module.extract_columns

    def unstorable(document: Any) -> list[detector_module.ObservedColumn]:
        columns = real(document)
        if columns[0].table_name != "poisoned":
            return columns
        # PostgreSQL refuses a NUL in text: the insert of this version fails.
        return [replace(column, key="a\x00b") for column in columns]

    async with make_stack() as stack:
        chain = await stack.chain()
        poisoned = await published(stack, chain.team, "poisoned", ["customer_email"])
        await published(stack, chain.team, "a", ["customer_email"])
        await published(stack, chain.team, "b", ["customer_email"])
        monkeypatch.setattr(detector_module, "extract_columns", unstorable)
        det = detector(stack)

        assert await det.pass_once() == (3, 1)

        assert evidence(stack, sql, poisoned) == []
        assert len(evidence(stack, sql)) == 2
        # The watermark moved: the same version is not tried again on every pass.
        assert await det.scan_once() == 0


async def test_a_partition_at_the_pair_budget_is_grouped_and_marked_clean(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clustering, "MAX_COMPARED_PAIRS", 0)
    async with make_stack() as stack:
        chain = await stack.chain()
        other = await stack.team_in_org(chain.org, "other")
        columns = ["billing_postal_area", "shipping_postal_area"]
        await published(stack, chain.team, "x", columns)
        await published(stack, other, "y", columns)

        with structlog.testing.capture_logs() as logs:
            assert await detector(stack).pass_once() == (2, 2)

        assert [e["event"] for e in logs if e["log_level"] == "warning"] == [
            "glossary_detect_pair_budget"
        ]
        assert sql(stack.contracts_db_url, "SELECT dirty FROM glossary_detect_partition") == [
            {"dirty": False}
        ]


async def test_the_key_budget_groups_the_first_keys_only(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other = await stack.team_in_org(chain.org, "other")
        columns = ["alpha_code", "beta_code", "gamma_code"]
        await published(stack, chain.team, "x", columns)
        await published(stack, other, "y", columns)
        det = detector(stack, glossary_detect_max_keys=2)
        await det.scan_once()
        assert await det.detect_once() == 2
        assert candidate_keys(stack, sql) == ["alpha code", "beta code"]
        # Grouping again creates nothing new: the keys already have their owner.
        sql(stack.contracts_db_url, "UPDATE glossary_detect_partition SET dirty = true")
        assert await det.detect_once() == 0


async def test_wake_starts_a_pass_early_and_the_hook_keeps_a_detector(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        # The stack turns the loop off, yet the detector is there for manual passes.
        assert isinstance(stack.contracts_app.state.candidate_detector, CandidateDetector)
        assert not [t for t in asyncio.all_tasks() if t.get_name() == "glossary-detector"]

        chain = await stack.chain()
        det = detector(stack, glossary_detect_interval_s=3600)
        task = asyncio.create_task(det.run())
        try:
            for _ in range(50):
                if sql(stack.contracts_db_url, "SELECT 1 FROM glossary_detect_partition"):
                    break
                await asyncio.sleep(0.1)
            await published(stack, chain.team, "late", ["customer_email"])
            det.wake()
            for _ in range(50):
                if evidence(stack, sql):
                    break
                await asyncio.sleep(0.1)
            assert len(evidence(stack, sql)) == 1
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def purge_url(folder: str) -> str:
    return f"/internal/v1/contracts/folders/{folder}/purge"


async def test_a_folder_purge_removes_candidate_data_and_never_blocks(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other = await stack.team_in_org(chain.org, "other")
        gone = await published(stack, chain.team, "a", ["customer_email"])
        await published(stack, other, "b", ["customer_email"])
        await stack.contracts_app.state.candidate_detector.pass_once()
        assert len(evidence(stack, sql)) == 2
        admin = bearer(stack.admin_token)

        # Candidate data is neither a blocker nor a leftover kind of the usage answer.
        usage = await stack.client.get(
            f"/internal/v1/contracts/folders/{chain.team}/usage", headers=admin
        )
        assert usage.status_code == 200, usage.text
        assert not [key for key in usage.json() if "candidate" in key]

        response = await stack.client.delete(f"/api/v1/contracts/contracts/{gone}", headers=admin)
        assert response.status_code == 204, response.text
        purged = await stack.client.post(purge_url(chain.team), headers=admin)
        assert purged.status_code == 200, purged.text
        assert [row["folder_id"] for row in evidence(stack, sql)] == [uuid.UUID(other)]
        dirty = sql(
            stack.contracts_db_url,
            "SELECT dirty FROM glossary_detect_partition WHERE partition_folder_id = %s",
            chain.org,
        )
        assert dirty == [{"dirty": True}]

        # Purging the Organization removes its partition: candidates, keys and the partition row.
        purged = await stack.client.post(purge_url(chain.org), headers=admin)
        assert purged.status_code == 200, purged.text
        for query in (
            "SELECT 1 FROM glossary_candidate",
            "SELECT 1 FROM glossary_candidate_key",
            "SELECT 1 FROM glossary_candidate_evidence",
            "SELECT 1 FROM glossary_detect_partition",
        ):
            assert sql(stack.contracts_db_url, query) == [], query


GLOSSARY = "/api/v1/glossary"


def owned(stack: Any, sql: Sql, partition: str) -> dict[str, list[str]]:
    """Candidate id to its sorted keys in one partition."""
    rows = sql(
        stack.contracts_db_url,
        "SELECT candidate_id, key FROM glossary_candidate_key WHERE partition_folder_id = %s"
        " ORDER BY key",
        partition,
    )
    result: dict[str, list[str]] = {}
    for row in rows:
        result.setdefault(str(row["candidate_id"]), []).append(str(row["key"]))
    return result


def groups(stack: Any, sql: Sql, partition: str) -> list[list[str]]:
    return sorted(owned(stack, sql, partition).values())


async def term(stack: Any, name: str, folder: str, *, approve: bool) -> str:
    admin = bearer(stack.admin_token)
    me = await stack.identity.get("/api/v1/identity/me", headers=admin)
    body = {
        "name": name,
        "meaning": f"The {name.lower()} as the business records it.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": str(me.json()["principal_id"])},
    }
    made = await stack.client.post(f"{GLOSSARY}/folders/{folder}/terms", headers=admin, json=body)
    assert made.status_code == 201, made.text
    if approve:
        proposal = made.json()["proposal"]["id"]
        decided = await stack.client.post(f"{GLOSSARY}/proposals/{proposal}/approve", headers=admin)
        assert decided.status_code == 200, decided.text
    return str(made.json()["id"])


async def test_look_alikes_cluster_and_an_organization_abbreviation_joins_more(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        acme = await stack.chain()
        acme_other = await stack.team_in_org(acme.org, "other")
        globex = await stack.chain()
        globex_other = await stack.team_in_org(globex.org, "other")
        await published(stack, acme.team, "a", ["cust_email", "kd_nummer"])
        await published(stack, acme_other, "b", ["customer_email", "kunde_nummer"])
        await published(stack, globex.team, "c", ["kd_nummer"])
        await published(stack, globex_other, "d", ["kunde_nummer"])
        det = stack.contracts_app.state.candidate_detector
        await det.pass_once()
        assert groups(stack, sql, acme.org) == [["cust email", "customer email"]]
        assert groups(stack, sql, globex.org) == []

        added = await stack.client.post(
            f"{GLOSSARY}/organizations/{acme.org}/abbreviations",
            headers=bearer(stack.admin_token),
            json={"abbr": "kd", "expansion": "kunde"},
        )
        assert added.status_code == 201, added.text
        dirty = sql(
            stack.contracts_db_url,
            "SELECT dirty FROM glossary_detect_partition WHERE partition_folder_id = %s",
            acme.org,
        )
        assert dirty == [{"dirty": True}]
        # Every partition is grouped again; only Acme's list knows "kd".
        sql(stack.contracts_db_url, "UPDATE glossary_detect_partition SET dirty = true")
        await det.pass_once()
        assert groups(stack, sql, acme.org) == [
            ["cust email", "customer email"],
            ["kd nummer", "kunde nummer"],
        ]
        assert groups(stack, sql, globex.org) == []


async def test_approved_term_keys_are_skipped_and_proposed_ones_are_not(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other = await stack.team_in_org(chain.org, "other")
        await term(stack, "Invoice Total", chain.org, approve=True)
        await term(stack, "Loyalty Tier", stack.root_id, approve=True)
        await term(stack, "Ship Mode", chain.org, approve=False)
        columns = ["invoice_total", "loyalty_tier", "ship_mode"]
        await published(stack, chain.team, "a", columns)
        await published(stack, other, "b", ["inv_total", "loyalty_tier", "ship_mode"])
        await stack.contracts_app.state.candidate_detector.pass_once()
        assert groups(stack, sql, chain.org) == [["ship mode"]]


async def test_a_dismissed_candidate_stays_dismissed_and_takes_new_look_alikes(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other = await stack.team_in_org(chain.org, "other")
        third = await stack.team_in_org(chain.org, "third")
        await published(stack, chain.team, "a", ["cust_email"])
        await published(stack, other, "b", ["customer_email"])
        det = stack.contracts_app.state.candidate_detector
        await det.pass_once()
        [(candidate, keys)] = owned(stack, sql, chain.org).items()
        assert keys == ["cust email", "customer email"]
        # The dismiss route comes later; set the state the way it will.
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_candidate SET state = 'dismissed' WHERE id = %s",
            candidate,
        )
        await published(stack, third, "c", ["customerEmailAddress"])
        passes = []
        for _ in range(2):
            sql(stack.contracts_db_url, "UPDATE glossary_detect_partition SET dirty = true")
            passes.append(await det.pass_once())
        assert passes == [(1, 0), (0, 0)]  # no new candidate on either pass
        assert owned(stack, sql, chain.org) == {
            candidate: ["cust email", "customer email", "customer email address"]
        }
        states = sql(stack.contracts_db_url, "SELECT id, state FROM glossary_candidate")
        assert states == [{"id": uuid.UUID(candidate), "state": "dismissed"}]


async def test_generic_names_give_nothing_and_type_families_stay_apart(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        teams = [chain.team] + [await stack.team_in_org(chain.org, f"t{n}") for n in range(3)]
        await published(stack, teams[0], "a", [("id", "integer"), ("order_status", "string")])
        await published(stack, teams[1], "b", [("id", "integer"), ("order_status", "integer")])
        await published(stack, teams[2], "c", [("id", "integer"), ("orderStatus", "string")])
        await published(stack, teams[3], "d", [("id", "integer"), ("OrderStatus", "integer")])
        await stack.contracts_app.state.candidate_detector.pass_once()
        rows = sql(
            stack.contracts_db_url,
            "SELECT candidate_id, key, type_family FROM glossary_candidate_key ORDER BY key",
        )
        assert {row["key"] for row in rows} == {"order status"}
        by_candidate: dict[str, set[str]] = {}
        for row in rows:
            by_candidate.setdefault(str(row["candidate_id"]), set()).add(row["type_family"])
        assert sorted(map(sorted, by_candidate.values())) == [["integer"], ["string"]]


async def test_comparing_holds_no_abbreviation_list_lock(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        await published(stack, chain.team, "customers", ["customer_email"])
        real = detector_module.cluster
        held: list[int] = []

        def watched(*args: Any) -> Any:
            [row] = sql(
                stack.contracts_db_url,
                "SELECT count(*) AS n FROM pg_locks WHERE locktype = 'advisory' "
                "AND mode = 'ShareLock'",
            )
            held.append(row["n"])
            return real(*args)

        monkeypatch.setattr(detector_module, "cluster", watched)
        await stack.contracts_app.state.candidate_detector.pass_once()
        assert held == [0]


async def test_a_merge_committed_while_filing_takes_the_new_key_to_the_target(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        partition = uuid.UUID(chain.org)
        sessions = stack.contracts_app.state.candidate_detector._session_factory
        async with sessions() as session, session.begin():
            await candidates_module.assign_clusters(
                session, partition, [[("alpha", "string")], [("omega", "string")]]
            )
        owners = {
            row["key"]: row["candidate_id"]
            for row in sql(
                stack.contracts_db_url, "SELECT key, candidate_id FROM glossary_candidate_key"
            )
        }
        resolve = candidates_module._resolve_owner

        async def merged_just_after(session: Any, candidate_id: uuid.UUID) -> uuid.UUID:
            owner = await resolve(session, candidate_id)
            sql(
                stack.contracts_db_url,
                "UPDATE glossary_candidate SET state = 'merged', merged_into_id = %s, "
                "decided_by = 'test', decided_at = now() WHERE id = %s RETURNING id",
                owners["omega"],
                owners["alpha"],
            )
            return owner

        monkeypatch.setattr(candidates_module, "_resolve_owner", merged_just_after)
        async with sessions() as session, session.begin():
            await candidates_module.assign_clusters(
                session, partition, [[("alpha", "string"), ("alpha two", "string")]]
            )
        [filed] = sql(
            stack.contracts_db_url,
            "SELECT candidate_id FROM glossary_candidate_key WHERE key = 'alpha two'",
        )
        assert filed["candidate_id"] == owners["omega"]


async def test_a_disabled_detector_still_drops_the_evidence_of_a_deleted_contract(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        gone = await published(stack, chain.team, "gone", ["customer_email"])
        await detector(stack).scan_once()
        assert evidence(stack, sql, gone)
        admin = {"Authorization": f"Bearer {stack.admin_token}"}
        response = await stack.client.delete(f"/api/v1/contracts/contracts/{gone}", headers=admin)
        assert response.status_code in (200, 204), response.text
        task = asyncio.create_task(detector(stack).run(detect=False))
        try:
            for _ in range(50):
                if not evidence(stack, sql, gone):
                    break
                await asyncio.sleep(0.1)
            assert evidence(stack, sql, gone) == []
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_a_candidate_pruned_between_two_reads_is_a_404(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        await published(stack, chain.team, "one", ["customer_email"])
        await published(stack, chain.team, "two", ["customer_email"])
        await stack.contracts_app.state.candidate_detector.pass_once()
        [row] = sql(stack.contracts_db_url, "SELECT id FROM glossary_candidate")
        summaries = candidates_module._summaries

        async def pruned_just_after(*args: Any) -> Any:
            found = await summaries(*args)
            sql(stack.contracts_db_url, "DELETE FROM glossary_candidate_evidence RETURNING id")
            return found

        monkeypatch.setattr(candidates_module, "_summaries", pruned_just_after)
        response = await stack.client.get(
            f"{CANDIDATES}/{row['id']}", headers=bearer(stack.admin_token)
        )
        assert response.status_code == 404, response.text
