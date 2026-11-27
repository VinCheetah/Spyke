from __future__ import annotations

import httpx
import pytest

from spyke.infrastructure.sources.http import SourceHttpClient, SourceHttpError


def test_http_client_retries_transient_responses() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, request=request)
        return httpx.Response(200, content=b"{}", request=request)

    transport = httpx.MockTransport(handler)
    with SourceHttpClient(base_url="https://example.test", retries=1, transport=transport) as client:
        document = client.fetch("/clubs")

    assert calls == 2
    assert document.body == b"{}"


def test_http_client_raises_after_retry_budget() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(503, request=request))

    with (
        SourceHttpClient(base_url="https://example.test", retries=0, transport=transport) as client,
        pytest.raises(SourceHttpError),
    ):
        client.fetch("/clubs")
