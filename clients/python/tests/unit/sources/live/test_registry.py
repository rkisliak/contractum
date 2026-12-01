"""Every source kind the parser accepts has a connector, and every connector can be loaded."""

from __future__ import annotations

import importlib
import inspect

import pytest
from support.drivers import require_driver

from contractum.sources.live import CONNECTORS
from contractum.sources.live.spec import KINDS


def test_every_kind_the_parser_accepts_has_a_connector() -> None:
    assert set(KINDS) <= set(CONNECTORS)
    assert set(CONNECTORS) <= set(KINDS)


@pytest.mark.parametrize("kind", sorted(CONNECTORS))
def test_every_connector_target_imports_and_resolves(kind: str) -> None:
    require_driver("sqlglot")
    module_name, _, attribute = CONNECTORS[kind].partition(":")

    connector = getattr(importlib.import_module(module_name), attribute)

    assert callable(connector)
    assert module_name == f"contractum.sources.live.{kind}"


_ADAPTERS = [
    ("contractum.sources.live.postgres", "PostgresAdapter"),
    ("contractum.sources.live.sqlserver", "SqlServerAdapter"),
    ("contractum.sources.live.snowflake", "SnowflakeAdapter"),
    ("contractum.sources.live.databricks", "DatabricksAdapter"),
    ("contractum.sources.live.databricks_spark", "SparkAdapter"),
]


def test_the_adapter_list_covers_every_connector_module() -> None:
    connectors = {target.partition(":")[0] for target in CONNECTORS.values()}
    assert connectors <= {module for module, _ in _ADAPTERS}


@pytest.mark.parametrize(("module_name", "name"), _ADAPTERS)
def test_every_adapter_can_export_its_catalog(module_name: str, name: str) -> None:
    from contractum.sources.live.catalog import CatalogAdapter

    require_driver("sqlglot")
    adapter = getattr(importlib.import_module(module_name), name)

    # The protocol is structural: the class has the method with the protocol's signature.
    assert callable(getattr(adapter, "catalog_columns", None))
    assert inspect.signature(adapter.catalog_columns).parameters.keys() == {"self", "schema"}
    assert issubclass(adapter, CatalogAdapter)
