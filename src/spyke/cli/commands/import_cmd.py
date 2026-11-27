"""Commande CLI ``spyke import`` pour récupérer les référentiels FFVB."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Generator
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
    TimeRemainingColumn,
)
from rich.table import Column, Table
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
from spyke.domain.enums import ArchiveMode, Echelon
from spyke.infrastructure.ffvb.bulk_calendar import CalendarDownloadResult, CalendarDownloadStatus
from spyke.infrastructure.ffvb.bulk_documents import (
    DocumentBatchSummary,
    DocumentDownloadResult,
    DocumentDownloadStatus,
)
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
    """Affiche la cadence mesurée pour une tâche en cours ou terminée."""

    def render(self, task: Task) -> Text:
        if task.speed is None or task.speed <= 0:
            return Text("—", style="dim cyan", justify="right")
        return Text(f"{task.speed:.1f}/s", style="cyan", justify="right")


@contextmanager
def make_progress(output: Console) -> Generator[Progress, None, None]:
    """Construit la présentation alignée et détaillée des étapes d'import."""
    progress = Progress(
        SpinnerColumn(),
        TextColumn("{task.description}", table_column=Column(width=22, no_wrap=True)),
        BarColumn(bar_width=24),
        MofNCompleteColumn(),
        TaskProgressColumn(),
        _RateColumn(),
        TimeElapsedColumn(),
        TextColumn("[dim]<[/dim]"),
        TimeRemainingColumn(),
        TextColumn("{task.fields[detail]}"),
        console=output,
        refresh_per_second=10,
        transient=False,
    )
    with progress:
        yield progress


@dataclass(slots=True)
class LiveStageTracker:
    """Agrège les compteurs temps réel d'une étape sans saturer le rafraîchissement console."""

    progress: Progress
    task_id: TaskID
    total: int
    unit_label: str = ""
    completed: int = 0
    cached: int = 0
    updated: int = 0
    unchanged: int = 0
    blank: int = 0
    not_found: int = 0
    errors: int = 0
    last_item: str = ""
    concurrency: int | None = None
    p50_ms: float | None = None
    rate_per_sec: float | None = None
    _last_flush: float = field(default_factory=time.perf_counter)

    def _format_detail(self) -> str:
        parts: list[str] = []
        if self.concurrency is not None:
            parts.append(f"C={self.concurrency}")
        if self.p50_ms is not None and self.p50_ms > 0:
            parts.append(f"P50={self.p50_ms:.0f}ms")
        if self.rate_per_sec is not None and self.rate_per_sec > 0:
            parts.append(f"{self.rate_per_sec:.1f}/s")

        counters: list[str] = []
        if self.updated:
            counters.append(f"[green]maj:{self.updated:,}[/green]")
        if self.cached:
            counters.append(f"[blue]cache:{self.cached:,}[/blue]")
        if self.unchanged:
            counters.append(f"[dim]inch:{self.unchanged:,}[/dim]")
        if self.blank:
            counters.append(f"[yellow]vierge:{self.blank:,}[/yellow]")
        if self.not_found:
            counters.append(f"[yellow]404:{self.not_found:,}[/yellow]")
        if self.errors:
            counters.append(f"[red]err:{self.errors:,}[/red]")

        segments: list[str] = []
        if parts:
            segments.append(f"[dim]{' · '.join(parts)}[/dim]")
        if counters:
            segments.append(" ".join(counters))
        elif self.last_item:
            segments.append(f"[dim]{self.last_item}[/dim]")
        return " · ".join(segments)

    def _maybe_flush(self, *, force: bool = False) -> None:
        now = time.perf_counter()
        if not force and self.total > 50 and (now - self._last_flush) < 0.08:
            return
        self._last_flush = now
        self.progress.update(
            self.task_id,
            completed=min(self.completed, self.total) if self.total > 0 else self.completed,
            detail=self._format_detail(),
        )

    def on_document(self, res: DocumentDownloadResult) -> None:
        self.completed += 1
        self.last_item = res.task.key_id
        match res.status:
            case DocumentDownloadStatus.CACHED | DocumentDownloadStatus.SKIPPED_IMMUTABLE:
                self.cached += 1
            case DocumentDownloadStatus.UPDATED:
                self.updated += 1
            case DocumentDownloadStatus.UNCHANGED:
                self.unchanged += 1
            case _:
                self.errors += 1
        self._maybe_flush()

    def on_calendar(self, res: CalendarDownloadResult) -> None:
        self.completed += 1
        self.last_item = f"{res.season} {res.entity_code}"
        match res.status:
            case CalendarDownloadStatus.CACHED | CalendarDownloadStatus.SKIPPED_IMMUTABLE:
                self.cached += 1
            case CalendarDownloadStatus.UPDATED:
                self.updated += 1
            case CalendarDownloadStatus.UNCHANGED:
                self.unchanged += 1
            case CalendarDownloadStatus.EMPTY:
                self.blank += 1
            case CalendarDownloadStatus.ERROR:
                self.errors += 1
        self._maybe_flush()

    def on_fdme(self, res: FdmeDownloadResult) -> None:
        self.completed += 1
        self.last_item = res.task.match_code
        match res.status:
            case FdmeDownloadStatus.DOWNLOADED:
                self.updated += 1
            case FdmeDownloadStatus.ALREADY_PRESENT:
                self.cached += 1
            case FdmeDownloadStatus.BLANK_TEMPLATE:
                self.blank += 1
            case FdmeDownloadStatus.NOT_FOUND:
                self.not_found += 1
            case _:
                self.errors += 1
        self._maybe_flush()

    def on_telemetry(self, snap: ConcurrencySnapshot) -> None:
        self.concurrency = snap.current_concurrency
        self.p50_ms = snap.recent_p50_latency * 1000.0
        self.rate_per_sec = snap.download_rate_per_sec
        self._maybe_flush(force=True)

    def finish(self, label: str, summary_text: str) -> None:
        final_total = max(1, self.total)
        detail = self._format_detail()
        final_detail = f"{summary_text} ({detail})" if detail else summary_text
        self.progress.update(
            self.task_id,
            total=final_total,
            completed=final_total,
            description=f"[green]✓ {label}[/green]",
            detail=final_detail,
        )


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
            volume = f"{step.items_count:,} {step.items_unit}"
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


