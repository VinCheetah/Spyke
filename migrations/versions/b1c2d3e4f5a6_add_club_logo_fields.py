"""add_club_logo_fields

Revision ID: b1c2d3e4f5a6
Revises: a7c8d9e0f1a2
Create Date: 2026-12-02 14:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b1c2d3e4f5a6"
down_revision: str | Sequence[str] | None = "a7c8d9e0f1a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("club", sa.Column("logo_path", sa.String(length=500), nullable=True))
    op.add_column("club", sa.Column("logo_url", sa.String(length=1000), nullable=True))
    op.add_column("club", sa.Column("logo_source", sa.String(length=32), nullable=True))
    op.add_column("club", sa.Column("logo_status", sa.String(length=32), nullable=True))
    op.add_column("club", sa.Column("logo_confidence", sa.Float(), nullable=True))
    op.add_column("club", sa.Column("logo_match_reason", sa.String(length=255), nullable=True))
    op.add_column("club", sa.Column("logo_external_id", sa.String(length=128), nullable=True))
    op.add_column("club", sa.Column("logo_external_name", sa.String(length=255), nullable=True))
    op.add_column("club", sa.Column("logo_width", sa.Integer(), nullable=True))
    op.add_column("club", sa.Column("logo_height", sa.Integer(), nullable=True))
    op.add_column("club", sa.Column("logo_mime", sa.String(length=64), nullable=True))
    op.add_column("club", sa.Column("logo_candidates", sa.JSON(), nullable=False, server_default="[]"))
    op.add_column("club", sa.Column("logo_updated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f("ix_club_logo_source"), "club", ["logo_source"], unique=False)
    op.create_index(op.f("ix_club_logo_status"), "club", ["logo_status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_club_logo_status"), table_name="club")
    op.drop_index(op.f("ix_club_logo_source"), table_name="club")
    op.drop_column("club", "logo_updated_at")
    op.drop_column("club", "logo_candidates")
    op.drop_column("club", "logo_mime")
    op.drop_column("club", "logo_height")
    op.drop_column("club", "logo_width")
    op.drop_column("club", "logo_external_name")
    op.drop_column("club", "logo_external_id")
    op.drop_column("club", "logo_match_reason")
    op.drop_column("club", "logo_confidence")
    op.drop_column("club", "logo_status")
    op.drop_column("club", "logo_source")
    op.drop_column("club", "logo_url")
    op.drop_column("club", "logo_path")
