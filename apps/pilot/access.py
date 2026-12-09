"""Single-owner transport authentication around every pilot ASGI route."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send

if TYPE_CHECKING:
    from apps.pilot.config import PilotConfig

MAX_AUTHORIZATION_BYTES = 4096
MAX_CREDENTIAL_BYTES = 2048
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_STRIPPED_HEADERS = frozenset({
    b"authorization", b"proxy-authorization", b"proxy-authenticate", b"forwarded",
    b"remote-user", b"x-real-ip", b"x-user", b"x-user-id", b"x-owner",
    b"x-scopeproof-owner", b"x-scopeproof-user",
})
_STRIPPED_PREFIXES = (b"x-auth-", b"x-authenticated-", b"x-forwarded-")
_NO_STORE = [(b"cache-control", b"no-store"), (b"pragma", b"no-cache")]


class _SessionExpired(Exception):
    """Internal control flow for a connection that has reached its deadline."""


async def _wait_for_session_expiry(seconds: int) -> None:
    """Keep one bounded timer per authenticated WebSocket connection."""
    await asyncio.sleep(seconds)


def _connection_time() -> float:
    return asyncio.get_running_loop().time()


def _header_values(scope: Scope, name: bytes) -> list[bytes]:
    return [value for key, value in scope.get("headers", []) if key.lower() == name]


def _clean_scope(scope: Scope) -> Scope:
    cleaned = dict(scope)
    cleaned["headers"] = [
        (key, value)
        for key, value in scope.get("headers", [])
        if key.lower() not in _STRIPPED_HEADERS
        and not key.lower().startswith(_STRIPPED_PREFIXES)
    ]
    return cleaned


def _no_store(message: Message) -> Message:
    copied = dict(message)
    copied["headers"] = [
        (key, value) for key, value in message.get("headers", [])
        if key.lower() not in {b"cache-control", b"pragma"}
    ] + list(_NO_STORE)
    return copied


async def _deny(scope: Scope, receive: Receive, send: Send, status: int) -> None:
    if scope["type"] == "websocket":
        event = await receive()
        if event["type"] == "websocket.disconnect":
            return
        if "websocket.http.response" in scope.get("extensions", {}):
            await send({
                "type": "websocket.http.response.start", "status": 403,
                "headers": list(_NO_STORE),
            })
            await send({"type": "websocket.http.response.body", "body": b"Access denied."})
        else:
            await send({"type": "websocket.close", "code": 1008, "reason": "Access denied."})
        return

    headers = [*_NO_STORE, (b"content-type", b"text/plain; charset=utf-8")]
    if status == 401:
        headers.append((
            b"www-authenticate", b'Basic realm="ScopeProof owner pilot", charset="UTF-8"',
        ))
    body = b"Authentication required." if status == 401 else b"Access denied."
    headers.append((b"content-length", str(len(body)).encode("ascii")))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({
        "type": "http.response.body", "body": b"" if scope.get("method") == "HEAD" else body,
    })


class OwnerAccessMiddleware:
    """Require TLS, canonical origin and one owner's Basic credentials on all routes.

    Credentials are checked for each HTTP request and WebSocket handshake. An
    authenticated WebSocket has a fixed maximum lifetime, including when idle.
    Identity and proxy headers supplied by the caller never reach the child app.
    """

    def __init__(self, app: ASGIApp, config: PilotConfig) -> None:
        self.app = app
        self.config = config
        self._host = urlsplit(config.origin).netloc.encode("ascii").lower()

    def _valid_origin(self, scope: Scope) -> bool:
        expected_scheme = "wss" if scope["type"] == "websocket" else "https"
        if scope.get("scheme") != expected_scheme:
            return False
        hosts = _header_values(scope, b"host")
        if len(hosts) != 1 or hosts[0].lower() != self._host:
            return False
        origins = _header_values(scope, b"origin")
        if len(origins) > 1:
            return False
        needs_origin = scope["type"] == "websocket" or scope.get("method") not in _SAFE_METHODS
        if not origins:
            return not needs_origin
        return origins[0] == self.config.origin.encode("ascii")

    def _authorized(self, scope: Scope) -> bool:
        headers = _header_values(scope, b"authorization")
        if len(headers) != 1 or len(headers[0]) > MAX_AUTHORIZATION_BYTES:
            return False
        parts = headers[0].split(b" ")
        if len(parts) != 2 or parts[0].lower() != b"basic":
            return False
        try:
            raw = base64.b64decode(parts[1], validate=True)
            if (
                not raw or len(raw) > MAX_CREDENTIAL_BYTES
                or base64.b64encode(raw) != parts[1]
                or any(value < 32 or value == 127 for value in raw)
            ):
                return False
            username, password = raw.decode("utf-8").split(":", 1)
            if not username or not password:
                return False
        except (ValueError, UnicodeError, binascii.Error):
            return False
        owner_matches = hmac.compare_digest(
            username.encode("utf-8"), self.config.owner_username.encode("utf-8"),
        )
        try:
            # Verify even for another username; do not expose a cheaper username path.
            password_matches = self.config.verify_password(password) is True
        except Exception:
            # Do not expose verifier exceptions or credential input to responses/logs.
            return False
        return owner_matches and password_matches

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] not in {"http", "websocket"}:
            raise RuntimeError("Unsupported ASGI connection type")
        if not self._valid_origin(scope):
            await _deny(scope, receive, send, 403)
            return
        if not self._authorized(scope):
            await _deny(scope, receive, send, 401)
            return
        clean_scope = _clean_scope(scope)
        if scope["type"] == "http":
            async def guarded_http_send(message: Message) -> None:
                await send(
                    _no_store(message) if message["type"] == "http.response.start" else message,
                )

            await self.app(clean_scope, receive, guarded_http_send)
            return
        await self._websocket(clean_scope, receive, send)

    async def _websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        closed = False
        deadline = _connection_time() + self.config.session_seconds

        async def guarded_receive() -> Message:
            if closed or _connection_time() >= deadline:
                raise _SessionExpired
            message = await receive()
            if closed or _connection_time() >= deadline:
                raise _SessionExpired
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal closed
            if closed or _connection_time() >= deadline:
                raise _SessionExpired
            if message["type"] == "websocket.close" or (
                message["type"] == "websocket.http.response.body"
                and not message.get("more_body", False)
            ):
                closed = True
            await send(_no_store(message) if message["type"] == "websocket.accept" else message)

        child = asyncio.create_task(self.app(scope, guarded_receive, guarded_send))
        timer = asyncio.create_task(_wait_for_session_expiry(self.config.session_seconds))
        try:
            done, _ = await asyncio.wait({child, timer}, return_when=asyncio.FIRST_COMPLETED)
            expired = timer in done
            if child in done:
                error = child.exception()
                if isinstance(error, _SessionExpired):
                    expired = True
                elif error is not None:
                    raise error
            if expired and not closed:
                closed = True
                await send({
                    "type": "websocket.close", "code": 1008,
                    "reason": "Owner session expired. Reconnect to authenticate again.",
                })
        finally:
            for task in (child, timer):
                if not task.done():
                    task.cancel()
            await asyncio.gather(child, timer, return_exceptions=True)
