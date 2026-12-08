"""Reusable Rich progress bars and duration formatting for Spyke CLI facet commands."""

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


def make_facet_progress(console: Console, *, disable: bool = False) -> Progress:
    """Create a Rich ``Progress`` instance showing speed, elapsed time, and ETA."""
    return Progress(
        SpinnerColumn(finished_text="[green]✓[/green]"),
        TextColumn("{task.description}", table_column=Column(width=30, no_wrap=True)),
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


class FacetProgressTracker:
    """Maps multi-phase ``(phase, done, total, detail)`` callbacks onto Rich ``Progress`` tasks."""

    def __init__(
        self,
        progress: Progress,
        *,
        phase_labels: dict[str, str] | None = None,
        prefix: str = "",
    ) -> None:
        self.progress = progress
        self.phase_labels = phase_labels or {}
        self.prefix = prefix
        self._tasks: dict[str, TaskID] = {}
        self._started_at: dict[str, float] = {}
        self.phase_durations: dict[str, float] = {}
        self._active_phase: str | None = None

    def callback(self, phase: str, done: int, total: int, detail: str = "") -> None:
        """Update or create the Rich task corresponding to ``phase``."""
        now = time.perf_counter()
        if self._active_phase is not None and self._active_phase != phase:
            prev = self._active_phase
            prev_tid = self._tasks.get(prev)
            if prev_tid is not None:
                task_obj = self.progress.tasks[prev_tid]
                if not task_obj.finished and task_obj.total:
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
        tid = self._tasks.get(phase)
        label = self._label_for(phase)
        if tid is None:
            tid = self.progress.add_task(
                f"[cyan]{label}[/cyan]",
                total=safe_total,
                completed=safe_done,
                detail=f"[dim]{detail}[/dim]" if detail else "",
            )
            self._tasks[phase] = tid
        else:
            is_done = safe_done >= safe_total and total > 0
            desc = f"[green]{label}[/green]" if is_done else f"[cyan]{label}[/cyan]"
            self.progress.update(
                tid,
                total=safe_total,
                completed=safe_done,
                description=desc,
                detail=f"[dim]{detail}[/dim]" if detail else "",
            )
            if is_done:
                self.phase_durations[phase] = round(now - self._started_at[phase], 3)

    def finish_all(self) -> None:
        """Mark any remaining open phase tasks as completed."""
        now = time.perf_counter()
        for phase, tid in self._tasks.items():
            task_obj = self.progress.tasks[tid]
            if not task_obj.finished and task_obj.total:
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
def track_facet_progress(
    console: Console,
    *,
    phase_labels: dict[str, str] | None = None,
    disable: bool = False,
) -> Generator[tuple[Progress, FacetProgressTracker]]:
    """Context manager yielding ``(Progress, FacetProgressTracker)`` and auto-completing tasks."""
    with make_facet_progress(console, disable=disable) as progress:
        tracker = FacetProgressTracker(progress, phase_labels=phase_labels)
        try:
            yield progress, tracker
        finally:
            tracker.finish_all()
