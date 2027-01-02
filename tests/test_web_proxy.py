"""Live asynchronous proxy integration tests for HTTP, HTTPS CONNECT, Whitelist/Blocklist, and socket resilience."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx
import pytest

from airlock.core.models import ListMode, TargetType
from airlock.core.web_blocker import (
    ActiveListRule,
    BlockedActivityLog,
    WebBlockerProxy,
)


@asynccontextmanager
async def _dummy_upstream_servers() -> AsyncIterator[tuple[int, int]]:
    """Spin up a local HTTP origin server and a raw TCP echo server (simulating TLS payload relay)."""

    async def handle_http_origin(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            req_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not req_line:
                return
            parts = req_line.decode("latin-1").strip().split(" ")
            method = parts[0] if parts else "GET"
            path = parts[1] if len(parts) > 1 else "/"

            content_length = 0
            host_hdr = ""
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                if not line or line in (b"\r\n", b"\n"):
                    break
                decoded = line.decode("latin-1").strip()
                if decoded.lower().startswith("content-length:"):
                    content_length = int(decoded.split(":", 1)[1].strip())
                elif decoded.lower().startswith("host:"):
                    host_hdr = decoded.split(":", 1)[1].strip()

            body_bytes = b""
            if content_length > 0:
                body_bytes = await asyncio.wait_for(
                    reader.readexactly(content_length), timeout=5.0
                )

            resp_body = (
                f"ORIGIN_OK method={method} host={host_hdr} path={path} body={body_bytes.decode('utf-8', errors='replace')}"
            ).encode("utf-8")
            header = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(resp_body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            writer.write(header + resp_body)
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def handle_tls_like_echo(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while True:
                data = await asyncio.wait_for(reader.read(4096), timeout=5.0)
                if not data:
                    break
                writer.write(b"ECHO:" + data)
                await writer.drain()
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    http_srv = await asyncio.start_server(handle_http_origin, "127.0.0.1", 0)
    echo_srv = await asyncio.start_server(handle_tls_like_echo, "127.0.0.1", 0)
    http_port = int(http_srv.sockets[0].getsockname()[1])
    echo_port = int(echo_srv.sockets[0].getsockname()[1])
    try:
        yield http_port, echo_port
    finally:
        http_srv.close()
        echo_srv.close()
        await http_srv.wait_closed()
        await echo_srv.wait_closed()


async def _raw_connect_request(
    proxy_port: int, target_authority: str, payload: bytes = b"HELLO_TLS_STREAM"
) -> tuple[int, bytes]:
    """Open a raw TCP connection to the proxy, issue `CONNECT`, and test tunnel bytes if 200."""
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
    try:
        req = (
            f"CONNECT {target_authority} HTTP/1.1\r\n"
            f"Host: {target_authority}\r\n\r\n"
        ).encode("ascii")
        writer.write(req)
        await writer.drain()

        status_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
        code = int(status_line.decode("latin-1").split(" ")[1])
        while True:
            hdr = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not hdr or hdr in (b"\r\n", b"\n"):
                break

        if code != 200:
            rest = await asyncio.wait_for(reader.read(1024), timeout=5.0)
            return code, rest

        writer.write(payload)
        await writer.drain()
        echoed = await asyncio.wait_for(reader.read(1024), timeout=5.0)
        return code, echoed
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


@pytest.mark.asyncio
async def test_live_proxy_blocklist_http_and_connect() -> None:
    async with _dummy_upstream_servers() as (http_port, echo_port):
        log = BlockedActivityLog()

        def resolver(_host: str, port: int) -> tuple[str, int]:
            return ("127.0.0.1", echo_port if port == 443 else http_port)

        proxy = WebBlockerProxy(
            host="127.0.0.1",
            port=0,
            blocked_log=log,
            upstream_resolver=resolver,
        )
        proxy.set_rules(
            [
                ActiveListRule(
                    source_type="quick_block",
                    source_id=7,
                    task_name="Afternoon Coding",
                    list_id=1,
                    list_name="Distractions",
                    mode=ListMode.BLOCKLIST,
                    target_type=TargetType.WEBSITE,
                    items=("youtube.com", "reddit.com"),
                    remaining_seconds=1500.0,
                )
            ]
        )
        await proxy.start()
        try:
            proxy_url = f"http://127.0.0.1:{proxy.bound_port}"
            async with httpx.AsyncClient(
                proxy=proxy_url, timeout=5.0, trust_env=False
            ) as client:
                # 1. Allowed HTTP GET & POST succeed end-to-end
                r_ok = await client.get("http://docs.example.test/guide?page=2")
                assert r_ok.status_code == 200
                assert "ORIGIN_OK method=GET host=docs.example.test path=/guide?page=2" in r_ok.text

                r_post = await client.post(
                    "http://myyoutube.com/api/submit", content=b"payload=42"
                )
                assert r_post.status_code == 200
                assert "body=payload=42" in r_post.text

                # 2. Blocked HTTP GET returns 403 HTML block page with task & remaining time
                r_blocked = await client.get("http://www.youtube.com/watch?v=123")
                assert r_blocked.status_code == 403
                assert "Afternoon Coding" in r_blocked.text
                assert "www.youtube.com" in r_blocked.text
                assert "25m 00s" in r_blocked.text

            # 3. Allowed HTTPS CONNECT establishes bidirectional tunnel
            code_ok, echoed = await _raw_connect_request(
                proxy.bound_port, "github.com:443", b"ENCRYPTED_BYTES"
            )
            assert code_ok == 200
            assert echoed == b"ECHO:ENCRYPTED_BYTES"

            # 4. Blocked HTTPS CONNECT returns 403 Forbidden cleanly
            code_blk, body_blk = await _raw_connect_request(
                proxy.bound_port, "m.youtube.com:443"
            )
            assert code_blk == 403
            assert b"Blocked" in body_blk

            # 5. BlockedActivityLog recorded both blocked attempts
            recent = log.list_recent()
            blocked_targets = [e.target for e in recent]
            assert "m.youtube.com" in blocked_targets
            assert "www.youtube.com" in blocked_targets
        finally:
            await proxy.stop()


@pytest.mark.asyncio
async def test_live_proxy_whitelist_mode_and_localhost_bypass() -> None:
    async with _dummy_upstream_servers() as (http_port, echo_port):
        log = BlockedActivityLog()

        def resolver(_host: str, port: int) -> tuple[str, int]:
            return ("127.0.0.1", echo_port if port == 443 else http_port)

        proxy = WebBlockerProxy(
            host="127.0.0.1",
            port=0,
            blocked_log=log,
            upstream_resolver=resolver,
        )
        proxy.set_rules(
            [
                ActiveListRule(
                    source_type="schedule",
                    source_id=2,
                    task_name="Exam Study Whitelist",
                    list_id=3,
                    list_name="Study Portals",
                    mode=ListMode.WHITELIST,
                    target_type=TargetType.WEBSITE,
                    items=("university.edu",),
                    remaining_seconds=3600.0,
                )
            ]
        )
        await proxy.start()
        try:
            proxy_url = f"http://127.0.0.1:{proxy.bound_port}"
            async with httpx.AsyncClient(
                proxy=proxy_url, timeout=5.0, trust_env=False
            ) as client:
                # Whitelisted subdomain allowed
                ok_resp = await client.get("http://portal.university.edu/courses")
                assert ok_resp.status_code == 200

                # Unlisted domain blocked in Whitelist mode (HTTP)
                unlisted_http = await client.get("http://news.ycombinator.com/")
                assert unlisted_http.status_code == 403
                assert "Study Portals" in unlisted_http.text

                # Localhost & 127.0.0.1 ALWAYS bypass whitelist
                local_resp = await client.get(f"http://localhost:{http_port}/health")
                assert local_resp.status_code == 200

            # Unlisted domain blocked in Whitelist mode (HTTPS CONNECT)
            code_unlisted, _ = await _raw_connect_request(
                proxy.bound_port, "discord.com:443"
            )
            assert code_unlisted == 403

            # Whitelisted domain allowed (HTTPS CONNECT)
            code_wl, echoed = await _raw_connect_request(
                proxy.bound_port, "canvas.university.edu:443", b"PING"
            )
            assert code_wl == 200
            assert echoed == b"ECHO:PING"
        finally:
            await proxy.stop()


@pytest.mark.asyncio
async def test_proxy_abrupt_disconnect_malformed_requests_and_ring_buffer_cap() -> None:
    async with _dummy_upstream_servers() as (http_port, _echo_port):
        log = BlockedActivityLog()
        for idx in range(130):
            log.record(
                target_type=TargetType.WEBSITE,
                target=f"site-{idx}.com",
                reason="Test overflow",
                active_task="Stress",
            )
        assert len(log) == 100
        assert log.list_recent()[0].target == "site-129.com"

        proxy = WebBlockerProxy(
            host="127.0.0.1",
            port=0,
            blocked_log=log,
            upstream_resolver=lambda _h, _p: ("127.0.0.1", http_port),
        )
        await proxy.start()
        try:
            # 1. Abrupt EOF immediately after connecting
            _, w1 = await asyncio.open_connection("127.0.0.1", proxy.bound_port)
            w1.close()
            await w1.wait_closed()

            # 2. Garbage malformed request line -> clean 400 Bad Request
            r2, w2 = await asyncio.open_connection("127.0.0.1", proxy.bound_port)
            w2.write(b"NOT_HTTP_GARBAGE\r\n\r\n")
            await w2.drain()
            resp2 = await asyncio.wait_for(r2.readline(), timeout=5.0)
            assert b"400" in resp2
            w2.close()
            await w2.wait_closed()

            # 3. Verify proxy event loop is completely healthy afterward
            async with httpx.AsyncClient(
                proxy=f"http://127.0.0.1:{proxy.bound_port}",
                timeout=5.0,
                trust_env=False,
            ) as client:
                healthy = await client.get("http://healthy.example.test/ok")
                assert healthy.status_code == 200
        finally:
            await proxy.stop()
