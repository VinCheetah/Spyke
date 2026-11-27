"""High-performance async HTTP engines (PycURL with C libcurl keep-alive + httpx fallback)."""

from __future__ import annotations

import abc
import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from types import TracebackType
from typing import Self
from urllib.parse import urlencode

import httpx
import pycurl  # type: ignore[import-untyped]

from spyke.infrastructure.sources.concurrency import TimingBreakdown
from spyke.infrastructure.sources.http import ParameterMapping, url_params_to_str

DEFAULT_USER_AGENT = "Spyke/0.1 (+https://github.com/spyke-project)"


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Raw HTTP fetch outcome paired with detailed phase timings."""

    url: str
    body: bytes
    status_code: int
    content_type: str | None = None
    timings: TimingBreakdown = field(default_factory=TimingBreakdown)
    error: str = ""


class AsyncHttpEngine(abc.ABC):
    """Abstract interface for high-concurrency async HTTP fetching."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        max_bytes: int = 20 * 1024 * 1024,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        if not base_url.strip():
            raise ValueError("base_url must not be empty")
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.user_agent = user_agent

    @abc.abstractmethod
    async def initialize(self) -> None:
        """Initialize connection pools and worker resources."""

    @abc.abstractmethod
    async def close(self) -> None:
        """Close all connections and release worker resources."""

    async def __aenter__(self) -> Self:
        await self.initialize()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.close()

    def build_url(self, path: str, params: ParameterMapping | None = None) -> str:
        """Build a full URL from ``base_url``, ``path``, and optional query params."""
        target = path if path.startswith(("http://", "https://")) else f"{self.base_url}/{path.lstrip('/')}"
        str_params = url_params_to_str(params)
        if not str_params:
            return target
        separator = "&" if "?" in target else "?"
        return f"{target}{separator}{urlencode(str_params, doseq=True)}"

    @abc.abstractmethod
    async def fetch(
        self,
        path: str,
        *,
        method: str = "GET",
        params: ParameterMapping | None = None,
        data: ParameterMapping | None = None,
        timeout: float | None = None,
    ) -> FetchResult:
        """Fetch raw bytes from ``path`` via GET or POST and measure phase timings."""

    async def post(
        self,
        path: str,
        *,
        data: ParameterMapping | None = None,
        params: ParameterMapping | None = None,
        timeout: float | None = None,
    ) -> FetchResult:
        """Send an HTTP form-encoded POST request to ``path``."""
        return await self.fetch(path, method="POST", params=params, data=data, timeout=timeout)


