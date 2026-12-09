"""Sous-commandes CLI ``spyke db`` pour gérer et observer la base de données principale."""

from __future__ import annotations

import csv
import io
import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Annotated, Any, cast

import typer
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.progress import Progress
from rich.table import Table
from sqlalchemy import exists, func, inspect, select, text
from sqlalchemy.engine import Engine, make_url

from spyke.application.cleaning.verification import audit_database_quality
from spyke.application.database.layers import REFRESH_PIPELINE_STEPS, DatabaseLayerManager
from spyke.application.imports.archive_loader import load_dataset_from_archive
from spyke.application.imports.ingestion import SpykeIngestionService
from spyke.application.statistics.engine import StatisticsEngine
from spyke.cli.args import EntityParam, SeasonParam
from spyke.cli.shared.arg_resolver import resolve_seasons
from spyke.cli.shared.db_domain_views import (
    CANONICAL_RESOURCES,
    SHOW_RESOURCES,
    AmbiguousResourceError,
    ListFilter,
    ResourceNotFoundError,
    list_domain_resource,
    render_domain_list,
    show_domain_resource,
)
from spyke.cli.shared.db_inspector import (
    browse_table,
    execute_readonly_query,
    format_cell,
    get_table_schema,
    get_tables_overview,
    serialize_value,
)
from spyke.cli.shared.progress import (
    StageProgressTracker,
    format_duration,
    make_progress,
    render_coverage_bar,
    status_badge,
    track_progress,
)
from spyke.infrastructure.database.models.models import (
    AddressModel,
    ClubModel,
    ClubSeasonStatisticsModel,
    ClubStatisticsModel,
    CoachCareerStatisticsModel,
    CoachSeasonStatisticsModel,
    CompetitionModel,
    CompetitionStatisticsModel,
    DatabaseLayerStateModel,
    EntityModel,
    EntityResolutionModel,
    EntitySeasonStatisticsModel,
    EntityStatisticsModel,
    ExternalIdentifierModel,
    ImportErrorModel,
    ImportRunModel,
    ImportStepModel,
    MatchCoachModel,
    MatchModel,
    MatchPlayerModel,
    MatchRefereeModel,
    MatchSanctionModel,
    MatchSetModel,
    MatchSetSubstitutionModel,
    MatchSetTeamModel,
    MatchSetTimeoutModel,
    MatchStatisticsModel,
    NewsItemModel,
    PersonModel,
    PlayerCareerStatisticsModel,
    PlayerMatchRoleModel,
    PlayerMatchStatisticsModel,
    PlayerRoleEstimateModel,
    PlayerSeasonStatisticsModel,
    PoolModel,
    PoolStatisticsModel,
    PrecomputedAnalyticsModel,
    RefereeCareerStatisticsModel,
    RefereeSeasonStatisticsModel,
    SeasonModel,
    TeamMatchStatisticsModel,
    TeamModel,
    TeamSeasonModel,
    TeamSeasonStatisticsModel,
    TeamStatisticsModel,
    VenueModel,
)
from spyke.infrastructure.database.session import (
    DatabaseSession,
    checkpoint_database,
    database_url,
    get_engine,
    init_database,
    reset_database,
    vacuum_database,
)
from spyke.infrastructure.storage.service import ArchiveService

console = Console()

db_app = typer.Typer(
    name="db",
    help="Gérer et observer la base de données principale Spyke.",
    no_args_is_help=True,
)

_COUNT_TABLES: tuple[tuple[str, type[Any]], ...] = (
    ("season", SeasonModel),
    ("entity", EntityModel),
    ("address", AddressModel),
    ("club", ClubModel),
    ("venue", VenueModel),
    ("competition", CompetitionModel),
    ("pool", PoolModel),
    ("team", TeamModel),
    ("team_season", TeamSeasonModel),
    ("person", PersonModel),
    ("match", MatchModel),
    ("match_set", MatchSetModel),
    ("match_set_team", MatchSetTeamModel),
    ("match_set_substitution", MatchSetSubstitutionModel),
    ("match_set_timeout", MatchSetTimeoutModel),
    ("match_player", MatchPlayerModel),
    ("match_coach", MatchCoachModel),
    ("match_referee", MatchRefereeModel),
    ("match_sanction", MatchSanctionModel),
    ("match_statistics", MatchStatisticsModel),
    ("team_match_statistics", TeamMatchStatisticsModel),
    ("player_match_statistics", PlayerMatchStatisticsModel),
    ("player_season_statistics", PlayerSeasonStatisticsModel),
    ("player_career_statistics", PlayerCareerStatisticsModel),
    ("team_season_statistics", TeamSeasonStatisticsModel),
    ("team_statistics", TeamStatisticsModel),
    ("coach_season_statistics", CoachSeasonStatisticsModel),
    ("coach_career_statistics", CoachCareerStatisticsModel),
    ("referee_season_statistics", RefereeSeasonStatisticsModel),
    ("referee_career_statistics", RefereeCareerStatisticsModel),
    ("club_season_statistics", ClubSeasonStatisticsModel),
    ("club_statistics", ClubStatisticsModel),
    ("pool_statistics", PoolStatisticsModel),
    ("competition_statistics", CompetitionStatisticsModel),
    ("entity_season_statistics", EntitySeasonStatisticsModel),
    ("entity_statistics", EntityStatisticsModel),
    ("import_run", ImportRunModel),
    ("import_step", ImportStepModel),
    ("import_error", ImportErrorModel),
    ("external_identifier", ExternalIdentifierModel),
    ("entity_resolution", EntityResolutionModel),
    ("precomputed_analytics", PrecomputedAnalyticsModel),
    ("database_layer_state", DatabaseLayerStateModel),
    ("news_item", NewsItemModel),
    ("player_role_estimate", PlayerRoleEstimateModel),
    ("player_match_role", PlayerMatchRoleModel),
)


def _resolve_url_and_engine(ctx: typer.Context) -> tuple[str, Engine, bool]:
    """Return ``(url, engine, should_dispose)`` honoring ``--url`` or ``SPYKE_DATABASE_URL``."""
    obj: Any = ctx.obj
    custom_url = cast(dict[str, Any], obj).get("database_url") if isinstance(obj, dict) else None
    if isinstance(custom_url, str) and custom_url:
        return custom_url, get_engine(custom_url), True
    url = database_url()
    return url, get_engine(url), True


@db_app.callback()
def db_root(
    ctx: typer.Context,
    url: Annotated[
        str | None,
        typer.Option("--url", help="URL SQLAlchemy cible (défaut : SPYKE_DATABASE_URL ou configuration)."),
    ] = None,
) -> None:
    """Point d'entrée des commandes de gestion et d'observation de la base principale."""
    ctx.ensure_object(dict)
    if url is not None:
        ctx.obj["database_url"] = url


@db_app.command("init")
def db_init(ctx: typer.Context) -> None:
    """Créer les tables manquantes dans la base de données principale."""
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        init_database(engine)
        console.print(f"[green]✓[/green] Schéma initialisé sur [cyan]{engine.url}[/cyan]")
    finally:
        if dispose:
            engine.dispose()


@db_app.command("reset")
def db_reset(
    ctx: typer.Context,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Confirmer la réinitialisation complète.")] = False,
) -> None:
    """Supprimer et recréer toutes les tables de la base de données principale."""
    if not yes:
        typer.confirm("Réinitialiser entièrement la base de données principale ?", abort=True)
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        reset_database(engine)
        console.print(f"[green]✓[/green] Base réinitialisée sur [cyan]{engine.url}[/cyan]")
    finally:
        if dispose:
            engine.dispose()


@db_app.command("optimize")
def db_optimize(
    ctx: typer.Context,
    vacuum: Annotated[
        bool,
        typer.Option("--vacuum", help="Exécuter VACUUM + ANALYZE en plus du checkpoint WAL."),
    ] = False,
) -> None:
    """Compacter le journal WAL SQLite et optimiser la base de données principale."""
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        t0 = time.perf_counter()
        if vacuum:
            vacuum_database(engine)
            action = "Checkpoint WAL + VACUUM + ANALYZE"
        else:
            checkpoint_database(engine)
            action = "Checkpoint WAL (TRUNCATE)"
        console.print(f"[green]✓[/green] {action} terminé en {format_duration(time.perf_counter() - t0)}")
    finally:
        if dispose:
            engine.dispose()