def render_acquisition_breakdown(
    output: Console,
    *,
    entities_summary: DocumentBatchSummary | None,
    clubs_summary: DocumentBatchSummary | None,
    competitions_summary: DocumentBatchSummary | None,
    calendar_results: list[CalendarDownloadResult],
    adressier_summary: DocumentBatchSummary | None,
) -> None:
    """Affiche un tableau consolidé des statuts de téléchargement/cache par phase."""
    rows: list[tuple[str, str, str, str]] = []

    def add_doc_row(label: str, summary: DocumentBatchSummary | None) -> None:
        if summary is None or not summary.results:
            return
        counts = summary.counts
        cached = counts.get(DocumentDownloadStatus.CACHED, 0) + counts.get(
            DocumentDownloadStatus.SKIPPED_IMMUTABLE, 0
        )
        updated = counts.get(DocumentDownloadStatus.UPDATED, 0)
        unchanged = counts.get(DocumentDownloadStatus.UNCHANGED, 0)
        errors = (
            counts.get(DocumentDownloadStatus.ERROR, 0)
            + counts.get(DocumentDownloadStatus.INVALID, 0)
            + counts.get(DocumentDownloadStatus.NOT_FOUND, 0)
            + counts.get(DocumentDownloadStatus.RATE_LIMITED, 0)
        )
        details: list[str] = []
        if updated:
            details.append(f"maj:{updated:,}")
        if cached:
            details.append(f"cache:{cached:,}")
        if unchanged:
            details.append(f"inchangé:{unchanged:,}")
        if errors:
            details.append(f"err:{errors:,}")
        rate = f"{summary.throughput_rps:.1f} req/s" if summary.throughput_rps > 0 else "cache O(1)"
        rows.append((label, f"{len(summary.results):,}", " · ".join(details), rate))

    add_doc_row("Entités (annuaires)", entities_summary)
    add_doc_row("Clubs", clubs_summary)
    add_doc_row("Compétitions", competitions_summary)

    if calendar_results:
        cal_counts = Counter(r.status for r in calendar_results)
        cal_details = [f"{st.value.lower()}:{cnt:,}" for st, cnt in cal_counts.items() if cnt > 0]
        cal_total_time = sum(r.duration_s for r in calendar_results)
        cal_rate = f"{len(calendar_results) / cal_total_time:.1f} exp/s" if cal_total_time > 0 else "cache O(1)"
        rows.append(("Calendriers CSV", f"{len(calendar_results):,}", " · ".join(cal_details), cal_rate))

    add_doc_row("Adressiers (équipes)", adressier_summary)

    if not rows:
        return

    table = Table(box=box.SIMPLE, expand=True)
    table.add_column("Phase", style="bold")
    table.add_column("Tâches", justify="right")
    table.add_column("Répartition")
    table.add_column("Débit réseau", justify="right", style="cyan")
    for label, total_str, detail_str, rate_str in rows:
        table.add_row(label, total_str, detail_str, rate_str)

    output.print(
        Panel(
            table,
            title="[bold]Détail des acquisitions référentielles[/bold]",
            border_style="dim",
            box=box.ROUNDED,
        )
    )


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


