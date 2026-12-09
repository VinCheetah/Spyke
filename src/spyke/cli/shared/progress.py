"""Unified, throttled Rich progress bars, status badges, and formatting helpers for Spyke CLI."""

from __future__ import annotations

import time
from collections.abc import Callable, Generator
from contextlib import contextmanager

from rich.console import Console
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
from rich.table import Column
from rich.text import Text

ProgressCallback = Callable[[str, int, int, str], None]

_STATUS_BADGES: dict[str, str] = {
    "READY": "[bold green]✓ READY[/bold green]",
    "DONE": "[bold green]✓ FAIT[/bold green]",
    "PARTIAL": "[bold yellow]◐ PARTIAL[/bold yellow]",
    "STALE": "[bold yellow]↻ STALE[/bold yellow]",
    "PENDING": "[yellow]○ PENDING[/yellow]",
    "EMPTY": "[red]✗ EMPTY[/red]",
    "SKIPPED": "[dim]↷ À JOUR[/dim]",
    "ERROR": "[bold red]✗ ERREUR[/bold red]",
}


def status_badge(status: str) -> str:
    """Return a styled Rich status badge for a database layer or pipeline step."""
    return _STATUS_BADGES.get(status.upper(), f"[dim]{status}[/dim]")


def render_coverage_bar(pct: float | None, *, width: int = 10) -> str:
    """Render a compact colored Unicode progress bar with percentage for CLI tables."""
    if pct is None:
        return "[dim]—[/dim]"
    clamped = max(0.0, min(100.0, float(pct)))
    filled = int(round((clamped / 100.0) * width))
    color = "green" if clamped >= 85.0 else ("yellow" if clamped >= 40.0 else "red")
    bar = "█" * filled + "░" * (width - filled)
    return f"[{color}]{bar}[/{color}] {clamped:5.1f}%"


def format_duration(seconds: float | None) -> str:
    """Format a duration in seconds into a compact human-readable French string."""
    if seconds is None:
        return "—"
    seconds = max(0.0, float(seconds))
    if seconds < 1.0:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60.0:
        return f"{seconds:.1f} s"
    total_seconds = int(round(seconds))
    minutes, remaining = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {remaining:02d}s"
    return f"{minutes}m {remaining:02d}s"


def format_rate(count: int, duration: float, unit: str = "") -> str:
    """Format a throughput rate cleanly without division by zero."""
    if count <= 0 or duration <= 0:
        return f"0 {unit}/s".strip() if unit else "—"
    rate = count / duration
    value = f"{rate:,.0f}" if rate >= 100 else (f"{rate:.1f}" if rate >= 10 else f"{rate:.2f}")
    return f"{value} {unit}/s" if unit else f"{value}/s"


class RateColumn(ProgressColumn):
    """Display throughput (items/s) only while a task is actively running."""

    def render(self, task: Task) -> Text:
        if task.finished or task.speed is None or task.speed <= 0:
            return Text("", justify="right")
        speed = task.speed
        txt = f"{speed:,.0f}/s" if speed >= 100 else f"{speed:.1f}/s"
        return Text(txt, style="cyan", justify="right")


class RemainingColumn(ProgressColumn):
    """Display estimated time remaining (ETA) while a task is in progress."""

    def __init__(self) -> None:
        super().__init__()
        self._inner = TimeRemainingColumn()

    def render(self, task: Task) -> Text:
        if task.finished:
            return Text("")
        remaining = self._inner.render(task)
        text = remaining.plain.strip()
        if not text or text == "-:--:--":
            return Text("")
        return Text.assemble(("ETA ", "dim"), remaining)


def make_progress(
    console: Console,
    *,
    label_width: int = 28,
    disable: bool = False,
) -> Progress:
    """Create a unified, aligned Rich ``Progress`` instance with speed, elapsed time, and ETA."""
    return Progress(
        SpinnerColumn(finished_text="[green]✓[/green]"),
        TextColumn("{task.description}", table_column=Column(width=label_width, no_wrap=True)),
        BarColumn(bar_width=24, complete_style="cyan", finished_style="green"),
        MofNCompleteColumn(),
        TaskProgressColumn(),
        RateColumn(),
        TimeElapsedColumn(),
        RemainingColumn(),
        TextColumn("{task.fields[detail]}"),
        console=console,
        refresh_per_second=8,
        transient=False,
        disable=disable,
    )


