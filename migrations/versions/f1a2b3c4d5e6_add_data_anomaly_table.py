"""add_data_anomaly_table

Revision ID: f1a2b3c4d5e6
Revises: e8a3b4c5d6f1
Create Date: 2026-12-01 12:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "e8a3b4c5d6f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "data_anomaly",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("import_run_id", sa.Integer(), nullable=True),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("match_code", sa.String(length=64), nullable=True),
        sa.Column("season_code", sa.String(length=16), nullable=True),
        sa.Column("organizer_code", sa.String(length=32), nullable=True),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("field_name", sa.String(length=64), nullable=True),
        sa.Column("original_value", sa.Text(), nullable=True),
        sa.Column("corrected_value", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["import_run_id"],
            ["import_run.id"],
            name=op.f("fk_data_anomaly_import_run_id_import_run"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_anomaly")),
    )
    op.create_index("ix_data_anomaly_cat_status", "data_anomaly", ["category", "status"], unique=False)
    op.create_index(op.f("ix_data_anomaly_category"), "data_anomaly", ["category"], unique=False)
    op.create_index(op.f("ix_data_anomaly_entity_id"), "data_anomaly", ["entity_id"], unique=False)
    op.create_index("ix_data_anomaly_entity_lookup", "data_anomaly", ["entity_type", "entity_id"], unique=False)
    op.create_index(op.f("ix_data_anomaly_entity_type"), "data_anomaly", ["entity_type"], unique=False)
    op.create_index(op.f("ix_data_anomaly_import_run_id"), "data_anomaly", ["import_run_id"], unique=False)
    op.create_index(op.f("ix_data_anomaly_match_code"), "data_anomaly", ["match_code"], unique=False)
    op.create_index(op.f("ix_data_anomaly_organizer_code"), "data_anomaly", ["organizer_code"], unique=False)
    op.create_index(op.f("ix_data_anomaly_season_code"), "data_anomaly", ["season_code"], unique=False)
    op.create_index(op.f("ix_data_anomaly_severity"), "data_anomaly", ["severity"], unique=False)
    op.create_index(op.f("ix_data_anomaly_source"), "data_anomaly", ["source"], unique=False)
    op.create_index(op.f("ix_data_anomaly_status"), "data_anomaly", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_data_anomaly_status"), table_name="data_anomaly")
    op.drop_index(op.f("ix_data_anomaly_source"), table_name="data_anomaly")
    op.drop_index(op.f("ix_data_anomaly_severity"), table_name="data_anomaly")
    op.drop_index(op.f("ix_data_anomaly_season_code"), table_name="data_anomaly")
    op.drop_index(op.f("ix_data_anomaly_organizer_code"), table_name="data_anomaly")
    op.drop_index(op.f("ix_data_anomaly_match_code"), table_name="data_anomaly")
    op.drop_index(op.f("ix_data_anomaly_import_run_id"), table_name="data_anomaly")
    op.drop_index(op.f("ix_data_anomaly_entity_type"), table_name="data_anomaly")
    op.drop_index("ix_data_anomaly_entity_lookup", table_name="data_anomaly")
    op.drop_index(op.f("ix_data_anomaly_entity_id"), table_name="data_anomaly")
    op.drop_index(op.f("ix_data_anomaly_category"), table_name="data_anomaly")
    op.drop_index("ix_data_anomaly_cat_status", table_name="data_anomaly")
    op.drop_table("data_anomaly")
