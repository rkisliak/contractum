"""The candidate detector: published column names become glossary candidates (DETC-01).

``CandidateDetector`` is an asyncio task in the contracts service, modelled on the sunset
scheduler. One replica runs it at a time (session advisory lock ``dc-glossary-detect``). A pass:

1. Prunes: evidence of contracts that lost their Latest (unpublished or deleted) is removed, with
   their watermark rows, and their partitions are marked dirty.
2. Scans (``scan_once``): at most ``glossary_detect_batch_versions`` Latest versions whose id
   differs from the watermark ``glossary_detect_scan`` (an anti-join, in contract id order, so an
   unchanged contract is never read again). Each document's columns are extracted off the event
   loop; the contract's evidence rows are replaced, its watermark moves and its partition is
   marked dirty. Each version is written in its own savepoint: a document that cannot be stored
   is logged (ids and the error class only) and skipped with its watermark moved, so it never
   stops the other documents or the grouping.
3. Clusters (``detect_once``): each dirty partition is read on at most
   ``glossary_detect_max_keys`` distinct keys in key order, with the partition's merged
   abbreviation list (built-in plus the Organization list, read under the list's shared lock).
   Keys that equal a key of an approved term of the partition chain (the Organization's terms and
   ROOT terms), directly or through an abbreviation spelling, are left out. ``clustering.cluster``
   groups the rest, comparing a bounded number of pairs (logged when the bound is reached); a
   cluster with evidence from at least two distinct sources (a contract, or an uploaded
   (folder, table)) is filed through ``candidates.assign_clusters``, which keeps each key with
   its owner, so a dismissed candidate stays dismissed and takes its new look-alikes.

A stored key is ``dc_odcs.match_key`` of the column name, cut like the term keys so it always
fits its index.

Only a property's ``name``, ``logicalType``, ``physicalType`` and ``description`` (cut at 1000
characters) are read; examples, quality rules and every other value are never touched. The
detector writes no audit event: its rows are derived data, rebuilt from published contracts.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

import structlog
from dc_core.app import LifespanHook
from dc_odcs.terms import abbreviation_variants, iter_properties, match_key
from fastapi import FastAPI
from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import DataError, DBAPIError, StatementError

from dc_contracts.advisory_lock import close_session_lock, try_session_lock
from dc_contracts.glossary.abbreviations import organization_abbreviations, share_organization_list
from dc_contracts.glossary.candidates import assign_clusters, mark_dirty, type_family
from dc_contracts.glossary.clustering import MAX_COMPARED_PAIRS, Observation, cluster
from dc_contracts.glossary.keys import MAX_KEY_CHARS, merged_abbreviations
from dc_contracts.glossary.models import MAX_EVIDENCE_DESCRIPTION_CHARS
from dc_contracts.settings import ContractsSettings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

_log = structlog.get_logger("dc_contracts.glossary.detector")

LOCK_KEY = "dc-glossary-detect"
MIN_SOURCES = 2
MAX_COLUMN_NAME_CHARS = 512
MAX_TABLE_NAME_CHARS = 256
MAX_TYPE_CHARS = 128
MAX_COLUMNS_PER_DOCUMENT = 5000
# SQLSTATE classes a document's own content can cause, besides a data exception: integrity
# violation and program limit exceeded. Anything else (a lost connection, a deadlock) fails the
# pass.
_DOCUMENT_SQLSTATES = frozenset({"23", "54"})

_PRUNE = text(
    """
    WITH gone AS (
        DELETE FROM glossary_detect_scan s
        USING contract c
        WHERE c.id = s.contract_id
          AND (c.latest_version_id IS NULL OR c.deleted_at IS NOT NULL)
        RETURNING s.contract_id
    )
    DELETE FROM glossary_candidate_evidence e
    USING gone
    WHERE e.contract_id = gone.contract_id
    RETURNING e.partition_folder_id
    """
)
_PENDING = text(
    """
    SELECT c.id AS contract_id, c.folder_id, c.ancestor_ids, c.organization_id,
           v.id AS version_id, v.document
    FROM contract c
    JOIN contract_version v ON v.id = c.latest_version_id
    LEFT JOIN glossary_detect_scan s ON s.contract_id = c.id
    WHERE c.deleted_at IS NULL
      AND (s.version_id IS NULL OR s.version_id <> c.latest_version_id)
    ORDER BY c.id
    LIMIT :limit
    """
)
_DELETE_CONTRACT_EVIDENCE = text(
    "DELETE FROM glossary_candidate_evidence WHERE contract_id = :contract_id"
)
_INSERT_EVIDENCE = text(
    """
    INSERT INTO glossary_candidate_evidence
        (partition_folder_id, key, type_family, source, folder_id, folder_ancestor_ids,
         contract_id, version_id, table_name, pointer, column_name, logical_type, physical_type,
         description)
    VALUES (:partition, :key, :family, 'contract', :folder_id, :ancestors, :contract_id,
            :version_id, :table_name, :pointer, :column_name, :logical_type, :physical_type,
            :description)
    """
).bindparams(bindparam("ancestors", type_=ARRAY(PG_UUID(as_uuid=True))))
_UPSERT_SCAN = text(
    """
    INSERT INTO glossary_detect_scan (contract_id, version_id) VALUES (:contract_id, :version_id)
    ON CONFLICT (contract_id) DO UPDATE SET version_id = EXCLUDED.version_id, scanned_at = now()
    """
)
_DIRTY = text(
    "SELECT partition_folder_id FROM glossary_detect_partition WHERE dirty"
    " ORDER BY partition_folder_id"
)
_KEY_COUNT = text(
    "SELECT count(DISTINCT key) FROM glossary_candidate_evidence"
    " WHERE partition_folder_id = :partition"
)
# One row per (key, type family): a spelling, a description and at most two distinct sources
# (enough to decide the two-source minimum of a cluster exactly).
_NODES = text(
    """
    WITH keys AS (
        SELECT key FROM glossary_candidate_evidence
        WHERE partition_folder_id = :partition
        GROUP BY key
        ORDER BY key COLLATE "C"
        LIMIT :max_keys
    ),
    tagged AS (
        SELECT e.key, e.type_family, e.column_name, e.description,
               CASE WHEN e.source = 'contract' THEN 'c:' || e.contract_id::text
                    ELSE 'u:' || e.folder_id::text || ':' || coalesce(e.table_name, '')
               END AS source_key
        FROM glossary_candidate_evidence e JOIN keys ON keys.key = e.key
        WHERE e.partition_folder_id = :partition
    )
    SELECT key, type_family,
           min(column_name COLLATE "C") AS spelling,
           min(description COLLATE "C") AS description,
           (array_agg(DISTINCT source_key ORDER BY source_key))[1:2] AS sources
    FROM tagged
    GROUP BY key, type_family
    ORDER BY key COLLATE "C", type_family
    """
)
# Keys of approved terms in the partition chain: the Organization's terms and ROOT terms.
_APPROVED_KEYS = text(
    """
    SELECT DISTINCT k.key
    FROM glossary_term_key k JOIN glossary_term t ON t.id = k.term_id
    WHERE t.state = 'approved'
      AND (t.organization_id = :partition OR t.organization_id IS NULL)
    """
)
_CLEAN = text(
    "UPDATE glossary_detect_partition SET dirty = false, clustered_at = now()"
    " WHERE partition_folder_id = :partition AND changed_at <= :started"
)


@dataclass(frozen=True)
class ObservedColumn:
    """One schema property as the detector sees it: names and types, never a value."""

    table_name: str | None
    pointer: str
    name: str
    key: str
    logical_type: str | None
    physical_type: str | None
    description: str | None

    @property
    def type_family(self) -> str:
        return type_family(self.logical_type, self.physical_type)


def _bounded(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped[:limit] if stripped else None


def _table_names(document: Any) -> dict[int, str | None]:
    schema = document.get("schema") if isinstance(document, dict) else None
    if not isinstance(schema, list):
        return {}
    return {
        index: _bounded(element.get("name"), MAX_TABLE_NAME_CHARS)
        if isinstance(element, dict)
        else None
        for index, element in enumerate(schema)
    }


def extract_columns(document: Any) -> list[ObservedColumn]:
    """Every named schema property of ``document`` with only its name, types and description."""
    tables = _table_names(document)
    columns: list[ObservedColumn] = []
    for pointer, prop in iter_properties(document):
        if len(columns) >= MAX_COLUMNS_PER_DOCUMENT:
            break
        name = prop.get("name")
        if not isinstance(name, str) or len(name) > MAX_COLUMN_NAME_CHARS:
            continue
        key = match_key(name)
        if not key:
            continue
        index_text = pointer.split("/")[2] if pointer.startswith("/schema/") else ""
        table = tables.get(int(index_text)) if index_text.isdigit() else None
        columns.append(
            ObservedColumn(
                table_name=table,
                pointer=pointer,
                name=name,
                key=key,
                logical_type=_bounded(prop.get("logicalType"), MAX_TYPE_CHARS),
                physical_type=_bounded(prop.get("physicalType"), MAX_TYPE_CHARS),
                description=_bounded(prop.get("description"), MAX_EVIDENCE_DESCRIPTION_CHARS),
            )
        )
    return columns


def _caused_by_document(exc: Exception) -> bool:
    """Whether a scan error comes from the document, so a retry would fail the same way."""
    if isinstance(exc, DataError):
        # Includes the values the driver itself refuses (a NUL character), which have no SQLSTATE.
        return True
    if isinstance(exc, DBAPIError):
        return str(getattr(exc.orig, "sqlstate", None) or "")[:2] in _DOCUMENT_SQLSTATES
    return isinstance(exc, StatementError | ValueError | TypeError | KeyError | RecursionError)


def _log_pair_budget(nodes: int) -> None:
    # Counts only: never a key or a folder name. The partition is still marked clean, so the same
    # oversized input is not compared again until it changes.
    _log.warning("glossary_detect_pair_budget", nodes=nodes, budget=MAX_COMPARED_PAIRS)


def is_approved(key: str, abbreviations: Mapping[str, str], approved: frozenset[str]) -> bool:
    """Whether a column key, or one of its abbreviation spellings, is an approved term's key."""
    if not approved:
        return False
    cut = key[:MAX_KEY_CHARS].rstrip()
    if cut in approved:
        return True
    return any(
        variant[:MAX_KEY_CHARS].rstrip() in approved
        for variant in abbreviation_variants(cut, abbreviations)
    )


