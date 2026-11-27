"""Commande CLI ``spyke import`` pour récupérer les référentiels FFVB."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    ProgressColumn,
    SpinnerColumn,
    Task,
    TaskID,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table
from rich.text import Text

from spyke.application.imports.adressier import AdressierImporter
from spyke.application.imports.calendar import CalendarImporter
from spyke.application.imports.clubs import ClubsImporter
from spyke.application.imports.competitions import CompetitionImporter
from spyke.application.imports.entities import EntitiesImporter
from spyke.application.imports.fdme import FdmeImporter
from spyke.cli.args import (
    AllEntitiesParam,
    ArchiveModeParam,
    ConcurrencyModeParam,
    ConcurrencyParam,
    DryRunParam,
    EngineParam,
    EntityParam,
    ForceParam,
    HeavyConcurrencyParam,
    LimitParam,
    SeasonParam,
    SkipFdmeParam,
    VerboseParam,
)
from spyke.cli.shared.arg_resolver import resolve_seasons
from spyke.cli.shared.output_formatting import max_show
from spyke.config import settings
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import ArchiveMode
from spyke.infrastructure.ffvb.bulk_calendar import CalendarDownloadResult
from spyke.infrastructure.ffvb.bulk_fdme import (
    FdmeBatchSummary,
    FdmeDownloadResult,
    FdmeDownloadStatus,
)
from spyke.infrastructure.ffvb.dto import (
    ClubRecord,
    CompetitionRecord,
    EntityRecord,
    MatchRecord,
    Record,
    TeamRecord,
)
from spyke.infrastructure.sources.concurrency import ConcurrencySnapshot

console = Console()
IMPORT_STEPS = (
    ("entities", "Entités FFVB", "entités"),
    ("clubs", "Clubs FFVB", "clubs"),
    ("competitions", "Compétitions FFVB", "compétitions"),
    ("matches", "Matchs FFVB", "matchs"),
    ("teams", "Équipes FFVB", "équipes"),
    ("fdme", "FDME FFVB", "FDME"),
)


def format_duration(seconds: float) -> str:
    """Formate une durée de façon lisible, y compris pour les tâches rapides."""
    seconds = max(0.0, seconds)
    if seconds < 1:
        return f"{seconds * 1000:.0f} ms"
    total_seconds = int(seconds)
    minutes, remaining = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes:02d} min {remaining:02d} s"
    if minutes:
        return f"{minutes} min {remaining:02d} s"
    return f"{remaining} s"


def format_rate(count: int, duration: float, unit: str) -> str:
    """Formate une cadence sans division par zéro."""
    if count <= 0 or duration <= 0:
        return f"0 {unit}/s"
    rate = count / duration
    value = f"{rate:.0f}" if rate >= 100 else f"{rate:.1f}" if rate >= 10 else f"{rate:.2f}"
    return f"{value} {unit}/s"


class _RateColumn(ProgressColumn):
    """Affiche la cadence mesurée pour une tâche terminée ou en cours."""

    def render(self, task: Task) -> Text:
        if task.speed is None or task.speed <= 0:
            return Text("—", style="dim cyan")
        return Text(f"{task.speed:.1f}/s", style="cyan")


@contextmanager
def make_progress(output: Console) -> Generator[Progress, None, None]:
    """Construit la présentation commune aux étapes d'import."""
    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(bar_width=None),
        MofNCompleteColumn(),
        TaskProgressColumn(),
        _RateColumn(),
        TimeElapsedColumn(),
        console=output,
        refresh_per_second=8,
        transient=False,
    )
    with progress:
        yield progress


@dataclass(slots=True)
class PipelineStep:
    """Mesure d'une étape du pipeline."""

    label: str
    duration: float
    items_count: int
    items_unit: str