def _update_overall_detail(progress: Progress, overall_task_id: TaskID, step_label: str) -> None:
    progress.update(overall_task_id, detail=f"[dim]{step_label}[/dim]")


def _run_entities_stage(
    progress: Progress,
    overall_task_id: TaskID,
    importer: EntitiesImporter,
    selected_entity_codes: list[str],
    all_entities: bool,
    *,
    engine_name: str,
    concurrency_mode: str,
    concurrency: int,
    force: bool,
) -> tuple[list[EntityRecord], float]:
    _update_overall_detail(progress, overall_task_id, "Entités FFVB")
    task_id = progress.add_task("[cyan]Entités FFVB[/cyan]", total=None, detail="[dim]liste & codes...[/dim]")
    started_at = time.perf_counter()
    tracker: LiveStageTracker | None = None
    try:
        records = importer.get_filtered_entities(selected_entity_codes, all_entities)
        importer.enrich_entities_codes(records)
        eligible = sum(
            1
            for e in records
            if e.entity_type in (Echelon.REGIONAL, Echelon.DEPARTEMENTAL) and e.num_ffvb is not None
        )
        progress.update(task_id, total=max(1, eligible), completed=0, detail="[dim]annuaires...[/dim]")
        tracker = LiveStageTracker(progress=progress, task_id=task_id, total=max(1, eligible))

        importer.enrich_entities(
            records,
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            concurrency=concurrency,
            force=force,
            on_progress=tracker.on_document,
            on_telemetry=tracker.on_telemetry,
        )
    except Exception:
        progress.update(task_id, description="[red]✗ Entités FFVB[/red]")
        raise

    tracker.finish("Entités FFVB", f"[bold]{len(records):,}[/bold] entités")
    progress.advance(overall_task_id)
    return records, time.perf_counter() - started_at


def _run_clubs_stage(
    progress: Progress,
    overall_task_id: TaskID,
    importer: ClubsImporter,
    entities: list[EntityRecord],
    *,
    engine_name: str,
    concurrency_mode: str,
    concurrency: int,
    force: bool,
) -> tuple[list[ClubRecord], float]:
    _update_overall_detail(progress, overall_task_id, "Clubs FFVB")
    unique_count = len({code for e in entities if e.clubs_code is not None for code in e.clubs_code})
    total = max(1, unique_count)
    task_id = progress.add_task("[cyan]Clubs FFVB[/cyan]", total=total, detail="")
    tracker = LiveStageTracker(progress=progress, task_id=task_id, total=total)
    started_at = time.perf_counter()

    try:
        clubs = importer.get_clubs(
            None,
            entities,
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            concurrency=concurrency,
            force=force,
            on_progress=tracker.on_document,
            on_telemetry=tracker.on_telemetry,
        )
    except Exception:
        progress.update(task_id, description="[red]✗ Clubs FFVB[/red]")
        raise

    tracker.finish("Clubs FFVB", f"[bold]{len(clubs):,}[/bold] clubs")
    progress.advance(overall_task_id)
    return clubs, time.perf_counter() - started_at


