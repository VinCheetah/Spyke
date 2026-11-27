"""Sous-commandes CLI ``spyke archive`` pour gérer l'archive brute et sa base de données."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, cast

import typer
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from spyke.config import settings
from spyke.domain.enums import RawDataCategory
from spyke.infrastructure.storage.keys import normalize_season_code
from spyke.infrastructure.storage.models import ArchiveEntryModel, ArchiveStatus
from spyke.infrastructure.storage.service import ArchiveService, ArchiveStats

console = Console()

archive_app = typer.Typer(
    name="archive",
    help="Gérer l'archive des documents sources FFVB et sa base de données SQLite dédiée.",
    no_args_is_help=True,
)

FAILED_STATUSES: tuple[ArchiveStatus, ...] = (
    ArchiveStatus.NOT_FOUND,
    ArchiveStatus.BLANK_TEMPLATE,
    ArchiveStatus.INVALID,
    ArchiveStatus.RATE_LIMITED,
    ArchiveStatus.ERROR,
)

_STATUS_STYLES: dict[ArchiveStatus, str] = {
    ArchiveStatus.ARCHIVED: "green",
    ArchiveStatus.NOT_FOUND: "yellow",
    ArchiveStatus.BLANK_TEMPLATE: "dim yellow",
    ArchiveStatus.INVALID: "red",
    ArchiveStatus.RATE_LIMITED: "magenta",
    ArchiveStatus.ERROR: "bold red",
}


def _format_bytes(num_bytes: int) -> str:
    value = float(max(0, num_bytes))
    for unit in ("o", "Kio", "Mio", "Gio", "Tio"):
        if value < 1024.0 or unit == "Tio":
            return f"{int(value)} {unit}" if unit == "o" else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{num_bytes} o"


def _format_dt(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _status_badge(status: ArchiveStatus) -> str:
    style = _STATUS_STYLES.get(status, "white")
    return f"[{style}]{status.value}[/{style}]"


def _resolve_archive_dir(ctx: typer.Context) -> Path:
    obj: Any = ctx.obj
    if isinstance(obj, dict):
        candidate = cast(dict[str, Any], obj).get("archive_dir")
        if isinstance(candidate, Path):
            return candidate
    return settings.archive_dir


def _open_service(ctx: typer.Context) -> ArchiveService:
    return ArchiveService(archive_dir=_resolve_archive_dir(ctx))


def _serialize_entry(entry: ArchiveEntryModel) -> dict[str, Any]:
    return {
        "key": entry.key,
        "category": entry.category.value,
        "status": entry.status.value,
        "season": entry.season,
        "entity_code": entry.entity_code,
        "competition_code": entry.competition_code,
        "match_code": entry.match_code,
        "club_id": entry.club_id,
        "entity_type": entry.entity_type,
        "file_path": entry.file_path,
        "file_size": entry.file_size,
        "sha256": entry.sha256,
        "url": entry.url,
        "http_status": entry.http_status,
        "content_type": entry.content_type,
        "etag": entry.etag,
        "last_modified": entry.last_modified,
        "params": entry.params,
        "detail": entry.detail,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
        "updated_at": entry.updated_at.isoformat() if entry.updated_at else None,
        "fetched_at": entry.fetched_at.isoformat() if entry.fetched_at else None,
    }


def _stats_to_dict(stats: ArchiveStats) -> dict[str, Any]:
    return {
        "archive_dir": str(stats.archive_dir),
        "database_url": stats.database_url,
        "database_path": str(stats.database_path) if stats.database_path else None,
        "database_size_bytes": stats.database_size_bytes,
        "schema_version": stats.schema_version,
        "journal_mode": stats.journal_mode,
        "total_entries": stats.total_entries,
        "total_archived": stats.total_archived,
        "total_bytes": stats.total_bytes,
        "status_counts": {k.value: v for k, v in stats.status_counts.items()},
        "by_category": [
            {
                "category": row.category.value,
                "counts": {k.value: v for k, v in row.counts.items()},
                "total_entries": row.total_entries,
                "total_bytes": row.total_bytes,
            }
            for row in stats.by_category
        ],
        "by_season": [asdict(row) for row in stats.by_season],
    }


@archive_app.callback()
def archive_root(
    ctx: typer.Context,
    archive_dir: Annotated[
        Path | None,
        typer.Option(
            "--archive-dir",
            help="Répertoire racine de l'archive (défaut : répertoire configuré).",
        ),
    ] = None,
) -> None:
    """Point d'entrée des commandes de gestion de l'archive."""
    ctx.ensure_object(dict)
    if archive_dir is not None:
        ctx.obj["archive_dir"] = archive_dir


@archive_app.command("status")
def archive_status(
    ctx: typer.Context,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Afficher le résultat au format JSON."),
    ] = False,
) -> None:
    """Afficher l'état général, la base de données et les statistiques de l'archive."""
    with _open_service(ctx) as service:
        stats = service.get_stats()

    if json_output:
        console.print_json(json.dumps(_stats_to_dict(stats), ensure_ascii=False))
        return

    info_grid = Table.grid(padding=(0, 2))
    info_grid.add_column(style="bold cyan", justify="right")
    info_grid.add_column(style="white")
    info_grid.add_column(style="bold cyan", justify="right")
    info_grid.add_column(style="white")

    db_display = str(stats.database_path) if stats.database_path else stats.database_url
    info_grid.add_row(
        "Répertoire :",
        f"[cyan]{stats.archive_dir}[/cyan]",
        "Entrées BD :",
        f"[bold]{stats.total_entries:,}[/bold]",
    )
    info_grid.add_row(
        "Base de données :",
        f"[cyan]{db_display}[/cyan]",
        "Fichiers archivés :",
        f"[green]{stats.total_archived:,}[/green]",
    )
    info_grid.add_row(
        "Taille BD :",
        _format_bytes(stats.database_size_bytes),
        "Volume payloads :",
        f"[bold]{_format_bytes(stats.total_bytes)}[/bold]",
    )
    info_grid.add_row(
        "Schéma / Journal :",
        f"v{stats.schema_version or '?'} · {stats.journal_mode.upper()}",
        "",
        "",
    )
    console.print(
        Panel(
            info_grid,
            title="[bold cyan]📦 Archive Spyke[/bold cyan]",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )

    if not stats.by_category:
        console.print("[dim]L'archive est vide.[/dim]")
        return

    cat_table = Table(title="Répartition par catégorie", box=box.SIMPLE_HEAVY, expand=True)
    cat_table.add_column("Catégorie", style="bold cyan", no_wrap=True)
    cat_table.add_column("Archivés", justify="right", style="green", no_wrap=True)
    cat_table.add_column("404", justify="right", style="yellow", no_wrap=True)
    cat_table.add_column("Vierges", justify="right", style="dim yellow", no_wrap=True)
    cat_table.add_column("Invalides", justify="right", style="red", no_wrap=True)
    cat_table.add_column("Erreurs", justify="right", style="red", no_wrap=True)
    cat_table.add_column("Total", justify="right", style="bold", no_wrap=True)
    cat_table.add_column("Volume", justify="right", no_wrap=True)

    for row in stats.by_category:
        errors = row.counts.get(ArchiveStatus.ERROR, 0) + row.counts.get(ArchiveStatus.RATE_LIMITED, 0)
        cat_table.add_row(
            row.category.value,
            f"{row.counts.get(ArchiveStatus.ARCHIVED, 0):,}",
            f"{row.counts.get(ArchiveStatus.NOT_FOUND, 0):,}",
            f"{row.counts.get(ArchiveStatus.BLANK_TEMPLATE, 0):,}",
            f"{row.counts.get(ArchiveStatus.INVALID, 0):,}",
            f"{errors:,}",
            f"{row.total_entries:,}",
            _format_bytes(row.total_bytes),
        )
    console.print(cat_table)

    if stats.by_season:
        season_table = Table(title="Répartition par saison", box=box.SIMPLE_HEAVY, expand=True)
        season_table.add_column("Saison", style="bold cyan")
        season_table.add_column("Archivés", justify="right", style="green")
        season_table.add_column("Autres statuts", justify="right", style="yellow")
        season_table.add_column("Volume", justify="right")
        for srow in stats.by_season:
            season_table.add_row(
                srow.season,
                f"{srow.archived_count:,}",
                f"{srow.other_count:,}",
                _format_bytes(srow.total_bytes),
            )
        console.print(season_table)


@archive_app.command("list")
def archive_list(
    ctx: typer.Context,
    category: Annotated[
        RawDataCategory | None,
        typer.Option("--category", "-c", case_sensitive=False, help="Filtrer par catégorie."),
    ] = None,
    status: Annotated[
        ArchiveStatus | None,
        typer.Option("--status", "-s", case_sensitive=False, help="Filtrer par statut."),
    ] = None,
    season: Annotated[
        str | None,
        typer.Option("--season", "--saison", help="Filtrer par saison (ex: 2025/2026 ou 25/26)."),
    ] = None,
    entity: Annotated[
        str | None,
        typer.Option("--entity", "-e", help="Filtrer par code entité (ex: LIRA)."),
    ] = None,
    competition: Annotated[
        str | None,
        typer.Option("--competition", help="Filtrer par code compétition (ex: CMR)."),
    ] = None,
    search: Annotated[
        str | None,
        typer.Option("--search", "-q", help="Recherche partielle (clé, match, club, URL)."),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", "-l", min=1, help="Nombre maximal de lignes à afficher."),
    ] = 50,
    offset: Annotated[
        int,
        typer.Option("--offset", min=0, help="Décalage pour la pagination."),
    ] = 0,
    show_all: Annotated[
        bool,
        typer.Option("--all", "-a", help="Afficher toutes les entrées sans limite."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Afficher le résultat au format JSON."),
    ] = False,
) -> None:
    """Lister et filtrer les entrées indexées dans l'archive."""
    effective_limit = None if show_all else limit
    normalized_season = normalize_season_code(season) if season else None

    with _open_service(ctx) as service:
        entries, total = service.list_entries(
            category=category,
            status=status,
            season=normalized_season,
            entity_code=entity,
            competition_code=competition,
            search=search,
            limit=effective_limit,
            offset=offset,
        )

    if json_output:
        payload = {
            "total": total,
            "offset": offset,
            "count": len(entries),
            "entries": [_serialize_entry(e) for e in entries],
        }
        console.print_json(json.dumps(payload, ensure_ascii=False))
        return

    if not entries:
        console.print("[yellow]Aucune entrée ne correspond aux critères.[/yellow]")
        return

    table = Table(
        title=f"Entrées de l'archive ({offset + 1}–{offset + len(entries)} sur {total:,})",
        box=box.SIMPLE_HEAVY,
        expand=True,
    )
    table.add_column("Clé", style="cyan", min_width=24, overflow="fold")
    table.add_column("Catégorie", style="bold")
    table.add_column("Statut")
    table.add_column("Saison")
    table.add_column("Entité")
    table.add_column("Taille", justify="right")
    table.add_column("SHA-256", style="dim")
    table.add_column("Date", style="dim")

    for entry in entries:
        table.add_row(
            entry.key,
            entry.category.value,
            _status_badge(entry.status),
            entry.season or "—",
            entry.entity_code or "—",
            _format_bytes(entry.file_size) if entry.file_size else "—",
            entry.sha256[:12] if entry.sha256 else "—",
            _format_dt(entry.updated_at),
        )

    console.print(table)