@dataclass(slots=True)
class PipelineTimer:
    """Collecte les métriques et affiche le bilan final du pipeline."""

    started_at: float = field(default_factory=time.perf_counter)
    steps: list[PipelineStep] = field(default_factory=lambda: list[PipelineStep]())

    @property
    def duration(self) -> float:
        return time.perf_counter() - self.started_at

    def record(self, label: str, duration: float, items_count: int, items_unit: str) -> None:
        self.steps.append(
            PipelineStep(
                label=label,
                duration=max(0.0, duration),
                items_count=max(0, items_count),
                items_unit=items_unit,
            )
        )

    def render_summary(self, output: Console) -> None:
        """Affiche les durées, volumes et cadences réellement mesurés."""
        if not self.steps:
            return

        table = Table(box=box.SIMPLE_HEAVY, expand=True)
        table.add_column("Étape", style="bold cyan")
        table.add_column("Durée", justify="right")
        table.add_column("Volume", justify="right")
        table.add_column("Cadence", justify="right", style="green")
        for step in self.steps:
            volume = f"{step.items_count} {step.items_unit}"
            table.add_row(
                step.label,
                format_duration(step.duration),
                volume,
                format_rate(step.items_count, step.duration, step.items_unit),
            )
        table.add_row(
            "[bold]Total pipeline[/bold]",
            f"[bold]{format_duration(self.duration)}[/bold]",
            "",
            "",
        )
        output.print(
            Panel(
                table,
                title="[bold green]✓ Bilan de l'importation[/bold green]",
                border_style="green",
                box=box.ROUNDED,
            )
        )


def render_calendar_summary(output: Console, results: list[CalendarDownloadResult]) -> None:
    """Affiche le détail des statuts des exports CSV de ligues."""
    if not results:
        return
    counts = Counter(r.status for r in results)
    parts = [f"{status.value}: {count}" for status, count in counts.items() if count > 0]
    if parts:
        output.print(f"[dim]Calendriers CSV : {' · '.join(parts)}[/dim]")


