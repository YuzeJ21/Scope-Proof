"""Prepare a fresh local owner installation; never overwrite an existing pilot.

Run in a normal Terminal. No server, startup job or off-host transfer is started.
Real passwords are entered only through the existing pilot CLI's hidden prompts.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import os
import shlex
import shutil
import socket
import ssl
import stat
import subprocess
import sys
from functools import partial
from pathlib import Path
from zipfile import ZipFile

REPOSITORY = Path(__file__).resolve().parents[1]
DEFAULT_WHEEL = (
    REPOSITORY / "dist/owner-pilot-browser-candidate/scopeproof-0.2.10.dev0-py3-none-any.whl"
)
DEFAULT_PACKET = REPOSITORY / "docs/examples/ci-handoff/reader/constructed-ci-walkthrough.zip"
# An extracted kit has its own inventory and guide. Resolve both inputs together
# relative to this script, even if a bundled file is missing or the caller moved.
if all((REPOSITORY / name).is_file() for name in ("SHA256SUMS.txt", "OWNER_BROWSER_LIFECYCLE.md")):
    DEFAULT_WHEEL = REPOSITORY / "artifacts" / DEFAULT_WHEEL.name
    DEFAULT_PACKET = REPOSITORY / "artifacts" / DEFAULT_PACKET.name

PACKET_SHA256 = "827679498935d839be05ac14dd3382b186daefa9b4936853122cc33a31ba8582"
# These installers share a filename. Only the original Build B report omits the revision.
LEGACY_WHEEL_SHA256 = "f0e0a8d799bc0a52aabfe033ba4693252e3a1984ee2df233bfbe02d2377e072b"
LEGACY_REPORT_SHA256 = "94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a"
REVISION_WHEEL_SHA256 = "8d7452ba739c165bea770b16f413382e93ef1ff416c40b8e8f26476f35fe94c5"
PREVIOUS_WHEEL_SHA256 = "dda786c4128e2d7edd254f7662115b99773e69964e9163c4ed4028fdb7d3c2b1"
CURRENT_WHEEL_SHA256 = "603855e638b90c3a95e79274fa8f68ba8c58e376d583b8258d9b37d15f37d9eb"
CURRENT_REPORT_SHA256 = "45ba362b13067a5680780a27d75bfccccd93c3544df0890bb1461fdfdc649f75"
REVIEW_ID = "c643e15d-4fce-45f6-975d-eff780a093d9"


class _SetupParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "Owner setup arguments refused. Use --help for supported options.\n")


def _require_host() -> None:
    # This standalone entry point runs before pip can enforce requires-python.
    major, minor = sys.version_info[:2]
    if (major, minor) < (3, 11):
        raise ValueError(
            f"Detected Python {major}.{minor}. "
            "Run preflight and setup with Python 3.11 or newer, for example python3.12."
        )
    if os.name != "posix":
        raise ValueError("Use a POSIX host with Python 3.11 or newer")


def _require_terminal(interactive: bool) -> None:
    if not interactive:
        raise ValueError("Use an interactive POSIX Terminal with Python 3.11 or newer")


def _validate_owner_root(root: Path) -> Path:
    root = root.expanduser()
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("Select an absolute owner directory without parent traversal")
    if root.exists() or root.is_symlink():
        raise ValueError("Owner directory already exists; inspect it instead of overwriting it")
    root = root.parent.resolve(strict=True) / root.name
    if any((parent / ".git").exists() for parent in (root, *root.parents)):
        raise ValueError("Owner storage must be outside every repository checkout")
    if not root.parent.is_dir() or not os.access(root.parent, os.W_OK | os.X_OK):
        raise ValueError(
            "The owner directory's parent is unwritable in this session. "
            "Use --root with a new directory beneath a writable parent outside the checkout."
        )
    return root


def _check_localhost_certificate(server_context: ssl.SSLContext, certificate: Path) -> None:
    # This portable helper runs before the pilot package is installed. Check the
    # supplied leaf in memory, independently of the Mac's browser trust settings.
    verifier = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    verifier.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    verifier.load_verify_locations(cafile=str(certificate))
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = verifier.wrap_bio(to_client, to_server, server_hostname="localhost")
    server = server_context.wrap_bio(to_server, to_client, server_side=True)
    for _ in range(16):
        try:
            client.do_handshake()
            return
        except ssl.SSLWantReadError:
            pass
        try:
            server.do_handshake()
        except ssl.SSLWantReadError:
            continue
    raise ValueError("TLS verification for localhost did not complete")


def _validate_tls_method(
    tls_method: str | None, approve_local_trust: bool,
    certificate: Path | None, private_key: Path | None, *, interactive: bool,
) -> None:
    if tls_method not in {"mkcert", "provided"}:
        raise ValueError(
            "Use --tls-method provided with --certificate and --private-key for a trusted "
            "localhost certificate, or select --tls-method mkcert with explicit trust approval."
        )
    if tls_method == "mkcert":
        if not approve_local_trust:
            raise ValueError("mkcert installation and local trust changes need explicit approval")
        if certificate is not None or private_key is not None:
            raise ValueError("Do not combine certificate methods")
        if shutil.which("mkcert") is None and shutil.which("brew") is None:
            raise ValueError("Install mkcert through an owner-approved method first")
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
        # Supplying a callback suppresses OpenSSL's passphrase prompt during preflight.
        password = None if interactive else lambda: b""
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificate, private_key, password=password)
            _check_localhost_certificate(context, certificate)
        except ssl.SSLCertVerificationError:
            raise ValueError("The supplied certificate does not validate for localhost") from None
        except OSError as exc:
            raise ValueError(
                "The supplied certificate and private key could not be loaded",
            ) from exc


def _artifact_digest(path: Path) -> str:
    if not path.is_file():
        return ""
    with path.open("rb") as artifact:
        return hashlib.file_digest(artifact, "sha256").hexdigest()


def _verify_artifact(path: Path, expected: str, label: str) -> None:
    if _artifact_digest(path) != expected:
        raise ValueError(f"The {label} is missing or differs from its pinned SHA-256")


def report_digest_for_wheel(digest: str) -> str:
    if digest in (CURRENT_WHEEL_SHA256, PREVIOUS_WHEEL_SHA256, REVISION_WHEEL_SHA256):
        return CURRENT_REPORT_SHA256
    if digest == LEGACY_WHEEL_SHA256:
        return LEGACY_REPORT_SHA256
    raise ValueError(
        "The installer wheel differs from the verified SHA-256 pins. "
        "Stop and check the original pilot kit against its independently retained checksum."
    )


def _verified_installer(wheel: Path) -> tuple[str, str]:
    digest = _artifact_digest(wheel)
    if not digest:
        raise ValueError(
            "No installer file found. Run the helper from the extracted kit "
            "or specify its verified installer with --wheel."
        )
    return digest, report_digest_for_wheel(digest)


def validate_setup(
    root: Path, *, tls_method: str | None, approve_local_trust: bool,
    certificate: Path | None = None, private_key: Path | None = None,
    wheel: Path = DEFAULT_WHEEL, packet: Path = DEFAULT_PACKET,
    interactive: bool = True,
) -> tuple[Path, str, str]:
    """Return the canonical root and matching installer and report digests without writing."""
    _require_host()
    _require_terminal(interactive)
    root = _validate_owner_root(root)
    _validate_tls_method(
        tls_method, approve_local_trust, certificate, private_key, interactive=True,
    )
    wheel_digest, report_digest = _verified_installer(wheel)
    _verify_artifact(packet, PACKET_SHA256, "constructed packet")
    return root, wheel_digest, report_digest


def _socket_preflight() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 8443))


def preflight(
    root: Path, *, tls_method: str | None = None, approve_local_trust: bool = False,
    certificate: Path | None = None, private_key: Path | None = None,
    wheel: Path = DEFAULT_WHEEL, packet: Path = DEFAULT_PACKET,
) -> int:
    """Report independent setup checks without creating files or updating trust."""
    _require_host()

    def check_installer() -> None:
        wheel_digest, report_digest = _verified_installer(wheel)
        print(f"Installer SHA-256 {wheel_digest}")
        print(f"Expected Build B comparison SHA-256 {report_digest}")
        if wheel_digest != CURRENT_WHEEL_SHA256:
            print("Earlier pilot installer. Confirm the version and matching recovery kit.")

    checks = (
        ("Interactive Terminal", partial(_require_terminal, sys.stdin.isatty())),
        ("New owner directory", partial(_validate_owner_root, root)),
        ("Verified wheel", check_installer),
        (
            "Constructed packet",
            partial(_verify_artifact, packet, PACKET_SHA256, "constructed packet"),
        ),
        (
            "Local TLS method",
            partial(
                _validate_tls_method, tls_method, approve_local_trust, certificate,
                private_key, interactive=False,
            ),
        ),
        ("Loopback port 127.0.0.1:8443", _socket_preflight),
    )
    ready = True
    for label, check in checks:
        try:
            check()
        except (ValueError, OSError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else exc.strerror
            print(f"Blocked — {label}. {reason or 'Prerequisite unavailable.'}")
            if check is _socket_preflight and isinstance(exc, OSError):
                if exc.errno == errno.EADDRINUSE:
                    print("Port 8443 is already in use. Check for an existing pilot before setup.")
                elif exc.errno in (errno.EACCES, errno.EPERM):
                    print("Retry --preflight in a Terminal that permits local connections.")
            ready = False
        else:
            print(f"Passed — {label}.")
    print("No files were installed. This check does not verify browser trust or backup recovery.")
    return 0 if ready else 2


def _copy_new(source: Path, destination: Path) -> None:
    # Exclusive publication protects an existing artifact/key even if called again.
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(source.read_bytes())


def prepare(
    root: Path, *, tls_method: str | None, approve_local_trust: bool = False,
    certificate: Path | None = None, private_key: Path | None = None,
    wheel: Path = DEFAULT_WHEEL, packet: Path = DEFAULT_PACKET,
) -> None:
    root, wheel_digest, report_digest = validate_setup(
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
        artifact = root / "artifacts" / DEFAULT_WHEEL.name
        retained_packet = root / "artifacts" / DEFAULT_PACKET.name
        _copy_new(wheel, artifact)
        _copy_new(packet, retained_packet)
        # Refuse a source that changed between the preflight and the copy.
        _verify_artifact(artifact, wheel_digest, "copied wheel")
        _verify_artifact(retained_packet, PACKET_SHA256, "copied packet")
        with (root / "artifacts/SHA256SUMS.txt").open("x", encoding="utf-8") as output:
            output.write(f"{wheel_digest}  {artifact.name}\n")
            output.write(f"{PACKET_SHA256}  {retained_packet.name}\n")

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

        # The pinned installer checks key pairing only. Verify localhost against
        # the actual copied or generated files before prompting for credentials.
        _validate_tls_method("provided", False, cert, key, interactive=True)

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

        with ZipFile(retained_packet) as archive:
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
        _verify_artifact(report, report_digest, "constructed comparison")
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
    parser = _SetupParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=Path.home() / "ScopeProofPilot")
    parser.add_argument("--tls-method", choices=("mkcert", "provided"))
    parser.add_argument("--approve-local-trust", action="store_true")
    parser.add_argument("--certificate", type=Path)
    parser.add_argument("--private-key", type=Path)
    parser.add_argument(
        "--wheel", type=Path, default=DEFAULT_WHEEL,
        help="Path to a copy of the exact verified wheel",
    )
    parser.add_argument(
        "--packet", type=Path, default=DEFAULT_PACKET,
        help="Path to a copy of the exact constructed Build B ZIP",
    )
    parser.add_argument("--preflight", action="store_true", help="Check setup without installing")
    args = vars(parser.parse_args(argv))
    check_only = args.pop("preflight")
    if not check_only and args["tls_method"] is None:
        parser.error("the following arguments are required: --tls-method")
    try:
        if check_only:
            return preflight(**args)
        prepare(**args)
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
