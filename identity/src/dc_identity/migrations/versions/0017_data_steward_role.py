"""data_steward role: the role check on role_assignments also accepts ``data_steward``

Phase 20: the Data Steward reviews and approves business glossary terms at its folder and below
and reads every contract there. Role names are stored in ``role_assignments.role``, so the check
constraint is replaced to list the new name. Downgrading refuses while a ``data_steward`` grant
exists, because the old check would reject the row.

Revision ID: 0017_data_steward_role
Revises: 0016_mail_step_up
Create Date: 2026-11-30
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017_data_steward_role"
down_revision: str | None = "0016_mail_step_up"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PREVIOUS_ROLES = (
    "global_admin",
    "global_reader",
    "org_admin",
    "org_reader",
    "project_admin",
    "project_editor",
    "team_admin",
    "team_editor",
    "team_reader",
    "policy_manager",
    "consumer",
    "notifier",
)
_ROLES = (*_PREVIOUS_ROLES, "data_steward")


def _role_check(roles: Sequence[str]) -> str:
    return "role IN (" + ", ".join(f"'{role}'" for role in roles) + ")"


def upgrade() -> None:
    op.drop_constraint("role_values", "role_assignments", type_="check")
    op.create_check_constraint("role_values", "role_assignments", _role_check(_ROLES))


def downgrade() -> None:
    held = op.get_bind().exec_driver_sql(
        "SELECT 1 FROM role_assignments WHERE role = 'data_steward' LIMIT 1"
    )
    if held.first() is not None:
        raise RuntimeError("remove data_steward grants before downgrading")
    op.drop_constraint("role_values", "role_assignments", type_="check")
    op.create_check_constraint("role_values", "role_assignments", _role_check(_PREVIOUS_ROLES))
