"""Dynamic adaptive concurrency controller and timing models for HTTP acquisition."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import enum
import logging
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self

logger = logging.getLogger(__name__)


class ConcurrencyMode(enum.StrEnum):
    """Concurrency regulation strategy."""

    STATIC = "static"
    AIMD = "aimd"
    GRADIENT = "gradient"


@dataclass(slots=True)
class TimingBreakdown:
    """Detailed timing in seconds for each phase of an individual request."""

    queue_wait: float = 0.0
    dns: float = 0.0
    connect: float = 0.0
    tls: float = 0.0
    ttfb: float = 0.0
    transfer: float = 0.0
    disk: float = 0.0
    total: float = 0.0
    reused_connection: bool = False

    @property
    def network_duration(self) -> float:
        """Pure network service time excluding queue wait and disk I/O."""
        service = self.ttfb + self.transfer
        return service if service > 0 else self.total


@dataclass(slots=True)
class ConcurrencySnapshot:
    """Telemetry data point recorded over time to track concurrency evolution."""

    timestamp: float
    elapsed_seconds: float
    current_concurrency: int
    active_requests: int
    queued_requests: int
    completed_requests: int
    download_rate_per_sec: float
    recent_p50_latency: float
    recent_p95_latency: float
    error_count: int
    status_msg: str = ""


class AdaptiveConcurrencyController:
    """Controls HTTP concurrency dynamically throughout a bulk download job.

    Supports:
    - STATIC: Fixed concurrency limit.
    - AIMD: Additive Increase / Multiplicative Decrease (reactive to 429/5xx and sustained queue delay).
    - GRADIENT: Vegas-style proactive latency-gradient scaling based on baseline RTT.
    """

    def __init__(
        self,
        mode: ConcurrencyMode | str = ConcurrencyMode.AIMD,
        initial_concurrency: int = 12,
        min_concurrency: int = 4,
        max_concurrency: int = 24,
        target_latency: float | None = None,
        latency_tolerance: float = 2.0,
        window_size: int = 20,
        step_increase: int = 1,
        decrease_factor: float = 0.7,
        sample_interval: float = 0.5,
    ) -> None:
        if not isinstance(mode, ConcurrencyMode):
            mode = ConcurrencyMode(mode.lower())
        self.mode: ConcurrencyMode = mode
        self.min_concurrency = max(1, min_concurrency)
        self.max_concurrency = max(self.min_concurrency, max_concurrency)
        self.current_concurrency = max(self.min_concurrency, min(initial_concurrency, self.max_concurrency))

        self.target_latency = target_latency
        self.latency_tolerance = latency_tolerance
        self.window_size = window_size
        self.step_increase = step_increase
        self.decrease_factor = decrease_factor
        self.sample_interval = sample_interval

        self._active_count = 0
        self._waiting_count = 0
        self._completed_count = 0
        self._error_count = 0
        self._recent_latencies: collections.deque[float] = collections.deque(maxlen=window_size)
        self._recent_outcomes: collections.deque[bool] = collections.deque(maxlen=window_size)

        self._min_rtt = float("inf")
        self._consecutive_successes = 0
        self._condition: asyncio.Condition | None = None

        self.start_time = time.perf_counter()
        self._last_sample_time = self.start_time
        self.history: collections.deque[ConcurrencySnapshot] = collections.deque(maxlen=2000)
        self._listeners: list[Callable[[ConcurrencySnapshot], None]] = []
        self._background_tasks: set[asyncio.Task[None]] = set()

    def _get_condition(self) -> asyncio.Condition:
        if self._condition is None:
            self._condition = asyncio.Condition()
        return self._condition

    def add_listener(self, callback: Callable[[ConcurrencySnapshot], None]) -> None:
        """Register a callback invoked on each periodic telemetry snapshot."""
        self._listeners.append(callback)

    async def acquire(self) -> None:
        """Acquire a concurrency slot, waiting if active count meets the current limit."""
        cond = self._get_condition()
        async with cond:
            self._waiting_count += 1
            try:
                while self._active_count >= self.current_concurrency:
                    await cond.wait()
                self._active_count += 1
            finally:
                self._waiting_count -= 1

    async def release(self) -> None:
        """Release a concurrency slot and wake waiting tasks."""
        cond = self._get_condition()
        async with cond:
            self._active_count = max(0, self._active_count - 1)
            cond.notify_all()

    async def __aenter__(self) -> Self:
        await self.acquire()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.release()

    def record_result(
        self,
        duration: float,
        is_success: bool,
        is_rate_limit: bool = False,
        is_server_error: bool = False,
        status_detail: str = "",
    ) -> None:
        """Feed pure network service time and outcome into the adaptive controller."""
        now = time.perf_counter()
        self._completed_count += 1
        self._recent_latencies.append(duration)
        self._recent_outcomes.append(is_success)

        if not is_success or is_rate_limit or is_server_error:
            self._error_count += 1
            self._consecutive_successes = 0
        else:
            self._consecutive_successes += 1
            if 0 < duration < self._min_rtt:
                self._min_rtt = duration

        if self.mode != ConcurrencyMode.STATIC:
            self._adjust_concurrency(is_success, is_rate_limit, is_server_error, status_detail)

        if (now - self._last_sample_time) >= self.sample_interval:
            self._take_snapshot(now, status_detail)

    def _adjust_concurrency(
        self,
        is_success: bool,
        is_rate_limit: bool,
        is_server_error: bool,
        status_detail: str,
    ) -> None:
        old_concurrency = self.current_concurrency

        if self.mode == ConcurrencyMode.AIMD:
            if is_rate_limit:
                new_c = max(self.min_concurrency, int(self.current_concurrency * 0.5))
                self.current_concurrency = new_c
                logger.info("Rate limit (429) encountered; concurrency %d -> %d", old_concurrency, new_c)
            elif is_server_error:
                new_c = max(self.min_concurrency, int(self.current_concurrency * self.decrease_factor))
                self.current_concurrency = new_c
                logger.warning("Server error (%s); concurrency %d -> %d", status_detail, old_concurrency, new_c)
            elif not is_success:
                new_c = max(self.min_concurrency, int(self.current_concurrency * self.decrease_factor))
                self.current_concurrency = new_c
            elif len(self._recent_latencies) >= 5:
                recent_med = statistics.median(self._recent_latencies)
                effective_threshold = (
                    self.target_latency
                    if self.target_latency is not None
                    else max(1.0, self._min_rtt * self.latency_tolerance)
                )

                if recent_med > (effective_threshold * 1.5) and recent_med > 1.2:
                    if self._consecutive_successes >= 6:
                        self.current_concurrency = max(self.min_concurrency, self.current_concurrency - 1)
                        self._consecutive_successes = 0
                elif self._consecutive_successes >= 3:
                    self.current_concurrency = min(self.max_concurrency, self.current_concurrency + self.step_increase)
                    self._consecutive_successes = 0

        elif self.mode == ConcurrencyMode.GRADIENT:
            if is_rate_limit or is_server_error or not is_success:
                self.current_concurrency = max(self.min_concurrency, int(self.current_concurrency * 0.6))
            elif len(self._recent_latencies) >= 5 and self._min_rtt < float("inf"):
                recent_median = statistics.median(self._recent_latencies)
                gradient = self._min_rtt / max(1e-4, recent_median)
                target = self.current_concurrency * gradient + 1.0
                self.current_concurrency = max(self.min_concurrency, min(self.max_concurrency, int(target)))

        if self.current_concurrency > old_concurrency and self._condition is not None:
            with contextlib.suppress(RuntimeError):
                loop = asyncio.get_running_loop()
                task = loop.create_task(self._wake_waiters())
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)

    async def _wake_waiters(self) -> None:
        if self._condition is not None:
            async with self._condition:
                self._condition.notify_all()

    def _take_snapshot(self, now: float, status_msg: str = "") -> ConcurrencySnapshot:
        elapsed = now - self.start_time
        rate = self._completed_count / elapsed if elapsed > 0 else 0.0

        if self._recent_latencies:
            sorted_lat = sorted(self._recent_latencies)
            p50 = sorted_lat[len(sorted_lat) // 2]
            p95 = sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))]
        else:
            p50 = p95 = 0.0

        snap = ConcurrencySnapshot(
            timestamp=now,
            elapsed_seconds=round(elapsed, 2),
            current_concurrency=self.current_concurrency,
            active_requests=self._active_count,
            queued_requests=self._waiting_count,
            completed_requests=self._completed_count,
            download_rate_per_sec=round(rate, 2),
            recent_p50_latency=round(p50, 4),
            recent_p95_latency=round(p95, 4),
            error_count=self._error_count,
            status_msg=status_msg,
        )
        self.history.append(snap)
        self._last_sample_time = now

        for listener in self._listeners:
            with contextlib.suppress(Exception):
                listener(snap)

        return snap

    def get_summary_stats(self) -> dict[str, Any]:
        """Return aggregate concurrency statistics observed during the run."""
        concurrencies = [s.current_concurrency for s in self.history] if self.history else [self.current_concurrency]
        return {
            "mode": self.mode.value,
            "min_observed": min(concurrencies),
            "max_observed": max(concurrencies),
            "mean_concurrency": round(statistics.mean(concurrencies), 1),
            "final_concurrency": self.current_concurrency,
            "total_snapshots": len(self.history),
        }