@archive_app.command("show")
def archive_show(
    ctx: typer.Context,
    query: Annotated[
        str,
        typer.Argument(help="Clé exacte, code match ou code club à inspecter."),
    ],
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Afficher les métadonnées complètes en JSON."),
    ] = False,
) -> None:
    """Afficher les métadonnées détaillées et vérifier l'état disque d'une entrée."""
    with _open_service(ctx) as service:
        matches = service.find_matching_entries(query)
        if not matches:
            console.print(f"[red]Aucune entrée trouvée pour {query!r}.[/red]")
            raise typer.Exit(code=1)

        if len(matches) > 1:
            console.print(f"[yellow]{len(matches)} entrées correspondent à {query!r} :[/yellow]")
            for item in matches:
                console.print(f"  • [cyan]{item.key}[/cyan] ({item.status.value})")
            console.print("[dim]Précisez la clé exacte.[/dim]")
            raise typer.Exit(code=1)

        entry = matches[0]
        disk_exists = False
        disk_size: int | None = None
        disk_sha_ok: bool | None = None

        if entry.file_path:
            disk_path = (service.archive_dir / entry.file_path).resolve()
            if disk_path.is_file():
                disk_exists = True
                data = disk_path.read_bytes()
                disk_size = len(data)
                if entry.sha256:
                    disk_sha_ok = hashlib.sha256(data).hexdigest() == entry.sha256

    if json_output:
        payload = _serialize_entry(entry)
        payload["disk"] = {
            "exists": disk_exists,
            "size": disk_size,
            "sha256_valid": disk_sha_ok,
        }
        console.print_json(json.dumps(payload, ensure_ascii=False))
        return

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column(style="white")

    grid.add_row("Clé :", entry.key)
    grid.add_row("Catégorie :", entry.category.value)
    grid.add_row("Statut :", _status_badge(entry.status))
    grid.add_row("Saison :", entry.season or "—")
    grid.add_row("Entité :", entry.entity_code or "—")
    grid.add_row("Compétition :", entry.competition_code or "—")
    grid.add_row("Match :", entry.match_code or "—")
    grid.add_row("Club :", entry.club_id or "—")
    grid.add_row("Type entité :", entry.entity_type or "—")
    grid.add_row("Fichier :", entry.file_path or "—")
    grid.add_row("Taille BD :", _format_bytes(entry.file_size))
    grid.add_row("SHA-256 :", entry.sha256 or "—")
    grid.add_row("HTTP :", f"{entry.http_status} ({entry.content_type or '—'})")
    grid.add_row("URL :", entry.url or "—")
    grid.add_row("Détail :", entry.detail or "—")
    grid.add_row("Paramètres :", json.dumps(entry.params, ensure_ascii=False))
    grid.add_row("Créé le :", _format_dt(entry.created_at))
    grid.add_row("Mis à jour le :", _format_dt(entry.updated_at))
    grid.add_row("Téléchargé le :", _format_dt(entry.fetched_at))

    if entry.file_path:
        if not disk_exists:
            disk_state = "[red]MANQUANT sur disque[/red]"
        elif disk_sha_ok is False:
            disk_state = f"[red]CORROMPU (SHA-256 invalide, taille {_format_bytes(disk_size or 0)})[/red]"
        elif disk_size != entry.file_size:
            disk_state = f"[yellow]TAILLE DIFFÉRENTE ({disk_size} vs {entry.file_size})[/yellow]"
        else:
            disk_state = f"[green]OK ({_format_bytes(disk_size or 0)}, SHA-256 vérifié)[/green]"
        grid.add_row("Disque :", disk_state)

    console.print(
        Panel(
            grid,
            title=f"[bold cyan]🔍 {entry.key}[/bold cyan]",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )


@archive_app.command("verify")
def archive_verify(
    ctx: typer.Context,
    category: Annotated[
        RawDataCategory | None,
        typer.Option("--category", "-c", case_sensitive=False, help="Limiter à une catégorie."),
    ] = None,
    season: Annotated[
        str | None,
        typer.Option("--season", "--saison", help="Limiter à une saison."),
    ] = None,
    entity: Annotated[
        str | None,
        typer.Option("--entity", "-e", help="Limiter à une entité."),
    ] = None,
    checksum: Annotated[
        bool,
        typer.Option("--checksum", help="Recalculer le SHA-256 de chaque fichier sur disque."),
    ] = False,
    pdf: Annotated[
        bool,
        typer.Option("--pdf", help="Valider l'intégrité structurelle (%PDF-, %%EOF) des FDME."),
    ] = False,
    fix: Annotated[
        bool,
        typer.Option("--fix", help="Corriger les anomalies (supprimer entrées cassées et fichiers orphelins)."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", "-d", help="Simuler les corrections sans rien modifier."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Ne pas demander de confirmation avant --fix."),
    ] = False,
) -> None:
    """Vérifier la cohérence entre la base de données de l'archive et les fichiers sur disque."""
    normalized_season = normalize_season_code(season) if season else None

    with _open_service(ctx) as service:
        report = service.verify(
            category=category,
            season=normalized_season,
            entity_code=entity,
            check_hashes=checksum,
            check_pdfs=pdf,
            fix=False,
        )

        table = Table(box=box.SIMPLE_HEAVY, expand=True)
        table.add_column("Contrôle", style="bold")
        table.add_column("Résultat", justify="right")

        db_ok = report.db_integrity == ["ok"]
        table.add_row(
            "Intégrité SQLite",
            "[green]OK[/green]" if db_ok else f"[red]{', '.join(report.db_integrity)}[/red]",
        )
        table.add_row("Entrées archivées vérifiées", f"{report.checked_entries:,}")
        table.add_row("Entrées valides", f"[green]{report.valid_entries:,}[/green]")
        table.add_row(
            "Fichiers manquants",
            f"[red]{len(report.missing_files):,}[/red]" if report.missing_files else "0",
        )
        table.add_row(
            "Tailles incohérentes",
            f"[red]{len(report.size_mismatches):,}[/red]" if report.size_mismatches else "0",
        )
        if checksum:
            table.add_row(
                "Empreintes SHA-256 invalides",
                f"[red]{len(report.hash_mismatches):,}[/red]" if report.hash_mismatches else "0",
            )
        if pdf:
            table.add_row(
                "PDFs corrompus",
                f"[red]{len(report.invalid_pdfs):,}[/red]" if report.invalid_pdfs else "0",
            )
        if category is None and normalized_season is None and entity is None:
            table.add_row(
                "Fichiers orphelins sur disque",
                (
                    f"[yellow]{len(report.orphan_files):,} ({_format_bytes(report.orphan_bytes)})[/yellow]"
                    if report.orphan_files
                    else "0"
                ),
            )

        border = "green" if report.is_clean else "yellow"
        console.print(
            Panel(
                table,
                title="[bold]🩺 Vérification de l'archive[/bold]",
                border_style=border,
                box=box.ROUNDED,
            )
        )

        if report.is_clean:
            console.print("[green]✓ Archive saine et parfaitement synchronisée.[/green]")
            return

        for label, keys in (
            ("Manquants", report.missing_files),
            ("Tailles invalides", report.size_mismatches),
            ("SHA-256 invalides", report.hash_mismatches),
            ("PDFs invalides", report.invalid_pdfs),
        ):
            if keys:
                sample = ", ".join(keys[:5])
                suffix = f" (+{len(keys) - 5} autres)" if len(keys) > 5 else ""
                console.print(f"[red]{label} ({len(keys)}) :[/red] {sample}{suffix}")

        if report.orphan_files:
            sample_orphans = ", ".join(str(p.relative_to(service.archive_dir)) for p in report.orphan_files[:5])
            suffix = f" (+{len(report.orphan_files) - 5} autres)" if len(report.orphan_files) > 5 else ""
            console.print(f"[yellow]Orphelins ({len(report.orphan_files)}) :[/yellow] {sample_orphans}{suffix}")

        if not fix:
            console.print("[dim]Relancez avec --fix pour réparer automatiquement ces anomalies.[/dim]")
            raise typer.Exit(code=1)

        if not dry_run and not yes:
            confirmed = typer.confirm(
                "Appliquer les corrections (suppression des entrées cassées et des fichiers orphelins) ?",
                default=False,
            )
            if not confirmed:
                console.print("[dim]Opération annulée.[/dim]")
                raise typer.Exit(code=1)

        fixed_report = service.verify(
            category=category,
            season=normalized_season,
            entity_code=entity,
            check_hashes=checksum,
            check_pdfs=pdf,
            fix=True,
            dry_run=dry_run,
        )

        prefix = "[dim](Simulation)[/dim] " if dry_run else ""
        console.print(
            f"{prefix}[green]✓ Correction terminée :[/green] "
            f"{fixed_report.fixed_entries:,} entrée(s) nettoyée(s), "
            f"{fixed_report.removed_orphans:,} fichier(s) orphelin(s) supprimé(s), "
            f"{fixed_report.removed_empty_dirs:,} dossier(s) vide(s) supprimé(s)."
        )


@archive_app.command("clean")
def archive_clean(
    ctx: typer.Context,
    orphans: Annotated[
        bool,
        typer.Option("--orphans", help="Supprimer les fichiers sur disque non répertoriés dans la base."),
    ] = False,
    failed: Annotated[
        bool,
        typer.Option("--failed", help="Supprimer les entrées en échec (404, vierges, invalides, erreurs)."),
    ] = False,
    status: Annotated[
        ArchiveStatus | None,
        typer.Option("--status", "-s", case_sensitive=False, help="Supprimer les entrées ayant ce statut."),
    ] = None,
    category: Annotated[
        RawDataCategory | None,
        typer.Option("--category", "-c", case_sensitive=False, help="Limiter à une catégorie."),
    ] = None,
    season: Annotated[
        str | None,
        typer.Option("--season", "--saison", help="Limiter à une saison."),
    ] = None,
    entity: Annotated[
        str | None,
        typer.Option("--entity", "-e", help="Limiter à une entité."),
    ] = None,
    older_than: Annotated[
        int | None,
        typer.Option("--older-than", min=1, help="Limiter aux entrées non mises à jour depuis N jours."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", "-d", help="Simuler le nettoyage sans rien supprimer."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Ne pas demander de confirmation."),
    ] = False,
) -> None:
    """Nettoyer les fichiers orphelins et/ou les entrées en échec de l'archive."""
    if not orphans and not failed and status is None:
        console.print(
            "[red]Spécifiez au moins une cible de nettoyage : --orphans, --failed ou --status <statut>.[/red]"
        )
        raise typer.Exit(code=2)

    normalized_season = normalize_season_code(season) if season else None
    statuses: tuple[ArchiveStatus, ...] | ArchiveStatus | None = None
    if failed and status is not None:
        statuses = tuple(dict.fromkeys((*FAILED_STATUSES, status)))
    elif failed:
        statuses = FAILED_STATUSES
    elif status is not None:
        statuses = status

    with _open_service(ctx) as service:
        orphan_preview: list[Path] = []
        orphan_bytes = 0
        if orphans:
            orphan_preview, orphan_bytes = service.clean_orphans(dry_run=True)

        db_preview = None
        if statuses is not None:
            db_preview = service.delete_where(
                category=category,
                status=statuses,
                season=normalized_season,
                entity_code=entity,
                older_than_days=older_than,
                delete_files=True,
                dry_run=True,
            )

        total_items = len(orphan_preview) + (db_preview.matched_entries if db_preview else 0)
        if total_items == 0:
            console.print("[green]Rien à nettoyer.[/green]")
            return

        if orphan_preview:
            console.print(
                f"Fichiers orphelins à supprimer : [yellow]{len(orphan_preview):,}[/yellow] "
                f"({_format_bytes(orphan_bytes)})"
            )
        if db_preview and db_preview.matched_entries:
            console.print(
                f"Entrées BD à supprimer : [yellow]{db_preview.matched_entries:,}[/yellow] "
                f"(fichiers : {db_preview.deleted_files:,}, {_format_bytes(db_preview.freed_bytes)})"
            )

        if dry_run:
            console.print("[dim](Simulation) Aucune modification effectuée.[/dim]")
            return

        if not yes and not typer.confirm("Confirmer le nettoyage ?", default=False):
            console.print("[dim]Opération annulée.[/dim]")
            raise typer.Exit(code=1)

        if orphans:
            removed_orphans, freed_orphans = service.clean_orphans(dry_run=False)
            console.print(
                f"[green]✓ Orphelins supprimés :[/green] {len(removed_orphans):,} ({_format_bytes(freed_orphans)})"
            )
        if statuses is not None:
            res = service.delete_where(
                category=category,
                status=statuses,
                season=normalized_season,
                entity_code=entity,
                older_than_days=older_than,
                delete_files=True,
                dry_run=False,
            )
            console.print(
                f"[green]✓ Entrées supprimées :[/green] {res.deleted_entries:,} "
                f"({res.deleted_files:,} fichier(s), {_format_bytes(res.freed_bytes)})"
            )


@archive_app.command("delete")
def archive_delete(
    ctx: typer.Context,
    keys: Annotated[
        list[str] | None,
        typer.Argument(help="Clé(s) exacte(s) à supprimer (sinon utiliser les filtres)."),
    ] = None,
    category: Annotated[
        RawDataCategory | None,
        typer.Option("--category", "-c", case_sensitive=False, help="Supprimer par catégorie."),
    ] = None,
    status: Annotated[
        ArchiveStatus | None,
        typer.Option("--status", "-s", case_sensitive=False, help="Supprimer par statut."),
    ] = None,
    season: Annotated[
        str | None,
        typer.Option("--season", "--saison", help="Supprimer par saison."),
    ] = None,
    entity: Annotated[
        str | None,
        typer.Option("--entity", "-e", help="Supprimer par entité."),
    ] = None,
    competition: Annotated[
        str | None,
        typer.Option("--competition", help="Supprimer par compétition."),
    ] = None,
    delete_all: Annotated[
        bool,
        typer.Option("--all", help="Autoriser la suppression de toutes les entrées si aucun filtre."),
    ] = False,
    keep_files: Annotated[
        bool,
        typer.Option("--keep-files", help="Ne supprimer que l'index BD et conserver les fichiers sur disque."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", "-d", help="Simuler la suppression sans rien modifier."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Ne pas demander de confirmation."),
    ] = False,
) -> None:
    """Supprimer des entrées ciblées (et leurs fichiers) pour forcer un re-téléchargement."""
    has_filters = any(x is not None for x in (category, status, season, entity, competition))
    if not keys and not has_filters and not delete_all:
        console.print(
            "[red]Spécifiez au moins une clé, un filtre (--category, --season, --entity, --status) ou --all.[/red]"
        )
        raise typer.Exit(code=2)

    normalized_season = normalize_season_code(season) if season else None

    with _open_service(ctx) as service:
        if keys:
            preview = service.delete_by_keys(keys, delete_files=not keep_files, dry_run=True)
        else:
            preview = service.delete_where(
                category=category,
                status=status,
                season=normalized_season,
                entity_code=entity,
                competition_code=competition,
                delete_files=not keep_files,
                dry_run=True,
            )

        if preview.matched_entries == 0:
            console.print("[yellow]Aucune entrée correspondante à supprimer.[/yellow]")
            return

        console.print(
            f"Cible : [yellow]{preview.matched_entries:,}[/yellow] entrée(s), "
            f"{preview.deleted_files:,} fichier(s) ({_format_bytes(preview.freed_bytes)})."
        )
        if dry_run:
            console.print("[dim](Simulation) Aucune suppression effectuée.[/dim]")
            return

        if not yes and not typer.confirm("Confirmer la suppression ?", default=False):
            console.print("[dim]Opération annulée.[/dim]")
            raise typer.Exit(code=1)

        if keys:
            result = service.delete_by_keys(keys, delete_files=not keep_files, dry_run=False)
        else:
            result = service.delete_where(
                category=category,
                status=status,
                season=normalized_season,
                entity_code=entity,
                competition_code=competition,
                delete_files=not keep_files,
                dry_run=False,
            )

        console.print(
            f"[green]✓ Supprimé :[/green] {result.deleted_entries:,} entrée(s), "
            f"{result.deleted_files:,} fichier(s) ({_format_bytes(result.freed_bytes)})."
        )


@archive_app.command("vacuum")
def archive_vacuum(ctx: typer.Context) -> None:
    """Compacter la base de données SQLite de l'archive et purger les dossiers vides."""
    with _open_service(ctx) as service:
        before, after = service.vacuum()
    diff = max(0, before - after)
    console.print(
        f"[green]✓ Base de données compactée :[/green] "
        f"{_format_bytes(before)} → {_format_bytes(after)} (gain : {_format_bytes(diff)})."
    )


@archive_app.command("reset")
def archive_reset(
    ctx: typer.Context,
    db_only: Annotated[
        bool,
        typer.Option("--db-only", help="Réinitialiser uniquement la base de données (conserver les fichiers)."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Confirmer sans invite interactive."),
    ] = False,
) -> None:
    """Réinitialiser complètement l'archive (base de données et fichiers téléchargés)."""
    target_desc = "la base de données de l'archive" if db_only else "TOUTE l'archive (base + fichiers)"
    if not yes and not typer.confirm(f"Voulez-vous vraiment réinitialiser {target_desc} ?", default=False):
        console.print("[dim]Opération annulée.[/dim]")
        raise typer.Exit(code=1)

    with _open_service(ctx) as service:
        service.reset(db_only=db_only)
    console.print(f"[green]✓ Réinitialisation terminée ({target_desc}).[/green]")
