"""HTTP-level tests for AsanaClient.request_json against a local server."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import urllib.error

import pytest

from tasksmith.asana import AsanaClient
from tasksmith.asana.client import BASE
from tasksmith.asana.errors import AsanaAPIError, AsanaConfigError, AsanaRateLimitError


@dataclass
class Reply:
    status: int = 200
    body: bytes = b"{}"
    hold: bool = False
    headers: dict[str, str] = field(default_factory=dict)
    drop: bool = False


def closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass
class Fake:
    port: int = 0
    script: list[Reply] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    release: threading.Event = field(default_factory=threading.Event)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture
def server() -> Iterator[Fake]:
    fake = Fake()

    class Handler(BaseHTTPRequestHandler):
        def _serve(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            fake.requests.append(
                {"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body}
            )
            idx = min(len(fake.requests) - 1, len(fake.script) - 1)
            reply = fake.script[idx]
            if reply.drop:
                self.close_connection = True
                return
            if reply.hold:
                fake.release.wait(timeout=30)
            try:
                self.send_response(reply.status)
                for name, value in reply.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(reply.body)))
                self.end_headers()
                self.wfile.write(reply.body)
            except OSError:
                pass

        do_GET = do_POST = do_PUT = do_DELETE = _serve

        def log_message(self, *args: Any) -> None:
            pass

    class Srv(ThreadingHTTPServer):
        daemon_threads = True

    srv = Srv(("127.0.0.1", 0), Handler)
    fake.port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield fake
    finally:
        fake.release.set()
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


def make(
    server: Fake, role: str = "reader", timeout: float = 5.0
) -> tuple[AsanaClient, list[float]]:
    waits: list[float] = []
    client = AsanaClient(
        "test-token",
        role=role,  # type: ignore[arg-type]
        base_url=server.url,
        sleep=waits.append,
        timeout=timeout,
    )
    return client, waits


def test_reader_get_allowed_and_post_rejected(server: Fake) -> None:
    server.script = [Reply(body=b'{"ok": 1}')]
    client, _ = make(server)
    assert client.request_json("GET", "/tasks/1") == {"ok": 1}
    assert len(server.requests) == 1
    with pytest.raises(AsanaConfigError):
        client.request_json("POST", "/tasks", body={"name": "x"})
    assert len(server.requests) == 1


def test_writer_post_is_sent(server: Fake) -> None:
    server.script = [Reply()]
    client, _ = make(server, role="writer")
    client.request_json("POST", "/tasks", body={"name": "x"})
    assert [r["method"] for r in server.requests] == ["POST"]


def test_request_shape_and_replies(server: Fake) -> None:
    server.script = [Reply(body=b'{"data": {"gid": "1"}}'), Reply(body=b"")]
    client, _ = make(server, role="writer")
    out = client.request_json("POST", "/tasks", query="opt_fields=name", body={"name": "x"})
    assert out == {"data": {"gid": "1"}}
    req = server.requests[0]
    assert req["path"] == "/tasks?opt_fields=name"
    assert json.loads(req["body"]) == {"data": {"name": "x"}}
    assert req["headers"]["Content-Type"] == "application/json"
    assert req["headers"]["Authorization"] == "Bearer test-token"
    assert client.request_json("GET", "/tasks/1") == {}


def test_retry_on_503_then_success(server: Fake) -> None:
    server.script = [Reply(503), Reply(503), Reply(body=b'{"ok": true}')]
    client, waits = make(server)
    assert client.request_json("GET", "/x") == {"ok": True}
    assert waits == [1.0, 2.0]
    assert len(server.requests) == 3


def test_rate_limit_exhausted(server: Fake) -> None:
    server.script = [Reply(429, b"slow down")]
    client, waits = make(server)
    with pytest.raises(AsanaRateLimitError) as ei:
        client.request_json("GET", "/x")
    assert ei.value.status_code == 429
    assert len(server.requests) == 4
    assert waits == [1.0, 2.0, 4.0]


def test_404_is_not_retried(server: Fake) -> None:
    server.script = [Reply(404, b"not found")]
    client, waits = make(server)
    with pytest.raises(AsanaAPIError) as ei:
        client.request_json("GET", "/x")
    assert ei.value.status_code == 404
    assert ei.value.body == "not found"
    assert len(server.requests) == 1
    assert waits == []


def test_persistent_500_raises_api_error(server: Fake) -> None:
    server.script = [Reply(500, b"boom")]
    client, _ = make(server)
    with pytest.raises(AsanaAPIError) as ei:
        client.request_json("GET", "/x")
    assert not isinstance(ei.value, AsanaRateLimitError)
    assert ei.value.status_code == 500


def test_read_timeout_retried_then_raises(server: Fake) -> None:
    server.script = [Reply(hold=True)]
    client, waits = make(server, timeout=0.2)
    with pytest.raises(AsanaAPIError, match="read timed out"):
        client.request_json("GET", "/x")
    assert len(server.requests) == 3
    assert waits == [1.0, 2.0]


def test_write_timeout_not_retried(server: Fake) -> None:
    server.script = [Reply(hold=True)]
    client, waits = make(server, role="writer", timeout=0.2)
    with pytest.raises(AsanaAPIError, match="write timed out"):
        client.request_json("POST", "/x", body={"a": 1})
    assert len(server.requests) == 1
    assert waits == []


@pytest.mark.parametrize(
    ("raw", "message"),
    [(b"not json", "not valid JSON"), (b"[1, 2]", "not a JSON object")],
)
def test_bad_payload(server: Fake, raw: bytes, message: str) -> None:
    server.script = [Reply(body=raw)]
    client, _ = make(server)
    with pytest.raises(AsanaAPIError, match=message) as ei:
        client.request_json("GET", "/x")
    assert ei.value.body == raw.decode()


def test_config_errors() -> None:
    with pytest.raises(AsanaConfigError):
        AsanaClient("")
    with pytest.raises(AsanaConfigError):
        AsanaClient("t", role="admin")  # type: ignore[arg-type]


def test_defaults() -> None:
    client = AsanaClient("t")
    assert client._base_url == BASE
    assert client._sleep is time.sleep
    assert client._timeout == 60


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_post_5xx_is_not_retried(server: Fake, status: int) -> None:
    server.script = [Reply(status)]
    client, waits = make(server, role="writer")
    with pytest.raises(AsanaAPIError) as ei:
        client.request_json("POST", "/tasks", body={"name": "x"})
    assert ei.value.status_code == status
    assert len(server.requests) == 1
    assert waits == []


def test_post_429_is_retried(server: Fake) -> None:
    server.script = [Reply(429), Reply(body=b'{"ok": 1}')]
    client, waits = make(server, role="writer")
    assert client.request_json("POST", "/tasks", body={"name": "x"}) == {"ok": 1}
    assert len(server.requests) == 2
    assert waits == [1.0]


@pytest.mark.parametrize(("method", "role"), [("GET", "reader"), ("POST", "writer")])
def test_connection_refused_raises_api_error(method: str, role: str) -> None:
    waits: list[float] = []
    client = AsanaClient(
        "test-token",
        role=role,  # type: ignore[arg-type]
        base_url=f"http://127.0.0.1:{closed_port()}",
        sleep=waits.append,
        timeout=5.0,
    )
    body = {"name": "x"} if method == "POST" else None
    with pytest.raises(AsanaAPIError) as ei:
        client.request_json(method, "/tasks", body=body)
    assert ei.value.status_code is None
    assert ei.value.body is None
    assert isinstance(ei.value.__cause__, (OSError, urllib.error.URLError))
    assert waits == []


@pytest.mark.parametrize(("method", "role"), [("GET", "reader"), ("POST", "writer")])
def test_connection_closed_before_reply_raises_api_error(
    server: Fake, method: str, role: str
) -> None:
    server.script = [Reply(drop=True)]
    client, _ = make(server, role=role)
    body = {"name": "x"} if method == "POST" else None
    with pytest.raises(AsanaAPIError) as ei:
        client.request_json(method, "/tasks", body=body)
    assert ei.value.status_code is None
    assert ei.value.__cause__ is not None
    assert len(server.requests) == 1


def test_retry_after_is_honored(server: Fake) -> None:
    server.script = [Reply(429, headers={"Retry-After": "90"}), Reply(body=b'{"ok": 1}')]
    client, waits = make(server)
    assert client.request_json("GET", "/tasks/1") == {"ok": 1}
    assert waits == [90.0]


@pytest.mark.parametrize("headers", [{}, {"Retry-After": "soon"}, {"Retry-After": "-5"}, {"Retry-After": "1.5"}])
def test_retry_after_missing_or_unreadable_uses_backoff(server: Fake, headers: dict[str, str]) -> None:
    server.script = [Reply(429, headers=headers), Reply(429, headers=headers), Reply(body=b'{"ok": 1}')]
    client, waits = make(server)
    assert client.request_json("GET", "/tasks/1") == {"ok": 1}
    assert waits == [1.0, 2.0]
