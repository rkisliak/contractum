"""The candidate detector against a real database: one replica, watermark, budgets, prune, purge.

- Two detectors on one database: only the advisory lock holder scans.
- A pass reads at most ``glossary_detect_batch_versions`` Latest versions; the next pass goes on
  with the rest, and an unchanged contract is never read again.
- A changed Latest replaces the contract's evidence; a deleted contract loses it.
- A partition above ``glossary_detect_max_keys`` keys is grouped on its first keys only.
- ``wake()`` starts a pass before the interval ends; with the loop off the detector still exists.
- A folder purge removes the folder's candidate data and never blocks.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest
from dc_contracts.glossary.detector import CandidateDetector
from dc_contracts.settings import ContractsSettings

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]
CANDIDATES = "/api/v1/glossary/candidates"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def document(table: str, columns: list[str]) -> bytes:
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
    for name in columns:
        lines += [f"      - name: {name}", "        logicalType: string"]
    return ("\n".join(lines) + "\n").encode()


async def published(stack: Any, folder: str, table: str, columns: list[str]) -> str:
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
        assert len(after) == 2 and before.isdisjoint({row["id"] for row in after})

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
        for table in (
            "glossary_candidate",
            "glossary_candidate_key",
            "glossary_candidate_evidence",
            "glossary_detect_partition",
        ):
            assert sql(stack.contracts_db_url, f"SELECT 1 FROM {table}") == [], table  # noqa: S608
