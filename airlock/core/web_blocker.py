"""Asynchronous local HTTP/HTTPS forward proxy and shared blocked activity ring buffer."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import html
import logging
import threading
from typing import Callable, Optional, Sequence
from urllib.parse import urlsplit

from airlock import config
from airlock.core.domain_matcher import (
    is_always_allowed_host,
    matches_any_domain,
    normalize_domain,
)
from airlock.core.models import BlockedEntry, ListMode, TargetType

logger = logging.getLogger("airlock.web_blocker")

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "proxy-connection",
        "proxy-authenticate",
        "proxy-authorization",
        "keep-alive",
        "te",
        "trailer",
    }
)


@dataclass(frozen=True)
class ActiveListRule:
    """Immutable compiled rule applied by WebBlockerProxy or AppBlocker."""

    source_type: str  # "schedule" | "quick_block"
    source_id: int
    task_name: str
    list_id: int
    list_name: str
    mode: ListMode
    target_type: TargetType
    items: tuple[str, ...]
    remaining_seconds: Optional[float] = None


@dataclass(frozen=True)
class RuleDecision:
    allowed: bool
    reason: str = ""
    task_name: str = ""
    list_name: str = ""
    remaining_seconds: Optional[float] = None


class BlockedActivityLog:
    """Thread-safe fixed-capacity ring buffer of recently blocked websites and applications."""

    def __init__(self, maxlen: int = config.BLOCKED_LOG_MAX_ENTRIES) -> None:
        self._entries: deque[BlockedEntry] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def record(
        self,
        *,
        target_type: TargetType,
        target: str,
        reason: str,
        active_task: str,
    ) -> BlockedEntry:
        entry = BlockedEntry(
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            target_type=target_type,
            target=target,
            reason=reason,
            active_task=active_task or "Active Focus Rule",
        )
        with self._lock:
            self._entries.appendleft(entry)
        return entry

    def list_recent(self, limit: int = config.BLOCKED_LOG_MAX_ENTRIES) -> list[BlockedEntry]:
        capped = max(1, min(limit, config.BLOCKED_LOG_MAX_ENTRIES))
        with self._lock:
            return list(self._entries)[:capped]

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def evaluate_website_rules(
    raw_host: str, rules: Sequence[ActiveListRule]
) -> RuleDecision:
    """Evaluate a host against active website rules using monotonic conjunction semantics.

    - Loopback addresses (`localhost`, `127.0.0.1`, `::1`) ALWAYS pass.
    - Multiple active blocklists block their union.
    - Active whitelists permit ONLY whitelisted domains (and multiple whitelists intersect).
    - Blocklists override whitelists if a domain matches both.
    """
    host = normalize_domain(raw_host)
    if not host:
        return RuleDecision(allowed=False, reason="Malformed hostname")

    if is_always_allowed_host(host):
        return RuleDecision(allowed=True)

    web_rules = [r for r in rules if r.target_type == TargetType.WEBSITE]
    if not web_rules:
        return RuleDecision(allowed=True)

    # 1. Union of all active Blocklists
    for rule in web_rules:
        if rule.mode == ListMode.BLOCKLIST and matches_any_domain(host, rule.items):
            return RuleDecision(
                allowed=False,
                reason=f"Blocked by website blocklist '{rule.list_name}'",
                task_name=rule.task_name,
                list_name=rule.list_name,
                remaining_seconds=rule.remaining_seconds,
            )

    # 2. Conjunction of all active Whitelists
    for rule in web_rules:
        if rule.mode == ListMode.WHITELIST and not matches_any_domain(host, rule.items):
            return RuleDecision(
                allowed=False,
                reason=f"Not permitted by active website whitelist '{rule.list_name}'",
                task_name=rule.task_name,
                list_name=rule.list_name,
                remaining_seconds=rule.remaining_seconds,
            )

    return RuleDecision(allowed=True)


def format_remaining_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "Scheduled block active"
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    return f"{minutes}m {secs:02d}s"


def render_block_html(host: str, decision: RuleDecision) -> bytes:
    safe_host = html.escape(host)
    safe_task = html.escape(decision.task_name or "Active Focus Session")
    safe_reason = html.escape(decision.reason or "Blocked by active Airlock policy")
    safe_remaining = html.escape(format_remaining_duration(decision.remaining_seconds))
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Blocked by Airlock</title>
  <style>
    body {{
      margin: 0; padding: 0; min-height: 100vh;
      display: flex; align-items: center; justify-content: center;
      background: #000000; color: #fafafa;
      font-family: "Space Grotesk", "Segoe UI Variable", "Segoe UI", system-ui, sans-serif;
    }}
    .card {{
      max-width: 520px; width: 90%;
      background: #0E0E11; border: 1px solid #26262C;
      clip-path: polygon(0 0, calc(100% - 18px) 0, 100% 18px, 100% 100%, 18px 100%, 0 calc(100% - 18px));
      padding: 32px; box-shadow: 0 18px 42px rgba(0, 0, 0, 0.85);
    }}
    .badge {{
      display: inline-block; padding: 5px 12px;
      background: rgba(255, 59, 92, 0.16); color: #FF3B5C; border: 1px solid rgba(255, 59, 92, 0.45);
      clip-path: polygon(0 0, calc(100% - 6px) 0, 100% 6px, 100% 100%, 6px 100%, 0 calc(100% - 6px));
      font-size: 11px; font-weight: 800; letter-spacing: 0.08em; text-transform: uppercase;
    }}
    h1 {{ margin: 16px 0 8px; font-size: 26px; letter-spacing: 0.03em; text-transform: uppercase; }}
    .domain {{ color: #D9FF00; font-family: Consolas, monospace; word-break: break-all; font-weight: 700; }}
    .meta {{
      margin-top: 20px; padding-top: 16px; border-top: 1px solid #26262C;
      font-size: 14px; line-height: 1.8; color: #A1A1AA;
    }}
    .meta strong {{ color: #FAFAFA; text-transform: uppercase; font-size: 11.5px; letter-spacing: 0.06em; }}
  </style>
</head>
<body>
  <div class="card">
    <span class="badge">Airlock Access Restricted</span>
    <h1>Site Blocked</h1>
    <p>Access to <span class="domain">{safe_host}</span> is currently restricted.</p>
    <div class="meta">
      <div><strong>Active Task:</strong> {safe_task}</div>
      <div><strong>Rule:</strong> {safe_reason}</div>
      <div><strong>Remaining Time:</strong> {safe_remaining}</div>
    </div>
  </div>
</body>
</html>
"""
    return page.encode("utf-8")


