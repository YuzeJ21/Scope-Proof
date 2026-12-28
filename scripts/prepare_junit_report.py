"""Make one report-only XML file from a bounded local JUnit report."""

from __future__ import annotations

import argparse
from pathlib import Path

from scopeproof_core.importers.ci_attempt import prepare_junit_report
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES


def prepare_report(source: Path, output: Path) -> None:
    """Keep stable identifiers and outcome markers. Refuse to change any result."""
    with source.open("rb") as stream:
        raw = stream.read(MAX_CI_STATUS_BYTES + 1)
    payload = prepare_junit_report(raw).encode("utf-8")
    with output.open("xb") as stream:
        stream.write(payload)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        prepare_report(args.source, args.output)
    except (OSError, ValueError):
        parser.error(
            "Use a fresh destination and a valid JUnit report up to 1 MiB with 1 to 512 "
            "unique cases whose identities do not depend on file paths."
        )


if __name__ == "__main__":
    main()
