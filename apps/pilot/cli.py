"""Explicit offline setup, protected serving, and review-only pilot recovery."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from apps.pilot.config import exclusive_pilot_store, initialize_pilot, load_config
from scopeproof_core.version import __version__


class PilotSetupReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: int = 1
    config_file: str
    storage_id: str
    origin: str


class _PrivateArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's default diagnostic can echo a mistakenly supplied password argument.
        self.exit(2, "Pilot arguments refused. Use --help for supported commands.\n")


def _path(value: str) -> Path:
    path = Path(value).expanduser().absolute()
    if ".." in path.parts:
        raise argparse.ArgumentTypeError("pilot paths must omit parent traversal")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = _PrivateArgumentParser(
        description="Prepare a protected, single-owner ScopeProof pilot",
    )
    parser.add_argument("--version", action="version", version=f"scopeproof-pilot {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser(
        "init", help="Create private configuration; no service is started",
    )
    initialize.add_argument("--config", type=_path, required=True)
    initialize.add_argument("--storage-dir", type=_path, required=True)
    initialize.add_argument("--owner", default="owner")
    initialize.add_argument("--origin", default="https://localhost:8443")
    for name in ("check", "serve"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=_path, required=True)
        command.add_argument("--certificate", type=_path, required=True)
        command.add_argument("--private-key", type=_path, required=True)
    backup = commands.add_parser("backup", help="Stop the pilot first; copy only saved reviews")
    backup.add_argument("--config", type=_path, required=True)
    backup.add_argument("--output", type=_path, required=True)
    restore = commands.add_parser("restore", help="Validate and restore into a new directory")
    restore.add_argument("--backup", type=_path, required=True)
    restore.add_argument("--destination", type=_path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            if not sys.stdin.isatty():
                raise ValueError("initialize interactively; no passwords in arguments")
            password = getpass.getpass("Owner password (20..256 characters): ")
            if password != getpass.getpass("Repeat owner password: "):
                raise ValueError("owner passwords differ")
            config = initialize_pilot(
                args.config, args.storage_dir, password=password,
                owner_username=args.owner, origin=args.origin,
            )
            print(PilotSetupReceipt(
                config_file=str(args.config), storage_id=config.storage_id, origin=config.origin,
            ).model_dump_json())
        elif args.command == "backup":
            from apps.pilot.backup import backup_reviews

            config = load_config(args.config)
            if args.output.is_relative_to(Path(config.storage_dir)):
                raise ValueError("backup output must be outside review storage")
            with exclusive_pilot_store(config) as storage:
                print(backup_reviews(storage, args.output).model_dump_json())
        elif args.command == "restore":
            from apps.pilot.backup import restore_reviews

            print(restore_reviews(args.backup, args.destination).model_dump_json())
        else:
            from apps.pilot.server import serve, validate_tls

            config = load_config(args.config)
            if args.command == "check":
                with exclusive_pilot_store(config):
                    validate_tls(args.certificate, args.private_key, config)
                print(PilotSetupReceipt(
                    config_file=str(args.config), storage_id=config.storage_id,
                    origin=config.origin,
                ).model_dump_json())
            else:
                serve(config, certificate=args.certificate, private_key=args.private_key)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, ImportError):
        # Never render Pydantic input values, credentials, request headers, or key material.
        print("Pilot operation refused. Check private configuration, paths, permissions, "
              "TLS files, and whether the pilot is already running.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