async def _safe_close_writer(writer: Optional[asyncio.StreamWriter]) -> None:
    if writer is None:
        return
    try:
        if not writer.is_closing():
            writer.close()
        await writer.wait_closed()
    except (OSError, asyncio.CancelledError, RuntimeError):
        pass


def _parse_authority(authority: str, default_port: int) -> tuple[str, int]:
    """Parse `host[:port]` or `[ipv6][:port]` into `(raw_host, port)`."""
    s = authority.strip()
    if not s:
        return "", default_port

    if s.startswith("["):
        end_bracket = s.find("]")
        if end_bracket == -1:
            return "", default_port
        host = s[1:end_bracket]
        rest = s[end_bracket + 1 :]
        if not rest:
            return host, default_port
        if rest.startswith(":") and rest[1:].isdigit():
            port = int(rest[1:])
            if 1 <= port <= 65535:
                return host, port
        return "", default_port

    if s.count(":") == 1:
        host_part, port_part = s.split(":", 1)
        if port_part.isdigit():
            port = int(port_part)
            if 1 <= port <= 65535:
                return host_part, port
        return "", default_port

    return s, default_port


class WebBlockerProxy:
    """High-stability pure-`asyncio` local HTTP and HTTPS `CONNECT` forward proxy."""

    def __init__(
        self,
        *,
        host: str = config.PROXY_HOST,
        port: int = config.PROXY_PORT,
        blocked_log: Optional[BlockedActivityLog] = None,
        connect_timeout: float = config.PROXY_CONNECT_TIMEOUT_SEC,
        header_timeout: float = config.PROXY_HEADER_TIMEOUT_SEC,
        idle_timeout: float = config.PROXY_IDLE_TIMEOUT_SEC,
        upstream_resolver: Optional[Callable[[str, int], tuple[str, int]]] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.blocked_log = blocked_log if blocked_log is not None else BlockedActivityLog()
        self.connect_timeout = connect_timeout
        self.header_timeout = header_timeout
        self.idle_timeout = idle_timeout
        self._upstream_resolver = upstream_resolver

        self._rules_lock = threading.Lock()
        self._rules: tuple[ActiveListRule, ...] = ()
        self._server: Optional[asyncio.AbstractServer] = None
        self._client_tasks: set[asyncio.Task[None]] = set()

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._server.is_serving()

    @property
    def bound_port(self) -> int:
        if self._server and self._server.sockets:
            sockname = self._server.sockets[0].getsockname()
            return int(sockname[1])
        return self.port

    def set_rules(self, rules: Sequence[ActiveListRule]) -> None:
        web_only = tuple(r for r in rules if r.target_type == TargetType.WEBSITE)
        with self._rules_lock:
            self._rules = web_only

    def get_rules(self) -> tuple[ActiveListRule, ...]:
        with self._rules_lock:
            return self._rules

    def evaluate_domain(self, raw_host: str) -> RuleDecision:
        return evaluate_website_rules(raw_host, self.get_rules())

    async def start(self) -> None:
        if self._server is not None:
            return
        self._server = await asyncio.start_server(
            self._on_client_connected,
            host=self.host,
            port=self.port,
            backlog=256,
        )
        logger.info("Airlock Web Proxy listening on %s:%s", self.host, self.bound_port)

    async def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            server.close()

        tasks = list(self._client_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._client_tasks.clear()

        if server is not None:
            try:
                await server.wait_closed()
            except OSError:
                pass
        logger.info("Airlock Web Proxy stopped.")

    def _on_client_connected(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.create_task(self._handle_client(reader, writer))
        self._client_tasks.add(task)
        task.add_done_callback(self._client_tasks.discard)

    async def _handle_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        up_writer: Optional[asyncio.StreamWriter] = None
        try:
            raw_req_line = await asyncio.wait_for(
                client_reader.readline(), timeout=self.header_timeout
            )
            if not raw_req_line:
                return
            if len(raw_req_line) > 16384:
                await self._send_simple_status(client_writer, 414, "URI Too Long")
                return

            req_line = raw_req_line.decode("latin-1", errors="replace").strip("\r\n")
            parts = req_line.split(" ")
            if len(parts) != 3:
                await self._send_simple_status(client_writer, 400, "Bad Request")
                return
            method, target, http_version = parts[0].upper(), parts[1], parts[2].upper()
            if not http_version.startswith("HTTP/1."):
                await self._send_simple_status(client_writer, 505, "HTTP Version Not Supported")
                return

            # Read headers safely up to configured byte limit.
            headers: list[tuple[str, str]] = []
            headers_lower: dict[str, str] = {}
            total_header_bytes = len(raw_req_line)
            while True:
                line = await asyncio.wait_for(
                    client_reader.readline(), timeout=self.header_timeout
                )
                if not line or line in (b"\r\n", b"\n"):
                    break
                total_header_bytes += len(line)
                if total_header_bytes > config.PROXY_MAX_HEADER_BYTES or len(headers) > 150:
                    await self._send_simple_status(
                        client_writer, 431, "Request Header Fields Too Large"
                    )
                    return
                decoded = line.decode("latin-1", errors="replace").strip("\r\n")
                if ":" not in decoded:
                    continue
                k, v = decoded.split(":", 1)
                k_clean, v_clean = k.strip(), v.strip()
                headers.append((k_clean, v_clean))
                headers_lower[k_clean.lower()] = v_clean

            if method == "CONNECT":
                await self._handle_connect(
                    target, client_reader, client_writer, headers_lower
                )
            else:
                up_writer = await self._handle_http(
                    method,
                    target,
                    http_version,
                    headers,
                    headers_lower,
                    client_reader,
                    client_writer,
                )
        except (
            ConnectionResetError,
            BrokenPipeError,
            ConnectionAbortedError,
            TimeoutError,
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.CancelledError,
            OSError,
        ):
            pass
        except Exception as exc:  # pragma: no cover - ultimate crash-safety net
            logger.exception("Unexpected error in proxy client handler: %s", exc)
        finally:
            await _safe_close_writer(up_writer)
            await _safe_close_writer(client_writer)

    async def _handle_connect(
        self,
        target: str,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        headers_lower: dict[str, str],
    ) -> None:
        raw_host, port = _parse_authority(target, 443)
        if not raw_host and "host" in headers_lower:
            raw_host, port = _parse_authority(headers_lower["host"], 443)

        norm_host = normalize_domain(raw_host)
        if not norm_host:
            await self._send_simple_status(client_writer, 400, "Bad Request")
            return

        decision = self.evaluate_domain(norm_host)
        if not decision.allowed:
            self.blocked_log.record(
                target_type=TargetType.WEBSITE,
                target=norm_host,
                reason=decision.reason,
                active_task=decision.task_name,
            )
            body = b"Blocked by Airlock Policy.\n"
            resp = (
                b"HTTP/1.1 403 Forbidden\r\n"
                b"Content-Type: text/plain; charset=utf-8\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n"
                b"Proxy-Agent: Airlock\r\n\r\n"
                + body
            )
            client_writer.write(resp)
            await client_writer.drain()
            return

        dial_host, dial_port = (
            self._upstream_resolver(norm_host, port)
            if self._upstream_resolver is not None
            else (norm_host, port)
        )
        up_writer: Optional[asyncio.StreamWriter] = None
        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(dial_host, dial_port),
                timeout=self.connect_timeout,
            )
        except (OSError, TimeoutError, asyncio.TimeoutError):
            await self._send_simple_status(client_writer, 502, "Bad Gateway")
            return

        try:
            client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await client_writer.drain()
            await self._bidirectional_relay(
                client_reader, client_writer, up_reader, up_writer
            )
        finally:
            await _safe_close_writer(up_writer)

    async def _handle_http(
        self,
        method: str,
        target: str,
        http_version: str,
        headers: list[tuple[str, str]],
        headers_lower: dict[str, str],
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> Optional[asyncio.StreamWriter]:
        raw_host = ""
        port = 80
        origin_path = target

        if target.lower().startswith(("http://", "ws://")):
            parsed = urlsplit(target)
            if parsed.hostname:
                raw_host = parsed.hostname
            try:
                if parsed.port:
                    port = int(parsed.port)
            except ValueError:
                await self._send_simple_status(client_writer, 400, "Bad Request")
                return None
            origin_path = parsed.path or "/"
            if parsed.query:
                origin_path = f"{origin_path}?{parsed.query}"
        else:
            host_hdr = headers_lower.get("host", "")
            raw_host, port = _parse_authority(host_hdr, 80)
            if not origin_path.startswith("/"):
                origin_path = f"/{origin_path}"

        norm_host = normalize_domain(raw_host)
        if not norm_host:
            await self._send_simple_status(client_writer, 400, "Bad Request")
            return None

        # Prevent recursive self-proxy loop if client hits 127.0.0.1:<proxy_port> directly.
        if norm_host in ("127.0.0.1", "localhost", "::1") and port == self.bound_port:
            await self._send_simple_status(
                client_writer, 200, "OK", body=b"Airlock Proxy Active\n"
            )
            return None

        decision = self.evaluate_domain(norm_host)
        if not decision.allowed:
            self.blocked_log.record(
                target_type=TargetType.WEBSITE,
                target=norm_host,
                reason=decision.reason,
                active_task=decision.task_name,
            )
            html_body = render_block_html(norm_host, decision)
            resp_headers = (
                "HTTP/1.1 403 Forbidden\r\n"
                "Content-Type: text/html; charset=utf-8\r\n"
                f"Content-Length: {len(html_body)}\r\n"
                "Cache-Control: no-store, no-cache, must-revalidate\r\n"
                "Connection: close\r\n"
                "Proxy-Agent: Airlock\r\n\r\n"
            ).encode("ascii")
            client_writer.write(resp_headers)
            if method != "HEAD":
                client_writer.write(html_body)
            await client_writer.drain()
            return None

        dial_host, dial_port = (
            self._upstream_resolver(norm_host, port)
            if self._upstream_resolver is not None
            else (norm_host, port)
        )
        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(dial_host, dial_port),
                timeout=self.connect_timeout,
            )
        except (OSError, TimeoutError, asyncio.TimeoutError):
            await self._send_simple_status(client_writer, 502, "Bad Gateway")
            return None

        # Reconstruct origin-form HTTP/1.1 request without proxy hop-by-hop headers.
        is_upgrade = "upgrade" in headers_lower
        out_lines = [f"{method} {origin_path} {http_version}"]
        has_host = False
        for k, v in headers:
            kl = k.lower()
            if kl in _HOP_BY_HOP_HEADERS:
                continue
            if kl == "connection":
                continue
            if kl == "host":
                has_host = True
            out_lines.append(f"{k}: {v}")

        if not has_host:
            host_val = f"[{norm_host}]" if ":" in norm_host else norm_host
            if port != 80:
                host_val = f"{host_val}:{port}"
            out_lines.append(f"Host: {host_val}")

        out_lines.append("Connection: Upgrade" if is_upgrade else "Connection: close")
        out_lines.append("")
        out_lines.append("")

        up_writer.write("\r\n".join(out_lines).encode("latin-1"))
        await up_writer.drain()

        # For bodyless requests (GET/HEAD/OPTIONS/DELETE without Content-Length or Transfer-Encoding),
        # we still run bidirectional relay cleanly; when upstream closes (`Connection: close`),
        # we close cleanly without hanging on an idle browser keep-alive socket.
        has_req_body = (
            "content-length" in headers_lower
            or "transfer-encoding" in headers_lower
            or is_upgrade
        )
        if has_req_body:
            await self._bidirectional_relay(
                client_reader, client_writer, up_reader, up_writer
            )
        else:
            await self._pump_stream(up_reader, client_writer)
        return up_writer

    async def _pump_stream(
        self, src: asyncio.StreamReader, dst: asyncio.StreamWriter
    ) -> None:
        try:
            while True:
                chunk = await asyncio.wait_for(
                    src.read(config.PROXY_BUFFER_SIZE), timeout=self.idle_timeout
                )
                if not chunk:
                    try:
                        if dst.can_write_eof():
                            dst.write_eof()
                    except (OSError, RuntimeError):
                        pass
                    break
                dst.write(chunk)
                await dst.drain()
        except (
            ConnectionResetError,
            BrokenPipeError,
            ConnectionAbortedError,
            TimeoutError,
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.CancelledError,
            OSError,
        ):
            pass

    async def _bidirectional_relay(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        up_reader: asyncio.StreamReader,
        up_writer: asyncio.StreamWriter,
    ) -> None:
        t_c2u = asyncio.create_task(self._pump_stream(client_reader, up_writer))
        t_u2c = asyncio.create_task(self._pump_stream(up_reader, client_writer))
        try:
            done, pending = await asyncio.wait(
                {t_c2u, t_u2c}, return_when=asyncio.FIRST_COMPLETED
            )
            # Allow the opposite direction a short grace window to finish draining final bytes
            # (essential for half-closed TCP / TLS close_notify), then cancel cleanly.
            if pending:
                _, still_pending = await asyncio.wait(pending, timeout=2.0)
                for p in still_pending:
                    p.cancel()
                if still_pending:
                    await asyncio.gather(*still_pending, return_exceptions=True)
        except asyncio.CancelledError:
            t_c2u.cancel()
            t_u2c.cancel()
            await asyncio.gather(t_c2u, t_u2c, return_exceptions=True)
            raise

    async def _send_simple_status(
        self,
        writer: asyncio.StreamWriter,
        code: int,
        reason: str,
        body: Optional[bytes] = None,
    ) -> None:
        payload = body if body is not None else f"{code} {reason}\n".encode("ascii")
        msg = (
            f"HTTP/1.1 {code} {reason}\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(payload)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + payload
        writer.write(msg)
        await writer.drain()
