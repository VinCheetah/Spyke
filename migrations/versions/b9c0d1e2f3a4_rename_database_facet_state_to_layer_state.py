"""rename_database_facet_state_to_layer_state

Revision ID: b9c0d1e2f3a4
Revises: a8b9c0d1e2f3
Create Date: 2026-12-09 10:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b9c0d1e2f3a4"
down_revision: str | Sequence[str] | None = "a8b9c0d1e2f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if insp.has_table("database_facet_state") and not insp.has_table("database_layer_state"):
        existing_ix = {ix["name"] for ix in insp.get_indexes("database_facet_state")}
        if "ix_database_facet_state_facet" in existing_ix:
            op.drop_index("ix_database_facet_state_facet", table_name="database_facet_state")
        op.rename_table("database_facet_state", "database_layer_state")
        with op.batch_alter_table("database_layer_state") as batch_op:
            batch_op.alter_column("facet", new_column_name="layer", existing_type=sa.String(length=32), nullable=False)
        op.create_index("ix_database_layer_state_layer", "database_layer_state", ["layer"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if insp.has_table("database_layer_state") and not insp.has_table("database_facet_state"):
        existing_ix = {ix["name"] for ix in insp.get_indexes("database_layer_state")}
        if "ix_database_layer_state_layer" in existing_ix:
            op.drop_index("ix_database_layer_state_layer", table_name="database_layer_state")
        with op.batch_alter_table("database_layer_state") as batch_op:
            batch_op.alter_column("layer", new_column_name="facet", existing_type=sa.String(length=32), nullable=False)
        op.rename_table("database_layer_state", "database_facet_state")
        op.create_index("ix_database_facet_state_facet", "database_facet_state", ["facet"], unique=True)
