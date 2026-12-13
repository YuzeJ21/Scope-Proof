"""The owner gate covers transport routes before any workbench operation."""

import asyncio
import base64
import os
from dataclasses import dataclass

import httpx
import pytest
from starlette.responses import JSONResponse
from starlette.testclient import TestClient, WebSocketDenialResponse
from starlette.types import Message, Scope

from apps.pilot import access

ORIGIN = "https://pilot.example.test:8443"
USERNAME = "pilot-owner"
PASSWORD = "constructed-only-password"
PATHS = ("/", "/media/known-download.html", "/_stcore/upload_file/session/file", "/_stcore/stream")


@dataclass(frozen=True)
class _Config:
    owner_username: str = USERNAME
    origin: str = ORIGIN
    session_seconds: int = 60

    def verify_password(self, value: str) -> bool:
        return value == PASSWORD


def _authorization(username=USERNAME, password=PASSWORD):
    return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()


def _request(path="/", *, method="GET", headers=(), scheme="https", config=None):
    calls = []

    async def child(scope, receive, send):
        calls.append(scope)
        response = JSONResponse({
            "path": scope["path"],
            "headers": [[key.decode(), value.decode()] for key, value in scope["headers"]],
        }, headers={"cache-control": "public, max-age=3600"})
        await response(scope, receive, send)

    async def run():
        app = access.OwnerAccessMiddleware(child, config or _Config())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=ORIGIN.replace("https:", f"{scheme}:", 1),
        ) as client:
            return await client.request(method, path, headers=headers)

    return asyncio.run(run()), calls


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT", "POST", "DELETE", "OPTIONS"])
def test_every_http_transport_route_requires_owner(path, method):
    response, calls = _request(path, method=method, headers={"origin": ORIGIN})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == (
        'Basic realm="ScopeProof owner pilot", charset="UTF-8"'
    )
    assert response.headers["cache-control"] == "no-store"
    assert calls == []


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT", "POST", "DELETE", "OPTIONS"])
def test_owner_reaches_transport_with_credentials_removed_and_no_cache(path, method):
    response, calls = _request(path, method=method, headers={
        "authorization": _authorization(), "origin": ORIGIN,
        "x-forwarded-user": "another-owner", "x-auth-request-user": "another-owner",
        "x-authenticated-sub": "another-owner", "remote-user": "another-owner",
        "forwarded": "host=evil.test;proto=https", "proxy-authorization": "secret-proxy",
        "cookie": "_xsrf=constructed-cookie", "x-xsrftoken": "constructed-xsrf",
    })
    assert response.status_code == 200
    assert len(calls) == 1
    assert response.headers["cache-control"] == "no-store"
    if method != "HEAD":
        child_headers = dict(response.json()["headers"])
        assert "authorization" not in child_headers
        assert not any(key.startswith(("x-auth", "x-forwarded")) for key in child_headers)
        assert not any(
            key in child_headers for key in ("remote-user", "forwarded", "proxy-authorization")
        )
        assert child_headers["cookie"] == "_xsrf=constructed-cookie"
        assert child_headers["x-xsrftoken"] == "constructed-xsrf"
    assert PASSWORD not in response.text


@pytest.mark.parametrize("credential", [
    "", "Bearer supplied-token", "Basic", "Basic ", "Basic !!!!",
    "Basic Zm9v", "Basic Zm9vOg==", "Basic Og==", "Basic  Zm9vOmJhcg==",
    "Basic Zm9vOmJhcg==\t", "Basic " + "YQ==" * 1500,
    "Basic " + base64.b64encode(b"\xff:password").decode(),
    "Basic " + base64.b64encode(b"pilot-owner:password\n").decode(),
    _authorization(password="wrong-password"), _authorization(username="another-owner"),
])
def test_malformed_or_other_credentials_fail_closed(credential):
    response, calls = _request(headers={"authorization": credential})
    assert response.status_code == 401
    assert calls == []
    assert credential not in response.text or credential == ""


