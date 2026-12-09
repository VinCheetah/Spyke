"""extended_analytics_statistics_tables

Revision ID: c4d7a1e39b12
Revises: b9e9db872981
Create Date: 2026-11-28 17:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import spyke

revision: str = "c4d7a1e39b12"
down_revision: str | Sequence[str] | None = "b9e9db872981"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "match_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("match_id", sa.Integer(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("total_sets", sa.Integer(), nullable=False),
        sa.Column("timeline_valid_sets", sa.Integer(), nullable=False),
        sa.Column("all_timelines_valid", sa.Boolean(), nullable=False),
        sa.Column("total_rallies", sa.Integer(), nullable=False),
        sa.Column("max_service_run", sa.Integer(), nullable=False),
        sa.Column("lead_changes", sa.Integer(), nullable=False),
        sa.Column("ties_count", sa.Integer(), nullable=False),
        sa.Column("tiebreak_played", sa.Boolean(), nullable=False),
        sa.Column("comeback_match", sa.Boolean(), nullable=False),
        sa.Column("close_sets_count", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["match_id"], ["match.id"], name=op.f("fk_match_statistics_match_id_match"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_match_statistics")),
        sa.UniqueConstraint("match_id", name=op.f("uq_match_statistics_match_id")),
    )

    op.create_table(
        "team_match_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("match_id", sa.Integer(), nullable=False),
        sa.Column("team_season_id", sa.Integer(), nullable=True),
        sa.Column("side", sa.Enum("HOME", "AWAY", name="side", native_enum=False), nullable=False),
        sa.Column("won", sa.Boolean(), nullable=True),
        sa.Column("sets_won", sa.Integer(), nullable=False),
        sa.Column("sets_lost", sa.Integer(), nullable=False),
        sa.Column("points_for", sa.Integer(), nullable=False),
        sa.Column("points_against", sa.Integer(), nullable=False),
        sa.Column("service_turns", sa.Integer(), nullable=False),
        sa.Column("serves_attempted", sa.Integer(), nullable=False),
        sa.Column("break_points", sa.Integer(), nullable=False),
        sa.Column("sideouts_earned", sa.Integer(), nullable=False),
        sa.Column("immediate_sideouts", sa.Integer(), nullable=False),
        sa.Column("opponent_service_turns", sa.Integer(), nullable=False),
        sa.Column("opponent_serves_attempted", sa.Integer(), nullable=False),
        sa.Column("max_service_run", sa.Integer(), nullable=False),
        sa.Column("timeouts_called", sa.Integer(), nullable=False),
        sa.Column("timeouts_effective", sa.Integer(), nullable=False),
        sa.Column("substitutions_made", sa.Integer(), nullable=False),
        sa.Column("sanctions_count", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["match_id"], ["match.id"], name=op.f("fk_team_match_statistics_match_id_match"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["team_season_id"],
            ["team_season.id"],
            name=op.f("fk_team_match_statistics_team_season_id_team_season"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_team_match_statistics")),
        sa.UniqueConstraint("match_id", "side", name="uq_team_match_statistics_side"),
    )
    op.create_index(op.f("ix_team_match_statistics_match_id"), "team_match_statistics", ["match_id"], unique=False)
    op.create_index(
        op.f("ix_team_match_statistics_team_season_id"), "team_match_statistics", ["team_season_id"], unique=False
    )
    op.create_index(
        "ix_team_match_stats_ts_match", "team_match_statistics", ["team_season_id", "match_id"], unique=False
    )

    op.create_index(
        "ix_player_match_stats_person_match", "player_match_statistics", ["person_id", "match_id"], unique=False
    )

    op.create_table(
        "player_career_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("seasons_played", sa.Integer(), nullable=False),
        sa.Column("teams_count", sa.Integer(), nullable=False),
        sa.Column("clubs_count", sa.Integer(), nullable=False),
        sa.Column("matches_listed", sa.Integer(), nullable=False),
        sa.Column("matches_played", sa.Integer(), nullable=False),
        sa.Column("sets_started", sa.Integer(), nullable=False),
        sa.Column("sets_subbed_in", sa.Integer(), nullable=False),
        sa.Column("sets_played", sa.Integer(), nullable=False),
        sa.Column("wins", sa.Integer(), nullable=False),
        sa.Column("losses", sa.Integer(), nullable=False),
        sa.Column("service_turns", sa.Integer(), nullable=False),
        sa.Column("serves_attempted", sa.Integer(), nullable=False),
        sa.Column("points_won_serving", sa.Integer(), nullable=False),
        sa.Column("max_service_run", sa.Integer(), nullable=False),
        sa.Column("sanctions_count", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["person_id"], ["person.id"], name=op.f("fk_player_career_statistics_person_id_person"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_player_career_statistics")),
        sa.UniqueConstraint("person_id", name=op.f("uq_player_career_statistics_person_id")),
    )

    op.create_table(
        "team_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("team_id", sa.Integer(), nullable=False),
        sa.Column("seasons_played", sa.Integer(), nullable=False),
        sa.Column("matches_played", sa.Integer(), nullable=False),
        sa.Column("wins", sa.Integer(), nullable=False),
        sa.Column("losses", sa.Integer(), nullable=False),
        sa.Column("forfeits", sa.Integer(), nullable=False),
        sa.Column("sets_won", sa.Integer(), nullable=False),
        sa.Column("sets_lost", sa.Integer(), nullable=False),
        sa.Column("points_for", sa.Integer(), nullable=False),
        sa.Column("points_against", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["team_id"], ["team.id"], name=op.f("fk_team_statistics_team_id_team"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_team_statistics")),
        sa.UniqueConstraint("team_id", name=op.f("uq_team_statistics_team_id")),
    )

    op.create_table(
        "coach_season_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=False),
        sa.Column("team_season_id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("matches_coached", sa.Integer(), nullable=False),
        sa.Column("wins", sa.Integer(), nullable=False),
        sa.Column("losses", sa.Integer(), nullable=False),
        sa.Column("sets_won", sa.Integer(), nullable=False),
        sa.Column("sets_lost", sa.Integer(), nullable=False),
        sa.Column("tiebreaks_played", sa.Integer(), nullable=False),
        sa.Column("tiebreaks_won", sa.Integer(), nullable=False),
        sa.Column("timeouts_called", sa.Integer(), nullable=False),
        sa.Column("timeouts_effective", sa.Integer(), nullable=False),
        sa.Column("substitutions_made", sa.Integer(), nullable=False),
        sa.Column("sanctions_count", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["person_id"], ["person.id"], name=op.f("fk_coach_season_statistics_person_id_person"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["season_id"], ["season.id"], name=op.f("fk_coach_season_statistics_season_id_season"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["team_season_id"],
            ["team_season.id"],
            name=op.f("fk_coach_season_statistics_team_season_id_team_season"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coach_season_statistics")),
        sa.UniqueConstraint("season_id", "team_season_id", "person_id", name="uq_coach_season_statistics"),
    )
    op.create_index(
        op.f("ix_coach_season_statistics_person_id"), "coach_season_statistics", ["person_id"], unique=False
    )
    op.create_index(
        op.f("ix_coach_season_statistics_season_id"), "coach_season_statistics", ["season_id"], unique=False
    )
    op.create_index(
        op.f("ix_coach_season_statistics_team_season_id"), "coach_season_statistics", ["team_season_id"], unique=False
    )

    op.create_table(
        "coach_career_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("seasons_played", sa.Integer(), nullable=False),
        sa.Column("teams_count", sa.Integer(), nullable=False),
        sa.Column("clubs_count", sa.Integer(), nullable=False),
        sa.Column("matches_coached", sa.Integer(), nullable=False),
        sa.Column("wins", sa.Integer(), nullable=False),
        sa.Column("losses", sa.Integer(), nullable=False),
        sa.Column("sets_won", sa.Integer(), nullable=False),
        sa.Column("sets_lost", sa.Integer(), nullable=False),
        sa.Column("tiebreaks_played", sa.Integer(), nullable=False),
        sa.Column("tiebreaks_won", sa.Integer(), nullable=False),
        sa.Column("timeouts_called", sa.Integer(), nullable=False),
        sa.Column("timeouts_effective", sa.Integer(), nullable=False),
        sa.Column("substitutions_made", sa.Integer(), nullable=False),
        sa.Column("sanctions_count", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["person_id"], ["person.id"], name=op.f("fk_coach_career_statistics_person_id_person"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coach_career_statistics")),
        sa.UniqueConstraint("person_id", name=op.f("uq_coach_career_statistics_person_id")),
    )

    op.create_table(
        "referee_season_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("matches_officiated", sa.Integer(), nullable=False),
        sa.Column("matches_first_ref", sa.Integer(), nullable=False),
        sa.Column("matches_second_ref", sa.Integer(), nullable=False),
        sa.Column("matches_scorer", sa.Integer(), nullable=False),
        sa.Column("five_set_matches", sa.Integer(), nullable=False),
        sa.Column("total_duration_minutes", sa.Integer(), nullable=False),
        sa.Column("sanctions_issued", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["person_id"], ["person.id"], name=op.f("fk_referee_season_statistics_person_id_person"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["season_id"], ["season.id"], name=op.f("fk_referee_season_statistics_season_id_season"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_referee_season_statistics")),
        sa.UniqueConstraint("season_id", "person_id", name="uq_referee_season_statistics"),
    )
    op.create_index(
        op.f("ix_referee_season_statistics_person_id"), "referee_season_statistics", ["person_id"], unique=False
    )
    op.create_index(
        op.f("ix_referee_season_statistics_season_id"), "referee_season_statistics", ["season_id"], unique=False
    )

    op.create_table(
        "referee_career_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("seasons_played", sa.Integer(), nullable=False),
        sa.Column("matches_officiated", sa.Integer(), nullable=False),
        sa.Column("matches_first_ref", sa.Integer(), nullable=False),
        sa.Column("matches_second_ref", sa.Integer(), nullable=False),
        sa.Column("matches_scorer", sa.Integer(), nullable=False),
        sa.Column("five_set_matches", sa.Integer(), nullable=False),
        sa.Column("total_duration_minutes", sa.Integer(), nullable=False),
        sa.Column("sanctions_issued", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["person_id"], ["person.id"], name=op.f("fk_referee_career_statistics_person_id_person"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_referee_career_statistics")),
        sa.UniqueConstraint("person_id", name=op.f("uq_referee_career_statistics_person_id")),
    )

    op.create_table(
        "club_season_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=False),
        sa.Column("club_id", sa.Integer(), nullable=False),
        sa.Column("teams_count", sa.Integer(), nullable=False),
        sa.Column("unique_players", sa.Integer(), nullable=False),
        sa.Column("unique_coaches", sa.Integer(), nullable=False),
        sa.Column("matches_played", sa.Integer(), nullable=False),
        sa.Column("wins", sa.Integer(), nullable=False),
        sa.Column("losses", sa.Integer(), nullable=False),
        sa.Column("forfeits", sa.Integer(), nullable=False),
        sa.Column("sets_won", sa.Integer(), nullable=False),
        sa.Column("sets_lost", sa.Integer(), nullable=False),
        sa.Column("points_for", sa.Integer(), nullable=False),
        sa.Column("points_against", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_club_season_statistics_club_id_club"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["season_id"], ["season.id"], name=op.f("fk_club_season_statistics_season_id_season"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_club_season_statistics")),
        sa.UniqueConstraint("season_id", "club_id", name="uq_club_season_statistics"),
    )
    op.create_index(op.f("ix_club_season_statistics_club_id"), "club_season_statistics", ["club_id"], unique=False)
    op.create_index(op.f("ix_club_season_statistics_season_id"), "club_season_statistics", ["season_id"], unique=False)

    op.create_table(
        "pool_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("pool_id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=False),
        sa.Column("teams_count", sa.Integer(), nullable=False),
        sa.Column("matches_total", sa.Integer(), nullable=False),
        sa.Column("matches_played", sa.Integer(), nullable=False),
        sa.Column("fdme_count", sa.Integer(), nullable=False),
        sa.Column("tiebreak_matches", sa.Integer(), nullable=False),
        sa.Column("forfeits_count", sa.Integer(), nullable=False),
        sa.Column("avg_duration_minutes", sa.Float(), nullable=True),
        sa.Column("total_points", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["pool_id"], ["pool.id"], name=op.f("fk_pool_statistics_pool_id_pool"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["season_id"], ["season.id"], name=op.f("fk_pool_statistics_season_id_season"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pool_statistics")),
        sa.UniqueConstraint("pool_id", name=op.f("uq_pool_statistics_pool_id")),
    )
    op.create_index(op.f("ix_pool_statistics_season_id"), "pool_statistics", ["season_id"], unique=False)

    op.create_table(
        "competition_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("competition_id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=False),
        sa.Column("pools_count", sa.Integer(), nullable=False),
        sa.Column("teams_count", sa.Integer(), nullable=False),
        sa.Column("clubs_count", sa.Integer(), nullable=False),
        sa.Column("matches_total", sa.Integer(), nullable=False),
        sa.Column("matches_played", sa.Integer(), nullable=False),
        sa.Column("fdme_count", sa.Integer(), nullable=False),
        sa.Column("tiebreak_matches", sa.Integer(), nullable=False),
        sa.Column("unique_players", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["competition_id"],
            ["competition.id"],
            name=op.f("fk_competition_statistics_competition_id_competition"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["season_id"], ["season.id"], name=op.f("fk_competition_statistics_season_id_season"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_competition_statistics")),
        sa.UniqueConstraint("competition_id", name=op.f("uq_competition_statistics_competition_id")),
    )
    op.create_index(op.f("ix_competition_statistics_season_id"), "competition_statistics", ["season_id"], unique=False)

    op.create_table(
        "entity_season_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=False),
        sa.Column("competitions_count", sa.Integer(), nullable=False),
        sa.Column("pools_count", sa.Integer(), nullable=False),
        sa.Column("clubs_count", sa.Integer(), nullable=False),
        sa.Column("teams_count", sa.Integer(), nullable=False),
        sa.Column("matches_total", sa.Integer(), nullable=False),
        sa.Column("matches_played", sa.Integer(), nullable=False),
        sa.Column("fdme_count", sa.Integer(), nullable=False),
        sa.Column("unique_players", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["entity_id"], ["entity.id"], name=op.f("fk_entity_season_statistics_entity_id_entity"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["season_id"], ["season.id"], name=op.f("fk_entity_season_statistics_season_id_season"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_entity_season_statistics")),
        sa.UniqueConstraint("entity_id", "season_id", name="uq_entity_season_statistics"),
    )
    op.create_index(
        op.f("ix_entity_season_statistics_entity_id"), "entity_season_statistics", ["entity_id"], unique=False
    )
    op.create_index(
        op.f("ix_entity_season_statistics_season_id"), "entity_season_statistics", ["season_id"], unique=False
    )

    op.create_table(
        "entity_statistics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("seasons_count", sa.Integer(), nullable=False),
        sa.Column("competitions_count", sa.Integer(), nullable=False),
        sa.Column("pools_count", sa.Integer(), nullable=False),
        sa.Column("clubs_count", sa.Integer(), nullable=False),
        sa.Column("teams_count", sa.Integer(), nullable=False),
        sa.Column("matches_total", sa.Integer(), nullable=False),
        sa.Column("matches_played", sa.Integer(), nullable=False),
        sa.Column("fdme_count", sa.Integer(), nullable=False),
        sa.Column("unique_players", sa.Integer(), nullable=False),
        sa.Column("metrics", spyke.infrastructure.database.models.base.JsonValue(), nullable=False),
        sa.Column("statistics_version", sa.String(length=32), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["entity_id"], ["entity.id"], name=op.f("fk_entity_statistics_entity_id_entity"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_entity_statistics")),
        sa.UniqueConstraint("entity_id", name=op.f("uq_entity_statistics_entity_id")),
    )


def downgrade() -> None:
    op.drop_table("entity_statistics")
    op.drop_index(op.f("ix_entity_season_statistics_season_id"), table_name="entity_season_statistics")
    op.drop_index(op.f("ix_entity_season_statistics_entity_id"), table_name="entity_season_statistics")
    op.drop_table("entity_season_statistics")
    op.drop_index(op.f("ix_competition_statistics_season_id"), table_name="competition_statistics")
    op.drop_table("competition_statistics")
    op.drop_index(op.f("ix_pool_statistics_season_id"), table_name="pool_statistics")
    op.drop_table("pool_statistics")
    op.drop_index(op.f("ix_club_season_statistics_season_id"), table_name="club_season_statistics")
    op.drop_index(op.f("ix_club_season_statistics_club_id"), table_name="club_season_statistics")
    op.drop_table("club_season_statistics")
    op.drop_table("referee_career_statistics")
    op.drop_index(op.f("ix_referee_season_statistics_season_id"), table_name="referee_season_statistics")
    op.drop_index(op.f("ix_referee_season_statistics_person_id"), table_name="referee_season_statistics")
    op.drop_table("referee_season_statistics")
    op.drop_table("coach_career_statistics")
    op.drop_index(op.f("ix_coach_season_statistics_team_season_id"), table_name="coach_season_statistics")
    op.drop_index(op.f("ix_coach_season_statistics_season_id"), table_name="coach_season_statistics")
    op.drop_index(op.f("ix_coach_season_statistics_person_id"), table_name="coach_season_statistics")
    op.drop_table("coach_season_statistics")
    op.drop_table("team_statistics")
    op.drop_table("player_career_statistics")
    op.drop_index("ix_player_match_stats_person_match", table_name="player_match_statistics")
    op.drop_index("ix_team_match_stats_ts_match", table_name="team_match_statistics")
    op.drop_index(op.f("ix_team_match_statistics_team_season_id"), table_name="team_match_statistics")
    op.drop_index(op.f("ix_team_match_statistics_match_id"), table_name="team_match_statistics")
    op.drop_table("team_match_statistics")
    op.drop_table("match_statistics")
