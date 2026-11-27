"""Adapters for external data sources."""

from spyke.infrastructure.sources.async_http import (
    AsyncHttpEngine,
    FetchResult,
    HttpxAsyncEngine,
    PycurlAsyncEngine,
    create_async_engine,
)
from spyke.infrastructure.sources.concurrency import (
    AdaptiveConcurrencyController,
    ConcurrencyMode,
    ConcurrencySnapshot,
    TimingBreakdown,
)
from spyke.infrastructure.sources.http import (
    HttpDocument,
    ParameterMapping,
    ParameterValue,
    SourceHttpClient,
    SourceHttpError,
)

__all__ = [
    "AdaptiveConcurrencyController",
    "AsyncHttpEngine",
    "ConcurrencyMode",
    "ConcurrencySnapshot",
    "FetchResult",
    "HttpDocument",
    "HttpxAsyncEngine",
    "ParameterMapping",
    "ParameterValue",
    "PycurlAsyncEngine",
    "SourceHttpClient",
    "SourceHttpError",
    "TimingBreakdown",
    "create_async_engine",
]
