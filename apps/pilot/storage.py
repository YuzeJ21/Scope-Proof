"""Bind a running pilot to one existing private volume, never an empty fallback."""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from apps.pilot.config import (
    MARKER,
    PilotConfig,
    StoreIdentity,
    _absolute_path,
    _private_directory,
    validate_storage,
)
from scopeproof_core.storage.atomic_files import read_text_no_follow
from scopeproof_core.storage.json_store import JsonReviewStore, UnsafeReviewStore

PILOT_BINDING_ENV = "SCOPEPROOF_PILOT_STORE_BINDING"
_MAX_BINDING_BYTES = 8192
_UNAVAILABLE = "Pilot storage is unavailable. Stop the pilot and verify its volume."
_NO_STORE = [(b"cache-control", b"no-store"), (b"pragma", b"no-cache")]


class PilotStoreUnavailable(UnsafeReviewStore):
    """The original bound volume or its owner marker is no longer available."""


class PilotStoreBinding(BaseModel):
    """Volatile process binding, re-created only after explicit pilot startup checks."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    storage_dir: str
    storage_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    owner_username: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    device: int = Field(ge=0)
    inode: int = Field(gt=0)

    _validate_path = field_validator("storage_dir")(_absolute_path)

    def require_available(self) -> Path:
        try:
            directory = _private_directory(Path(self.storage_dir))
            metadata = directory.stat(follow_symlinks=False)
            if (
                (metadata.st_dev, metadata.st_ino) != (self.device, self.inode)
                or stat.S_IMODE(metadata.st_mode) != 0o700
            ):
                raise ValueError("pilot volume differs")
            marker = StoreIdentity.model_validate_json(read_text_no_follow(
                directory / MARKER, max_bytes=1024,
            ))
            if (marker.storage_id, marker.owner_username) != (
                self.storage_id, self.owner_username,
            ):
                raise ValueError("pilot marker differs")
            after = directory.stat(follow_symlinks=False)
            if (after.st_dev, after.st_ino) != (self.device, self.inode):
                raise ValueError("pilot volume changed")
        except (OSError, ValueError):
            raise PilotStoreUnavailable(_UNAVAILABLE) from None
        return directory


def bind_store(config: PilotConfig) -> PilotStoreBinding:
    directory = validate_storage(config)
    metadata = directory.stat(follow_symlinks=False)
    binding = PilotStoreBinding(
        storage_dir=str(directory), storage_id=config.storage_id,
        owner_username=config.owner_username, device=metadata.st_dev, inode=metadata.st_ino,
    )
    binding.require_available()
    return binding


class BoundPilotReviewStore(JsonReviewStore):
    """Keep all existing record/gate behavior while refusing a lost bound directory."""

    def __init__(self, binding: PilotStoreBinding) -> None:
        self.binding = PilotStoreBinding.model_validate(binding.model_dump(mode="python"))
        self.binding.require_available()
        super().__init__(Path(self.binding.storage_dir))

    def _require_safe_directory(self) -> None:
        self.binding.require_available()
        super()._require_safe_directory()


def workbench_store(directory: Path) -> JsonReviewStore:
    raw = os.environ.get(PILOT_BINDING_ENV)
    if raw is None:
        return JsonReviewStore(directory)
    try:
        if len(raw.encode("utf-8")) > _MAX_BINDING_BYTES:
            raise ValueError("pilot binding exceeds its bound")
        binding = PilotStoreBinding.model_validate_json(raw)
        if str(directory) != binding.storage_dir:
            raise ValueError("workbench path differs from bound pilot volume")
        return BoundPilotReviewStore(binding)
    except (OSError, ValueError):
        raise PilotStoreUnavailable(_UNAVAILABLE) from None


async def _http_unavailable(scope: Scope, send: Send) -> None:
    body = b"Pilot storage unavailable."
    await send({
        "type": "http.response.start", "status": 503,
        "headers": [*_NO_STORE, (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii"))],
    })
    await send({"type": "http.response.body", "body": b"" if scope.get("method") == "HEAD"
                else body})


class StoreGuardMiddleware:
    """Inner storage guard; the owner-authentication middleware remains outermost."""

    def __init__(self, app: ASGIApp, binding: PilotStoreBinding) -> None:
        self.app = app
        self.binding = PilotStoreBinding.model_validate(binding.model_dump(mode="python"))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] not in {"http", "websocket"}:
            raise RuntimeError("Unsupported ASGI connection type")
        try:
            self.binding.require_available()
        except PilotStoreUnavailable:
            if scope["type"] == "http":
                await _http_unavailable(scope, send)
            else:
                await send({"type": "websocket.close", "code": 1008,
                            "reason": "Pilot storage unavailable."})
            return
        if scope["type"] == "http":
            await self._http(scope, receive, send)
            return
        await self._websocket(scope, receive, send)

    async def _http(self, scope: Scope, receive: Receive, send: Send) -> None:
        refused = False

        async def guarded_send(message: Message) -> None:
            nonlocal refused
            if refused:
                return
            # Cached media can reach this point after the bound volume disappears.
            if message["type"] == "http.response.start":
                try:
                    self.binding.require_available()
                except PilotStoreUnavailable:
                    refused = True
                    await _http_unavailable(scope, send)
                    return
            await send(message)

        await self.app(scope, receive, guarded_send)

    async def _websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        lost = asyncio.Event()
        closed = False

        async def require_store() -> None:
            try:
                self.binding.require_available()
            except PilotStoreUnavailable:
                lost.set()
                # Let the supervisor stop a child that catches its guard exception.
                await asyncio.sleep(0)
                raise

        async def guarded_receive() -> Message:
            nonlocal closed
            await require_store()
            message = await receive()
            if message["type"] == "websocket.disconnect":
                closed = True
            await require_store()
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal closed
            await require_store()
            if message["type"] == "websocket.close":
                closed = True
            await send(message)

        child = asyncio.create_task(self.app(scope, guarded_receive, guarded_send))
        watcher = asyncio.create_task(lost.wait())
        try:
            done, _ = await asyncio.wait({child, watcher}, return_when=asyncio.FIRST_COMPLETED)
            error = child.exception() if child in done and not child.cancelled() else None
            if watcher in done or isinstance(error, PilotStoreUnavailable):
                if not closed:
                    closed = True
                    await send({"type": "websocket.close", "code": 1008,
                                "reason": "Pilot storage unavailable."})
            elif error is not None:
                raise error
        finally:
            for task in (child, watcher):
                if not task.done():
                    task.cancel()
            await asyncio.gather(child, watcher, return_exceptions=True)