class StageProgressTracker:
    """Maps multi-phase ``(phase, done, total, detail)`` callbacks onto Rich ``Progress`` tasks with throttling."""

    def __init__(
        self,
        progress: Progress,
        *,
        phase_labels: dict[str, str] | None = None,
        prefix: str = "",
        min_refresh_interval: float = 0.08,
    ) -> None:
        self.progress = progress
        self.phase_labels = phase_labels or {}
        self.prefix = prefix
        self._min_refresh_interval = min_refresh_interval
        self._tasks: dict[str, TaskID] = {}
        self._started_at: dict[str, float] = {}
        self._last_flush: dict[str, float] = {}
        self.phase_durations: dict[str, float] = {}
        self._active_phase: str | None = None

    def _find_task(self, tid: TaskID) -> Task | None:
        for task in self.progress.tasks:
            if task.id == tid:
                return task
        return None

    def callback(self, phase: str, done: int, total: int, detail: str = "") -> None:
        """Update or create the Rich task corresponding to ``phase`` without saturating console I/O."""
        now = time.perf_counter()
        if self._active_phase is not None and self._active_phase != phase:
            prev = self._active_phase
            prev_tid = self._tasks.get(prev)
            if prev_tid is not None:
                task_obj = self._find_task(prev_tid)
                if task_obj is not None and not task_obj.finished and task_obj.total:
                    self.progress.update(
                        prev_tid,
                        completed=task_obj.total,
                        description=f"[green]{self._label_for(prev)}[/green]",
                    )
            if prev in self._started_at and prev not in self.phase_durations:
                self.phase_durations[prev] = round(now - self._started_at[prev], 3)

        self._active_phase = phase
        if phase not in self._started_at:
            self._started_at[phase] = now

        safe_total = max(1, int(total))
        safe_done = max(0, min(int(done), safe_total))
        is_done = safe_done >= safe_total and total > 0
        tid = self._tasks.get(phase)
        label = self._label_for(phase)
        formatted_detail = f"[dim]{detail}[/dim]" if detail else ""

        if tid is None:
            tid = self.progress.add_task(
                f"[green]{label}[/green]" if is_done else f"[cyan]{label}[/cyan]",
                total=safe_total,
                completed=safe_done,
                detail=formatted_detail,
            )
            self._tasks[phase] = tid
            self._last_flush[phase] = now
            if is_done:
                self.phase_durations[phase] = round(now - self._started_at[phase], 3)
            return

        # Throttle intermediate refreshes on high-volume loops to protect CPU throughput
        last = self._last_flush.get(phase, 0.0)
        if not is_done and safe_total > 50 and (now - last) < self._min_refresh_interval:
            return

        self._last_flush[phase] = now
        desc = f"[green]{label}[/green]" if is_done else f"[cyan]{label}[/cyan]"
        self.progress.update(
            tid,
            total=safe_total,
            completed=safe_done,
            description=desc,
            detail=formatted_detail,
        )
        if is_done:
            self.phase_durations[phase] = round(now - self._started_at[phase], 3)

    def fail_active(self, reason: str = "") -> None:
        """Visually mark the currently active phase as failed."""
        if self._active_phase is None:
            return
        tid = self._tasks.get(self._active_phase)
        if tid is not None:
            label = self._label_for(self._active_phase)
            self.progress.update(
                tid,
                description=f"[red]✗ {label}[/red]",
                detail=f"[red]{reason}[/red]" if reason else "",
            )

    def finish_all(self) -> None:
        """Mark any remaining open phase tasks as completed."""
        now = time.perf_counter()
        for phase, tid in self._tasks.items():
            task_obj = self._find_task(tid)
            if task_obj is not None and not task_obj.finished and task_obj.total:
                self.progress.update(
                    tid,
                    completed=task_obj.total,
                    description=f"[green]{self._label_for(phase)}[/green]",
                )
            if phase in self._started_at and phase not in self.phase_durations:
                self.phase_durations[phase] = round(now - self._started_at[phase], 3)

    def _label_for(self, phase: str) -> str:
        base = self.phase_labels.get(phase, phase)
        return f"{self.prefix}{base}" if self.prefix else base


@contextmanager
def track_progress(
    console: Console,
    *,
    phase_labels: dict[str, str] | None = None,
    label_width: int = 28,
    disable: bool = False,
) -> Generator[tuple[Progress, StageProgressTracker]]:
    """Context manager yielding ``(Progress, StageProgressTracker)`` and auto-completing tasks."""
    with make_progress(console, label_width=label_width, disable=disable) as progress:
        tracker = StageProgressTracker(progress, phase_labels=phase_labels)
        try:
            yield progress, tracker
        except Exception as exc:
            tracker.fail_active(str(exc)[:60])
            raise
        else:
            tracker.finish_all()
