"""normalize_division_enum_values

Revision ID: a7c8d9e0f1a2
Revises: f1a2b3c4d5e6
Create Date: 2026-12-01 14:25:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c8d9e0f1a2"
down_revision: str | Sequence[str] | None = "f1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_POOL_TABLE = sa.table(
    "pool",
    sa.column("division", sa.String(length=22)),
)

_UPGRADE_MAP: tuple[tuple[str, str], ...] = (
    ("PRE_NATIONALE", "PRE NATIONALE"),
    ("PRE_REGIONALE", "PRE REGIONALE"),
    ("UNKNOW", "UNKNOWN"),
)

_DOWNGRADE_MAP: tuple[tuple[str, str], ...] = (
    ("PRE NATIONALE", "PRE_NATIONALE"),
    ("PRE REGIONALE", "PRE_REGIONALE"),
)


def upgrade() -> None:
    for old_value, new_value in _UPGRADE_MAP:
        op.execute(_POOL_TABLE.update().where(_POOL_TABLE.c.division == old_value).values(division=new_value))


def downgrade() -> None:
    for new_value, old_value in _DOWNGRADE_MAP:
        op.execute(_POOL_TABLE.update().where(_POOL_TABLE.c.division == new_value).values(division=old_value))