@pytest.mark.parametrize("headers", [
    [("authorization", _authorization()), ("authorization", _authorization())],
    [("authorization", _authorization()), ("host", "evil.test")],
    [("authorization", _authorization()), ("host", "pilot.example.test:8443"),
     ("host", "pilot.example.test:8443")],
    [("authorization", _authorization()), ("origin", ORIGIN), ("origin", ORIGIN)],
    [("authorization", _authorization()), ("origin", "https://evil.test")],
    [("authorization", _authorization()), ("origin", "null")],
])
def test_ambiguous_authorization_host_and_origin_never_reach_child(headers):
    response, calls = _request(headers=headers)
    assert response.status_code in {401, 403}
    assert calls == []


@pytest.mark.parametrize("method", ["PUT", "POST", "PATCH", "DELETE"])
def test_unsafe_method_requires_origin_even_with_owner_credentials(method):
    response, calls = _request(method=method, headers={"authorization": _authorization()})
    assert response.status_code == 403
    assert calls == []


def test_forwarded_tls_and_host_headers_do_not_authorize_cleartext():
    response, calls = _request(scheme="http", headers={
        "authorization": _authorization(), "x-forwarded-proto": "https",
        "x-forwarded-host": "pilot.example.test:8443", "origin": ORIGIN,
    })
    assert response.status_code == 403
    assert "www-authenticate" not in response.headers
    assert calls == []


def test_verifier_exceptions_do_not_disclose_credentials(capsys, caplog):
    class BrokenConfig(_Config):
        def verify_password(self, value):
            raise ValueError(f"do not disclose {value}")

    response, calls = _request(config=BrokenConfig(), headers={"authorization": _authorization()})
    assert response.status_code == 401 and calls == []
    assert PASSWORD not in response.text + capsys.readouterr().out + caplog.text


async def _echo_websocket(scope, receive, send):
    assert (await receive())["type"] == "websocket.connect"
    await send({"type": "websocket.accept"})
    await send({
        "type": "websocket.send", "text": ",".join(key.decode() for key, _ in scope["headers"]),
    })
    await send({"type": "websocket.close", "code": 1000})


def test_websocket_owner_uses_the_same_gate_and_stripped_headers():
    app = access.OwnerAccessMiddleware(_echo_websocket, _Config())
    client = TestClient(app, base_url=ORIGIN)
    with client.websocket_connect(
        "wss://pilot.example.test:8443/_stcore/stream",
        headers={
            "authorization": _authorization(), "origin": ORIGIN, "x-auth-request-user": "spoof",
        },
    ) as websocket:
        header_names = websocket.receive_text().split(",")
        assert "authorization" not in header_names
        assert "x-auth-request-user" not in header_names


@pytest.mark.parametrize("headers", [
    {}, {"authorization": _authorization()},
    {"authorization": _authorization(password="incorrect"), "origin": ORIGIN},
    {"authorization": _authorization(), "origin": "https://evil.test"},
    {"authorization": _authorization(), "origin": ORIGIN, "host": "evil.test"},
])
def test_websocket_denial_is_an_http_403_and_does_not_call_child(headers):
    async def forbidden_child(scope, receive, send):
        raise AssertionError("Denied connections must not reach the workbench")

    app = access.OwnerAccessMiddleware(forbidden_child, _Config())
    # Avoid starting the child lifespan; this test only exercises WebSocket transport.
    client = TestClient(app, base_url=ORIGIN)
    with pytest.raises(WebSocketDenialResponse) as denied, client.websocket_connect(
        "wss://pilot.example.test:8443/_stcore/stream", headers=headers,
    ):
        pass
    assert denied.value.status_code == 403
    assert denied.value.headers["cache-control"] == "no-store"


def _websocket_scope(*, extension=True, scheme="wss", authorized=True) -> Scope:
    return {
        "type": "websocket", "scheme": scheme, "path": "/_stcore/stream",
        "headers": [
            (b"host", b"pilot.example.test:8443"), (b"origin", ORIGIN.encode()),
            (b"authorization", _authorization().encode() if authorized else b"Basic invalid"),
        ],
        "extensions": {"websocket.http.response": {}} if extension else {},
    }


