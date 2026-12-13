"""An active owner pilot never recreates or writes into a lost replacement volume."""

import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette
from streamlit.runtime.media_file_storage import MediaFileKind
from streamlit.runtime.memory_media_file_storage import MemoryMediaFileStorage
from streamlit.web.server.starlette.starlette_routes import create_media_routes

from apps.pilot.access import OwnerAccessMiddleware
from apps.pilot.config import MARKER, initialize_pilot, load_config
from apps.pilot.storage import (
    PILOT_BINDING_ENV,
    BoundPilotReviewStore,
    PilotStoreUnavailable,
    StoreGuardMiddleware,
    bind_store,
    workbench_store,
)
from scopeproof_core.storage.json_store import JsonReviewStore

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="owner pilot requires POSIX volume binding",
)
_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def volume(tmp_path):
    directory = tmp_path / "reviews"
    config = initialize_pilot(
        tmp_path / "owner.json", directory, password="CONSTRUCTED-owner-password-123456789",
    )
    raw = (_ROOT / "docs/examples/ci-handoff/source/inputs/B-review.json").read_bytes()
    state = JsonReviewStore.decode_record(raw.decode(), require_recorded_facts=True)
    record = directory / f"{state.review.review_id}.json"
    record.write_bytes(raw)
    return directory, bind_store(config), state, raw


def _lose_volume(volume, *, replace=False):
    directory, *_ = volume
    marker = (directory / MARKER).read_bytes()
    moved = directory.with_name("displaced-reviews")
    directory.rename(moved)
    if replace:
        directory.mkdir(mode=0o700)
        (directory / MARKER).write_bytes(marker)
    return moved


def test_bound_store_preserves_normal_validation_and_saved_review_state(volume):
    directory, binding, state, _ = volume
    store = BoundPilotReviewStore(binding)
    assert store.load(state.review.review_id) == state
    store.save(state)
    assert JsonReviewStore(directory).load(state.review.review_id) == state
    assert store.load(state.review.review_id).bundle.gate == state.bundle.gate
    assert not store.load(state.review.review_id).review.final_acceptance


@pytest.mark.parametrize("replace", [False, True])
def test_lost_or_replaced_live_volume_never_gets_recreated_or_mutated(volume, replace):
    directory, binding, state, raw = volume
    store = BoundPilotReviewStore(binding)
    moved = _lose_volume(volume, replace=replace)
    with pytest.raises(PilotStoreUnavailable):
        store.save(state)
    with pytest.raises(PilotStoreUnavailable):
        store.list_review_ids()
    assert (moved / f"{state.review.review_id}.json").read_bytes() == raw
    if replace:
        assert set(p.name for p in directory.iterdir()) == {MARKER}
    else:
        assert not directory.exists()


@pytest.mark.parametrize("damage", ["missing", "identity", "owner", "symlink", "permissions"])
def test_active_marker_and_private_directory_changes_fail_closed(volume, damage, tmp_path):
    directory, binding, state, raw = volume
    store = BoundPilotReviewStore(binding)
    marker = directory / MARKER
    if damage == "missing":
        marker.unlink()
    elif damage == "permissions":
        directory.chmod(0o750)
    elif damage == "symlink":
        original = tmp_path / "marker-copy"
        marker.rename(original)
        marker.symlink_to(original)
    else:
        payload = json.loads(marker.read_bytes())
        payload["storage_id" if damage == "identity" else "owner_username"] = (
            "f" * 32 if damage == "identity" else "different-owner"
        )
        marker.write_text(json.dumps(payload))
    with pytest.raises(PilotStoreUnavailable):
        store.save(state)
    assert (directory / f"{state.review.review_id}.json").read_bytes() == raw


@pytest.mark.parametrize("source", ["marker", "binding"])
def test_duplicate_storage_identity_blocks_live_access(volume, monkeypatch, source):
    directory, binding, state, raw = volume
    marker = directory / MARKER
    prefix = '{"storage_id":"' + "0" * 32 + '",'
    payload = binding.model_dump_json()
    if source == "marker":
        marker.write_text(prefix + marker.read_text()[1:])
    else:
        payload = prefix + payload[1:]
    monkeypatch.setenv(PILOT_BINDING_ENV, payload)

    with pytest.raises(PilotStoreUnavailable):
        workbench_store(directory)
    assert (directory / f"{state.review.review_id}.json").read_bytes() == raw


def test_workbench_binding_is_explicit_and_never_falls_back(volume, tmp_path, monkeypatch):
    directory, binding, state, _ = volume
    monkeypatch.delenv(PILOT_BINDING_ENV, raising=False)
    assert type(workbench_store(directory)) is JsonReviewStore
    monkeypatch.setenv(PILOT_BINDING_ENV, binding.model_dump_json())
    store = workbench_store(directory)
    assert isinstance(store, BoundPilotReviewStore)
    assert store.load(state.review.review_id) == state
    other = tmp_path / "other"
    with pytest.raises(PilotStoreUnavailable):
        workbench_store(other)
    assert not other.exists()
    _lose_volume(volume)
    with pytest.raises(PilotStoreUnavailable):
        workbench_store(directory)
    assert not directory.exists()