def render_fdme_summary(output: Console, summary: FdmeBatchSummary) -> None:
    """Affiche le bilan détaillé du téléchargement massif des FDME."""
    table = Table(box=box.SIMPLE_HEAVY, expand=True)
    table.add_column("Métrique FDME", style="bold")
    table.add_column("Valeur", justify="right")

    counts = summary.counts
    downloaded = counts.get(FdmeDownloadStatus.DOWNLOADED, 0)
    already_present = counts.get(FdmeDownloadStatus.ALREADY_PRESENT, 0)
    blank = counts.get(FdmeDownloadStatus.BLANK_TEMPLATE, 0)
    not_found = counts.get(FdmeDownloadStatus.NOT_FOUND, 0)
    errors = counts.get(FdmeDownloadStatus.ERROR, 0) + counts.get(FdmeDownloadStatus.INVALID, 0)
    rate_limited = counts.get(FdmeDownloadStatus.RATE_LIMITED, 0)

    table.add_row("Total de feuilles traitées", f"{len(summary.results):,}")
    table.add_row("Téléchargées avec succès", f"[green]{downloaded:,}[/green]")
    table.add_row("Déjà en archive (O(1))", f"{already_present:,}")
    table.add_row("Feuilles vierges ignorées", f"{blank:,}")
    table.add_row("Non trouvées (404)", f"{not_found:,}")
    table.add_row("Erreurs réseau / validation", f"{errors:,}")
    table.add_row("Limitation HTTP 429", f"{rate_limited:,}")
    table.add_row("Volume téléchargé", f"{summary.total_bytes / (1024 * 1024):.2f} MiB")
    table.add_row("Durée téléchargement FDME", format_duration(summary.wall_time))
    if downloaded > 0 and summary.wall_time > 0:
        table.add_row("Débit effectif", f"[bold green]{summary.throughput_rps:.2f} PDF/s[/bold green]")
        table.add_row("Bande passante utile", f"{summary.throughput_mbps:.2f} MiB/s")

    conc = summary.concurrency_stats
    table.add_row(
        "Concurrence (mode · min/moy/max)",
        f"{str(conc.get('mode', '')).upper()} · "
        f"{conc.get('min_observed', 0)} / {conc.get('mean_concurrency', 0)} / {conc.get('max_observed', 0)}",
    )

    output.print(
        Panel(
            table,
            title="[bold cyan]⚡ Bilan Téléchargement FDME[/bold cyan]",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )


def _run_stage[RecordItem: Record](
    progress: Progress,
    overall_task_id: TaskID,
    label: str,
    unit: str,
    operation: Callable[[], list[RecordItem]],
) -> tuple[list[RecordItem], float]:
    """Exécute une étape et laisse son état final visible dans la barre."""
    task_id = progress.add_task(f"[cyan]{label}[/cyan]", total=1)
    started_at = time.perf_counter()
    try:
        records = operation()
    except Exception:
        progress.update(task_id, description=f"[red]✗ {label}[/red]")
        raise

    progress.update(
        task_id,
        completed=1,
        description=f"[green]✓ {label}[/green] · {len(records)} {unit}",
    )
    progress.advance(overall_task_id)
    return records, time.perf_counter() - started_at


def _run_calendar_stage(
    progress: Progress,
    overall_task_id: TaskID,
    importer: CalendarImporter,
    entities: list[EntityRecord],
    seasons: list[Season],
    *,
    engine_name: str,
    heavy_concurrency: int,
    force: bool,
) -> tuple[list[MatchRecord], float]:
    total = max(1, len(entities) * len(seasons))
    task_id = progress.add_task("[cyan]Matchs FFVB[/cyan]", total=total)
    started_at = time.perf_counter()

    def on_calendar_done(res: CalendarDownloadResult) -> None:
        progress.advance(task_id)
        progress.update(
            task_id,
            description=f"[cyan]Matchs FFVB[/cyan] · [dim]{res.season} {res.entity_code} ({res.status.value})[/dim]",
        )

    try:
        matches = importer.get_matches(
            entities,
            seasons,
            engine_name=engine_name,
            heavy_concurrency=heavy_concurrency,
            force=force,
            on_progress=on_calendar_done,
        )
    except Exception:
        progress.update(task_id, description="[red]✗ Matchs FFVB[/red]")
        raise

    progress.update(
        task_id,
        completed=total,
        description=f"[green]✓ Matchs FFVB[/green] · {len(matches)} matchs",
    )
    progress.advance(overall_task_id)
    return matches, time.perf_counter() - started_at


def _run_fdme_stage(
    progress: Progress,
    overall_task_id: TaskID,
    importer: FdmeImporter,
    matches: list[MatchRecord],
    *,
    engine_name: str,
    concurrency_mode: str,
    concurrency: int,
    force: bool,
    limit: int | None,
) -> FdmeBatchSummary:
    tasks = importer.build_tasks(matches, limit=limit)
    total = max(1, len(tasks))
    task_id = progress.add_task("[cyan]FDME FFVB[/cyan]", total=total)

    def on_fdme_progress(_res: FdmeDownloadResult) -> None:
        progress.advance(task_id)

    def on_telemetry(snap: ConcurrencySnapshot) -> None:
        progress.update(
            task_id,
            description=(
                f"[cyan]FDME FFVB[/cyan] [dim](C={snap.current_concurrency} | "
                f"P50={snap.recent_p50_latency * 1000:.0f}ms | "
                f"{snap.download_rate_per_sec:.1f} PDF/s)[/dim]"
            ),
        )

    try:
        summary = importer.download_fdmes(
            matches,
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            concurrency=concurrency,
            force=force,
            limit=limit,
            on_progress=on_fdme_progress,
            on_telemetry=on_telemetry,
        )
    except Exception:
        progress.update(task_id, description="[red]✗ FDME FFVB[/red]")
        raise

    downloaded = summary.counts.get(FdmeDownloadStatus.DOWNLOADED, 0)
    cached = summary.counts.get(FdmeDownloadStatus.ALREADY_PRESENT, 0)
    progress.update(
        task_id,
        completed=total,
        description=f"[green]✓ FDME FFVB[/green] · {downloaded} téléchargées, {cached} en cache",
    )
    progress.advance(overall_task_id)
    return summary


def import_data(
    entities: EntityParam = [],  # noqa: B006 - Typer uses this as the repeatable option default.
    seasons: SeasonParam = [],  # noqa: B006 - Typer uses this as the repeatable option default.
    all_entities: AllEntitiesParam = False,
    limit: LimitParam = None,
    force: ForceParam = False,
    dry_run: DryRunParam = False,
    archive_mode: ArchiveModeParam = ArchiveMode.USE,
    verbose: VerboseParam = False,
    engine: EngineParam = None,
    concurrency_mode: ConcurrencyModeParam = None,
    concurrency: ConcurrencyParam = None,
    heavy_concurrency: HeavyConcurrencyParam = None,
    skip_fdme: SkipFdmeParam = False,
) -> None:
    """Récupère les référentiels, calendriers CSV et FDME FFVB avec accélération parallèle."""
    from spyke.infrastructure.database.session import DatabaseSession
    from spyke.infrastructure.ffvb.client import FfvbClient

    selected_entity_codes = entities or []
    selected_seasons: list[Season] = resolve_seasons(seasons or [])
    effective_engine = (engine or settings.ffvb_http_engine).lower()
    effective_mode = (concurrency_mode.value if concurrency_mode else settings.ffvb_concurrency_mode).lower()
    effective_concurrency = concurrency if concurrency is not None else settings.ffvb_fdme_concurrency
    effective_heavy = (
        heavy_concurrency if heavy_concurrency is not None else settings.ffvb_calendar_heavy_concurrency
    )
    steps_count = len(IMPORT_STEPS) - (1 if skip_fdme else 0)

    render_config_panel(
        console,
        selected_entity_codes,
        selected_seasons,
        limit=limit,
        all_entities=all_entities,
        dry_run=dry_run,
        force=force,
        archive_mode=archive_mode,
        verbose=verbose,
        engine=effective_engine,
        concurrency_mode=effective_mode,
        concurrency=effective_concurrency,
        steps_count=steps_count,
    )

    timer = PipelineTimer()
    calendar_results: list[CalendarDownloadResult] = []
    fdme_summary: FdmeBatchSummary | None = None

    with DatabaseSession() as session, FfvbClient(archive_mode=archive_mode) as ffvb_client:
        entities_importer = EntitiesImporter(session=session, client=ffvb_client)
        with make_progress(console) as progress:
            overall_task_id = progress.add_task("[bold]Import FFVB[/bold]", total=steps_count)
            entity_records, duration = _run_stage(
                progress,
                overall_task_id,
                "Entités FFVB",
                "entités",
                lambda: _fetch_entities(entities_importer, selected_entity_codes, all_entities),
            )
            timer.record("Entités FFVB", duration, len(entity_records), "entités")

            clubs_importer = ClubsImporter(session=session, client=ffvb_client)
            clubs: list[ClubRecord]
            clubs, duration = _run_stage(
                progress,
                overall_task_id,
                "Clubs FFVB",
                "clubs",
                lambda: clubs_importer.get_clubs(ffvb_client, entity_records),
            )
            timer.record("Clubs FFVB", duration, len(clubs), "clubs")

            competition_importer = CompetitionImporter(session=session, client=ffvb_client)
            competitions: list[CompetitionRecord]
            competitions, duration = _run_stage(
                progress,
                overall_task_id,
                "Compétitions FFVB",
                "compétitions",
                lambda: competition_importer.get_competitions(entity_records, selected_seasons),
            )
            timer.record("Compétitions FFVB", duration, len(competitions), "compétitions")

            calendar_importer = CalendarImporter(session=session, client=ffvb_client)
            matches, duration = _run_calendar_stage(
                progress,
                overall_task_id,
                calendar_importer,
                entity_records,
                selected_seasons,
                engine_name=effective_engine,
                heavy_concurrency=effective_heavy,
                force=force,
            )
            calendar_results = getattr(calendar_importer, "last_results", [])
            timer.record("Matchs FFVB", duration, len(matches), "matchs")

            adressier_importer = AdressierImporter(session=session, client=ffvb_client)
            teams: list[TeamRecord]
            teams, duration = _run_stage(
                progress,
                overall_task_id,
                "Équipes FFVB",
                "équipes",
                lambda: adressier_importer.get_adressiers(entity_records, competitions, selected_seasons),
            )
            timer.record("Équipes FFVB", duration, len(teams), "équipes")

            if not skip_fdme:
                fdme_importer = FdmeImporter(session=session, client=ffvb_client)
                fdme_summary = _run_fdme_stage(
                    progress,
                    overall_task_id,
                    fdme_importer,
                    matches,
                    engine_name=effective_engine,
                    concurrency_mode=effective_mode,
                    concurrency=effective_concurrency,
                    force=force,
                    limit=limit,
                )
                timer.record("FDME FFVB", fdme_summary.wall_time, len(fdme_summary.results), "FDME")

    timer.render_summary(console)
    render_calendar_summary(console, calendar_results)
    if fdme_summary is not None:
        render_fdme_summary(console, fdme_summary)


def _fetch_entities(
    importer: EntitiesImporter,
    selected_entity_codes: list[str],
    all_entities: bool,
) -> list[EntityRecord]:
    """Récupère et enrichit les entités avant les étapes dépendantes."""
    entities_importer = importer
    records = entities_importer.get_filtered_entities(selected_entity_codes, all_entities)
    entities_importer.enrich_entities_codes(records)
    entities_importer.enrich_entities(records)
    return records


def render_config_panel(
    output: Console,
    entities: list[str],
    seasons: list[Season],
    *,
    limit: int | None,
    all_entities: bool,
    dry_run: bool,
    force: bool,
    archive_mode: ArchiveMode,
    verbose: bool,
    engine: str = "pycurl",
    concurrency_mode: str = "aimd",
    concurrency: int = 16,
    steps_count: int = len(IMPORT_STEPS),
) -> None:
    """Affiche la configuration effective avant de lancer le pipeline."""
    config_grid = Table.grid(padding=(0, 2))
    config_grid.add_column(style="bold cyan", justify="right")
    config_grid.add_column(style="white")
    config_grid.add_column(style="bold cyan", justify="right")
    config_grid.add_column(style="white")
    config_grid.add_row(
        "Saison(s) :",
        f"[cyan]{max_show(list(map(str, seasons)))}[/cyan]",
        "Limite :",
        f"[cyan]{limit or 'aucune'}[/cyan]",
    )
    entity_display = "toutes" if all_entities else max_show(entities) or "aucune"
    config_grid.add_row(
        "Entité(s) :",
        f"[cyan]{entity_display}[/cyan]",
        "Archive :",
        f"[cyan]{archive_mode.value}[/cyan]",
    )
    config_grid.add_row(
        "Moteur HTTP :",
        f"[cyan]{engine.upper()} ({concurrency_mode.upper()}, max={concurrency})[/cyan]",
        "Étapes :",
        f"[cyan]{steps_count}[/cyan]",
    )
    options = [name for name, enabled in (("dry-run", dry_run), ("force", force), ("verbose", verbose)) if enabled]
    config_grid.add_row(
        "Options :",
        f"[dim]{', '.join(options) or 'défaut'}[/dim]",
        "",
        "",
    )
    output.print(
        Panel(
            config_grid,
            title="[bold cyan]⚡ Spyke[/bold cyan] · [bold white]Importation FFVB[/bold white]",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )
