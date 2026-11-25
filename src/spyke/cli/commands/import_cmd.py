"""Commande CLI ``spyke import`` pour récupérer les référentiels FFVB."""

from __future__ import annotations

import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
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
    DryRunParam,
    EntityParam,
    ForceParam,
    LimitParam,
    SeasonParam,
    VerboseParam,
)
from spyke.cli.shared.arg_resolver import resolve_seasons
from spyke.cli.shared.output_formatting import max_show
from spyke.domain.entities.organisation import Season
from spyke.domain.enums import ArchiveMode
from spyke.infrastructure.ffvb.dto import (
    ClubRecord,
    CompetitionRecord,
    EntityRecord,
    FdmeRecord,
    MatchRecord,
    Record,
    TeamRecord,
)

console = Console()
IMPORT_STEPS = (
    ("entities", "Entités FFVB", "entités"),
    ("clubs", "Clubs FFVB", "clubs"),
    ("competitions", "Compétitions FFVB", "compétitions"),
    ("matches", "Matchs FFVB", "matchs"),
    ("teams", "Équipes FFVB", "équipes"),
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
    """Construit la présentation commune aux cinq étapes d'import."""
    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(bar_width=None),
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


def _run_stage[RecordList: Record](
    progress: Progress,
    overall_task_id: TaskID,
    label: str,
    unit: str,
    operation: Callable[[], list[RecordList]],
) -> tuple[list[RecordList], float]:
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


def import_data(
    entities: EntityParam = [],  # noqa: B006 - Typer uses this as the repeatable option default.
    seasons: SeasonParam = [],  # noqa: B006 - Typer uses this as the repeatable option default.
    all_entities: AllEntitiesParam = False,
    limit: LimitParam = None,
    force: ForceParam = False,
    dry_run: DryRunParam = False,
    archive_mode: ArchiveModeParam = ArchiveMode.USE,
    verbose: VerboseParam = False,
) -> None:
    """Récupère les référentiels FFVB sélectionnés et affiche leur progression."""
    from spyke.infrastructure.database.session import DatabaseSession
    from spyke.infrastructure.ffvb.client import FfvbClient

    selected_entity_codes = entities or []
    selected_seasons: list[Season] = resolve_seasons(seasons or [])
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
    )

    timer = PipelineTimer()
    ffvb_client = FfvbClient()
    with DatabaseSession() as session:
        entities_importer = EntitiesImporter(session=session, client=ffvb_client)
        with make_progress(console) as progress:
            overall_task_id = progress.add_task("[bold]Import FFVB[/bold]", total=len(IMPORT_STEPS))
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
            matches: list[MatchRecord]
            matches, duration = _run_stage(
                progress,
                overall_task_id,
                "Matchs FFVB",
                "matchs",
                lambda: calendar_importer.get_matches(entity_records, selected_seasons),
            )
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
            
            fdme_importer = FdmeImporter(session=session, client=ffvb_client)
            fdme_records: list[FdmeRecord]
            fdme_records = fdme_importer.get_fdme(matches)
            timer.record("FDME FFVB", duration, len(fdme_records), "fdme")

    timer.render_summary(console)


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
    options = [name for name, enabled in (("dry-run", dry_run), ("force", force), ("verbose", verbose)) if enabled]
    config_grid.add_row(
        "Options :",
        f"[dim]{', '.join(options) or 'défaut'}[/dim]",
        "Étapes :",
        f"[cyan]{len(IMPORT_STEPS)}[/cyan]",
    )
    output.print(
        Panel(
            config_grid,
            title="[bold cyan]⚡ Spyke[/bold cyan] · [bold white]Importation FFVB[/bold white]",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )
