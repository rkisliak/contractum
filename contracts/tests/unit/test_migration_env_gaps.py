"""The contracts Alembic environment refuses a glossary model on another metadata."""

from __future__ import annotations

import runpy
from pathlib import Path
from types import SimpleNamespace

import dc_contracts
import pytest
from dc_contracts.glossary import models as glossary_models
from sqlalchemy import MetaData

pytestmark = pytest.mark.unit

ENV = Path(dc_contracts.__file__).parent / "migrations" / "env.py"


def test_a_glossary_model_on_a_foreign_metadata_stops_the_migration_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stray = SimpleNamespace(metadata=MetaData())
    monkeypatch.setattr(
        glossary_models, "GLOSSARY_MODELS", [*glossary_models.GLOSSARY_MODELS, stray]
    )
    with pytest.raises(RuntimeError, match="every glossary model must use the contracts metadata"):
        runpy.run_path(str(ENV))
