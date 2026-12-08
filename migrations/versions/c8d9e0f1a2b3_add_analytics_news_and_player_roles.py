"""add_analytics_news_and_player_roles

Revision ID: c8d9e0f1a2b3
Revises: b1c2d3e4f5a6
Create Date: 2026-12-03 20:50:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8d9e0f1a2b3"
down_revision: str | Sequence[str] | None = "b1c2d3e4f5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "precomputed_analytics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cache_key", sa.String(length=160), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_precomputed_analytics")),
    )
    op.create_index(op.f("ix_precomputed_analytics_cache_key"), "precomputed_analytics", ["cache_key"], unique=True)
    op.create_index(op.f("ix_precomputed_analytics_category"), "precomputed_analytics", ["category"], unique=False)

    op.create_table(
        "database_facet_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("facet", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column("items_total", sa.Integer(), nullable=False),
        sa.Column("items_covered", sa.Integer(), nullable=False),
        sa.Column("coverage_pct", sa.Float(), nullable=True),
        sa.Column("version", sa.String(length=32), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_database_facet_state")),
    )
    op.create_index(op.f("ix_database_facet_state_facet"), "database_facet_state", ["facet"], unique=True)

    op.create_table(
        "news_item",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("criterion_code", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("entity_scope", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("headline", sa.String(length=280), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("highlight_value", sa.String(length=64), nullable=False),
        sa.Column("route", sa.String(length=160), nullable=False),
        sa.Column("match_id", sa.Integer(), nullable=True),
        sa.Column("club_id", sa.Integer(), nullable=True),
        sa.Column("team_season_id", sa.Integer(), nullable=True),
        sa.Column("person_id", sa.Integer(), nullable=True),
        sa.Column("pool_id", sa.Integer(), nullable=True),
        sa.Column("event_date", sa.Date(), nullable=True),
        sa.Column("window_start", sa.Date(), nullable=True),
        sa.Column("window_end", sa.Date(), nullable=True),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["club_id"], ["club.id"], name=op.f("fk_news_item_club_id_club"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["match_id"], ["match.id"], name=op.f("fk_news_item_match_id_match"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["person_id"], ["person.id"], name=op.f("fk_news_item_person_id_person"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["pool_id"], ["pool.id"], name=op.f("fk_news_item_pool_id_pool"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["team_season_id"],
            ["team_season.id"],
            name=op.f("fk_news_item_team_season_id_team_season"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_news_item")),
    )
    op.create_index(op.f("ix_news_item_category"), "news_item", ["category"], unique=False)
    op.create_index(op.f("ix_news_item_club_id"), "news_item", ["club_id"], unique=False)
    op.create_index(op.f("ix_news_item_criterion_code"), "news_item", ["criterion_code"], unique=False)
    op.create_index(op.f("ix_news_item_event_date"), "news_item", ["event_date"], unique=False)
    op.create_index(op.f("ix_news_item_is_active"), "news_item", ["is_active"], unique=False)
    op.create_index(op.f("ix_news_item_match_id"), "news_item", ["match_id"], unique=False)
    op.create_index(op.f("ix_news_item_person_id"), "news_item", ["person_id"], unique=False)
    op.create_index(op.f("ix_news_item_pool_id"), "news_item", ["pool_id"], unique=False)
    op.create_index(op.f("ix_news_item_team_season_id"), "news_item", ["team_season_id"], unique=False)

    op.create_table(
        "player_role_estimate",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("primary_role", sa.String(length=23), nullable=False),
        sa.Column("secondary_role", sa.String(length=23), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("role_scores", sa.JSON(), nullable=False),
        sa.Column("roles_summary", sa.JSON(), nullable=False),
        sa.Column("team_roles", sa.JSON(), nullable=False),
        sa.Column("evidence_summary", sa.JSON(), nullable=False),
        sa.Column("matches_analyzed", sa.Integer(), nullable=False),
        sa.Column("estimation_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["person_id"], ["person.id"], name=op.f("fk_player_role_estimate_person_id_person"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_player_role_estimate")),
        sa.UniqueConstraint("person_id", name=op.f("uq_player_role_estimate_person_id")),
    )
    op.create_index(
        op.f("ix_player_role_estimate_primary_role"), "player_role_estimate", ["primary_role"], unique=False
    )

    op.create_table(
        "player_match_role",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("match_id", sa.Integer(), nullable=False),
        sa.Column("team_season_id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("estimated_role", sa.String(length=23), nullable=False),
        sa.Column("secondary_role", sa.String(length=23), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("role_scores", sa.JSON(), nullable=False),
        sa.Column("evidence_source", sa.String(length=64), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["match_id"], ["match.id"], name=op.f("fk_player_match_role_match_id_match"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["person_id"], ["person.id"], name=op.f("fk_player_match_role_person_id_person"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["team_season_id"],
            ["team_season.id"],
            name=op.f("fk_player_match_role_team_season_id_team_season"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_player_match_role")),
        sa.UniqueConstraint("match_id", "team_season_id", "person_id", name="uq_player_match_role"),
    )
    op.create_index(op.f("ix_player_match_role_estimated_role"), "player_match_role", ["estimated_role"], unique=False)
    op.create_index(op.f("ix_player_match_role_match_id"), "player_match_role", ["match_id"], unique=False)
    op.create_index(op.f("ix_player_match_role_person_id"), "player_match_role", ["person_id"], unique=False)
    op.create_index("ix_player_match_role_person_match", "player_match_role", ["person_id", "match_id"], unique=False)
    op.create_index(op.f("ix_player_match_role_team_season_id"), "player_match_role", ["team_season_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_player_match_role_team_season_id"), table_name="player_match_role")
    op.drop_index("ix_player_match_role_person_match", table_name="player_match_role")
    op.drop_index(op.f("ix_player_match_role_person_id"), table_name="player_match_role")
    op.drop_index(op.f("ix_player_match_role_match_id"), table_name="player_match_role")
    op.drop_index(op.f("ix_player_match_role_estimated_role"), table_name="player_match_role")
    op.drop_table("player_match_role")

    op.drop_index(op.f("ix_player_role_estimate_primary_role"), table_name="player_role_estimate")
    op.drop_table("player_role_estimate")

    op.drop_index(op.f("ix_news_item_team_season_id"), table_name="news_item")
    op.drop_index(op.f("ix_news_item_pool_id"), table_name="news_item")
    op.drop_index(op.f("ix_news_item_person_id"), table_name="news_item")
    op.drop_index(op.f("ix_news_item_match_id"), table_name="news_item")
    op.drop_index(op.f("ix_news_item_is_active"), table_name="news_item")
    op.drop_index(op.f("ix_news_item_event_date"), table_name="news_item")
    op.drop_index(op.f("ix_news_item_criterion_code"), table_name="news_item")
    op.drop_index(op.f("ix_news_item_club_id"), table_name="news_item")
    op.drop_index(op.f("ix_news_item_category"), table_name="news_item")
    op.drop_table("news_item")

    op.drop_index(op.f("ix_database_facet_state_facet"), table_name="database_facet_state")
    op.drop_table("database_facet_state")

    op.drop_index(op.f("ix_precomputed_analytics_category"), table_name="precomputed_analytics")
    op.drop_index(op.f("ix_precomputed_analytics_cache_key"), table_name="precomputed_analytics")
    op.drop_table("precomputed_analytics")
