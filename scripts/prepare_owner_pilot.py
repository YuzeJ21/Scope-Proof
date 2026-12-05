"""Prepare a fresh local owner installation; never overwrite an existing pilot.

Run in a normal Terminal. No server, startup job or off-host transfer is started.
Real passwords are entered only through the existing pilot CLI's hidden prompts.
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import socket
import ssl
import stat
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

REPOSITORY = Path(__file__).resolve().parents[1]
DEFAULT_WHEEL = REPOSITORY / "dist/owner-pilot-config-fix/scopeproof-0.2.10.dev0-py3-none-any.whl"
DEFAULT_PACKET = REPOSITORY / "docs/examples/ci-handoff/reader/constructed-ci-walkthrough.zip"
VERIFIED_WHEEL_SHA256 = "805b4f7cad104bb05f31de5887970c88dcbbf51d01ec9a1a76aa6676e98d02c6"
PACKET_SHA256 = "827679498935d839be05ac14dd3382b186daefa9b4936853122cc33a31ba8582"
REPORT_SHA256 = "94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a"
REVIEW_ID = "c643e15d-4fce-45f6-975d-eff780a093d9"


class _SetupParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "Owner setup arguments refused. Use --help for supported options.\n")


def validate_setup(
    root: Path, *, tls_method: str, approve_local_trust: bool,
    certificate: Path | None = None, private_key: Path | None = None,
    wheel: Path = DEFAULT_WHEEL, packet: Path = DEFAULT_PACKET,
    interactive: bool = True,
) -> Path:
    """Check all supplied inputs without creating, repairing or replacing data."""
    if os.name != "posix" or sys.version_info < (3, 11) or not interactive:
        raise ValueError("Use an interactive POSIX Terminal with Python 3.11 or newer")
    root = root.expanduser()
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("Select an absolute owner directory without parent traversal")
    if root.exists() or root.is_symlink():
        raise ValueError("Owner directory already exists; inspect it instead of overwriting it")
    root = root.parent.resolve(strict=True) / root.name
    if any((parent / ".git").exists() for parent in (root, *root.parents)):
        raise ValueError("Owner storage must be outside every repository checkout")
    if tls_method not in {"mkcert", "provided"}:
        raise ValueError("Choose mkcert or an existing trusted certificate")
    if tls_method == "mkcert":
        if not approve_local_trust:
            raise ValueError("mkcert installation and local trust changes need explicit approval")
        if certificate is not None or private_key is not None:
            raise ValueError("Do not combine certificate methods")
    else:
        if certificate is None or private_key is None:
            raise ValueError("Provide both the trusted certificate and its private key")
        for path in (certificate, private_key):
            if not path.is_absolute() or path.is_symlink() or not path.is_file():
                raise ValueError("Certificate files must be explicit regular absolute paths")
            if path.stat().st_size > 1024 * 1024:
                raise ValueError("Certificate files exceed the pilot size limit")
        metadata = private_key.stat()
        if metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) & 0o077:
            raise ValueError("The supplied private key must be owner-private")
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(certificate, private_key)
    for path, expected in ((wheel, VERIFIED_WHEEL_SHA256), (packet, PACKET_SHA256)):
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("The verified wheel or constructed packet is missing or differs")
    return root


def _socket_preflight() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 8443))


def _copy_new(source: Path, destination: Path) -> None:
    # Exclusive publication protects an existing artifact/key even if called again.
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(source.read_bytes())


def prepare(
    root: Path, *, tls_method: str, approve_local_trust: bool = False,
    certificate: Path | None = None, private_key: Path | None = None,
    wheel: Path = DEFAULT_WHEEL, packet: Path = DEFAULT_PACKET,
) -> None:
    root = validate_setup(
        root, tls_method=tls_method, approve_local_trust=approve_local_trust,
        certificate=certificate, private_key=private_key, wheel=wheel, packet=packet,
        interactive=sys.stdin.isatty(),
    )
    # Check the real port before installations, trust changes or owner-file creation.
    _socket_preflight()
    print(f"Preparing a new private owner installation at {root}", flush=True)
    if tls_method == "mkcert":
        print(
            "Approved: install mkcert if needed and update local certificate trust.",
            flush=True,
        )
    previous_umask = os.umask(0o077)
    try:
        root.mkdir(mode=0o700)
        folders = ("reviews", "config", "tls", "inputs", "exports", "backups", "artifacts", "cache")
        for name in folders:
            (root / name).mkdir(mode=0o700)
        artifact = root / "artifacts" / wheel.name
        _copy_new(wheel, artifact)
        _copy_new(packet, root / "artifacts" / packet.name)
        with (root / "artifacts/SHA256SUMS.txt").open("x", encoding="utf-8") as output:
            output.write(f"{VERIFIED_WHEEL_SHA256}  {wheel.name}\n")
            output.write(f"{PACKET_SHA256}  {packet.name}\n")

        environment = os.environ.copy()
        environment["PIP_CACHE_DIR"] = str(root / "cache/pip")
        environment["UV_CACHE_DIR"] = str(root / "cache/uv")
        subprocess.run([sys.executable, "-m", "venv", str(root / "runtime")], check=True)
        python = root / "runtime/bin/python"
        subprocess.run(
            [str(python), "-m", "pip", "install", f"{artifact}[pilot]"],
            env=environment, check=True,
        )
        pilot = root / "runtime/bin/scopeproof-pilot"
        core = root / "runtime/bin/scopeproof"
        cert, key = root / "tls/cert.pem", root / "tls/key.pem"
        if tls_method == "mkcert":
            mkcert = shutil.which("mkcert")
            if mkcert is None:
                brew = shutil.which("brew")
                if brew is None:
                    raise ValueError("Install mkcert through an owner-approved method first")
                subprocess.run([brew, "install", "mkcert"], check=True)
                mkcert = shutil.which("mkcert")
                if mkcert is None:
                    raise ValueError("mkcert must be available on PATH after installation")
            subprocess.run([mkcert, "-install"], check=True)
            subprocess.run([
                mkcert, "-cert-file", str(cert), "-key-file", str(key), "localhost",
            ], check=True)
            key.chmod(0o600)
        else:
            assert certificate is not None and private_key is not None
            _copy_new(certificate, cert)
            _copy_new(private_key, key)

        config = root / "config/owner.json"
        # Inherit the Terminal directly: getpass is hidden and the CLI enforces TTY input.
        subprocess.run([
            str(pilot), "init", "--config", str(config), "--storage-dir", str(root / "reviews"),
            "--owner", "owner", "--origin", "https://localhost:8443",
        ], check=True)
        subprocess.run([
            str(pilot), "check", "--config", str(config),
            "--certificate", str(cert), "--private-key", str(key),
        ], check=True)

        with ZipFile(root / "artifacts" / packet.name) as archive:
            archive.extractall(root / "inputs/constructed-build-b")
        inputs = root / "inputs/constructed-build-b/inputs"
        subprocess.run([
            str(core), "import-review", "--input", str(inputs / "B-review.json"),
            "--storage-dir", str(root / "reviews"),
        ], check=True)
        report = root / "exports/setup-comparison.html"
        subprocess.run([
            str(core), "ci-snapshot", REVIEW_ID,
            str(inputs / "B-targeted-scopeproof-manifest.json"), "--previous-manifest",
            str(inputs / "B-scopeproof-manifest.json"), "--storage-dir", str(root / "reviews"),
            "--output", str(report),
        ], check=True)
        if sha256(report.read_bytes()).hexdigest() != REPORT_SHA256:
            raise ValueError("Constructed comparison differs from the verified report")
        if (root / "reviews" / f"{REVIEW_ID}.json").read_bytes() != (
            inputs / "B-review.json"
        ).read_bytes():
            raise ValueError("The saved constructed review bytes changed")

        command = [
            str(pilot), "serve", "--config", str(config),
            "--certificate", str(cert), "--private-key", str(key),
        ]
        print("Owner files prepared; no server or startup job has been started.")
        print("Start the protected local session:\n" + shlex.join(command))
        print("Open https://localhost:8443 with certificate warnings absent.")
        print("Actual browser trust, persistent reopening and live rotation remain to be verified.")
    finally:
        os.umask(previous_umask)


def main(argv: list[str] | None = None) -> int:
    parser = _SetupParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home() / "ScopeProofPilot")
    parser.add_argument("--tls-method", choices=("mkcert", "provided"), required=True)
    parser.add_argument("--approve-local-trust", action="store_true")
    parser.add_argument("--certificate", type=Path)
    parser.add_argument("--private-key", type=Path)
    args = parser.parse_args(argv)
    try:
        prepare(**vars(args))
    except ValueError as exc:
        print(f"Owner setup refused: {exc}", file=sys.stderr)
        return 2
    except (OSError, subprocess.CalledProcessError):
        print(
            "Owner setup stopped. Check the selected paths, verified artifact, certificate method, "
            "Terminal access and port 8443. Any partial owner directory is preserved; do not "
            "delete or overwrite it without inspection.", file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
