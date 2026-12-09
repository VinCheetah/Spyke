"""add_match_pro_data_table

Revision ID: c0d1e2f3a4b5
Revises: b9c0d1e2f3a4
Create Date: 2026-12-09 12:50:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from spyke.infrastructure.database.models.base import JsonValue

revision: str = "c0d1e2f3a4b5"
down_revision: str | Sequence[str] | None = "b9c0d1e2f3a4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "match_pro_data",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("match_id", sa.Integer(), nullable=False),
        sa.Column("dataproject_match_id", sa.Integer(), nullable=True),
        sa.Column("comp_id", sa.Integer(), nullable=True),
        sa.Column("cid", sa.Integer(), nullable=True),
        sa.Column("pid", sa.Integer(), nullable=True),
        sa.Column("dataproject_url", sa.String(length=500), nullable=True),
        sa.Column("scoresheet_pdf_url", sa.String(length=500), nullable=True),
        sa.Column("datavolley_pdf_url", sa.String(length=500), nullable=True),
        sa.Column("spectators", sa.Integer(), nullable=True),
        sa.Column("mvp_name", sa.String(length=255), nullable=True),
        sa.Column("mvp_person_id", sa.Integer(), nullable=True),
        sa.Column("home_coach_name", sa.String(length=255), nullable=True),
        sa.Column("away_coach_name", sa.String(length=255), nullable=True),
        sa.Column("partial_scores", JsonValue(), nullable=False),
        sa.Column("set_durations", JsonValue(), nullable=False),
        sa.Column("home_players_stats", JsonValue(), nullable=False),
        sa.Column("away_players_stats", JsonValue(), nullable=False),
        sa.Column("rallies_by_set", JsonValue(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["match_id"], ["match.id"], name=op.f("fk_match_pro_data_match_id_match"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["mvp_person_id"], ["person.id"], name=op.f("fk_match_pro_data_mvp_person_id_person"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_match_pro_data")),
        sa.UniqueConstraint("match_id", name=op.f("uq_match_pro_data_match_id")),
    )
    op.create_index(
        op.f("ix_match_pro_data_dataproject_match_id"),
        "match_pro_data",
        ["dataproject_match_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_match_pro_data_mvp_person_id"),
        "match_pro_data",
        ["mvp_person_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_match_pro_data_mvp_person_id"), table_name="match_pro_data")
    op.drop_index(op.f("ix_match_pro_data_dataproject_match_id"), table_name="match_pro_data")
    op.drop_table("match_pro_data")
