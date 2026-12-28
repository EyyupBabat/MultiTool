"""Local threaded HTTP servers used by the download tests (no external network).

Features are switched per test through attributes on :class:`FileServer`:
range support, ETag, Content-Disposition, throttling, injected failures and
request logging. :class:`ForwardProxy` is a tiny HTTP forward proxy that maps a
fake host name (which does not resolve directly) to a local server, so tests can
simulate "only the proxy / VPN works" and switch it off mid-download.
"""
from __future__ import annotations

import http.client
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import socket
from socketserver import TCPServer
import threading
import time
from urllib.parse import urlsplit

# Test processes never open windows, show notifications, watch the clipboard or power off.
for _name in ('MULTITOOL_NO_WINDOWS', 'MULTITOOL_NO_CLIPBOARD', 'MULTITOOL_NO_POWER'):
    os.environ.setdefault(_name, '1')

FAKE_HOST = 'files.mt-test.invalid'  # .invalid never resolves: direct connections fail


_resolve = socket.getaddrinfo


def _without_fake_hosts(host, *args, **kwargs):
    # A VPN client with "fake IP" DNS answers for every name, .invalid included.
    if str(host).endswith('.invalid'):
        raise socket.gaierror(socket.EAI_NONAME, 'Name or service not known')
    return _resolve(host, *args, **kwargs)


socket.getaddrinfo = _without_fake_hosts


class _LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        TCPServer.server_bind(self)         # HTTPServer also asks DNS for this computer's name: 35 s on macOS
        self.server_name, self.server_port = self.server_address[:2]


class _QuietServer(_LocalServer):
    def handle_error(self, request, client_address):
        pass  # clients closing connections early (pause / cancel) is expected


