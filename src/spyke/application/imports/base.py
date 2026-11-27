from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from spyke.infrastructure.database.models.base import Base
from spyke.infrastructure.database.session import Session
from spyke.infrastructure.ffvb.client import FfvbClient
from spyke.infrastructure.ffvb.dto import Record


@dataclass(frozen=True)
class ImportSummary:
    """Counters returned by one idempotent referential import."""

    seen: int
    created: int
    updated: int


def run_async[T](coro: Coroutine[Any, Any, T]) -> T:
    """Execute an async coroutine safely from synchronous or notebook contexts."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class BaseImporter[T_RecordType: Record, T_ModelType: Base]:
    """Base class for all importers."""

    def __init__(self, session: Session, client: FfvbClient) -> None:
        self.session: Session = session
        self.client: FfvbClient = client
