"""Alembic environment for contracts (sync psycopg URL; own version table)."""

from dc_contracts.glossary.models import GLOSSARY_MODELS
from dc_contracts.models import ContractsBase
from dc_contracts.settings import ContractsSettings
from dc_core.migrations import run_env

# The glossary models live in their own module. Importing it registers their tables on the
# contracts metadata; a model on another metadata would be invisible to ``check``.
if any(model.metadata is not ContractsBase.metadata for model in GLOSSARY_MODELS):
    raise RuntimeError("every glossary model must use the contracts metadata")

run_env(
    metadata=ContractsBase.metadata,
    default_version_table="alembic_version_contracts",
    url_factory=lambda: ContractsSettings().sqlalchemy_url(),
)
