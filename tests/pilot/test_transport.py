"""Native Streamlit ASGI upload/download checks without a TCP listener.

The separate AppTest journey exercises the workbench controls. This test uses
the real WebSocket file-URL protocol, upload handler and media handler behind
the pilot gate; test-only manager inspection verifies their exact stored bytes.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "constructed-pilot-transport-password"
ROTATED_PASSWORD = "constructed-pilot-transport-rotated-password"


def _exercise(tmp: Path, root: Path, *, restart: bool) -> None:
    import base64
    from hashlib import sha256
    from zipfile import ZipFile

    from starlette.testclient import TestClient, WebSocketDenialResponse

    from apps.pilot.config import initialize_pilot, load_config
    from apps.pilot.server import create_pilot_app
    from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.storage.json_store import JsonReviewStore
    from scopeproof_core.storage.transfer import import_review

    config_path = tmp / "pilot.json"
    cert, key = tmp / "certificate.pem", tmp / "private-key.pem"
    packet = tmp / "walkthrough"
    archive_path = root / "docs/examples/ci-handoff/reader/constructed-ci-walkthrough.zip"
    with ZipFile(archive_path) as archive:
        originals = {name: archive.read(name) for name in archive.namelist()}
        assert len(originals) == 14
        if not restart:
            archive.extractall(packet)
    inputs = packet / "inputs"
    if restart:
        previous = load_config(config_path)
        previous_bytes = config_path.read_bytes()
        rotated_path = tmp / "pilot-rotated.json"
        initialize_pilot(
            rotated_path, Path(previous.storage_dir), password=ROTATED_PASSWORD,
            owner_username=previous.owner_username, origin=previous.origin,
        )
        config = load_config(rotated_path)
        assert config.storage_id == previous.storage_id
        assert config_path.read_bytes() == previous_bytes
        password = ROTATED_PASSWORD
    else:
        config = initialize_pilot(config_path, tmp / "reviews", password=PASSWORD)
        password = PASSWORD
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "1", "-subj", "/CN=localhost",
        ], capture_output=True, check=True, timeout=15)
        key.chmod(0o600)
        import_review(JsonReviewStore(Path(config.storage_dir)), inputs / "B-review.json")

    store = JsonReviewStore(Path(config.storage_dir))
    review_id = "c643e15d-4fce-45f6-975d-eff780a093d9"
    record = Path(config.storage_dir) / f"{review_id}.json"
    assert record.read_bytes() == originals["inputs/B-review.json"]
    app = create_pilot_app(config, certificate=cert, private_key=key)
    from streamlit import config as streamlit_config
    from streamlit.web.server.starlette.starlette_server_config import XSRF_COOKIE_NAME

    expected_options = {
        "browser.gatherUsageStats": False,
        "browser.serverAddress": config.hostname,
        "browser.serverPort": config.port,
        "server.enableCORS": True,
        "server.enableXsrfProtection": True,
        "server.enableStaticServing": False,
        "server.maxUploadSize": 68,
        "server.maxMessageSize": 68,
        "server.fileWatcherType": "none",
        "server.sslCertFile": str(cert),
        "server.sslKeyFile": str(key),
        "client.showErrorDetails": "none",
    }
    actual_options = {name: streamlit_config.get_option(name) for name in expected_options}
    assert actual_options == expected_options
    basic = "Basic " + base64.b64encode(f"{config.owner_username}:{password}".encode()).decode()
    auth_headers = {"authorization": basic, "origin": config.origin}

    with TestClient(app, base_url=config.origin) as client:
        for path in ("/", "/_stcore/health", "/media/known.html", "/_stcore/upload_file/x/y"):
            denied = client.get(path)
            assert denied.status_code == 401 and denied.headers["cache-control"] == "no-store"
            assert client.get(path, auth=("owner", "incorrect")).status_code == 401
        assert client.get("/", headers=auth_headers).status_code == 200
        health = client.get("/_stcore/health", headers=auth_headers)
        assert health.status_code == 200 and health.text == "ok"
        assert health.headers["cache-control"] == "no-store"
        assert client.get(
            "/", headers={**auth_headers, "host": "another-owner.test"},
        ).status_code == 403
        assert client.get(
            "/", headers={**auth_headers, "origin": "https://another-owner.test"},
        ).status_code == 403
        with pytest.raises(WebSocketDenialResponse) as denied, client.websocket_connect(
            "wss://localhost:8443/_stcore/stream", headers={"origin": config.origin},
        ):
            pass
        assert denied.value.status_code == 403

        xsrf = client.cookies.get(XSRF_COOKIE_NAME)
        assert xsrf, "The real health route must establish the native XSRF cookie"
        if restart:
            old_basic = "Basic " + base64.b64encode(
                f"{config.owner_username}:{PASSWORD}".encode()
            ).decode()
            retired = {**auth_headers, "authorization": old_basic}
            assert client.get("/", headers=retired).status_code == 401
            assert client.get("/_stcore/health", headers=retired).status_code == 401
            stream = "wss://localhost:8443/_stcore/stream"
            protocols = ["streamlit", xsrf]
            with pytest.raises(WebSocketDenialResponse) as denied, client.websocket_connect(
                stream, headers=retired, subprotocols=protocols,
            ):
                pass
            assert denied.value.status_code == 403
            with client.websocket_connect(stream, headers=auth_headers, subprotocols=protocols):
                pass
        else:
            from streamlit.proto.BackMsg_pb2 import BackMsg
            from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
            from streamlit.runtime import get_instance

            with client.websocket_connect(
                "wss://localhost:8443/_stcore/stream", headers=auth_headers,
                subprotocols=["streamlit", xsrf],
            ) as websocket:
                initialize = BackMsg()
                initialize.rerun_script.SetInParent()
                websocket.send_bytes(initialize.SerializeToString())
                for _ in range(100):
                    response = ForwardMsg.FromString(websocket.receive_bytes())
                    if response.HasField("new_session"):
                        break
                else:
                    raise AssertionError("Native WebSocket did not initialize the browser session")
                assert response.new_session.config.gather_usage_stats is False, (
                    "Pilot must disable usage statistics in the native browser session"
                )

                request = BackMsg()
                request.file_urls_request.request_id = "constructed-build-b-upload"
                request.file_urls_request.file_names.append("B-targeted-scopeproof-manifest.json")
                websocket.send_bytes(request.SerializeToString())
                for _ in range(1000):
                    response = ForwardMsg.FromString(websocket.receive_bytes())
                    if response.HasField("file_urls_response"):
                        break
                else:
                    raise AssertionError("Native WebSocket did not supply a file upload URL")
                assert (
                    response.file_urls_response.response_id == request.file_urls_request.request_id
                )
                upload, = response.file_urls_response.file_urls
                session_id = upload.upload_url.rsplit("/", 2)[-2]
                runtime = get_instance()
                assert runtime.is_active_session(session_id)
                manifest = originals["inputs/B-targeted-scopeproof-manifest.json"]
                headers = {**auth_headers, "x-xsrftoken": xsrf}
                files = {
                    "file": ("B-targeted-scopeproof-manifest.json", manifest, "application/json"),
                }
                # Denial must happen before the native manager receives any file.
                assert client.put(upload.upload_url, files=files, headers={
                    "origin": config.origin, "x-xsrftoken": xsrf,
                }).status_code == 401
                assert runtime.uploaded_file_mgr.get_files(session_id, [upload.file_id]) == []
                assert client.put(upload.upload_url, files=files, headers={
                    **headers, "x-xsrftoken": "incorrect-token",
                }).status_code == 403
                uploaded = client.put(upload.upload_url, files=files, headers=headers)
                assert uploaded.status_code == 204
                stored, = runtime.uploaded_file_mgr.get_files(session_id, [upload.file_id])
                assert stored.data == manifest

                state = store.load(review_id)
                comparison = compare_ci_status(
                    state.bundle, originals["inputs/B-scopeproof-manifest.json"], stored.data,
                )
                html = export_ci_comparison_html(comparison).encode()
                assert state.review.head_sha.encode() in html
                for raw in (originals["inputs/B-scopeproof-manifest.json"], manifest):
                    assert sha256(raw).hexdigest().encode() in html
                assert b"Action required" in html and b"Recorded final acceptance" in html
                media_url = runtime.media_file_mgr.add(
                    html, "text/html", "constructed-transport-report",
                    file_name="build-b-comparison.html", is_for_static_download=True,
                )
                assert client.get(media_url).status_code == 401
                assert client.get(media_url, auth=("owner", "incorrect")).status_code == 401
                downloaded = client.get(media_url, headers=auth_headers)
                assert downloaded.status_code == 200
                assert downloaded.content == html
                assert downloaded.headers["cache-control"] == "no-store"
                assert "build-b-comparison.html" in downloaded.headers["content-disposition"]
                assert PASSWORD.encode() not in downloaded.content
                assert config.password_hash.encode() not in downloaded.content
                assert client.delete(upload.delete_url, headers=headers).status_code == 204
                assert runtime.uploaded_file_mgr.get_files(session_id, [upload.file_id]) == []
    assert record.read_bytes() == originals["inputs/B-review.json"]
    assert {name: (packet / name).read_bytes() for name in originals} == originals
    print("native-restart-preserved" if restart else "native-upload-download-protected")


def test_native_pilot_transport_and_fresh_process_restart(tmp_path: Path) -> None:
    if os.name != "posix" or shutil.which("openssl") is None:
        pytest.skip("pilot preparation requires POSIX permissions and OpenSSL")
    runtime = tmp_path.resolve()
    home = runtime / "isolated-home"
    home.mkdir(mode=0o700)
    environment = os.environ.copy()
    environment["HOME"] = str(home)
    environment.pop("PYTHONPATH", None)
    for phase in ("exercise", "restart"):
        result = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), "--native", phase,
             str(runtime), str(ROOT)],
            cwd=runtime, env=environment, capture_output=True, text=True, timeout=60, check=False,
        )
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert PASSWORD not in output and ROTATED_PASSWORD not in output
        expected = (
            "native-restart-preserved" if phase == "restart" else "native-upload-download-protected"
        )
        assert expected in result.stdout


if __name__ == "__main__" and len(sys.argv) == 5 and sys.argv[1] == "--native":
    sys.path.insert(0, sys.argv[4])
    _exercise(Path(sys.argv[3]), Path(sys.argv[4]), restart=sys.argv[2] == "restart")