@pytest.mark.parametrize("raw", ["", "{", "null", "{}", "x" * 8193])
def test_invalid_binding_environment_never_creates_an_unbound_store(tmp_path, monkeypatch, raw):
    monkeypatch.setenv(PILOT_BINDING_ENV, raw)
    directory = tmp_path / "must-not-exist"
    with pytest.raises(PilotStoreUnavailable):
        workbench_store(directory)
    assert not directory.exists()


@pytest.mark.parametrize("field,value", [("device", True), ("inode", 0),
    ("storage_dir", "relative"), ("client_secret", "CONSTRUCTED_NEVER_DISPLAY")])
def test_binding_contract_rejects_wrong_types_or_extra_fields(volume, monkeypatch, field, value):
    directory, binding, *_ = volume
    payload = binding.model_dump()
    payload[field] = value
    monkeypatch.setenv(PILOT_BINDING_ENV, json.dumps(payload))
    with pytest.raises(PilotStoreUnavailable) as error:
        workbench_store(directory)
    assert "CONSTRUCTED_NEVER_DISPLAY" not in str(error.value)


def test_http_guard_denies_lost_volume_without_delegating_to_application(volume):
    _, binding, *_ = volume
    calls = []
    messages = []

    async def application(scope, receive, send):
        calls.append(scope)

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        messages.append(message)

    _lose_volume(volume)
    asyncio.run(StoreGuardMiddleware(application, binding)(
        {"type": "http", "method": "GET"}, receive, send,
    ))
    assert calls == []
    assert messages[0]["status"] == 503
    assert (b"cache-control", b"no-store") in messages[0]["headers"]
    assert messages[1]["body"] == b"Pilot storage unavailable."


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_native_media_response_is_withheld_if_volume_is_lost_before_start(
    volume, monkeypatch, method,
):
    directory, binding, state, review_bytes = volume
    config = load_config(directory.parent / "owner.json")
    media = MemoryMediaFileStorage("/media")
    report = b"Constructed report from the cached download"
    file_id = media.load_and_get_id(
        report, "application/octet-stream", MediaFileKind.DOWNLOADABLE, filename="report.html",
    )
    url = media.get_url(file_id)
    original_lookup = media.get_file
    displaced = []

    def lookup_then_lose_volume(file_id):
        cached = original_lookup(file_id)
        if not displaced:
            displaced.append(_lose_volume(volume))
        return cached

    monkeypatch.setattr(media, "get_file", lookup_then_lose_volume)
    inner = Starlette(routes=create_media_routes(media, None))
    app = OwnerAccessMiddleware(StoreGuardMiddleware(inner, binding), config=config)

    async def download():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=config.origin,
        ) as client:
            return await client.request(
                method, url, headers={"origin": config.origin},
                auth=(config.owner_username, "CONSTRUCTED-owner-password-123456789"),
            )

    response = asyncio.run(download())

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.content == (b"" if method == "HEAD" else b"Pilot storage unavailable.")
    moved, = displaced
    assert (moved / f"{state.review.review_id}.json").read_bytes() == review_bytes
    assert not directory.exists()


@pytest.mark.parametrize("loss_point", ["before-receive", "after-receive", "before-send"])
def test_websocket_guard_closes_when_volume_changes_during_active_journey(volume, loss_point):
    _, binding, *_ = volume
    messages = []
    child_stopped = []

    async def application(scope, receive, send):
        try:
            await send({"type": "websocket.accept"})
            if loss_point == "before-receive":
                _lose_volume(volume)
            await receive()
            if loss_point == "before-send":
                _lose_volume(volume)
            await send({"type": "websocket.send", "text": "MUST_NOT_BE_DELIVERED"})
        finally:
            child_stopped.append(True)

    async def receive():
        if loss_point == "after-receive":
            _lose_volume(volume)
        return {"type": "websocket.receive", "text": "constructed user interaction"}

    async def send(message):
        messages.append(message)

    asyncio.run(StoreGuardMiddleware(application, binding)({"type": "websocket"}, receive, send))
    assert messages == [
        {"type": "websocket.accept"},
        {"type": "websocket.close", "code": 1008, "reason": "Pilot storage unavailable."},
    ]
    assert child_stopped == [True]


def test_websocket_child_cannot_swallow_lost_store_and_continue_sending(volume):
    _, binding, *_ = volume
    messages = []
    child_stopped = []

    async def application(scope, receive, send):
        try:
            await send({"type": "websocket.accept"})
            _lose_volume(volume)
            while True:
                try:
                    await receive()
                except PilotStoreUnavailable:
                    continue
        finally:
            child_stopped.append(True)

    async def receive():
        return {"type": "websocket.receive", "text": "unused"}

    async def send(message):
        messages.append(message)

    async def run():
        await asyncio.wait_for(
            StoreGuardMiddleware(application, binding)({"type": "websocket"}, receive, send),
            timeout=2,
        )

    asyncio.run(run())
    assert messages[-1]["type"] == "websocket.close" and messages[-1]["code"] == 1008
    assert child_stopped == [True]