def test_websocket_without_denial_extension_closes_without_accepting():
    async def run():
        async def forbidden_child(scope, receive, send):
            raise AssertionError("Denied connection reached child")

        sent = []

        async def receive():
            return {"type": "websocket.connect"}

        async def send(message):
            sent.append(message)

        await access.OwnerAccessMiddleware(forbidden_child, _Config())(
            _websocket_scope(extension=False, authorized=False), receive, send,
        )
        assert sent == [{"type": "websocket.close", "code": 1008, "reason": "Access denied."}]

    asyncio.run(run())


@pytest.mark.skipif(os.name != "posix", reason="pilot requires POSIX permissions")
def test_initialized_pilot_credentials_authenticate_without_exposing_config(tmp_path):
    from apps.pilot.config import initialize_pilot

    config = initialize_pilot(
        tmp_path / "pilot.json", tmp_path / "reviews", password=PASSWORD,
        owner_username=USERNAME, origin=ORIGIN,
    )
    response, calls = _request(config=config, headers={"authorization": _authorization()})
    assert response.status_code == 200 and len(calls) == 1
    for wrong in (
        _authorization(username="another-owner"), _authorization(password="wrong-password"),
    ):
        denied, calls = _request(config=config, headers={"authorization": wrong})
        assert denied.status_code == 401 and calls == []
    assert PASSWORD not in (tmp_path / "pilot.json").read_text()
    assert config.password_hash not in response.text
    assert config.password_salt not in response.text


def test_idle_websocket_is_closed_at_session_deadline_and_child_is_cancelled(monkeypatch):
    async def run():
        accepted = asyncio.Event()
        expiry = asyncio.Event()
        cancelled = asyncio.Event()
        sent: list[Message] = []
        received = asyncio.Queue()
        await received.put({"type": "websocket.connect"})

        async def child(scope, receive, send):
            assert (await receive())["type"] == "websocket.connect"
            await send({"type": "websocket.accept"})
            accepted.set()
            try:
                await receive()
            finally:
                cancelled.set()

        async def timer(seconds):
            assert seconds == 60
            await expiry.wait()

        async def send(message):
            sent.append(message)

        monkeypatch.setattr(access, "_wait_for_session_expiry", timer)
        task = asyncio.create_task(access.OwnerAccessMiddleware(child, _Config())(
            _websocket_scope(), received.get, send,
        ))
        await asyncio.wait_for(accepted.wait(), 1)
        expiry.set()
        await asyncio.wait_for(task, 1)
        assert sent[0]["type"] == "websocket.accept"
        assert sent[-1]["type"] == "websocket.close" and sent[-1]["code"] == 1008
        assert cancelled.is_set()

    asyncio.run(run())


def test_message_delivered_after_deadline_never_reaches_workbench(monkeypatch):
    async def run():
        clock = [1000.0]
        accepted = asyncio.Event()
        received = asyncio.Queue()
        await received.put({"type": "websocket.connect"})
        sent = []
        workbench_messages = []

        async def child(scope, receive, send):
            await receive()
            await send({"type": "websocket.accept"})
            accepted.set()
            workbench_messages.append(await receive())

        async def timer(seconds):
            await asyncio.Event().wait()

        async def send(message):
            sent.append(message)

        monkeypatch.setattr(access, "_connection_time", lambda: clock[0])
        monkeypatch.setattr(access, "_wait_for_session_expiry", timer)
        task = asyncio.create_task(access.OwnerAccessMiddleware(child, _Config())(
            _websocket_scope(), received.get, send,
        ))
        await asyncio.wait_for(accepted.wait(), 1)
        clock[0] += 60
        await received.put({"type": "websocket.receive", "text": "late mutation"})
        await asyncio.wait_for(task, 1)
        assert workbench_messages == []
        assert sent[-1]["type"] == "websocket.close" and sent[-1]["code"] == 1008

    asyncio.run(run())
