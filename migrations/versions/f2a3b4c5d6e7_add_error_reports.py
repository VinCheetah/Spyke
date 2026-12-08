"""add_error_reports

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-07 01:55:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2a3b4c5d6e7"
down_revision: str | Sequence[str] | None = "e1f2a3b4c5d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "error_report_category",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column("entity_hints", sa.JSON(), nullable=False),
        sa.Column("is_predefined", sa.Boolean(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["user_account.id"],
            name=op.f("fk_error_report_category_created_by_user_id_user_account"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_error_report_category")),
    )
    op.create_index(op.f("ix_error_report_category_slug"), "error_report_category", ["slug"], unique=True)

    op.create_table(
        "error_report",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("entity_label", sa.String(length=255), nullable=True),
        sa.Column("page_url", sa.String(length=500), nullable=False),
        sa.Column("season_code", sa.String(length=16), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("expected_value", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("reporter_user_id", sa.Integer(), nullable=True),
        sa.Column("reporter_name", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["error_report_category.id"],
            name=op.f("fk_error_report_category_id_error_report_category"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reporter_user_id"],
            ["user_account.id"],
            name=op.f("fk_error_report_reporter_user_id_user_account"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_error_report")),
    )
    op.create_index(op.f("ix_error_report_category_id"), "error_report", ["category_id"], unique=False)
    op.create_index(op.f("ix_error_report_created_at"), "error_report", ["created_at"], unique=False)
    op.create_index("ix_error_report_entity", "error_report", ["entity_type", "entity_id"], unique=False)
    op.create_index(op.f("ix_error_report_entity_id"), "error_report", ["entity_id"], unique=False)
    op.create_index(op.f("ix_error_report_entity_type"), "error_report", ["entity_type"], unique=False)
    op.create_index(op.f("ix_error_report_reporter_user_id"), "error_report", ["reporter_user_id"], unique=False)
    op.create_index(op.f("ix_error_report_season_code"), "error_report", ["season_code"], unique=False)
    op.create_index(op.f("ix_error_report_status"), "error_report", ["status"], unique=False)
    op.create_index("ix_error_report_status_created", "error_report", ["status", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_error_report_status_created", table_name="error_report")
    op.drop_index(op.f("ix_error_report_status"), table_name="error_report")
    op.drop_index(op.f("ix_error_report_season_code"), table_name="error_report")
    op.drop_index(op.f("ix_error_report_reporter_user_id"), table_name="error_report")
    op.drop_index(op.f("ix_error_report_entity_type"), table_name="error_report")
    op.drop_index(op.f("ix_error_report_entity_id"), table_name="error_report")
    op.drop_index("ix_error_report_entity", table_name="error_report")
    op.drop_index(op.f("ix_error_report_created_at"), table_name="error_report")
    op.drop_index(op.f("ix_error_report_category_id"), table_name="error_report")
    op.drop_table("error_report")
    op.drop_index(op.f("ix_error_report_category_slug"), table_name="error_report_category")
    op.drop_table("error_report_category")
