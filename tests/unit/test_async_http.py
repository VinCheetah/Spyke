from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from spyke.infrastructure.sources.async_http import (
    HttpxAsyncEngine,
    PycurlAsyncEngine,
    create_async_engine,
)


def test_httpx_async_engine_fetches_and_enforces_max_bytes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            from urllib.parse import parse_qs

            parsed = parse_qs(request.content.decode())
            poules = ",".join(parsed.get("adr_poule[]", []))
            club = parsed.get("id_club", [""])[0]
            return httpx.Response(200, content=f"post:{club}:{poules}".encode(), request=request)
        if request.url.path.endswith("/big"):
            return httpx.Response(200, content=b"x" * 2048, request=request)
        if request.url.path.endswith("/missing"):
            return httpx.Response(404, request=request)
        return httpx.Response(
            200,
            content=b"ok:" + request.url.params.get("codent", "").encode(),
            headers={"content-type": "text/plain"},
            request=request,
        )

    transport = httpx.MockTransport(handler)

    async def run() -> None:
        async with HttpxAsyncEngine(
            base_url="https://example.test/ffvbapp/",
            max_bytes=512,
            transport=transport,
        ) as engine:
            ok = await engine.fetch("/resu/test.php", params={"codent": "LIRA"})
            assert ok.status_code == 200
            assert ok.body == b"ok:LIRA"
            assert ok.content_type == "text/plain"
            assert ok.timings.total >= 0.0

            missing = await engine.fetch("/missing")
            assert missing.status_code == 404
            assert missing.body == b""

            too_big = await engine.fetch("/big")
            assert "exceeds max size" in too_big.error

            posted = await engine.post("/resu/post.php", data={"id_club": "0690000", "adr_poule[]": ["P1", "P2"]})
            assert posted.status_code == 200
            assert posted.body == b"post:0690000:P1,P2"

    asyncio.run(run())


class _LocalTestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        if self.path.endswith("/big"):
            payload = b"A" * 4096
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        payload = f"path={self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        payload = f"POST {self.path} body={body}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def test_pycurl_async_engine_reuses_connections_and_enforces_limits() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LocalTestHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def run() -> None:
        base_url = f"http://127.0.0.1:{port}/ffvbapp"
        async with PycurlAsyncEngine(
            base_url=base_url,
            worker_threads=2,
            timeout=5.0,
            max_bytes=1024,
        ) as engine:
            first = await engine.fetch("/resu/ffvolley_fdme.php", params={"codmatch": "M001"})
            assert first.status_code == 200
            assert first.body == b"path=/ffvbapp/resu/ffvolley_fdme.php?codmatch=M001"
            assert first.content_type == "application/pdf"

            # Subsequent requests on single/few worker threads should reuse keep-alive connections
            results = [
                await engine.fetch("/resu/ffvolley_fdme.php", params={"codmatch": f"M{i:03d}"})
                for i in range(6)
            ]
            assert all(r.status_code == 200 for r in results)
            assert any(r.timings.reused_connection for r in results)

            too_big = await engine.fetch("/big")
            assert "exceeds max size" in too_big.error

            # Verify POST followed by GET on reused handles resets HTTPGET cleanly
            post_res = await engine.post("/adressier/rech_aff_club.php", data={"id_club": "0690001"})
            assert post_res.status_code == 200
            assert post_res.body == b"POST /ffvbapp/adressier/rech_aff_club.php body=id_club=0690001"

            get_after_post = await engine.fetch("/resu/ffvolley_fdme.php", params={"codmatch": "AFTER"})
            assert get_after_post.status_code == 200
            assert get_after_post.body == b"path=/ffvbapp/resu/ffvolley_fdme.php?codmatch=AFTER"

        # Creating a second engine after close() must not reuse stale closed handles/share
        async with create_async_engine("pycurl", base_url=base_url, worker_threads=2) as engine2:
            again = await engine2.fetch("/resu/ffvolley_fdme.php", params={"codmatch": "M999"})
            assert again.status_code == 200

    try:
        asyncio.run(run())
    finally:
        server.shutdown()
        server.server_close()
