"""One HTTP request with a hard end, on the standard library only."""
from __future__ import annotations

import base64
import errno
import http.client
import io
import os
import queue
import selectors
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, TypeVar, Union

CHUNK = 64 * 1024
#: The longest one wait on a connection, seconds: a stop is seen within it.
SLICE = 0.2

T = TypeVar("T")


class TooSlow(Exception):
    """The request did not end inside its time."""


class NoAnswer(Exception):
    """The request got no whole answer. ``sent`` False: it never left this machine."""

    def __init__(self, message: str, sent: bool) -> None:
        super().__init__(message)
        self.sent = sent


class TooLarge(Exception):
    pass


class Stopped(Exception):
    """The caller gave up on it."""


@dataclass(frozen=True)
class Request:
    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    body: Optional[bytes] = field(default=None, repr=False)
    max_bytes: int = 4 * 1024 * 1024


@dataclass(frozen=True)
class Response:
    status: int
    #: Names in lower case.
    headers: Mapping[str, str]
    body: bytes = field(repr=False)


class Stop:
    """Ends a running request from another thread: ``stop()``."""

    def __init__(self) -> None:
        self.on = False

    def __call__(self) -> None:
        self.on = True


class _Wire:
    """A connected socket whose every wait ends at the request's time or at its stop. It waits in short slices: a
    shutdown by another thread does not end a blocked read on Windows."""

    def __init__(self, sock: socket.socket, end: float, stop: Stop) -> None:
        self.sock, self.end, self.stop = sock, end, stop

    def again(self, op: Callable[[], T]) -> T:
        while True:
            self.sock.settimeout(_pause(self.end, self.stop))
            try:
                return op()
            except TimeoutError:
                # Nothing was taken or given: a read, a write and a handshake all go on where they were.
                pass

    # What http.client uses of a socket.

    def sendall(self, data: Any) -> None:
        view = memoryview(data).cast("B")
        while view:
            piece = view
            view = view[self.again(lambda: self.sock.send(piece)) :]

    def makefile(self, *a: Any, **k: Any) -> io.BufferedReader:
        return io.BufferedReader(_Read(self), CHUNK)

    def close(self) -> None:
        """http.client closes its connection when an answer says so, before that answer's body is read: the socket stays
        open until send() is done with it."""


class _Read(io.RawIOBase):
    def __init__(self, wire: _Wire) -> None:
        self.wire = wire

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        return self.wire.again(lambda: self.wire.sock.recv_into(b))


_context: Optional[ssl.SSLContext] = None


def _tls() -> ssl.SSLContext:
    global _context
    if _context is None:
        c = ssl.create_default_context()
        try:
            # A Python inside another program may have no certificates of the system; often it has these.
            import certifi  # type: ignore[import-not-found, import-untyped, unused-ignore]

            c.load_verify_locations(certifi.where())
        except Exception:
            pass
        _context = c
    return _context


def _pause(end: float, stop: Stop) -> float:
    """How long one wait may be: a slice, less at the end."""
    if stop.on:
        raise Stopped("stopped")
    left = end - time.monotonic()
    if left <= 0:
        raise TooSlow("the time passed")
    return min(SLICE, left)


def _lookup(host: str, port: int, end: float, stop: Stop) -> List[Any]:
    """The host's addresses. A lookup has no time limit of its own: it is left to its thread when the time passes."""
    got: "queue.SimpleQueue[Union[List[Any], Exception]]" = queue.SimpleQueue()

    def work() -> None:
        try:
            got.put(socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM))
        except ValueError as e:
            # A name no host can have.
            got.put(OSError(f"{host}: {e}"))
        except Exception as e:
            got.put(e)

    threading.Thread(target=work, daemon=True, name="decenmind-lookup").start()
    while True:
        try:
            r = got.get(timeout=_pause(end, stop))
        except queue.Empty:
            continue
        if isinstance(r, Exception):
            raise r
        return r


def _reach(sock: socket.socket, address: Any, end: float, stop: Stop) -> None:
    sock.setblocking(False)
    e = sock.connect_ex(address)
    if e not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EAGAIN, getattr(errno, "WSAEWOULDBLOCK", 0)):
        raise OSError(e, os.strerror(e))
    with selectors.DefaultSelector() as s:
        s.register(sock, selectors.EVENT_WRITE)
        while not s.select(_pause(end, stop)):
            pass
    e = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
    if e:
        raise OSError(e, os.strerror(e))