class PycurlAsyncEngine(AsyncHttpEngine):
    """Ultra-fast async HTTP engine backed by libcurl C, persistent handles, and CurlShare.

    Uses a bounded ThreadPoolExecutor with per-thread persistent ``pycurl.Curl`` handles
    sharing DNS, SSL session, and connection pools via ``pycurl.CurlShare``.
    """

    def __init__(
        self,
        base_url: str,
        *,
        worker_threads: int = 24,
        timeout: float = 30.0,
        max_bytes: int = 20 * 1024 * 1024,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        super().__init__(base_url, timeout=timeout, max_bytes=max_bytes, user_agent=user_agent)
        self.worker_threads = max(1, worker_threads)
        self._executor: ThreadPoolExecutor | None = None
        self._share: pycurl.CurlShare | None = None
        self._thread_local = threading.local()
        self._handles_lock = threading.Lock()
        self._handles: list[pycurl.Curl] = []

    async def initialize(self) -> None:
        if self._executor is not None:
            return

        self._thread_local = threading.local()
        self._executor = ThreadPoolExecutor(
            max_workers=self.worker_threads,
            thread_name_prefix="spyke-pycurl",
        )
        share = pycurl.CurlShare()
        share.setopt(pycurl.SH_SHARE, pycurl.LOCK_DATA_DNS)
        share.setopt(pycurl.SH_SHARE, pycurl.LOCK_DATA_SSL_SESSION)
        share.setopt(pycurl.SH_SHARE, pycurl.LOCK_DATA_CONNECT)
        self._share = share

    async def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=True)
            self._executor = None

        with self._handles_lock:
            for handle in self._handles:
                handle.close()
            self._handles.clear()

        if self._share is not None:
            self._share.close()
            self._share = None

    def _get_thread_handle(self) -> pycurl.Curl:
        handle: pycurl.Curl | None = getattr(self._thread_local, "curl_handle", None)
        if handle is None:
            handle = pycurl.Curl()
            if self._share is not None:
                handle.setopt(pycurl.SHARE, self._share)
            handle.setopt(pycurl.FOLLOWLOCATION, 1)
            handle.setopt(pycurl.USERAGENT, self.user_agent)
            handle.setopt(pycurl.TCP_NODELAY, 1)
            handle.setopt(pycurl.NOSIGNAL, 1)
            self._thread_local.curl_handle = handle
            with self._handles_lock:
                self._handles.append(handle)
        return handle

    def _sync_fetch(
        self,
        url: str,
        method: str,
        encoded_body: str | None,
        effective_timeout: float,
    ) -> FetchResult:
        handle = self._get_thread_handle()
        buffer = bytearray()
        exceeded_limit = False
        timings = TimingBreakdown()

        def write_chunk(chunk: bytes) -> int:
            nonlocal exceeded_limit
            if len(buffer) + len(chunk) > self.max_bytes:
                exceeded_limit = True
                return 0
            buffer.extend(chunk)
            return len(chunk)

        timeout_int = max(1, int(effective_timeout))
        connect_timeout_int = max(1, min(15, timeout_int))

        try:
            handle.setopt(pycurl.URL, url)
            if method == "POST":
                handle.setopt(pycurl.POST, 1)
                handle.setopt(pycurl.POSTFIELDS, encoded_body or "")
            else:
                handle.setopt(pycurl.HTTPGET, 1)
            handle.setopt(pycurl.TIMEOUT, timeout_int)
            handle.setopt(pycurl.CONNECTTIMEOUT, connect_timeout_int)
            handle.setopt(pycurl.WRITEFUNCTION, write_chunk)

            t_start = time.perf_counter()
            handle.perform()
            t_end = time.perf_counter()

            http_status = int(handle.getinfo(pycurl.RESPONSE_CODE))
            content_type_raw = handle.getinfo(pycurl.CONTENT_TYPE)
            content_type = str(content_type_raw) if content_type_raw else None
            effective_url_raw = handle.getinfo(pycurl.EFFECTIVE_URL)
            effective_url = str(effective_url_raw) if effective_url_raw else url

            dns = float(handle.getinfo(pycurl.NAMELOOKUP_TIME))
            conn = float(handle.getinfo(pycurl.CONNECT_TIME))
            appconn = float(handle.getinfo(pycurl.APPCONNECT_TIME))
            ttfb = float(handle.getinfo(pycurl.STARTTRANSFER_TIME))
            total = float(handle.getinfo(pycurl.TOTAL_TIME))

            timings.dns = dns
            timings.connect = max(0.0, conn - dns)
            timings.tls = max(0.0, appconn - conn) if appconn > 0 else 0.0
            timings.ttfb = max(0.0, ttfb - (appconn if appconn > 0 else conn))
            timings.transfer = max(0.0, total - ttfb)
            timings.total = total if total > 0 else (t_end - t_start)
            timings.reused_connection = dns == 0.0 and conn == 0.0

            return FetchResult(
                url=effective_url,
                body=bytes(buffer),
                status_code=http_status,
                content_type=content_type,
                timings=timings,
            )

        except pycurl.error as err:
            timings.total = float(handle.getinfo(pycurl.TOTAL_TIME))
            if exceeded_limit:
                return FetchResult(
                    url=url,
                    body=b"",
                    status_code=0,
                    timings=timings,
                    error=f"Response exceeds max size {self.max_bytes}",
                )
            detail = f"PycurlError({err.args[0]}): {err.args[1]}" if len(err.args) == 2 else f"PycurlError: {err}"
            return FetchResult(
                url=url,
                body=b"",
                status_code=0,
                timings=timings,
                error=detail,
            )

    async def fetch(
        self,
        path: str,
        *,
        method: str = "GET",
        params: ParameterMapping | None = None,
        data: ParameterMapping | None = None,
        timeout: float | None = None,
    ) -> FetchResult:
        if self._executor is None or self._share is None:
            await self.initialize()
        assert self._executor is not None

        normalized_method = method.upper()
        if normalized_method not in {"GET", "POST"}:
            raise ValueError(f"Unsupported HTTP method: {method!r}")

        full_url = self.build_url(path, params)
        encoded_body: str | None = None
        if normalized_method == "POST":
            str_data = url_params_to_str(data)
            encoded_body = urlencode(str_data, doseq=True) if str_data else ""

        effective_timeout = timeout if timeout is not None else self.timeout
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor,
            self._sync_fetch,
            full_url,
            normalized_method,
            encoded_body,
            effective_timeout,
        )


