from __future__ import annotations

import asyncio

from spyke.infrastructure.sources.concurrency import (
    AdaptiveConcurrencyController,
    ConcurrencyMode,
    ConcurrencySnapshot,
)


def test_static_mode_never_changes_concurrency() -> None:
    ctrl = AdaptiveConcurrencyController(
        mode=ConcurrencyMode.STATIC,
        initial_concurrency=8,
        min_concurrency=2,
        max_concurrency=16,
    )
    for _ in range(10):
        ctrl.record_result(0.1, is_success=True)
    assert ctrl.current_concurrency == 8

    ctrl.record_result(0.5, is_success=False, is_rate_limit=True, status_detail="429")
    assert ctrl.current_concurrency == 8


def test_aimd_adapts_to_successes_errors_and_latency() -> None:
    ctrl = AdaptiveConcurrencyController(
        mode=ConcurrencyMode.AIMD,
        initial_concurrency=6,
        min_concurrency=2,
        max_concurrency=10,
        target_latency=0.5,
        step_increase=1,
        decrease_factor=0.5,
        sample_interval=0.0,
    )
    snapshots: list[ConcurrencySnapshot] = []
    ctrl.add_listener(snapshots.append)

    # Warm-up window requires >= 5 latencies; 5 consecutive successes ramp up (6 -> 7)
    for _ in range(5):
        ctrl.record_result(0.1, is_success=True)
    assert ctrl.current_concurrency == 7

    # High median latency (> 0.5 * 1.5 and > 1.2): once 2.0 dominates the window
    # and consecutive successes reach 6 under high latency, AIMD throttles -1.
    for _ in range(12):
        ctrl.record_result(2.0, is_success=True)
    assert ctrl.current_concurrency < 8

    # Rate limit 429 -> halve
    before_429 = ctrl.current_concurrency
    ctrl.record_result(0.2, is_success=False, is_rate_limit=True, status_detail="429")
    assert ctrl.current_concurrency == max(2, int(before_429 * 0.5))

    # Server error 503 -> decrease_factor 0.5 (clamped to min_concurrency=2)
    ctrl.record_result(0.2, is_success=False, is_server_error=True, status_detail="503")
    assert ctrl.current_concurrency == 2

    assert len(snapshots) > 0
    stats = ctrl.get_summary_stats()
    assert stats["mode"] == "aimd"
    assert stats["min_observed"] <= 2
    assert stats["max_observed"] >= 7


def test_gradient_mode_scales_with_latency() -> None:
    ctrl = AdaptiveConcurrencyController(
        mode=ConcurrencyMode.GRADIENT,
        initial_concurrency=6,
        min_concurrency=2,
        max_concurrency=16,
    )
    for _ in range(5):
        ctrl.record_result(0.1, is_success=True)
    assert ctrl.current_concurrency > 6

    ctrl.record_result(0.2, is_success=False, is_server_error=True)
    assert ctrl.current_concurrency < 16


def test_controller_limits_concurrent_slots() -> None:
    ctrl = AdaptiveConcurrencyController(
        mode=ConcurrencyMode.STATIC,
        initial_concurrency=3,
        min_concurrency=1,
        max_concurrency=3,
    )
    active = 0
    max_active = 0

    async def run() -> None:
        async def worker() -> None:
            nonlocal active, max_active
            async with ctrl:
                active += 1
                max_active = max(max_active, active)
                await asyncio.sleep(0.02)
                active -= 1

        await asyncio.gather(*(worker() for _ in range(9)))

    asyncio.run(run())
    assert max_active == 3
