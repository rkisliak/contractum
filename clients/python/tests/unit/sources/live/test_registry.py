"""Every source kind the parser accepts has a connector, and every connector can be loaded."""

from __future__ import annotations

import importlib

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