class HttpxAsyncEngine(AsyncHttpEngine):
    """Async HTTP engine powered by ``httpx.AsyncClient`` (useful as fallback and for mocked tests)."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        max_bytes: int = 20 * 1024 * 1024,
        user_agent: str = DEFAULT_USER_AGENT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(base_url, timeout=timeout, max_bytes=max_bytes, user_agent=user_agent)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    async def initialize(self) -> None:
        if self._client is not None and not self._client.is_closed:
            return

        limits = httpx.Limits(
            max_connections=None,
            max_keepalive_connections=32,
            keepalive_expiry=60.0,
        )
        timeout = httpx.Timeout(
            timeout=self.timeout,
            connect=min(15.0, self.timeout),
        )
        self._client = httpx.AsyncClient(
            limits=limits,
            timeout=timeout,
            headers={"User-Agent": self.user_agent},
            follow_redirects=True,
            http2=False,
            transport=self._transport,
        )

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    async def fetch(
        self,
        path: str,
        *,
        method: str = "GET",
        params: ParameterMapping | None = None,
        data: ParameterMapping | None = None,
        timeout: float | None = None,
    ) -> FetchResult:
        if self._client is None or self._client.is_closed:
            await self.initialize()
        assert self._client is not None

        normalized_method = method.upper()
        if normalized_method not in {"GET", "POST"}:
            raise ValueError(f"Unsupported HTTP method: {method!r}")

        full_url = self.build_url(path, params)
        request_data = url_params_to_str(data) if normalized_method == "POST" else None
        effective_timeout = timeout if timeout is not None else self.timeout
        timings = TimingBreakdown()
        t_start = time.perf_counter()
        buffer = bytearray()

        try:
            async with self._client.stream(
                normalized_method,
                full_url,
                data=request_data,
                timeout=httpx.Timeout(timeout=effective_timeout, connect=min(15.0, effective_timeout)),
            ) as response:
                status_code = response.status_code
                timings.ttfb = time.perf_counter() - t_start
                content_type = response.headers.get("content-type")
                final_url = str(response.url)

                if status_code != 200:
                    timings.total = time.perf_counter() - t_start
                    return FetchResult(
                        url=final_url,
                        body=b"",
                        status_code=status_code,
                        content_type=content_type,
                        timings=timings,
                    )

                t_transfer_start = time.perf_counter()
                async for chunk in response.aiter_bytes(64 * 1024):
                    if chunk:
                        buffer.extend(chunk)
                        if len(buffer) > self.max_bytes:
                            timings.total = time.perf_counter() - t_start
                            return FetchResult(
                                url=final_url,
                                body=b"",
                                status_code=status_code,
                                content_type=content_type,
                                timings=timings,
                                error=f"Response exceeds max size {self.max_bytes}",
                            )

                timings.transfer = time.perf_counter() - t_transfer_start
                timings.total = time.perf_counter() - t_start
                return FetchResult(
                    url=final_url,
                    body=bytes(buffer),
                    status_code=status_code,
                    content_type=content_type,
                    timings=timings,
                )
        except (httpx.TimeoutException, TimeoutError):
            timings.total = time.perf_counter() - t_start
            return FetchResult(url=full_url, body=b"", status_code=0, timings=timings, error="Request timed out")
        except Exception as exc:
            timings.total = time.perf_counter() - t_start
            return FetchResult(url=full_url, body=b"", status_code=0, timings=timings, error=str(exc))


def create_async_engine(
    engine_name: str = "pycurl",
    *,
    base_url: str,
    timeout: float = 30.0,
    worker_threads: int = 24,
    max_bytes: int = 20 * 1024 * 1024,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncHttpEngine:
    """Instantiate the requested async HTTP engine."""
    normalized = engine_name.strip().lower()
    if transport is not None or normalized == "httpx":
        return HttpxAsyncEngine(
            base_url=base_url,
            timeout=timeout,
            max_bytes=max_bytes,
            transport=transport,
        )
    if normalized == "pycurl":
        return PycurlAsyncEngine(
            base_url=base_url,
            worker_threads=worker_threads,
            timeout=timeout,
            max_bytes=max_bytes,
        )
    raise ValueError(f"Unsupported async HTTP engine: {engine_name!r}")
