"""add_pool_match_format_columns

Revision ID: a8b9c0d1e2f3
Revises: f2a3b4c5d6e7
Create Date: 2026-12-07 12:15:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8b9c0d1e2f3"
down_revision: str | Sequence[str] | None = "f2a3b4c5d6e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("pool") as batch_op:
        batch_op.add_column(sa.Column("sets_to_win", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("points_per_set", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("tiebreak_points", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("pool") as batch_op:
        batch_op.drop_column("tiebreak_points")
        batch_op.drop_column("points_per_set")
        batch_op.drop_column("sets_to_win")