def _run_competitions_stage(
    progress: Progress,
    overall_task_id: TaskID,
    importer: CompetitionImporter,
    entities: list[EntityRecord],
    seasons: list[Season],
    *,
    engine_name: str,
    concurrency_mode: str,
    concurrency: int,
    force: bool,
) -> tuple[list[CompetitionRecord], float]:
    _update_overall_detail(progress, overall_task_id, "Compétitions FFVB")
    total = max(1, len(entities) * len(seasons))
    task_id = progress.add_task("[cyan]Compétitions FFVB[/cyan]", total=total, detail="")
    tracker = LiveStageTracker(progress=progress, task_id=task_id, total=total)
    started_at = time.perf_counter()

    try:
        competitions = importer.get_competitions(
            entities,
            seasons,
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            concurrency=concurrency,
            force=force,
            on_progress=tracker.on_document,
            on_telemetry=tracker.on_telemetry,
        )
    except Exception:
        progress.update(task_id, description="[red]✗ Compétitions FFVB[/red]")
        raise

    tracker.finish("Compétitions FFVB", f"[bold]{len(competitions):,}[/bold] compétitions")
    progress.advance(overall_task_id)
    return competitions, time.perf_counter() - started_at


def _run_adressier_stage(
    progress: Progress,
    overall_task_id: TaskID,
    importer: AdressierImporter,
    entities: list[EntityRecord],
    competitions: list[CompetitionRecord],
    seasons: list[Season],
    *,
    engine_name: str,
    concurrency_mode: str,
    concurrency: int,
    force: bool,
) -> tuple[list[TeamRecord], float]:
    _update_overall_detail(progress, overall_task_id, "Équipes FFVB")
    build_tasks_fn = getattr(importer, "build_tasks", None)
    client_endpoints = getattr(getattr(importer, "client", None), "endpoints", None)
    if callable(build_tasks_fn) and client_endpoints is not None:
        planned = len(
            importer.build_tasks(
                entities,
                competitions,
                seasons,
                endpoint=client_endpoints.clubs_adressier,
                timeout=settings.ffvb_export_timeout,
            )
        )
    else:
        planned = len(entities) * len(seasons)

    total = max(1, planned)
    task_id = progress.add_task("[cyan]Équipes FFVB[/cyan]", total=total, detail="")
    tracker = LiveStageTracker(progress=progress, task_id=task_id, total=total)
    started_at = time.perf_counter()

    try:
        teams = importer.get_adressiers(
            entities,
            competitions,
            seasons,
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            concurrency=concurrency,
            force=force,
            on_progress=tracker.on_document,
            on_telemetry=tracker.on_telemetry,
        )
    except Exception:
        progress.update(task_id, description="[red]✗ Équipes FFVB[/red]")
        raise

    tracker.finish("Équipes FFVB", f"[bold]{len(teams):,}[/bold] équipes")
    progress.advance(overall_task_id)
    return teams, time.perf_counter() - started_at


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
    _update_overall_detail(progress, overall_task_id, "Matchs FFVB")
    total = max(1, len(entities) * len(seasons))
    task_id = progress.add_task("[cyan]Matchs FFVB[/cyan]", total=total, detail="")
    tracker = LiveStageTracker(progress=progress, task_id=task_id, total=total)
    started_at = time.perf_counter()

    try:
        matches = importer.get_matches(
            entities,
            seasons,
            engine_name=engine_name,
            heavy_concurrency=heavy_concurrency,
            force=force,
            on_progress=tracker.on_calendar,
        )
    except Exception:
        progress.update(task_id, description="[red]✗ Matchs FFVB[/red]")
        raise

    tracker.finish("Matchs FFVB", f"[bold]{len(matches):,}[/bold] matchs")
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
    _update_overall_detail(progress, overall_task_id, "FDME FFVB")
    tasks = importer.build_tasks(matches, limit=limit)
    total = max(1, len(tasks))
    task_id = progress.add_task("[cyan]FDME FFVB[/cyan]", total=total, detail="")
    tracker = LiveStageTracker(progress=progress, task_id=task_id, total=total)

    try:
        summary = importer.download_fdmes(
            matches,
            engine_name=engine_name,
            concurrency_mode=concurrency_mode,
            concurrency=concurrency,
            force=force,
            limit=limit,
            on_progress=tracker.on_fdme,
            on_telemetry=tracker.on_telemetry,
        )
    except Exception:
        progress.update(task_id, description="[red]✗ FDME FFVB[/red]")
        raise

    downloaded = summary.counts.get(FdmeDownloadStatus.DOWNLOADED, 0)
    cached = summary.counts.get(FdmeDownloadStatus.ALREADY_PRESENT, 0)
    tracker.finish("FDME FFVB", f"[bold]{downloaded + cached:,}[/bold] prêtes")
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
    effective_ref_concurrency = concurrency if concurrency is not None else settings.ffvb_referential_concurrency
    effective_addr_concurrency = (
        heavy_concurrency if heavy_concurrency is not None else settings.ffvb_addressier_concurrency
    )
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
    entities_summary: DocumentBatchSummary | None = None
    clubs_summary: DocumentBatchSummary | None = None
    competitions_summary: DocumentBatchSummary | None = None
    adressier_summary: DocumentBatchSummary | None = None
    calendar_results: list[CalendarDownloadResult] = []
    fdme_summary: FdmeBatchSummary | None = None

    with DatabaseSession() as session, FfvbClient(archive_mode=archive_mode) as ffvb_client:
        entities_importer = EntitiesImporter(session=session, client=ffvb_client)
        with make_progress(console) as progress:
            overall_task_id = progress.add_task("[bold]Import FFVB[/bold]", total=steps_count, detail="")
            entity_records, duration = _run_entities_stage(
                progress,
                overall_task_id,
                entities_importer,
                selected_entity_codes,
                all_entities,
                engine_name=effective_engine,
                concurrency_mode=effective_mode,
                concurrency=effective_ref_concurrency,
                force=force,
            )
            entities_summary = getattr(entities_importer, "last_summary", None)
            timer.record("Entités FFVB", duration, len(entity_records), "entités")

            clubs_importer = ClubsImporter(session=session, client=ffvb_client)
            clubs, duration = _run_clubs_stage(
                progress,
                overall_task_id,
                clubs_importer,
                entity_records,
                engine_name=effective_engine,
                concurrency_mode=effective_mode,
                concurrency=effective_ref_concurrency,
                force=force,
            )
            clubs_summary = getattr(clubs_importer, "last_summary", None)
            timer.record("Clubs FFVB", duration, len(clubs), "clubs")

            competition_importer = CompetitionImporter(session=session, client=ffvb_client)
            competitions, duration = _run_competitions_stage(
                progress,
                overall_task_id,
                competition_importer,
                entity_records,
                selected_seasons,
                engine_name=effective_engine,
                concurrency_mode=effective_mode,
                concurrency=effective_ref_concurrency,
                force=force,
            )
            competitions_summary = getattr(competition_importer, "last_summary", None)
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
            teams, duration = _run_adressier_stage(
                progress,
                overall_task_id,
                adressier_importer,
                entity_records,
                competitions,
                selected_seasons,
                engine_name=effective_engine,
                concurrency_mode=effective_mode,
                concurrency=effective_addr_concurrency,
                force=force,
            )
            adressier_summary = getattr(adressier_importer, "last_summary", None)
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

            progress.update(
                overall_task_id,
                description="[bold green]✓ Import FFVB[/bold green]",
                detail="[green]terminé[/green]",
            )

    timer.render_summary(console)
    render_acquisition_breakdown(
        console,
        entities_summary=entities_summary,
        clubs_summary=clubs_summary,
        competitions_summary=competitions_summary,
        calendar_results=calendar_results,
        adressier_summary=adressier_summary,
    )
    if fdme_summary is not None:
        render_fdme_summary(console, fdme_summary)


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
