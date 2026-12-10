"""Exercise the artifact binding before starting the browser test runner."""

from hashlib import sha256

import pytest

from scripts import stage_browser_candidate as staging
from scripts.stage_browser_candidate import stage_browser_candidate


def test_explicit_wheel_is_staged_byte_for_byte(tmp_path):
    original = tmp_path / "scopeproof-0.2.10.dev0-py3-none-any.whl"
    payload = b"CONSTRUCTED wheel bytes\n"
    original.write_bytes(payload)
    directory = tmp_path / "dist"
    staged = stage_browser_candidate(str(original), sha256(payload).hexdigest(), directory)
    assert staged == directory / original.name
    assert staged.read_bytes() == original.read_bytes() == payload


def test_default_browser_build_needs_no_staging(tmp_path):
    directory = tmp_path / "dist"
    assert stage_browser_candidate(None, None, directory) is None
    assert not directory.exists()


@pytest.mark.parametrize("missing", ["wheel", "digest"])
def test_partial_exact_wheel_selection_is_refused(tmp_path, missing):
    wheel = None if missing == "wheel" else "scopeproof-0.2.10.dev0-py3-none-any.whl"
    digest = None if missing == "digest" else "1" * 64
    directory = tmp_path / "dist"
    with pytest.raises(ValueError, match="Set both"):
        stage_browser_candidate(wheel, digest, directory)
    assert not directory.exists()


def test_wheel_from_another_build_is_refused(tmp_path):
    original = tmp_path / "scopeproof-0.2.10.dev0-py3-none-any.whl"
    original.write_bytes(b"CONSTRUCTED bytes for a different build\n")
    directory = tmp_path / "dist"
    with pytest.raises(ValueError, match="differs from the expected SHA-256"):
        stage_browser_candidate(str(original), "1" * 64, directory)
    assert not directory.exists()


def test_wheel_changed_during_staging_is_refused(tmp_path, monkeypatch):
    original = tmp_path / "scopeproof-0.2.10.dev0-py3-none-any.whl"
    payload = b"CONSTRUCTED expected wheel bytes"
    original.write_bytes(payload)
    directory = tmp_path / "dist"
    monkeypatch.setattr(staging, "copyfileobj", lambda source, target: target.write(b"changed"))
    with pytest.raises(ValueError, match="The staged wheel differs"):
        stage_browser_candidate(str(original), sha256(payload).hexdigest(), directory)
    assert not (directory / original.name).exists()
    assert original.read_bytes() == payload
