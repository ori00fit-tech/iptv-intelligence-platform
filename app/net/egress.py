"""Loopback-only forward proxy that every FFmpeg/FFprobe connection uses.

Checking a stream URL before launching FFmpeg is not enough: FFmpeg resolves
the name again and then follows redirects and playlist entries by itself. This
proxy applies the network policy to every one of those connections and dials
the exact IP it has just checked.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from .policy import FetchError, NetworkPolicy, SSRFError, resolve_checked
from .safe_fetch import parse_http_url

logger = logging.getLogger("iptv_intelligence")

_HEAD_TIMEOUT = 10.0
_CONNECT_TIMEOUT = 10.0
_DROP_HEADERS = {"host", "connection", "proxy-connection", "proxy-authorization",
                 "keep-alive", "te", "trailer", "transfer-encoding", "upgrade",
                 "content-length"}


class EgressProxy:
    def __init__(self, policy: NetworkPolicy):
        self.policy = policy
        self.url = ""
        self.first_request_at: Optional[float] = None   # time.monotonic()
        self.connect_s: Optional[float] = None          # first DNS + TCP connect
        self.refusal: Optional[str] = None              # why a connection was not made
        self._server: Optional[asyncio.Server] = None
        self._tasks: set[asyncio.Task] = set()

    async def __aenter__(self) -> "EgressProxy":
        self._server = await asyncio.start_server(self._on_client, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *exc) -> None:
        assert self._server is not None
        self._server.close()
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _on_client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        upstream: Optional[asyncio.StreamWriter] = None
        try:
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), _HEAD_TIMEOUT)
            asked_at = time.monotonic()
            if self.first_request_at is None:
                self.first_request_at = asked_at
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            tunnel = method == "CONNECT"
            if tunnel:
                _, host, port = parse_http_url("https://" + target)
            elif method in ("GET", "HEAD") and target.startswith("http://"):
                parts, host, port = parse_http_url(target)
            else:
                raise SSRFError("unsupported proxy request")

            ips = await asyncio.get_running_loop().run_in_executor(
                None, resolve_checked, host, port, self.policy)
            up_r, upstream = await self._dial(ips, port)
            if self.connect_s is None:
                self.connect_s = round(time.monotonic() - asked_at, 4)
            if tunnel:
                w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await asyncio.gather(_pipe(r, upstream), _pipe(up_r, w))
            else:
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                netloc = parts.netloc.rpartition("@")[2]
                kept = [ln for ln in lines[1:] if ln and
                        ln.split(":", 1)[0].strip().lower() not in _DROP_HEADERS]
                req = "\r\n".join([f"{method} {path} HTTP/1.1", f"Host: {netloc}",
                                   *kept, "Connection: close", "", ""])
                upstream.write(req.encode("latin-1"))
                await upstream.drain()
                await self._relay_one_response(r, up_r, w)
        except SSRFError:
            self.refusal = self.refusal or (
                "The stream leads to a private or restricted address, which this app blocks.")
            logger.warning("egress blocked a connection to a restricted destination")
            await _reply(w, b"403 Forbidden")
        except (FetchError, OSError, ValueError, asyncio.TimeoutError,
                asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
            if upstream is None and isinstance(e, (OSError, FetchError)):
                self.refusal = self.refusal or _no_connection(e)
            await _reply(w, b"502 Bad Gateway")
        finally:
            for s in (upstream, w):
                if s is not None:
                    s.close()
            self._tasks.discard(task)

    async def _dial(self, ips: list[str], port: int):
        last: Exception = OSError("no address")
        for ip in ips:
            try:
                return await asyncio.wait_for(
                    asyncio.open_connection(ip, port), _CONNECT_TIMEOUT)
            except (OSError, asyncio.TimeoutError) as e:
                last = e
        raise last

    @staticmethod
    async def _relay_one_response(client_r, up_r, client_w) -> None:
        """One request per connection. A second request on the same socket
        (possibly for another host) is never forwarded unchecked."""
        body = asyncio.create_task(_pipe(up_r, client_w))
        extra = asyncio.create_task(client_r.read(1))
        try:
            await asyncio.wait({body, extra}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (body, extra):
                t.cancel()
            await asyncio.gather(body, extra, return_exceptions=True)


def _no_connection(e: Exception) -> str:
    if isinstance(e, FetchError):
        return "The server's address could not be found (DNS)."
    if isinstance(e, ConnectionRefusedError):
        return "The server refuses connections. It may be offline."
    if isinstance(e, TimeoutError):               # asyncio.TimeoutError is the same class
        return "The server did not answer the connection."
    return "The server could not be reached."


async def _pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        while chunk := await r.read(65536):
            w.write(chunk)
            await w.drain()
    except OSError:
        pass
    finally:
        w.close()


async def _reply(w: asyncio.StreamWriter, status: bytes) -> None:
    try:
        w.write(b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await w.drain()
    except OSError:
        pass