@db_app.command("status")
def db_status(
    ctx: typer.Context,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Afficher l'état et les volumes de la base de données principale."""
    url, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        insp = inspect(engine)
        existing_tables = set(insp.get_table_names())

        counts: dict[str, int] = {}
        seasons_codes: list[str] = []
        last_run_info: dict[str, Any] | None = None
        journal_mode = make_url(url).get_backend_name()

        if journal_mode == "sqlite":
            with engine.connect() as conn:
                jm = conn.execute(text("PRAGMA journal_mode;")).scalar()
                if jm:
                    journal_mode = str(jm).upper()

        with DatabaseSession(engine) as session:
            for table_name, model in _COUNT_TABLES:
                if table_name in existing_tables:
                    counts[table_name] = int(session.scalar(select(func.count(model.id))) or 0)
                else:
                    counts[table_name] = 0
            if "season" in existing_tables:
                seasons_codes = list(session.scalars(select(SeasonModel.code).order_by(SeasonModel.start_year)).all())
            if "import_run" in existing_tables:
                last_run = session.scalar(select(ImportRunModel).order_by(ImportRunModel.id.desc()).limit(1))
                if last_run is not None:
                    last_run_info = {
                        "id": last_run.id,
                        "import_type": last_run.import_type,
                        "status": last_run.status,
                        "started_at": last_run.started_at.isoformat() if last_run.started_at else None,
                        "finished_at": last_run.finished_at.isoformat() if last_run.finished_at else None,
                        "success_count": last_run.success_count,
                    }

        if json_output:
            console.print_json(
                json.dumps(
                    {
                        "database_url": url,
                        "journal_mode": journal_mode,
                        "seasons": seasons_codes,
                        "tables": counts,
                        "last_import_run": last_run_info,
                    },
                    ensure_ascii=False,
                )
            )
            return

        info = Table.grid(padding=(0, 2))
        info.add_column(style="bold cyan", justify="right")
        info.add_column()
        info.add_row("URL :", f"[cyan]{escape(url)}[/cyan]")
        info.add_row("Moteur / Journal :", journal_mode)
        if seasons_codes:
            info.add_row("Saisons :", ", ".join(seasons_codes))
        if last_run_info:
            info.add_row(
                "Dernière ingestion :",
                f"#{last_run_info['id']} ({last_run_info['import_type']}) · {last_run_info['status']}",
            )
        console.print(Panel(info, title="[bold cyan]🗄 Base de Données Spyke[/bold cyan]", box=box.ROUNDED))

        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Table", style="bold cyan")
        tbl.add_column("Lignes", justify="right", style="green")
        for name, cnt in counts.items():
            tbl.add_row(name, f"{cnt:,}")
        console.print(tbl)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("tables")
def db_tables(
    ctx: typer.Context,
    non_empty: Annotated[
        bool,
        typer.Option("--non-empty", "-n", help="Masquer les tables vides (0 ligne)."),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Lister toutes les tables de la base avec leur catégorie, volumétrie et rôle."""
    url, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        items = get_tables_overview(engine, non_empty=non_empty)
        total_rows = sum(item.row_count for item in items)

        if json_output:
            payload = {
                "database_url": url,
                "total_tables": len(items),
                "total_rows": total_rows,
                "tables": [
                    {
                        "name": it.name,
                        "category": it.category,
                        "row_count": it.row_count,
                        "column_count": it.column_count,
                        "description": it.description,
                    }
                    for it in items
                ],
            }
            console.print_json(json.dumps(payload, ensure_ascii=False))
            return

        if not items:
            console.print("[yellow]Aucune table à afficher.[/yellow]")
            return

        tbl = Table(
            title=f"Tables de la base ({len(items)} table(s) · {total_rows:,} ligne(s))",
            box=box.SIMPLE_HEAVY,
            expand=True,
        )
        tbl.add_column("Table", style="bold cyan")
        tbl.add_column("Catégorie", style="dim")
        tbl.add_column("Lignes", justify="right", style="green")
        tbl.add_column("Colonnes", justify="right")
        tbl.add_column("Description")
        for it in items:
            row_style = "[dim]0[/dim]" if it.row_count == 0 else f"{it.row_count:,}"
            tbl.add_row(escape(it.name), escape(it.category), row_style, str(it.column_count), escape(it.description))
        console.print(tbl)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("schema")
def db_schema(
    ctx: typer.Context,
    table: Annotated[
        str | None,
        typer.Argument(help="Nom de la table à inspecter (omettre pour la vue globale)."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Inspecter la structure des tables (colonnes, types, clés étrangères et index)."""
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        try:
            schemas = get_table_schema(engine, table)
        except ValueError as exc:
            console.print(f"[red]{escape(str(exc))}[/red]")
            raise typer.Exit(code=1) from exc

        if json_output:
            payload = [
                {
                    "name": sc.name,
                    "category": sc.category,
                    "description": sc.description,
                    "row_count": sc.row_count,
                    "columns": [
                        {
                            "name": c.name,
                            "type": c.type_name,
                            "nullable": c.nullable,
                            "default": c.default,
                            "primary_key": c.primary_key,
                            "foreign_keys": c.foreign_keys,
                        }
                        for c in sc.columns
                    ],
                    "indexes": [{"name": ix.name, "columns": ix.columns, "unique": ix.unique} for ix in sc.indexes],
                    "referenced_by": sc.referenced_by,
                }
                for sc in schemas
            ]
            console.print_json(json.dumps(payload[0] if table is not None else payload, ensure_ascii=False))
            return

        if table is None:
            overview_tbl = Table(title=f"Schéma global ({len(schemas)} tables)", box=box.SIMPLE_HEAVY, expand=True)
            overview_tbl.add_column("Table", style="bold cyan")
            overview_tbl.add_column("Lignes", justify="right", style="green")
            overview_tbl.add_column("Colonnes", justify="right")
            overview_tbl.add_column("Clés étrangères")
            overview_tbl.add_column("Référencée par", style="dim")
            for sc in schemas:
                fks = ", ".join(fk for col in sc.columns for fk in col.foreign_keys) or "—"
                refs = ", ".join(sc.referenced_by[:4])
                if len(sc.referenced_by) > 4:
                    refs += f" (+{len(sc.referenced_by) - 4})"
                overview_tbl.add_row(
                    escape(sc.name),
                    f"{sc.row_count:,}",
                    str(len(sc.columns)),
                    escape(fks),
                    escape(refs or "—"),
                )
            console.print(overview_tbl)
            return

        sc = schemas[0]
        header = Table.grid(padding=(0, 2))
        header.add_column(style="bold cyan", justify="right")
        header.add_column()
        header.add_row("Table :", f"[bold]{escape(sc.name)}[/bold] ({escape(sc.category)})")
        header.add_row("Description :", escape(sc.description))
        header.add_row("Volume :", f"{sc.row_count:,} ligne(s) · {len(sc.columns)} colonne(s)")
        if sc.referenced_by:
            header.add_row("Référencée par :", escape(", ".join(sc.referenced_by)))
        console.print(Panel(header, title=f"[bold cyan]📐 Schéma : {escape(sc.name)}[/bold cyan]", box=box.ROUNDED))

        col_tbl = Table(title="Colonnes", box=box.SIMPLE_HEAVY, expand=True)
        col_tbl.add_column("#", justify="right", style="dim")
        col_tbl.add_column("Nom", style="bold cyan")
        col_tbl.add_column("Type")
        col_tbl.add_column("Nullable", justify="center")
        col_tbl.add_column("Clé / Référence")
        col_tbl.add_column("Défaut", style="dim")
        for idx, c in enumerate(sc.columns, start=1):
            key_parts: list[str] = []
            if c.primary_key:
                key_parts.append("[bold yellow]PK[/bold yellow]")
            for fk in c.foreign_keys:
                key_parts.append(f"[cyan]FK → {escape(fk)}[/cyan]")
            col_tbl.add_row(
                str(idx),
                escape(c.name),
                escape(c.type_name),
                "[dim]NULL[/dim]" if c.nullable else "[green]NOT NULL[/green]",
                " · ".join(key_parts) or "—",
                escape(c.default or "—"),
            )
        console.print(col_tbl)

        if sc.indexes:
            idx_tbl = Table(title="Index & Contraintes uniques", box=box.SIMPLE_HEAVY, expand=True)
            idx_tbl.add_column("Nom", style="cyan")
            idx_tbl.add_column("Colonnes")
            idx_tbl.add_column("Unique", justify="center")
            for ix in sc.indexes:
                idx_tbl.add_row(
                    escape(ix.name),
                    escape(", ".join(ix.columns)),
                    "[green]✓[/green]" if ix.unique else "[dim]✗[/dim]",
                )
            console.print(idx_tbl)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("browse")
def db_browse(
    ctx: typer.Context,
    table: Annotated[str, typer.Argument(help="Nom de la table à parcourir.")],
    row_id: Annotated[
        str | None,
        typer.Option("--id", help="Afficher une ligne précise (par clé primaire) en vue verticale complète."),
    ] = None,
    columns: Annotated[
        list[str] | None,
        typer.Option("--columns", "-c", help="Colonnes à afficher (ex: -c id,code,status)."),
    ] = None,
    where: Annotated[
        list[str] | None,
        typer.Option("--where", "-w", help="Filtre colonne (=, !=, >, >=, <, <=, ~). Ex: -w status=PLAYED"),
    ] = None,
    search: Annotated[
        str | None,
        typer.Option("--search", "-q", help="Recherche plein-texte sur les colonnes textuelles."),
    ] = None,
    order_by: Annotated[
        str | None,
        typer.Option("--order-by", "-o", help="Colonne de tri (défaut : clé primaire)."),
    ] = None,
    desc: Annotated[bool, typer.Option("--desc", help="Trier par ordre décroissant.")] = False,
    limit: Annotated[
        int,
        typer.Option("--limit", "-l", min=1, help="Nombre maximal de lignes à afficher."),
    ] = 25,
    offset: Annotated[int, typer.Option("--offset", min=0, help="Décalage pour la pagination.")] = 0,
    show_all: Annotated[bool, typer.Option("--all", "-a", help="Afficher toutes les lignes sans limite.")] = False,
    wide: Annotated[bool, typer.Option("--wide", help="Ne pas tronquer les valeurs longues.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher le résultat au format JSON.")] = False,
) -> None:
    """Parcourir, filtrer et rechercher proprement dans n'importe quelle table SQL."""
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        effective_limit = None if show_all else limit
        try:
            res = browse_table(
                engine,
                table,
                columns=columns,
                where=where,
                search=search,
                order_by=order_by,
                desc=desc,
                limit=effective_limit,
                offset=offset,
                row_id=row_id,
            )
        except ValueError as exc:
            console.print(f"[red]{escape(str(exc))}[/red]")
            raise typer.Exit(code=1) from exc

        if json_output:
            payload = {
                "table": res.table_name,
                "total": res.total_count,
                "offset": res.offset,
                "count": len(res.rows),
                "columns": res.columns,
                "rows": [{k: serialize_value(row[k]) for k in res.columns} for row in res.rows],
            }
            console.print_json(json.dumps(payload, ensure_ascii=False))
            return

        if not res.rows:
            if row_id is not None:
                console.print(f"[red]Aucune ligne trouvée dans {res.table_name!r} pour id={row_id!r}.[/red]")
                raise typer.Exit(code=1)
            console.print(f"[yellow]Aucune ligne dans {res.table_name!r} pour ces critères.[/yellow]")
            return

        if row_id is not None and len(res.rows) == 1:
            row = res.rows[0]
            grid = Table.grid(padding=(0, 2))
            grid.add_column(style="bold cyan", justify="right")
            grid.add_column()
            for col in res.columns:
                val = row[col]
                if isinstance(val, (dict, list)):
                    formatted = escape(json.dumps(val, ensure_ascii=False, indent=2))
                else:
                    formatted = format_cell(val, wide=True)
                grid.add_row(f"{escape(col)} :", formatted)
            console.print(
                Panel(
                    grid,
                    title=f"[bold cyan]🔎 {escape(res.table_name)} #{escape(row_id)}[/bold cyan]",
                    border_style="cyan",
                    box=box.ROUNDED,
                )
            )
            return

        start = res.offset + 1
        end = res.offset + len(res.rows)
        tbl = Table(
            title=f"{res.table_name} ({start}–{end} sur {res.total_count:,})",
            box=box.SIMPLE_HEAVY,
            expand=True,
        )
        for idx, col in enumerate(res.columns):
            tbl.add_column(escape(col), style="bold cyan" if idx == 0 else None)
        for row in res.rows:
            tbl.add_row(*(format_cell(row[col], wide=wide) for col in res.columns))
        console.print(tbl)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("query")
def db_query(
    ctx: typer.Context,
    sql: Annotated[str, typer.Argument(help="Requête SQL en lecture seule (ou '-' pour lire stdin).")],
    limit: Annotated[
        int,
        typer.Option("--limit", "-l", min=1, help="Nombre maximal de lignes retournées."),
    ] = 100,
    show_all: Annotated[bool, typer.Option("--all", "-a", help="Ne pas limiter le nombre de lignes.")] = False,
    wide: Annotated[bool, typer.Option("--wide", help="Ne pas tronquer les valeurs longues.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher le résultat au format JSON.")] = False,
    csv_output: Annotated[bool, typer.Option("--csv", help="Exporter le résultat au format CSV.")] = False,
) -> None:
    """Exécuter une requête SQL en lecture seule (SELECT, WITH, EXPLAIN, PRAGMA)."""
    if json_output and csv_output:
        console.print("[red]Choisissez soit --json soit --csv, pas les deux.[/red]")
        raise typer.Exit(code=2)

    raw_sql = sys.stdin.read() if sql.strip() == "-" else sql
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        effective_limit = None if show_all else limit
        try:
            res = execute_readonly_query(engine, raw_sql, limit=effective_limit)
        except Exception as exc:
            console.print(f"[red]Erreur SQL : {escape(str(exc))}[/red]")
            raise typer.Exit(code=2) from exc

        if json_output:
            payload = {
                "columns": res.columns,
                "count": len(res.rows),
                "truncated": res.truncated,
                "duration_ms": round(res.duration_ms, 2),
                "rows": [{k: serialize_value(row[k]) for k in res.columns} for row in res.rows],
            }
            console.print_json(json.dumps(payload, ensure_ascii=False))
            return

        if csv_output:
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=res.columns)
            writer.writeheader()
            for row in res.rows:
                writer.writerow({k: serialize_value(row[k]) for k in res.columns})
            console.print(buf.getvalue(), markup=False, soft_wrap=True, end="")
            return

        if not res.rows:
            console.print(f"[dim]Aucun résultat ({res.duration_ms:.1f} ms).[/dim]")
            return

        trunc_note = " · tronqué, utilisez --limit / --all" if res.truncated else ""
        tbl = Table(
            title=f"Résultat SQL ({len(res.rows):,} ligne(s) · {res.duration_ms:.1f} ms{trunc_note})",
            box=box.SIMPLE_HEAVY,
            expand=True,
        )
        for col in res.columns:
            tbl.add_column(escape(col), style="cyan" if col == res.columns[0] else None)
        for row in res.rows:
            tbl.add_row(*(format_cell(row[col], wide=wide) for col in res.columns))
        console.print(tbl)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("list")
def db_list(
    ctx: typer.Context,
    resource: Annotated[
        str,
        typer.Argument(
            help=f"Type d'objet à lister ({', '.join(CANONICAL_RESOURCES)}).",
            metavar="RESOURCE",
        ),
    ],
    season: Annotated[
        str | None,
        typer.Option("--season", "--saison", "-s", help="Filtrer par saison (ex: 2025/2026 ou 25/26)."),
    ] = None,
    entity: Annotated[
        str | None,
        typer.Option("--entity", "--entite", "-e", help="Filtrer par code entité FFVB (ex: LIRA, ABCCS)."),
    ] = None,
    pool: Annotated[
        str | None,
        typer.Option("--pool", "--poule", help="Filtrer par code poule (ex: BFA, SMA)."),
    ] = None,
    club: Annotated[
        str | None,
        typer.Option("--club", help="Filtrer par code FFVB ou nom de club."),
    ] = None,
    status: Annotated[
        str | None,
        typer.Option("--status", help="Filtrer par statut (ex: PLAYED, SCHEDULED, DONE) ou échelon."),
    ] = None,
    fdme: Annotated[
        bool | None,
        typer.Option("--fdme/--no-fdme", help="Filtrer les matchs avec ou sans feuille FDME."),
    ] = None,
    search: Annotated[
        str | None,
        typer.Option("--search", "-q", help="Recherche partielle (nom, code, ville, licence)."),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", "-l", min=1, help="Nombre maximal de lignes à afficher."),
    ] = 30,
    offset: Annotated[int, typer.Option("--offset", min=0, help="Décalage pour la pagination.")] = 0,
    show_all: Annotated[bool, typer.Option("--all", "-a", help="Afficher tous les résultats sans limite.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher le résultat au format JSON.")] = False,
) -> None:
    """Lister proprement les objets métier de la base (avec jointures et compteurs)."""
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        flt = ListFilter(
            season=season,
            entity=entity,
            pool=pool,
            club=club,
            status=status,
            has_fdme=fdme,
            search=search,
            limit=None if show_all else limit,
            offset=offset,
        )
        with DatabaseSession(engine) as session:
            try:
                payload = list_domain_resource(session, resource, flt)
            except ValueError as exc:
                console.print(f"[red]{escape(str(exc))}[/red]")
                raise typer.Exit(code=2) from exc

        if json_output:
            console.print_json(
                json.dumps(
                    {
                        "resource": payload.resource,
                        "total": payload.total,
                        "offset": payload.offset,
                        "count": len(payload.json_items),
                        "items": payload.json_items,
                    },
                    ensure_ascii=False,
                    default=serialize_value,
                )
            )
            return

        render_domain_list(console, payload)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("show")
def db_show(
    ctx: typer.Context,
    resource: Annotated[
        str,
        typer.Argument(
            help=f"Type d'objet à inspecter ({', '.join(SHOW_RESOURCES)}).",
            metavar="RESOURCE",
        ),
    ],
    query: Annotated[
        str,
        typer.Argument(help="Identifiant, code (match/poule/club/entité), licence ou nom."),
    ],
    json_output: Annotated[bool, typer.Option("--json", help="Afficher les détails complets en JSON.")] = False,
) -> None:
    """Afficher la fiche détaillée complète d'un objet (match, poule, club, équipe, personne, run...)."""
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        with DatabaseSession(engine) as session:
            try:
                payload = show_domain_resource(session, resource, query)
            except ValueError as exc:
                console.print(f"[red]{escape(str(exc))}[/red]")
                raise typer.Exit(code=2) from exc
            except ResourceNotFoundError as exc:
                console.print(f"[red]{escape(str(exc))}[/red]")
                raise typer.Exit(code=1) from exc
            except AmbiguousResourceError as exc:
                console.print(f"[yellow]{len(exc.candidates)} résultats correspondent à {exc.query!r} :[/yellow]")
                for item in exc.candidates:
                    console.print(f"  • [cyan]{escape(item)}[/cyan]")
                console.print("[dim]Précisez l'ID exact ou le code exact.[/dim]")
                raise typer.Exit(code=1) from exc

        if json_output:
            console.print_json(json.dumps(payload.json_data, ensure_ascii=False, default=serialize_value))
            return

        for renderable in payload.renderables:
            console.print(renderable)
    finally:
        if dispose:
            engine.dispose()


_STATS_PHASE_LABELS: dict[str, str] = {
    "clear_stats": "Stats · purge",
    "match_level": "Stats · matchs",
    "aggregates": "Stats · agrégations",
}

_ROLES_PHASE_LABELS: dict[str, str] = {
    "load_data": "Rôles · chargement",
    "signals": "Rôles · signaux",
    "belief_propagation": "Rôles · propagation",
    "persist_match_roles": "Rôles · écriture matchs",
    "aggregate_career": "Rôles · carrières",
}

_GEOCODE_PHASE_LABELS: dict[str, str] = {
    "cache_restore": "Géo · cache auxiliaire",
    "ban_street": "Géo · BAN rues",
    "ban_street_relaxed": "Géo · BAN rues (souple)",
    "ban_city": "Géo · BAN communes",
    "ban_city_relaxed": "Géo · BAN communes (souple)",
    "nominatim": "Géo · Nominatim",
    "ban_venues": "Géo · BAN salles",
    "ban_venues_city": "Géo · BAN communes salles",
    "nominatim_venues": "Géo · Nominatim salles",
}

_LOGOS_PHASE_LABELS: dict[str, str] = {
    "cache_restore": "Logos · cache auxiliaire",
    "volleybox_match": "Logos · Volleybox",
    "volleybox_details": "Logos · fiches ambiguës",
    "probe_and_download": "Logos · sites & images",
}


@dataclass(slots=True)
class _ArchiveIngestResult:
    """Telemetry produced by ``_run_archive_ingest`` for both ``db ingest`` and ``db refresh``."""

    parse_durations: dict[str, float] = field(default_factory=lambda: dict[str, float]())
    parse_volumes: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    stage_rows: list[tuple[str, int, float]] = field(default_factory=lambda: list[tuple[str, int, float]]())
    fdme_errors: list[tuple[str, str]] = field(default_factory=lambda: list[tuple[str, str]]())
    run_id_label: str = "run #0"
    matches_ingested: int = 0
    matches_changed: int = 0
    changed_match_ids: list[int] = field(default_factory=lambda: list[int]())
    duration_s: float = 0.0


def _collect_existing_fdme_keys(
    engine: Engine,
    season_codes: list[str] | None,
    entity_codes: list[str] | None,
) -> set[tuple[str, str, str]]:
    """Return ``(season_code, entity_code, match_code)`` tuples already persisted with FDME data."""
    keys: set[tuple[str, str, str]] = set()
    with DatabaseSession(engine) as session:
        has_players_expr = exists(select(MatchPlayerModel.id).where(MatchPlayerModel.match_id == MatchModel.id))
        stmt = (
            select(
                SeasonModel.code,
                EntityModel.code_ffvb,
                MatchModel.code,
                has_players_expr.label("has_players"),
            )
            .join(SeasonModel, MatchModel.season_id == SeasonModel.id)
            .join(EntityModel, MatchModel.organizer_id == EntityModel.id)
            .where(MatchModel.has_fdme.is_(True))
        )
        if season_codes:
            stmt = stmt.where(SeasonModel.code.in_(season_codes))
        if entity_codes:
            stmt = stmt.where(EntityModel.code_ffvb.in_(entity_codes))
        for scode, ecode, mcode, has_players in session.execute(stmt):
            eu = str(ecode).strip().upper()
            if eu == "AALNV" and not has_players:
                continue
            keys.add((str(scode), eu, str(mcode).strip()))
    return keys


def _run_archive_ingest(
    engine: Engine,
    progress: Progress,
    *,
    season_codes: list[str] | None,
    entity_codes: list[str] | None,
    effective_workers: int,
    skip_fdme: bool,
    force: bool,
    skip_statistics: bool = False,
) -> _ArchiveIngestResult:
    """Load archived FFVB documents and ingest them into the main DB with rich live progress."""
    from spyke.domain.enums import RawDataCategory
    from spyke.infrastructure.storage.models import ArchiveStatus

    t0 = time.perf_counter()
    with ArchiveService() as archive:
        if season_codes is None:
            cal_entries, _ = archive.list_entries(
                category=RawDataCategory.CALENDAR, status=ArchiveStatus.ARCHIVED, limit=None
            )
            discovered_seasons = sorted({e.season for e in cal_entries if e.season})
        else:
            discovered_seasons = list(season_codes)

        if len(discovered_seasons) <= 1:
            parse_task = progress.add_task("[cyan]Archive · parsing[/cyan]", total=7 if not skip_fdme else 6, detail="")
            fdme_task = (
                progress.add_task(
                    "[cyan]Archive · FDME PDF[/cyan]",
                    total=1,
                    detail=f"[dim]{effective_workers} workers[/dim]",
                )
                if not skip_fdme
                else None
            )

            def on_phase(name: str, count: int, dur: float) -> None:
                progress.advance(parse_task)
                progress.update(parse_task, detail=f"[dim]{name}: {count:,} ({format_duration(dur)})[/dim]")

            def on_fdme(done: int, total: int) -> None:
                if fdme_task is not None:
                    progress.update(fdme_task, total=max(1, total), completed=done)

            skip_fdme_keys = (
                _collect_existing_fdme_keys(engine, season_codes, entity_codes) if not force and not skip_fdme else None
            )
            dataset, load_stats = load_dataset_from_archive(
                archive,
                seasons=season_codes,
                entities=entity_codes,
                include_fdme=not skip_fdme,
                skip_fdme_keys=skip_fdme_keys or None,
                workers=effective_workers,
                on_phase=on_phase,
                on_fdme_progress=on_fdme,
            )
            progress.update(parse_task, description="[green]Archive · parsing[/green]")
            if fdme_task is not None:
                progress.update(
                    fdme_task,
                    completed=max(1, len(dataset.fdmes)),
                    total=max(1, len(dataset.fdmes)),
                    description="[green]Archive · FDME PDF[/green]",
                    detail=f"[dim]{len(dataset.fdmes):,} feuilles[/dim]",
                )

            db_stages_total = 9 if skip_statistics else 10
            ingest_task = progress.add_task("[cyan]Ingestion · base SQL[/cyan]", total=db_stages_total, detail="")
            stats_tracker = StageProgressTracker(progress, phase_labels=_STATS_PHASE_LABELS)

            def on_stage_start(name: str) -> None:
                progress.update(ingest_task, detail=f"[cyan]{name}...[/cyan]")

            def on_stage(name: str, count: int, dur: float) -> None:
                progress.advance(ingest_task)
                progress.update(ingest_task, detail=f"[dim]{name}: {count:,} ({format_duration(dur)})[/dim]")

            with DatabaseSession(engine) as session:
                service = SpykeIngestionService(session)
                report = service.ingest(
                    dataset,
                    import_type="archive_ingest",
                    skip_statistics=skip_statistics,
                    force_update=force,
                    on_stage=on_stage,
                    on_stage_start=on_stage_start,
                    on_stats_progress=None if skip_statistics else stats_tracker.callback,
                )
            stats_tracker.finish_all()
            progress.update(
                ingest_task,
                completed=db_stages_total,
                total=db_stages_total,
                description="[green]Ingestion · base SQL[/green]",
                detail=f"[dim]{report.counts.get('matches', 0):,} matchs[/dim]",
            )

            checkpoint_database(engine)
            return _ArchiveIngestResult(
                parse_durations=dict(load_stats.parse_durations),
                parse_volumes={
                    "entities": len(dataset.entities),
                    "clubs": len(dataset.clubs),
                    "competitions": len(dataset.competitions),
                    "adressier": len(dataset.teams),
                    "calendar": len(dataset.matches),
                    "pool_fdme": len(dataset.pool_headers),
                    "fdme": len(dataset.fdmes),
                },
                stage_rows=[(st.name, st.count, st.duration_s) for st in report.stages],
                fdme_errors=list(load_stats.fdme_errors),
                run_id_label=f"run #{report.import_run_id}",
                matches_ingested=report.counts.get("matches", 0),
                matches_changed=len(report.changed_match_ids),
                changed_match_ids=list(report.changed_match_ids),
                duration_s=round(time.perf_counter() - t0, 3),
            )

        # Multi-season archive: stream one season at a time to keep RAM bounded
        total_steps = len(discovered_seasons) + (0 if skip_statistics else 1)
        season_task = progress.add_task("[cyan]Ingestion multi-saisons[/cyan]", total=max(1, total_steps), detail="")
        fdme_task = (
            progress.add_task(
                "[cyan]Archive · FDME PDF[/cyan]",
                total=1,
                detail=f"[dim]{effective_workers} workers[/dim]",
            )
            if not skip_fdme
            else None
        )
        parse_durations: dict[str, float] = {}
        parse_volumes: dict[str, int] = {
            "entities": 0,
            "clubs": 0,
            "competitions": 0,
            "adressier": 0,
            "calendar": 0,
            "pool_fdme": 0,
            "fdme": 0,
        }
        fdme_errors: list[tuple[str, str]] = []
        stage_totals: dict[str, tuple[int, float]] = {}
        last_run_id = 0
        total_matches = 0
        all_changed_match_ids: list[int] = []
        skip_fdme_keys = (
            _collect_existing_fdme_keys(engine, discovered_seasons, entity_codes)
            if not force and not skip_fdme
            else None
        )

        with DatabaseSession(engine) as session:
            service = SpykeIngestionService(session)
            for idx, s_code in enumerate(discovered_seasons):
                progress.update(
                    season_task,
                    detail=f"[cyan]{s_code} ({idx + 1}/{len(discovered_seasons)}) · parsing...[/cyan]",
                )
                if fdme_task is not None:
                    progress.update(
                        fdme_task,
                        total=1,
                        completed=0,
                        description=f"[cyan]FDME · {s_code}[/cyan]",
                        detail=f"[dim]{effective_workers} workers[/dim]",
                    )

                def _on_s_phase(name: str, count: int, dur: float, sc: str = s_code) -> None:
                    progress.update(
                        season_task,
                        detail=f"[dim]{sc} · parse {name}: {count:,} ({format_duration(dur)})[/dim]",
                    )

                def _on_s_fdme(done: int, total: int) -> None:
                    if fdme_task is not None:
                        progress.update(fdme_task, total=max(1, total), completed=done)

                ds_s, l_stats = load_dataset_from_archive(
                    archive,
                    seasons=[s_code],
                    entities=entity_codes,
                    include_entities=(idx == 0),
                    include_clubs=(idx == 0),
                    include_fdme=not skip_fdme,
                    skip_fdme_keys=skip_fdme_keys or None,
                    workers=effective_workers,
                    on_phase=_on_s_phase,
                    on_fdme_progress=_on_s_fdme,
                )
                for p_k, p_d in l_stats.parse_durations.items():
                    parse_durations[p_k] = parse_durations.get(p_k, 0.0) + p_d
                parse_volumes["entities"] += len(ds_s.entities)
                parse_volumes["clubs"] += len(ds_s.clubs)
                parse_volumes["competitions"] += len(ds_s.competitions)
                parse_volumes["adressier"] += len(ds_s.teams)
                parse_volumes["calendar"] += len(ds_s.matches)
                parse_volumes["pool_fdme"] += len(ds_s.pool_headers)
                parse_volumes["fdme"] += len(ds_s.fdmes)
                fdme_errors.extend(l_stats.fdme_errors)

                rep_s = service.ingest(
                    ds_s,
                    import_type="archive_ingest",
                    skip_statistics=True,
                    force_update=force,
                    on_stage_start=lambda name, sc=s_code: progress.update(
                        season_task, detail=f"[cyan]{sc} · {name}...[/cyan]"
                    ),
                )
                last_run_id = rep_s.import_run_id
                total_matches += rep_s.counts.get("matches", 0)
                all_changed_match_ids.extend(rep_s.changed_match_ids)
                for st in rep_s.stages:
                    prev_c, prev_d = stage_totals.get(st.name, (0, 0.0))
                    stage_totals[st.name] = (prev_c + st.count, prev_d + st.duration_s)
                progress.advance(season_task)
                del ds_s

            if fdme_task is not None:
                progress.update(
                    fdme_task,
                    total=max(1, parse_volumes["fdme"]),
                    completed=max(1, parse_volumes["fdme"]),
                    description="[green]Archive · FDME PDF[/green]",
                    detail=f"[dim]{parse_volumes['fdme']:,} feuilles[/dim]",
                )

            dedup_changed = list(dict.fromkeys(all_changed_match_ids))
            if not skip_statistics:
                progress.update(season_task, detail="[cyan]statistiques globales...[/cyan]")
                stats_tracker = StageProgressTracker(progress, phase_labels=_STATS_PHASE_LABELS)
                has_existing_stats = session.scalar(select(MatchStatisticsModel.id).limit(1)) is not None
                eng = StatisticsEngine(session)
                if force or not has_existing_stats:
                    stats_rep = eng.recompute_all(on_progress=stats_tracker.callback)
                elif dedup_changed:
                    stats_rep = eng.recompute_incremental(dedup_changed, on_progress=stats_tracker.callback)
                else:
                    stats_rep = None
                stats_tracker.finish_all()
                session.commit()
                if stats_rep is not None:
                    stage_totals["statistics"] = (stats_rep.total_rows_written, stats_rep.duration_s)
                progress.advance(season_task)

        checkpoint_database(engine)
        progress.update(
            season_task,
            description="[green]Ingestion multi-saisons[/green]",
            detail=f"[dim]{total_matches:,} matchs ({len(dedup_changed):,} modifiés)[/dim]",
        )
        return _ArchiveIngestResult(
            parse_durations=parse_durations,
            parse_volumes=parse_volumes,
            stage_rows=[(k, v[0], v[1]) for k, v in stage_totals.items()],
            fdme_errors=fdme_errors,
            run_id_label=f"run #{last_run_id}",
            matches_ingested=total_matches,
            matches_changed=len(dedup_changed),
            changed_match_ids=dedup_changed,
            duration_s=round(time.perf_counter() - t0, 3),
        )


@db_app.command("ingest")
def db_ingest(
    ctx: typer.Context,
    seasons: SeasonParam = [],  # noqa: B006
    entities: EntityParam = [],  # noqa: B006
    workers: Annotated[
        int | None,
        typer.Option("--workers", "-w", min=1, help="Nombre de processus pour parser les FDME."),
    ] = None,
    reset: Annotated[
        bool,
        typer.Option("--reset", help="Réinitialiser le schéma avant l'ingestion."),
    ] = False,
    skip_fdme: Annotated[
        bool,
        typer.Option("--skip-fdme", help="Ignorer le parsing et l'ingestion des PDF FDME."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", help="Forcer la ré-ingestion même pour les matchs inchangés."),
    ] = False,
    refresh: Annotated[
        bool,
        typer.Option("--refresh", help="Recalculer rôles, actualités et précalcul UI après l'ingestion."),
    ] = False,
) -> None:
    """Nettoyer et ingérer à haute vitesse toutes les données de l'archive dans la base principale."""
    t_total = time.perf_counter()
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        if reset:
            reset_database(engine)
        else:
            init_database(engine)

        season_codes = [s.code for s in resolve_seasons(seasons)] if seasons else None
        entity_codes = [e.strip().upper() for e in entities] if entities else None
        effective_workers = workers or min(os.cpu_count() or 1, 8)

        with make_progress(console) as progress:
            res = _run_archive_ingest(
                engine,
                progress,
                season_codes=season_codes,
                entity_codes=entity_codes,
                effective_workers=effective_workers,
                skip_fdme=skip_fdme,
                force=force,
                skip_statistics=False,
            )
            stage_rows = list(res.stage_rows)

            if refresh:
                from spyke.application.database.precompute import PrecomputeService
                from spyke.application.news.service import NewsGenerationService
                from spyke.application.roles.estimator import PlayerRoleEstimator

                with DatabaseSession(engine) as session:
                    role_tracker = StageProgressTracker(progress, phase_labels=_ROLES_PHASE_LABELS)
                    role_rep = PlayerRoleEstimator(session).estimate_all(on_progress=role_tracker.callback)
                    role_tracker.finish_all()
                    session.commit()
                    stage_rows.append(("player_roles", role_rep.players_estimated, role_rep.duration_s))

                    news_tracker = StageProgressTracker(progress, phase_labels={"news": "Actualités récentes"})
                    news_rep = NewsGenerationService(session).compute_recent_news(on_progress=news_tracker.callback)
                    news_tracker.finish_all()
                    session.commit()
                    stage_rows.append(("news", news_rep.items_selected, news_rep.duration_s))

                    pre_tracker = StageProgressTracker(progress, phase_labels={"precompute": "Précalcul UI"})
                    pre_rep = PrecomputeService(session).precompute_all(on_progress=pre_tracker.callback)
                    pre_tracker.finish_all()
                    session.commit()
                    stage_rows.append(("precompute", pre_rep.snapshots_written, pre_rep.duration_s))

        total_elapsed = time.perf_counter() - t_total

        summary = Table(box=box.SIMPLE_HEAVY, expand=True)
        summary.add_column("Phase / Étape", style="bold cyan")
        summary.add_column("Volume", justify="right")
        summary.add_column("Durée", justify="right", style="green")
        summary.add_column("Cadence", justify="right", style="cyan")

        for p_name, p_dur in res.parse_durations.items():
            vol = res.parse_volumes.get(p_name, 0)
            rate = f"{vol / p_dur:,.0f}/s" if p_dur > 0 and vol > 0 else "—"
            summary.add_row(f"parse.{p_name}", f"{vol:,}", format_duration(p_dur), rate)

        for st_name, st_count, st_dur in stage_rows:
            rate = f"{st_count / st_dur:,.0f}/s" if st_dur > 0 and st_count > 0 else "—"
            summary.add_row(f"db.{st_name}", f"{st_count:,}", format_duration(st_dur), rate)

        summary.add_row("[bold]TOTAL[/bold]", "", f"[bold]{format_duration(total_elapsed)}[/bold]", "")
        console.print(
            Panel(
                summary,
                title=f"[bold green]✓ Ingestion terminée ({res.run_id_label})[/bold green]",
                border_style="green",
                box=box.ROUNDED,
            )
        )
        if res.fdme_errors:
            console.print(f"[yellow]⚠ {len(res.fdme_errors)} erreur(s) de parsing FDME.[/yellow]")
    finally:
        if dispose:
            engine.dispose()


@db_app.command("verify")
def db_verify(
    ctx: typer.Context,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher le rapport au format JSON.")] = False,
) -> None:
    """Vérifier la qualité des localisations, résolutions de gymnases et classifications de poules."""
    from dataclasses import asdict

    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        with DatabaseSession(engine) as session:
            rep = audit_database_quality(session)

        if json_output:
            console.print_json(json.dumps(asdict(rep), ensure_ascii=False))
            return

        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Domaine / Indicateur", style="bold cyan")
        tbl.add_column("Valeur", justify="right", style="green")
        tbl.add_row("Adresses (total)", f"{rep.addresses_total:,}")
        tbl.add_row(
            "Adresses par catégorie",
            ", ".join(f"{k}: {v:,}" for k, v in sorted(rep.addresses_by_category.items())) or "—",
        )
        tbl.add_row("Adresses sans code postal", f"{rep.addresses_missing_postal_code:,}")
        tbl.add_row("Adresses CEDEX", f"{rep.addresses_cedex:,}")
        tbl.add_row("Adresses sans GPS", f"{rep.addresses_missing_coords:,}")
        tbl.add_row(
            "Clubs (adresse / GPS)",
            f"{rep.clubs_total:,} ({rep.clubs_with_address:,} adr · {rep.clubs_with_coords:,} GPS)",
        )
        tbl.add_row("Gymnases (total)", f"{rep.venues_total:,}")
        tbl.add_row("Gymnases avec ville / sans ville", f"{rep.venues_city_qualified:,} / {rep.venues_city_less:,}")
        tbl.add_row("Gymnases avec GPS", f"{rep.venues_with_coords:,}")
        tbl.add_row("Gymnases placeholders détectés", f"{rep.venues_placeholder_count:,}")
        tbl.add_row("Doublons potentiels de gymnases", f"{len(rep.venues_potential_duplicates):,}")
        tbl.add_row(
            "Matchs (gymnase qualifié / sans ville / nul)",
            f"{rep.matches_with_city_qualified_venue:,} / {rep.matches_with_city_less_venue:,} / "
            f"{rep.matches_without_venue:,}",
        )
        tbl.add_row("Poules (total)", f"{rep.pools_total:,}")
        tbl.add_row("Poules par genre", ", ".join(f"{k}: {v:,}" for k, v in sorted(rep.pools_by_gender.items())) or "—")
        tbl.add_row("Poules suspectes (genre)", f"{len(rep.pools_suspect_gender):,}")
        console.print(Panel(tbl, title="[bold cyan]🔎 Audit Qualité des Données[/bold cyan]", box=box.ROUNDED))

        if rep.venues_potential_duplicates:
            dup_tbl = Table(title="Doublons potentiels de gymnases", box=box.SIMPLE)
            dup_tbl.add_column("Clé")
            dup_tbl.add_column("Noms")
            for key, names in rep.venues_potential_duplicates[:20]:
                dup_tbl.add_row(escape(key), escape(" | ".join(names)))
            console.print(dup_tbl)

        if rep.pools_suspect_gender:
            p_tbl = Table(title="Poules à genre suspect", box=box.SIMPLE)
            p_tbl.add_column("Code")
            p_tbl.add_column("Nom")
            p_tbl.add_column("Genre")
            for code, name, gender in rep.pools_suspect_gender[:20]:
                p_tbl.add_row(escape(code), escape(name), escape(gender))
            console.print(p_tbl)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("layers")
def db_layers(
    ctx: typer.Context,
    details: Annotated[
        bool,
        typer.Option("--details", "-d", help="Afficher les sous-étapes et durées détaillées de chaque couche."),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher les 6 couches au format JSON.")] = False,
) -> None:
    """Afficher l'état détaillé des 6 couches de la base (données, stats, géo, logos, actus, rôles)."""
    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        init_database(engine)
        with DatabaseSession(engine) as session:
            payload = DatabaseLayerManager(session).get_all_layers()

        if json_output:
            console.print_json(json.dumps(payload, ensure_ascii=False))
            return

        summary = cast(dict[str, Any], payload.get("summary") or {})
        overall_st = str(summary.get("overall_status") or "UNKNOWN")
        ready_cnt = int(summary.get("ready_count") or 0)
        total_cnt = int(summary.get("total_layers") or 0)
        rec_cmd = str(summary.get("recommended_action") or "—")

        banner = Table.grid(padding=(0, 2))
        banner.add_column(style="bold cyan", justify="right")
        banner.add_column()
        banner.add_column(style="bold cyan", justify="right")
        banner.add_column()
        banner.add_row(
            "État global :",
            f"{status_badge(overall_st)}  ([bold]{ready_cnt}/{total_cnt}[/bold] couches prêtes)",
            "Action :",
            f"[cyan]{escape(rec_cmd)}[/cyan]" if rec_cmd != "À jour" else "[green]✓ À jour[/green]",
        )
        border_color = (
            "green" if overall_st == "READY" else ("yellow" if overall_st in {"PARTIAL", "STALE"} else "cyan")
        )
        console.print(
            Panel(
                banner,
                title="[bold cyan]🧱 Couches de la base de données Spyke[/bold cyan]",
                border_style=border_color,
                box=box.ROUNDED,
            )
        )

        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Couche", style="bold cyan")
        tbl.add_column("Statut", no_wrap=True)
        tbl.add_column("Couverture", no_wrap=True)
        tbl.add_column("Indicateur principal")
        tbl.add_column("Durée", justify="right", style="green", no_wrap=True)
        tbl.add_column("Dernier calcul", no_wrap=True)
        tbl.add_column("Action recommandée", style="dim")

        layers_list = cast(list[dict[str, Any]], payload.get("layers") or [])
        for layer in layers_list:
            st = str(layer["status"])
            rec = str(layer.get("recommended_action") or "—")
            rec_styled = "[green]✓ À jour[/green]" if rec == "À jour" else escape(rec)
            tbl.add_row(
                escape(str(layer["label"])),
                status_badge(st),
                render_coverage_bar(layer.get("coverage_pct")),
                escape(str(layer.get("primary_metric") or "—")),
                format_duration(layer.get("duration_s")),
                escape(str(layer.get("last_run_at") or "—")[:19].replace("T", " ")),
                rec_styled,
            )
        console.print(tbl)

        stale_notes = [
            (str(layer["label"]), str(layer["stale_reason"])) for layer in layers_list if layer.get("stale_reason")
        ]
        if stale_notes:
            for lbl, reason in stale_notes:
                console.print(f"[yellow]↻ {escape(lbl)}[/yellow] : [dim]{escape(reason)}[/dim]")

        if details:
            det_tbl = Table(title="Détail des temps par sous-étape", box=box.SIMPLE_HEAVY, expand=True)
            det_tbl.add_column("Couche", style="bold cyan")
            det_tbl.add_column("Sous-étape / Clé")
            det_tbl.add_column("Durée", justify="right", style="green")
            has_rows = False
            for layer in layers_list:
                seen_keys: set[str] = set()
                for state_field in ("stats_state", "state"):
                    state = cast(dict[str, Any], layer.get(state_field) or {})
                    st_det = cast(dict[str, Any], state.get("details") or {})
                    timings_s = cast(dict[str, Any], st_det.get("stage_timings") or {})
                    for k, v in sorted(timings_s.items(), key=lambda x: -float(x[1])):
                        if k == "aggregates_total" or k in seen_keys:
                            continue
                        seen_keys.add(k)
                        has_rows = True
                        det_tbl.add_row(escape(str(layer["key"])), escape(str(k)), format_duration(float(v)))

                snapshots = cast(list[dict[str, Any]], layer.get("snapshots") or [])
                for sn in sorted(snapshots, key=lambda s: -float(s.get("duration_ms") or 0.0)):
                    sn_key = str(sn["cache_key"])
                    if sn_key in seen_keys:
                        continue
                    seen_keys.add(sn_key)
                    has_rows = True
                    det_tbl.add_row(
                        "global_stats",
                        escape(sn_key),
                        format_duration(float(sn["duration_ms"]) / 1000.0),
                    )
            if has_rows:
                console.print(det_tbl)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("precompute")
def db_precompute(
    ctx: typer.Context,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher le rapport au format JSON.")] = False,
) -> None:
    """Précalculer et persister les vues analytiques globales (accueil, France, records, filtres)."""
    from spyke.application.database.precompute import PrecomputeService

    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        init_database(engine)
        with (
            DatabaseSession(engine) as session,
            track_progress(
                console,
                phase_labels={"precompute": "Précalcul snapshots UI"},
                disable=json_output,
            ) as (_progress, tracker),
        ):
            rep = PrecomputeService(session).precompute_all(on_progress=tracker.callback)
            session.commit()

        if json_output:
            console.print_json(
                json.dumps(
                    {
                        "snapshots_written": rep.snapshots_written,
                        "keys": rep.keys,
                        "duration_s": rep.duration_s,
                        "timings_ms": rep.timings_ms,
                    },
                    ensure_ascii=False,
                )
            )
            return

        tbl = Table(title=f"Précalcul analytique ({format_duration(rep.duration_s)})", box=box.SIMPLE)
        tbl.add_column("Clé snapshot", style="cyan")
        tbl.add_column("Durée", justify="right", style="green")
        for key in rep.keys:
            tbl.add_row(escape(key), format_duration(rep.timings_ms.get(key, 0.0) / 1000.0))
        console.print(tbl)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("news")
def db_news(
    ctx: typer.Context,
    window_days: Annotated[int, typer.Option("--window-days", min=1, max=60, help="Fenêtre des derniers jours.")] = 14,
    limit: Annotated[int, typer.Option("--limit", min=1, max=100, help="Nombre max d'actualités conservées.")] = 24,
    criteria: Annotated[
        list[str] | None, typer.Option("--criteria", "-c", help="Filtrer les codes de critères.")
    ] = None,
    show_criteria: Annotated[bool, typer.Option("--show-criteria", help="Lister le registre des critères.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Générer les actualités diversifiées à partir des derniers matchs joués."""
    from spyke.application.news.registry import get_criteria_registry_summary
    from spyke.application.news.service import NewsGenerationService, get_active_news

    if show_criteria:
        reg = get_criteria_registry_summary()
        if json_output:
            console.print_json(json.dumps(reg, ensure_ascii=False))
            return
        tbl = Table(title=f"Registre des critères d'actualités ({len(reg)})", box=box.SIMPLE)
        tbl.add_column("Code", style="cyan")
        tbl.add_column("Catégorie")
        tbl.add_column("Portée")
        tbl.add_column("Titre")
        tbl.add_column("Priorité", justify="right")
        for c in reg:
            tbl.add_row(
                escape(c["code"]),
                escape(c["category"]),
                escape(c["entity_scope"]),
                escape(c["label"]),
                f"{c['base_priority']:.2f}",
            )
        console.print(tbl)
        return

    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        init_database(engine)
        with (
            DatabaseSession(engine) as session,
            track_progress(
                console,
                phase_labels={"news": "Détection actualités"},
                disable=json_output,
            ) as (_progress, tracker),
        ):
            rep = NewsGenerationService(session).compute_recent_news(
                window_days=window_days,
                max_items=limit,
                criteria_filter=criteria or None,
                on_progress=tracker.callback,
            )
            session.commit()
            digest = get_active_news(session, limit=limit)

        if json_output:
            console.print_json(
                json.dumps(
                    {
                        "window_start": rep.window_start.isoformat() if rep.window_start else None,
                        "window_end": rep.window_end.isoformat() if rep.window_end else None,
                        "matches_scanned": rep.matches_scanned,
                        "candidates_found": rep.candidates_found,
                        "items_selected": rep.items_selected,
                        "by_category": rep.by_category,
                        "by_criterion": rep.by_criterion,
                        "duration_s": rep.duration_s,
                        "stage_timings": rep.stage_timings,
                        "items": digest["items"],
                    },
                    ensure_ascii=False,
                )
            )
            return

        console.print(
            f"[green]✓ {rep.items_selected} actualités sélectionnées[/green] "
            f"(parmi {rep.candidates_found} candidats sur {rep.matches_scanned} matchs récents, "
            f"{format_duration(rep.duration_s)})"
        )
        tbl = Table(box=box.SIMPLE)
        tbl.add_column("Catégorie", style="cyan")
        tbl.add_column("Titre")
        tbl.add_column("Fait marquant")
        tbl.add_column("Valeur", style="bold")
        for item in digest["items"]:
            tbl.add_row(
                escape(item["category"]),
                escape(item["title"]),
                escape(item["headline"]),
                escape(item["highlight_value"]),
            )
        console.print(tbl)
    finally:
        if dispose:
            engine.dispose()


@db_app.command("roles")
def db_roles(
    ctx: typer.Context,
    match_ids: Annotated[
        list[int] | None, typer.Option("--match-id", "-m", help="Intégrer de nouveaux IDs de match en incrémental.")
    ] = None,
    stats_only: Annotated[
        bool, typer.Option("--stats-only", help="Afficher uniquement la répartition actuelle.")
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher au format JSON.")] = False,
) -> None:
    """Estimer les rôles des joueurs par propagation de croyances multi-matchs et double changements."""
    from spyke.application.roles.estimator import PlayerRoleEstimator

    _, engine, dispose = _resolve_url_and_engine(ctx)
    try:
        init_database(engine)
        with DatabaseSession(engine) as session:
            if stats_only:
                layers = DatabaseLayerManager(session).get_all_layers()
                role_layer = layers["by_key"]["player_roles"]
                if json_output:
                    console.print_json(json.dumps(role_layer, ensure_ascii=False))
                    return
                console.print(f"Rôles : [cyan]{role_layer['primary_metric']}[/cyan]")
                for r_name, cnt in sorted(role_layer["metrics"]["by_role"].items()):
                    console.print(f"  • {r_name}: {cnt:,}")
                return

            with track_progress(
                console,
                phase_labels={
                    "load_data": "Chargement matchs & sets",
                    "signals": "Signaux & timelines",
                    "belief_propagation": "Propagation croyances (BP)",
                    "persist_match_roles": "Écriture rôles par match",
                    "aggregate_career": "Agrégation carrières",
                },
                disable=json_output,
            ) as (_progress, tracker):
                est = PlayerRoleEstimator(session)
                rep = (
                    est.estimate_incremental(match_ids, on_progress=tracker.callback)
                    if match_ids
                    else est.estimate_all(on_progress=tracker.callback)
                )
            session.commit()

        if json_output:
            console.print_json(
                json.dumps(
                    {
                        "mode": rep.mode,
                        "matches_processed": rep.matches_processed,
                        "match_roles_written": rep.match_roles_written,
                        "players_estimated": rep.players_estimated,
                        "double_subs_detected": rep.double_subs_detected,
                        "serve_receive_shifts_detected": rep.serve_receive_shifts_detected,
                        "single_sub_links": rep.single_sub_links,
                        "iterations": rep.iterations,
                        "max_delta": rep.max_delta,
                        "duration_s": rep.duration_s,
                        "stage_timings": rep.stage_timings,
                        "role_distribution": rep.role_distribution,
                    },
                    ensure_ascii=False,
                )
            )
            return

        console.print(
            f"[green]✓ Estimation ({rep.mode}) terminée en {format_duration(rep.duration_s)}[/green] : "
            f"{rep.players_estimated:,} joueurs, {rep.match_roles_written:,} feuilles de match, "
            f"{rep.double_subs_detected:,} double-chgts, {rep.serve_receive_shifts_detected:,} glissements Srv/Réc "
            f"({rep.iterations} itérations)"
        )
        tbl = Table(title="Répartition estimée des rôles", box=box.SIMPLE)
        tbl.add_column("Rôle", style="cyan")
        tbl.add_column("Joueurs", justify="right")
        for r_key, cnt in sorted(rep.role_distribution.items(), key=lambda x: -x[1]):
            tbl.add_row(escape(r_key), f"{cnt:,}")
        console.print(tbl)
        if rep.stage_timings:
            ttbl = Table(title="Détail des temps par phase", box=box.SIMPLE)
            ttbl.add_column("Phase", style="cyan")
            ttbl.add_column("Durée", justify="right", style="green")
            for k, v in rep.stage_timings.items():
                ttbl.add_row(escape(k), format_duration(v))
            console.print(ttbl)
    finally:
        if dispose:
            engine.dispose()


def _resolve_refresh_steps(
    *,
    only: list[str] | None,
    offline: bool,
    skip_ingest: bool,
    skip_geocode: bool,
    skip_logos: bool,
    skip_stats: bool,
    skip_roles: bool,
    skip_news: bool,
    skip_precompute: bool,
) -> list[str]:
    """Resolve and validate the ordered list of pipeline steps for ``spyke db refresh``."""
    valid = set(REFRESH_PIPELINE_STEPS)
    if only:
        requested: set[str] = set()
        for raw in only:
            for tok in raw.split(","):
                cleaned = tok.strip().lower()
                if cleaned:
                    if cleaned not in valid:
                        raise ValueError(
                            f"Étape inconnue {cleaned!r}. Étapes valides : {', '.join(REFRESH_PIPELINE_STEPS)}."
                        )
                    requested.add(cleaned)
        steps = [s for s in REFRESH_PIPELINE_STEPS if s in requested]
    else:
        steps = list(REFRESH_PIPELINE_STEPS)

    skips = {
        "ingest": skip_ingest,
        "geocode": skip_geocode or offline,
        "logos": skip_logos or offline,
        "stats": skip_stats,
        "roles": skip_roles,
        "news": skip_news,
        "precompute": skip_precompute,
    }
    return [s for s in steps if not skips.get(s, False)]


_STEP_DISPLAY_NAMES: dict[str, str] = {
    "ingest": "Ingestion archive",
    "geocode": "Géocodage adresses & salles",
    "logos": "Logos des clubs",
    "stats": "Statistiques globales",
    "roles": "Rôles des joueurs",
    "news": "Actualités récentes",
    "precompute": "Précalcul snapshots UI",
}


@db_app.command("refresh")
def db_refresh(
    ctx: typer.Context,
    seasons: SeasonParam = [],  # noqa: B006
    entities: EntityParam = [],  # noqa: B006
    workers: Annotated[
        int | None,
        typer.Option("--workers", "-w", min=1, help="Nombre de processus pour parser les FDME."),
    ] = None,
    skip_fdme: Annotated[
        bool,
        typer.Option("--skip-fdme", help="Ignorer le parsing des PDF FDME lors de l'ingestion."),
    ] = False,
    only: Annotated[
        list[str] | None,
        typer.Option(
            "--only",
            "-o",
            help="N'exécuter que ces couches (ex: --only stats,precompute). Ordre respecté automatiquement.",
        ),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Mode hors-ligne : équivaut à --skip-geocode --skip-logos."),
    ] = False,
    skip_ingest: Annotated[bool, typer.Option("--skip-ingest", help="Ne pas lancer l'ingestion archive.")] = False,
    skip_geocode: Annotated[bool, typer.Option("--skip-geocode", help="Ne pas lancer le géocodage.")] = False,
    skip_logos: Annotated[bool, typer.Option("--skip-logos", help="Ne pas synchroniser les logos.")] = False,
    skip_stats: Annotated[bool, typer.Option("--skip-stats", help="Ne pas recalculer les statistiques.")] = False,
    skip_roles: Annotated[bool, typer.Option("--skip-roles", help="Ne pas recalculer les rôles joueurs.")] = False,
    skip_news: Annotated[bool, typer.Option("--skip-news", help="Ne pas régénérer les actualités.")] = False,
    skip_precompute: Annotated[bool, typer.Option("--skip-precompute", help="Ne pas précalculer les vues UI.")] = False,
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Forcer le recalcul même pour les couches déjà à jour."),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Afficher le bilan au format JSON.")] = False,
) -> None:
    """Actualiser l'ensemble des couches de la base dans l'ordre optimal des dépendances."""
    from spyke.application.database.precompute import PrecomputeService
    from spyke.application.geocoding import GeocodingService
    from spyke.application.logos import ClubLogoService
    from spyke.application.news.service import NewsGenerationService
    from spyke.application.roles.estimator import PlayerRoleEstimator

    try:
        active_steps = _resolve_refresh_steps(
            only=only,
            offline=offline,
            skip_ingest=skip_ingest,
            skip_geocode=skip_geocode,
            skip_logos=skip_logos,
            skip_stats=skip_stats,
            skip_roles=skip_roles,
            skip_news=skip_news,
            skip_precompute=skip_precompute,
        )
    except ValueError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=2) from exc

    if not active_steps:
        console.print("[yellow]Aucune couche sélectionnée pour l'actualisation.[/yellow]")
        return

    _, engine, dispose = _resolve_url_and_engine(ctx)
    summary: dict[str, Any] = {}
    t_total = time.perf_counter()
    season_codes = [s.code for s in resolve_seasons(seasons)] if seasons else None
    entity_codes = [e.strip().upper() for e in entities] if entities else None
    effective_workers = workers or min(os.cpu_count() or 1, 8)

    if not json_output:
        cfg = Table.grid(padding=(0, 2))
        cfg.add_column(style="bold cyan", justify="right")
        cfg.add_column()
        cfg.add_column(style="bold cyan", justify="right")
        cfg.add_column()
        steps_arrow = " → ".join(active_steps)
        mode_txt = "[yellow]forcé (--force)[/yellow]" if force else "[green]intelligent (incrémental)[/green]"
        cfg.add_row("Pipeline :", f"[cyan]{escape(steps_arrow)}[/cyan]", "Mode :", mode_txt)
        if "ingest" in active_steps:
            cfg.add_row(
                "Saisons :",
                ", ".join(season_codes) if season_codes else "toutes (archive)",
                "Workers FDME :",
                "désactivé" if skip_fdme else str(effective_workers),
            )
        console.print(
            Panel(
                cfg,
                title="[bold cyan]⚡ Spyke[/bold cyan] · [bold white]Actualisation complète de la base[/bold white]",
                border_style="cyan",
                box=box.ROUNDED,
            )
        )

    try:
        init_database(engine)
        upstream_mutated: set[str] = set()
        changed_match_ids: list[int] = []

        with make_progress(console, disable=json_output) as progress:
            master_task = progress.add_task(
                "[bold cyan]Actualisation globale[/bold cyan]",
                total=len(active_steps),
                detail="",
            )

            # Inspect initial layer freshness once (zero extra cost)
            with DatabaseSession(engine) as check_session:
                initial_layers = DatabaseLayerManager(check_session).get_all_layers()["by_key"]

            for step in active_steps:
                step_label = _STEP_DISPLAY_NAMES[step]
                progress.update(master_task, detail=f"[cyan]{step_label}...[/cyan]")

                if step == "ingest":
                    # Avoid double statistics computation when the dedicated `stats` step follows
                    defer_stats = "stats" in active_steps
                    ing_res = _run_archive_ingest(
                        engine,
                        progress,
                        season_codes=season_codes,
                        entity_codes=entity_codes,
                        effective_workers=effective_workers,
                        skip_fdme=skip_fdme,
                        force=force,
                        skip_statistics=defer_stats,
                    )
                    changed_match_ids = list(ing_res.changed_match_ids)
                    summary["ingest"] = {
                        "status": "DONE" if (changed_match_ids or force) else "SKIPPED",
                        "reason": "aucun match modifié" if not (changed_match_ids or force) else None,
                        "matches_ingested": ing_res.matches_ingested,
                        "matches_changed": ing_res.matches_changed,
                        "fdme_errors": len(ing_res.fdme_errors),
                        "duration_s": ing_res.duration_s,
                        "stage_timings": {name: round(dur, 3) for name, _cnt, dur in ing_res.stage_rows},
                    }
                    if changed_match_ids or force:
                        upstream_mutated.add("ingest")
                    # Refresh layer snapshot after ingestion
                    with DatabaseSession(engine) as check_session:
                        initial_layers = DatabaseLayerManager(check_session).get_all_layers()["by_key"]
                    progress.advance(master_task)
                    continue

                if step == "geocode":
                    geo_info = initial_layers.get("geocoding", {})
                    pending = int(geo_info.get("metrics", {}).get("addresses_pending") or 0)
                    if not force and pending == 0 and geo_info.get("status") in {"READY", "EMPTY"}:
                        summary["geocode"] = {
                            "status": "SKIPPED",
                            "reason": "aucune adresse en attente",
                            "addresses_geocoded": 0,
                            "duration_s": 0.0,
                        }
                        progress.advance(master_task)
                        continue
                    with DatabaseSession(engine) as session:
                        g_tracker = StageProgressTracker(progress, phase_labels=_GEOCODE_PHASE_LABELS)
                        g_rep = GeocodingService(session).geocode(
                            target="all",
                            force=force,
                            on_progress=g_tracker.callback,
                        )
                        g_tracker.finish_all()
                        session.commit()
                    summary["geocode"] = {
                        "status": "DONE",
                        "addresses_geocoded": g_rep.addresses_geocoded,
                        "venues_geocoded": g_rep.venues_geocoded_directly + g_rep.venues_synced_from_address,
                        "duration_s": round(g_rep.duration_s, 3),
                    }
                    if g_rep.addresses_geocoded > 0 or g_rep.venues_geocoded_directly > 0:
                        upstream_mutated.add("geocode")
                    progress.advance(master_task)
                    continue

                if step == "logos":
                    logo_info = initial_layers.get("logos", {})
                    pending = int(logo_info.get("metrics", {}).get("clubs_pending") or 0)
                    if not force and pending == 0 and logo_info.get("status") in {"READY", "EMPTY"}:
                        summary["logos"] = {
                            "status": "SKIPPED",
                            "reason": "tous les clubs évalués",
                            "processed": 0,
                            "duration_s": 0.0,
                        }
                        progress.advance(master_task)
                        continue
                    with DatabaseSession(engine) as session:
                        l_tracker = StageProgressTracker(progress, phase_labels=_LOGOS_PHASE_LABELS)
                        l_rep = ClubLogoService(session).sync(
                            source="all",
                            only_missing=not force,
                            force_verified=force,
                            on_progress=l_tracker.callback,
                        )
                        l_tracker.finish_all()
                        session.commit()
                    summary["logos"] = {
                        "status": "DONE",
                        "processed": l_rep.processed,
                        "auto_matched": l_rep.auto_matched,
                        "restored_from_cache": l_rep.restored_from_cache,
                        "duration_s": round(l_rep.duration_s, 3),
                    }
                    if l_rep.processed > 0 or l_rep.restored_from_cache > 0:
                        upstream_mutated.add("logos")
                    progress.advance(master_task)
                    continue

                if step == "stats":
                    gs_info = initial_layers.get("global_stats", {})
                    gs_metrics = gs_info.get("metrics", {})
                    existing_stats_rows = int(gs_metrics.get("match_statistics_rows") or 0)
                    playable_matches_cnt = int(gs_metrics.get("playable_matches") or 0)
                    stats_covered = existing_stats_rows >= playable_matches_cnt
                    stats_fresh = (
                        stats_covered and not bool(gs_metrics.get("stats_stale")) and gs_info.get("status") != "EMPTY"
                    )
                    if not force and stats_fresh and "ingest" not in upstream_mutated:
                        summary["statistics"] = {
                            "status": "SKIPPED",
                            "reason": "statistiques déjà à jour",
                            "rows_written": 0,
                            "duration_s": 0.0,
                        }
                        progress.advance(master_task)
                        continue
                    with DatabaseSession(engine) as session:
                        st_tracker = StageProgressTracker(progress, phase_labels=_STATS_PHASE_LABELS)
                        eng = StatisticsEngine(session)
                        use_incremental = (
                            not force
                            and bool(changed_match_ids)
                            and existing_stats_rows > 0
                            and (playable_matches_cnt - existing_stats_rows) <= len(changed_match_ids)
                        )
                        if use_incremental:
                            s_rep = eng.recompute_incremental(changed_match_ids, on_progress=st_tracker.callback)
                        else:
                            s_rep = eng.recompute_all(on_progress=st_tracker.callback)
                        st_tracker.finish_all()
                        session.commit()
                    checkpoint_database(engine)
                    summary["statistics"] = {
                        "status": "DONE",
                        "mode": s_rep.mode,
                        "rows_written": s_rep.total_rows_written,
                        "matches_analyzed": s_rep.matches_analyzed,
                        "duration_s": round(s_rep.duration_s, 3),
                        "stage_timings": s_rep.stage_timings,
                    }
                    upstream_mutated.add("stats")
                    progress.advance(master_task)
                    continue

                if step == "roles":
                    role_info = initial_layers.get("player_roles", {})
                    if not force and role_info.get("status") == "READY" and "ingest" not in upstream_mutated:
                        summary["player_roles"] = {
                            "status": "SKIPPED",
                            "reason": "rôles déjà à jour",
                            "players_estimated": 0,
                            "duration_s": 0.0,
                        }
                        progress.advance(master_task)
                        continue
                    with DatabaseSession(engine) as session:
                        r_tracker = StageProgressTracker(progress, phase_labels=_ROLES_PHASE_LABELS)
                        est = PlayerRoleEstimator(session)
                        use_inc_roles = (
                            not force
                            and bool(changed_match_ids)
                            and role_info.get("status") not in {"EMPTY", "PENDING"}
                        )
                        if use_inc_roles:
                            r_rep = est.estimate_incremental(changed_match_ids, on_progress=r_tracker.callback)
                        else:
                            r_rep = est.estimate_all(on_progress=r_tracker.callback)
                        r_tracker.finish_all()
                        session.commit()
                    checkpoint_database(engine)
                    summary["player_roles"] = {
                        "status": "DONE",
                        "mode": r_rep.mode,
                        "players_estimated": r_rep.players_estimated,
                        "double_subs_detected": r_rep.double_subs_detected,
                        "serve_receive_shifts_detected": r_rep.serve_receive_shifts_detected,
                        "duration_s": round(r_rep.duration_s, 3),
                        "stage_timings": r_rep.stage_timings,
                    }
                    upstream_mutated.add("roles")
                    progress.advance(master_task)
                    continue

                if step == "news":
                    news_info = initial_layers.get("news", {})
                    if (
                        not force
                        and news_info.get("status") == "READY"
                        and not ({"ingest", "stats"} & upstream_mutated)
                    ):
                        summary["news"] = {
                            "status": "SKIPPED",
                            "reason": "actualités déjà à jour",
                            "items_selected": 0,
                            "duration_s": 0.0,
                        }
                        progress.advance(master_task)
                        continue
                    with DatabaseSession(engine) as session:
                        n_tracker = StageProgressTracker(progress, phase_labels={"news": "Actualités récentes"})
                        n_rep = NewsGenerationService(session).compute_recent_news(on_progress=n_tracker.callback)
                        n_tracker.finish_all()
                        session.commit()
                    summary["news"] = {
                        "status": "DONE",
                        "items_selected": n_rep.items_selected,
                        "duration_s": round(n_rep.duration_s, 3),
                        "stage_timings": n_rep.stage_timings,
                    }
                    upstream_mutated.add("news")
                    progress.advance(master_task)
                    continue

                if step == "precompute":
                    gs_info = initial_layers.get("global_stats", {})
                    gs_metrics = gs_info.get("metrics", {})
                    snaps_ok = int(gs_metrics.get("precomputed_snapshots_valid") or 0) >= int(
                        gs_metrics.get("precomputed_snapshots_expected") or 1
                    )
                    pre_fresh = snaps_ok and not bool(gs_metrics.get("precompute_stale"))
                    if not force and pre_fresh and not upstream_mutated:
                        summary["precompute"] = {
                            "status": "SKIPPED",
                            "reason": "snapshots UI déjà à jour",
                            "snapshots_written": 0,
                            "duration_s": 0.0,
                        }
                        progress.advance(master_task)
                        continue
                    with DatabaseSession(engine) as session:
                        pre_tracker = StageProgressTracker(progress, phase_labels={"precompute": "Précalcul UI"})
                        p_rep = PrecomputeService(session).precompute_all(on_progress=pre_tracker.callback)
                        pre_tracker.finish_all()
                        session.commit()
                    summary["precompute"] = {
                        "status": "DONE",
                        "snapshots_written": p_rep.snapshots_written,
                        "duration_s": round(p_rep.duration_s, 3),
                        "timings_ms": p_rep.timings_ms,
                    }
                    progress.advance(master_task)

            progress.update(
                master_task,
                description="[bold green]Actualisation globale[/bold green]",
                detail="[green]terminé[/green]",
            )

        total_dur = round(time.perf_counter() - t_total, 3)

        if json_output:
            console.print_json(json.dumps(summary, ensure_ascii=False))
            return

        tbl = Table(box=box.SIMPLE_HEAVY, expand=True)
        tbl.add_column("Couche", style="bold cyan")
        tbl.add_column("Statut", no_wrap=True)
        tbl.add_column("Volume", justify="right")
        tbl.add_column("Durée", justify="right", style="green", no_wrap=True)
        tbl.add_column("Part", justify="right", no_wrap=True)
        tbl.add_column("Détail / Sous-étapes les plus longues", style="dim")

        for k, v in summary.items():
            st = str(v.get("status") or "DONE")
            count_val = (
                v.get("matches_ingested")
                or v.get("addresses_geocoded")
                or v.get("processed")
                or v.get("rows_written")
                or v.get("snapshots_written")
                or v.get("items_selected")
                or v.get("players_estimated")
                or 0
            )
            dur = float(v.get("duration_s") or 0.0)
            share = f"{(dur / total_dur * 100):.1f}%" if total_dur > 0 and dur > 0 else "—"
            if st == "SKIPPED":
                detail_txt = str(v.get("reason") or "à jour")
            else:
                raw_sub = v.get("stage_timings")
                sub: dict[str, float] = (
                    {str(sk): float(sv) for sk, sv in cast(dict[str, Any], raw_sub).items()}
                    if isinstance(raw_sub, dict)
                    else {}
                )
                raw_ms = v.get("timings_ms")
                if not sub and isinstance(raw_ms, dict):
                    sub = {str(sk): float(sv) / 1000.0 for sk, sv in cast(dict[str, Any], raw_ms).items()}
                detail_txt = ", ".join(
                    f"{sk}: {format_duration(sv)}"
                    for sk, sv in sorted(sub.items(), key=lambda x: -x[1])[:3]
                    if sk != "aggregates_total"
                )
            tbl.add_row(
                escape(k),
                status_badge(st),
                f"{count_val:,}" if st != "SKIPPED" else "—",
                format_duration(dur) if st != "SKIPPED" else "—",
                share,
                escape(detail_txt or "—"),
            )

        tbl.add_row("[bold]TOTAL[/bold]", "", "", f"[bold]{format_duration(total_dur)}[/bold]", "100%", "")
        console.print(
            Panel(
                tbl,
                title=f"[bold green]✓ Actualisation complète terminée ({format_duration(total_dur)})[/bold green]",
                border_style="green",
                box=box.ROUNDED,
            )
        )
    finally:
        if dispose:
            engine.dispose()
