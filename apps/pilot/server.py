"""TLS-only single-process ASGI entrypoint; never expose a second workbench listener."""

from __future__ import annotations

import os
import ssl
from pathlib import Path

from apps.pilot.config import (
    PilotConfig,
    exclusive_pilot_store,
    is_in_review_storage,
    validate_storage,
)
from apps.pilot.storage import PILOT_BINDING_ENV, StoreGuardMiddleware, bind_store
from apps.web.launcher import CI_MANIFEST_DIR_ENV, WORKBENCH_STORAGE_ENV
from scopeproof_core.storage.atomic_files import ensure_safe_directory, read_text_no_follow


def _validate_certificate_hostname(
    context: ssl.SSLContext,
    certificate_pem: str,
    hostname: str,
) -> None:
    """Check the hostname against the certificate presented in a local TLS handshake."""
    verifier = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    verifier.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    verifier.load_verify_locations(cadata=certificate_pem)
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = verifier.wrap_bio(to_client, to_server, server_hostname=hostname)
    server = context.wrap_bio(to_server, to_client, server_side=True)
    pending = [client, server]
    for _ in range(16):
        for endpoint in tuple(pending):
            try:
                endpoint.do_handshake()
            except ssl.SSLWantReadError:
                continue
            except ssl.SSLCertVerificationError:
                raise ValueError(
                    "TLS certificate does not validate for the configured pilot hostname"
                ) from None
            pending.remove(endpoint)
        if not pending:
            return
    raise ValueError("Pilot certificate verification did not complete")


def validate_tls(certificate: Path, private_key: Path, config: PilotConfig) -> ssl.SSLContext:
    """Check the explicit certificate/key pair before any listener can be opened."""
    for path in (certificate, private_key):
        if not path.is_absolute() or is_in_review_storage(path, Path(config.storage_dir)):
            raise ValueError("TLS files must be absolute and outside review storage")
        ensure_safe_directory(path.parent, create=False)
    certificate_pem = read_text_no_follow(certificate, max_bytes=1024 * 1024)
    read_text_no_follow(private_key, max_bytes=1024 * 1024)
    metadata = private_key.stat(follow_symlinks=False)
    if os.name != "posix" or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise ValueError("TLS private key must be owner-owned with mode 0600")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(certificate), str(private_key))
    _validate_certificate_hostname(context, certificate_pem, config.hostname)
    return context


def create_pilot_app(config: PilotConfig, *, certificate: Path, private_key: Path):
    """Construct once in a fresh process; all internal routes sit behind the owner gate."""
    validate_storage(config)
    validate_tls(certificate, private_key, config)
    binding = bind_store(config)
    os.environ.update({
        WORKBENCH_STORAGE_ENV: config.storage_dir,
        PILOT_BINDING_ENV: binding.model_dump_json(),
    })
    os.environ.pop(CI_MANIFEST_DIR_ENV, None)
    import streamlit as st
    from streamlit.web.bootstrap import load_config_options

    from apps.pilot.access import OwnerAccessMiddleware

    if st.__version__ != "1.66.1":
        raise ValueError("install the pinned pilot extra: Streamlit 1.66.1 is required")
    script = Path(__file__).parents[1] / "web" / "app.py"
    native_app = st.App(str(script))
    # Native ASGI startup bypasses Click's ordinary STREAMLIT_* parsing. Use
    # the same typed loader as App.run, after App establishes its script path
    # and before any route/runtime is constructed or browser session starts.
    load_config_options({
        "browser.gatherUsageStats": False,
        "browser.serverAddress": config.hostname,
        "browser.serverPort": config.port,
        "server.enableCORS": True,
        "server.enableXsrfProtection": True,
        "server.enableStaticServing": False,
        "server.maxUploadSize": 68,
        "server.maxMessageSize": 68,
        "server.fileWatcherType": "none",
        "server.sslCertFile": str(certificate),
        "server.sslKeyFile": str(private_key),
        "client.showErrorDetails": "none",
    })
    return OwnerAccessMiddleware(
        StoreGuardMiddleware(native_app, binding), config=config,
    )


def serve(config: PilotConfig, *, certificate: Path, private_key: Path) -> None:
    import uvicorn

    with exclusive_pilot_store(config):
        app = create_pilot_app(config, certificate=certificate, private_key=private_key)
        uvicorn.run(
            app, host="127.0.0.1", port=config.port, workers=1,
            ssl_certfile=str(certificate), ssl_keyfile=str(private_key),
            ssl_version=ssl.PROTOCOL_TLS_SERVER,
            proxy_headers=False, access_log=False, log_level="warning",
            reload=False, limit_concurrency=16, backlog=32,
            ws_max_size=68 * 1024 * 1024, timeout_graceful_shutdown=10,
        )