class FileServer:
    def __init__(self, payload: bytes, *, ranges: bool = True, etag: str | None = '"v1"',
                 disposition: str | None = None, content_type: str = 'application/octet-stream',
                 chunk: int = 16 * 1024, delay: float = 0.0, send_length: bool = True):
        self.payload = payload
        self.ranges = ranges
        self.etag = etag
        self.accept_if_range = lambda value: value == self.etag
        self.disposition = disposition
        self.content_type = content_type
        self.chunk = chunk
        self.delay = delay
        self.send_length = send_length
        self.fail_statuses: list[int] = []      # statuses returned (once each) before serving
        self.drop_after: int | None = None       # close connection after N body bytes (once)
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        self.html_paths: set[str] = set()
        self.redirect_to: str | None = None    # Location for /redirect (default /file.bin)
        self.slow_from: int | None = None      # byte offset from which responses are delayed
        self.force_status: int | None = None   # answer every request with this status; open bodies end
        self.fail_from: int | None = None      # ranged requests starting at/after this offset get 503 …
        self.fail_from_count = 0               # … this many times
        self.most_open: int | None = None      # more transfers at the same time are refused …
        self.over_status = 403                 # … with this status (200: an HTML page, 0: connection reset)
        self.silent = 0.0                      # seconds before a transfer (not the probe) is answered
        self.refused = 0
        self._open = 0
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            disable_nagle_algorithm = True      # macOS would add ~100 ms to every piece

            def log_message(self, *args):
                pass

            def do_HEAD(self):
                self._serve(head=True)

            def do_GET(self):
                self._serve(head=False)

            def _serve(self, head: bool):
                with server.lock:
                    over = server.most_open is not None and server._open >= server.most_open
                    server.refused += over
                    server._open += not over
                if not over:
                    try:
                        return self._answer(head)
                    finally:
                        with server.lock:
                            server._open -= 1
                if server.over_status == 0:
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                body = b'<html>Too many connections</html>'
                self.send_response(server.over_status)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                if not head:
                    self.wfile.write(body)

            def _answer(self, head: bool):
                with server.lock:
                    server.requests.append({'path': self.path, 'range': self.headers.get('Range'),
                                            'if_range': self.headers.get('If-Range'),
                                            'cookie': self.headers.get('Cookie'),
                                            'user_agent': self.headers.get('User-Agent'),
                                            'method': 'HEAD' if head else 'GET'})
                    status = server.fail_statuses.pop(0) if server.fail_statuses else None
                    status = server.force_status or status
                    match = re.fullmatch(r'bytes=(\d+)-\d*', self.headers.get('Range') or '')
                    if (not status and match and server.fail_from is not None and server.fail_from_count > 0
                            and int(match.group(1)) >= server.fail_from):
                        server.fail_from_count -= 1
                        status = 503
                    payload, etag = server.payload, server.etag
                if match and self.headers.get('Range') != 'bytes=0-0':
                    time.sleep(server.silent)
                if self.path.startswith('/redirect'):
                    self.send_response(302)
                    self.send_header('Location', server.redirect_to or '/file.bin')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                if self.path.split('?')[0] in server.html_paths:
                    body = b'<html><body>page</body></html>'
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    if not head:
                        self.wfile.write(body)
                    return
                if status:
                    self.send_response(status)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                start, end = 0, len(payload) - 1
                code = 200
                requested = self.headers.get('Range')
                if_range = self.headers.get('If-Range')
                if requested and server.ranges and (not if_range or server.accept_if_range(if_range)):
                    match = re.fullmatch(r'bytes=(\d+)-(\d*)', requested)
                    if match:
                        start = int(match.group(1))
                        end = min(int(match.group(2)) if match.group(2) else len(payload) - 1, len(payload) - 1)
                        if start >= len(payload):
                            self.send_response(416)
                            self.send_header('Content-Range', f'bytes */{len(payload)}')
                            self.send_header('Content-Length', '0')
                            self.end_headers()
                            return
                        code = 206
                body = payload[start:end + 1]
                self.send_response(code)
                self.send_header('Content-Type', server.content_type)
                if server.send_length:
                    self.send_header('Content-Length', str(len(body)))
                else:
                    self.send_header('Connection', 'close')
                if server.ranges:
                    self.send_header('Accept-Ranges', 'bytes')
                if code == 206:
                    self.send_header('Content-Range', f'bytes {start}-{end}/{len(payload)}')
                if etag:
                    self.send_header('ETag', etag)
                if server.disposition:
                    self.send_header('Content-Disposition', server.disposition)
                self.end_headers()
                if head:
                    return
                sent = 0
                try:
                    for offset in range(0, len(body), server.chunk):
                        piece = body[offset:offset + server.chunk]
                        with server.lock:
                            drop = server.drop_after
                            forced = server.force_status
                        if forced:
                            self.close_connection = True
                            self.connection.shutdown(socket.SHUT_RDWR)
                            return
                        if drop is not None and sent + len(piece) > drop:
                            with server.lock:
                                server.drop_after = None
                            self.wfile.write(piece[:max(0, drop - sent)])
                            self.wfile.flush()
                            self.close_connection = True
                            self.connection.shutdown(2)
                            return
                        self.wfile.write(piece)
                        sent += len(piece)
                        if server.delay and (server.slow_from is None or start + offset >= server.slow_from):
                            time.sleep(server.delay)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    self.close_connection = True
                if not server.send_length:
                    self.close_connection = True

        self.httpd = _QuietServer(('127.0.0.1', 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.httpd.server_address[1]}/file.bin'

    def base(self) -> str:
        return f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def ranged_requests(self) -> list[str]:
        with self.lock:
            return [r['range'] for r in self.requests if r['range'] and r['range'] != 'bytes=0-0']

    def __enter__(self) -> 'FileServer':
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class _ProxyServer(_LocalServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


class ForwardProxy:
    """Minimal HTTP forward proxy: ``http://FAKE_HOST/...`` → ``127.0.0.1:<upstream>``.

    ``hostname=None`` forwards requests for any host to the upstream server.

    ``enabled = False`` simulates the VPN client going away: open transfers are cut and
    new requests are refused at the TCP level (connection closed without an answer).
    """

    def __init__(self, upstream_port: int, hostname: str | None = FAKE_HOST):
        self.upstream_port = upstream_port
        self.hostname = hostname
        self.enabled = True
        self.requests = 0
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do_GET(self):
                self._forward('GET')

            def do_HEAD(self):
                self._forward('HEAD')

            def _cut(self):
                self.close_connection = True
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            def _forward(self, method):
                target = urlsplit(self.path)
                if not proxy.enabled:
                    return self._cut()
                if proxy.hostname and target.hostname != proxy.hostname:
                    self.send_response(502)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                proxy.requests += 1
                headers = {k: v for k, v in self.headers.items()
                           if k.lower() not in {'proxy-connection', 'connection', 'keep-alive', 'host'}}
                upstream = http.client.HTTPConnection('127.0.0.1', proxy.upstream_port, timeout=10)
                try:
                    path = target.path + (f'?{target.query}' if target.query else '')
                    upstream.request(method, path or '/', headers=headers)
                    response = upstream.getresponse()
                    self.send_response(response.status)
                    length = response.getheader('Content-Length')
                    for key, value in response.getheaders():
                        if key.lower() not in {'connection', 'transfer-encoding', 'keep-alive'}:
                            self.send_header(key, value)
                    if length is None:
                        self.send_header('Connection', 'close')
                        self.close_connection = True
                    self.end_headers()
                    if method == 'HEAD':
                        return
                    while True:
                        if not proxy.enabled:
                            return self._cut()
                        piece = response.read1(16 * 1024) if hasattr(response, 'read1') else response.read(16 * 1024)
                        if not piece:
                            break
                        self.wfile.write(piece)
                    if length is not None and response.length not in (None, 0):
                        self._cut()  # upstream ended early: pass the truncation on
                except (OSError, http.client.HTTPException):
                    self._cut()
                finally:
                    upstream.close()

        self.httpd = _ProxyServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def __enter__(self) -> 'ForwardProxy':
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.enabled = False
        self.httpd.shutdown()
        self.httpd.server_close()


def fake_url(server: FileServer, path: str = '/file.bin') -> str:
    """URL of ``server`` that is only reachable through a :class:`ForwardProxy`."""
    return f'http://{FAKE_HOST}{path}'