class CandidateDetector:
    """Scans published contracts and files candidates (see the module docstring)."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], settings: ContractsSettings
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """Start the next pass now instead of at the end of the interval."""
        self._wake.set()

    async def prune(self) -> int:
        """Drop evidence of contracts without a Latest; returns the rows removed."""
        async with self._session_factory() as session, session.begin():
            partitions = (await session.execute(_PRUNE)).scalars().all()
            await mark_dirty(session, list(partitions))
        return len(partitions)

    async def scan_once(self) -> int:
        """Prune, then scan at most the configured number of changed Latest versions."""
        await self.prune()
        async with self._session_factory() as session, session.begin():
            rows = (
                await session.execute(
                    _PENDING, {"limit": self._settings.glossary_detect_batch_versions}
                )
            ).all()
            for row in rows:
                try:
                    async with session.begin_nested():
                        await self._replace_evidence(session, row)
                except Exception as exc:
                    if not _caused_by_document(exc):
                        raise
                    # Ids and the error class only: never a column name or a value.
                    _log.warning(
                        "glossary_detect_version_skipped",
                        contract_id=str(row.contract_id),
                        version_id=str(row.version_id),
                        error=type(exc).__name__,
                    )
                    # The rows of the previous Latest are stale: drop them with the skip.
                    await session.execute(
                        _DELETE_CONTRACT_EVIDENCE, {"contract_id": row.contract_id}
                    )
                await session.execute(
                    _UPSERT_SCAN, {"contract_id": row.contract_id, "version_id": row.version_id}
                )
            await mark_dirty(session, [row.organization_id for row in rows])
        return len(rows)

    async def _replace_evidence(self, session: AsyncSession, row: Any) -> None:
        """Replace one contract's evidence rows with the columns of its Latest document."""
        columns = await asyncio.to_thread(extract_columns, row.document)
        await session.execute(_DELETE_CONTRACT_EVIDENCE, {"contract_id": row.contract_id})
        if not columns:
            return
        await session.execute(
            _INSERT_EVIDENCE,
            [
                {
                    "partition": row.organization_id,
                    "key": column.key,
                    "family": column.type_family,
                    "folder_id": row.folder_id,
                    "ancestors": list(row.ancestor_ids),
                    "contract_id": row.contract_id,
                    "version_id": row.version_id,
                    "table_name": column.table_name,
                    "pointer": column.pointer,
                    "column_name": column.name,
                    "logical_type": column.logical_type,
                    "physical_type": column.physical_type,
                    "description": column.description,
                }
                for column in columns
            ],
        )

    async def detect_once(self) -> int:
        """Group every dirty partition; returns the candidates created."""
        async with self._session_factory() as session:
            partitions: list[uuid.UUID] = list((await session.execute(_DIRTY)).scalars().all())
        created = 0
        for partition in partitions:
            created += await self._cluster(partition)
        return created

    async def _cluster(self, partition: uuid.UUID) -> int:
        max_keys = self._settings.glossary_detect_max_keys
        async with self._session_factory() as session, session.begin():
            started = (await session.execute(text("SELECT now()"))).scalar_one()
            total = (await session.execute(_KEY_COUNT, {"partition": partition})).scalar_one()
            if total > max_keys:
                # Counts only: never a key or a folder name.
                _log.warning("glossary_detect_key_budget", keys=total, budget=max_keys)
            await share_organization_list(session, partition)
            abbreviations = merged_abbreviations(
                await organization_abbreviations(session, partition)
            )
            approved = frozenset(
                str(key)
                for key in (await session.execute(_APPROVED_KEYS, {"partition": partition}))
                .scalars()
                .all()
            )
            rows = (
                await session.execute(_NODES, {"partition": partition, "max_keys": max_keys})
            ).all()
            observations = [
                Observation(
                    key=str(row.key),
                    spelling=str(row.spelling),
                    type_family=str(row.type_family),
                    description=row.description,
                    sources=frozenset(row.sources),
                )
                for row in rows
                if not is_approved(str(row.key), abbreviations, approved)
            ]
        # Outside any transaction: comparing is slow, and the list lock above would make every
        # new proposal of the Organization wait behind a list edit queued on it.
        clusters = await asyncio.to_thread(
            cluster, observations, abbreviations, partial(_log_pair_budget, len(observations))
        )
        async with self._session_factory() as session, session.begin():
            # A purge may have removed the partition's evidence while it was compared.
            if not (await session.execute(_KEY_COUNT, {"partition": partition})).scalar_one():
                clusters = []
            created = await assign_clusters(
                session,
                partition,
                [list(item.members) for item in clusters if len(item.sources) >= MIN_SOURCES],
            )
            await session.execute(_CLEAN, {"partition": partition, "started": started})
        return created

    async def pass_once(self) -> tuple[int, int]:
        """One full pass: scan, then group. Returns (versions scanned, candidates created)."""
        scanned = await self.scan_once()
        created = await self.detect_once()
        return scanned, created

    # --- the loop ------------------------------------------------------------------------------

    async def _try_lock(self) -> AsyncConnection | None:
        """Session advisory lock on one dedicated connection, held for the life of the loop."""
        return await try_session_lock(self._session_factory, LOCK_KEY, "CandidateDetector")

    @staticmethod
    async def _close_lock(conn: AsyncConnection | None) -> None:
        await close_session_lock(conn, LOCK_KEY, "glossary_detector_unlock_failed")

    async def _sleep(self, interval: float) -> None:
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=interval)
        except TimeoutError:
            pass
        self._wake.clear()

    async def _live_lock(self, lock_conn: AsyncConnection | None) -> AsyncConnection | None:
        """``lock_conn`` while it answers; a dead one is closed and None is returned."""
        if lock_conn is None:
            return None
        try:
            await lock_conn.execute(text("SELECT 1"))
        except Exception:
            await self._close_lock(lock_conn)
            return None
        return lock_conn

    async def run(self, *, detect: bool = True) -> None:
        """Detection loop (cancellable). Only the replica holding the advisory lock works.

        With ``detect`` off a pass only prunes: the evidence of a contract that lost its Latest
        must not stay visible because detection was switched off. The lock is then released
        after each pass.
        """
        interval = float(self._settings.glossary_detect_interval_s)
        lock_conn: AsyncConnection | None = None
        try:
            while True:
                try:
                    lock_conn = await self._live_lock(lock_conn)
                    if lock_conn is None:
                        lock_conn = await self._try_lock()
                    if lock_conn is not None and not detect:
                        await self.prune()
                        await self._close_lock(lock_conn)
                        lock_conn = None
                    elif lock_conn is not None:
                        scanned, created = await self.pass_once()
                        _log.info("glossary_detect_done", versions=scanned, candidates=created)
                    else:
                        _log.info("glossary_detect_lock_busy")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _log.warning("glossary_detect_failed", error=type(exc).__name__)
                await self._sleep(interval)
        finally:
            await self._close_lock(lock_conn)


def detector_hook(settings: ContractsSettings) -> LifespanHook:
    """Lifespan hook: ``app.state.candidate_detector`` is always set and a loop always runs.

    With detection disabled the loop only prunes."""

    @asynccontextmanager
    async def _hook(app: FastAPI) -> AsyncIterator[None]:
        detector = CandidateDetector(app.state.session_factory, settings)
        app.state.candidate_detector = detector
        enabled = settings.glossary_detect_enabled
        task = asyncio.create_task(
            detector.run(detect=enabled),
            name="glossary-detector" if enabled else "glossary-detector-prune",
        )
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return _hook
