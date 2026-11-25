"""add normalized addresses and scoped statistics

Revision ID: 7b3d2c1a4e6f
Revises: 29f9a58658d0
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7b3d2c1a4e6f"
down_revision: str | Sequence[str] | None = "29f9a58658d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "address",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("details", sa.Text(), nullable=True),
        sa.Column("street", sa.String(length=255), nullable=True),
        sa.Column("postal_code", sa.String(length=16), nullable=True),
        sa.Column("city", sa.String(length=255), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_address")),
    )
    op.add_column("club", sa.Column("address_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_club_address_id_address", "club", "address", ["address_id"], ["id"])
    op.add_column("venue", sa.Column("address_id", sa.Integer(), nullable=True))
    op.add_column("venue", sa.Column("address_text", sa.String(length=500), nullable=True))
    op.add_column("venue", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("venue", sa.Column("longitude", sa.Float(), nullable=True))
    op.create_foreign_key("fk_venue_address_id_address", "venue", "address", ["address_id"], ["id"])

    op.create_table(
        "player_match_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("match_id", sa.Integer(), nullable=False),
        sa.Column("team_id", sa.Integer(), nullable=False),
        sa.Column("player_external_id", sa.String(length=64), nullable=True),
        sa.Column("sets_played", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("points_won", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("points_lost", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("serves", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("service_points_won", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("aces", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("errors", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("metrics", sa.JSON(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["match_id"], ["match.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["team_id"], ["team_season.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_player_match_statistics")),
        sa.UniqueConstraint("match_id", "team_id", "player_external_id", name="uq_player_match_statistics"),
    )
    op.create_table(
        "player_season_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=False),
        sa.Column("team_id", sa.Integer(), nullable=False),
        sa.Column("player_external_id", sa.String(length=64), nullable=False),
        sa.Column("matches_played", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sets_played", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("points_won", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("points_lost", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("metrics", sa.JSON(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["season_id"], ["season.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["team_id"], ["team_season.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_player_season_statistics")),
        sa.UniqueConstraint("season_id", "team_id", "player_external_id", name="uq_player_season_statistics"),
    )
    op.create_table(
        "team_season_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=False),
        sa.Column("team_id", sa.Integer(), nullable=False),
        sa.Column("matches_played", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("wins", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("losses", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sets_won", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sets_lost", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("points_for", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("points_against", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("metrics", sa.JSON(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["season_id"], ["season.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["team_id"], ["team_season.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_team_season_statistics")),
        sa.UniqueConstraint("season_id", "team_id", name="uq_team_season_statistics"),
    )
    op.create_table(
        "club_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("club_id", sa.Integer(), nullable=False),
        sa.Column("seasons_played", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("matches_played", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("wins", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("losses", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("metrics", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["club_id"], ["club.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_club_statistics")),
        sa.UniqueConstraint("club_id", name="uq_club_statistics"),
    )


def downgrade() -> None:
    op.drop_table("club_statistics")
    op.drop_table("team_season_statistics")
    op.drop_table("player_season_statistics")
    op.drop_table("player_match_statistics")
    op.drop_constraint("fk_venue_address_id_address", "venue", type_="foreignkey")
    op.drop_column("venue", "longitude")
    op.drop_column("venue", "latitude")
    op.drop_column("venue", "address_text")
    op.drop_column("venue", "address_id")
    op.drop_constraint("fk_club_address_id_address", "club", type_="foreignkey")
    op.drop_column("club", "address_id")
    op.drop_table("address")