def _dial(host: str, port: int, end: float, stop: Stop) -> socket.socket:
    """Connected to the first of the host's addresses that answers; all of them together end by ``end``."""
    found = _lookup(host, port, end, stop)
    last: Exception = OSError("the host has no address")
    for i, (family, kind, proto, _, address) in enumerate(found):
        sock = socket.socket(family, kind, proto)
        now = time.monotonic()
        try:
            # One that never answers leaves time for the rest.
            _reach(sock, address, now + (end - now) / (len(found) - i), stop)
            return sock
        except (OSError, TooSlow) as e:
            sock.close()
            last = e
        except BaseException:
            sock.close()
            raise
    raise last


class _Connection(http.client.HTTPConnection):
    """http.client's, over a _Wire, with TLS when ``tls``."""

    def __init__(self, host: str, port: Optional[int], end: float, stop: Stop, tls: bool) -> None:
        super().__init__(host, port or (443 if tls else 80))
        self.end, self.stop, self.tls = end, stop, tls
        self.open: Optional[socket.socket] = None

    def connect(self) -> None:
        sock = _dial(self.host, self.port, self.end, self.stop)
        self.open = sock
        self.sock: Any = _Wire(sock, self.end, self.stop)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        far = getattr(self, "_tunnel_host", None)
        if far:
            getattr(self, "_tunnel")()
        if self.tls:
            s = _tls().wrap_socket(sock, server_hostname=far or self.host, do_handshake_on_connect=False)
            self.open = s
            self.sock = _Wire(s, self.end, self.stop)
            self.sock.again(s.do_handshake)


def _proxy(scheme: str, host: str) -> Optional[urllib.parse.SplitResult]:
    if urllib.request.proxy_bypass(host):
        return None
    p = urllib.request.getproxies().get(scheme)
    if not p:
        return None
    u = urllib.parse.urlsplit(p if "://" in p else f"http://{p}")
    return u if u.scheme == "http" and u.hostname else None


def _connection(u: urllib.parse.SplitResult, end: float, stop: Stop) -> Tuple[_Connection, str, Dict[str, str]]:
    """The connection, what to ask it for, and headers for a proxy."""
    host, tls = u.hostname or "", u.scheme == "https"
    target = urllib.parse.urlunsplit(("", "", u.path or "/", u.query, ""))
    proxy = _proxy(u.scheme, host)
    if proxy is None:
        return _Connection(host, u.port, end, stop, tls), target, {}
    auth: Dict[str, str] = {}
    if proxy.username:
        pair = f"{urllib.parse.unquote(proxy.username)}:{urllib.parse.unquote(proxy.password or '')}"
        auth = {"Proxy-Authorization": "Basic " + base64.b64encode(pair.encode()).decode()}
    c = _Connection(proxy.hostname or "", proxy.port or 80, end, stop, tls)
    if not tls:
        return c, urllib.parse.urlunsplit(u), auth
    c.set_tunnel(host, u.port or 443, headers=auth)
    return c, target, {}


def send(req: Request, timeout: float, stop: Optional[Stop] = None) -> Response:
    """The answer, or TooSlow / NoAnswer / TooLarge / Stopped. Redirects are not followed."""
    sent = False
    if timeout <= 0:
        raise TooSlow("no time left")
    try:
        conn, target, extra = _connection(urllib.parse.urlsplit(req.url), time.monotonic() + timeout, stop or Stop())
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise NoAnswer(str(e), False) from e
    try:
        conn.connect()
        sent = True
        unsent: Optional[OSError] = None
        try:
            conn.request(req.method, target, body=req.body, headers={"Connection": "close", **extra, **req.headers})
        except OSError as e:
            # The other side may have answered and closed before it read the whole body.
            unsent = e
        try:
            r = conn.getresponse()
        except Exception:
            if unsent is not None:
                raise unsent
            raise
        length = r.getheader("Content-Length")
        if length is not None and length.isdigit() and int(length) > req.max_bytes:
            raise TooLarge(f"{length} bytes; at most {req.max_bytes}")
        body = bytearray()
        while True:
            part = r.read(CHUNK)
            if not part:
                break
            body += part
            if len(body) > req.max_bytes:
                raise TooLarge(f"more than {req.max_bytes} bytes")
        # A connection cut short reads like its end: only the announced length tells.
        left: Any = r.length
        if left:
            raise NoAnswer(f"the answer was cut {left} bytes before its end", True)
        return Response(r.status, {k.lower(): v for k, v in r.getheaders()}, bytes(body))
    except (TooSlow, TimeoutError) as e:
        raise TooSlow(f"no whole answer in {timeout:.3g} s") from e
    except (OSError, http.client.HTTPException) as e:
        raise NoAnswer(str(e) or type(e).__name__, sent) from e
    finally:
        conn.close()
        if conn.open is not None:
            conn.open.close()
