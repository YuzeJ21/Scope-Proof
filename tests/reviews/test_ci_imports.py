"""Exercise entry points before test collection can preload the report exporters."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("first", ["ci_status", "ci_note", "resolution_history"])
def test_ci_and_history_import_in_a_fresh_interpreter(first):
    code = (
        f"import scopeproof_core.reviews.{first}\n"
        "from scopeproof_core.reviews.ci_note import NoteReference\n"
        "from scopeproof_core.reviews.ci_status import CIStatusManifest\n"
        "from scopeproof_core.reporting import export_html\n"
    )
    process = subprocess.run(
        [sys.executable, "-B", "-c", code], cwd=Path(__file__).resolve().parents[2],
        capture_output=True, text=True, timeout=20,
    )
    assert process.returncode == 0, process.stderr
