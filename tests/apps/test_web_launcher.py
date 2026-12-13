from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from scopeproof_core.version import __version__


def load_launcher():
    launcher_path = Path("apps/web/launcher.py")
    assert launcher_path.exists(), "installed web launcher is missing"

    spec = importlib.util.spec_from_file_location("scopeproof_test_web_launcher", launcher_path)
    assert spec is not None and spec.loader is not None
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    return launcher


def test_ci_handoff_requires_explicit_local_launch(tmp_path, monkeypatch) -> None:
    launcher = load_launcher()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(launcher.CI_MANIFEST_DIR_ENV, "/unselected/manifests")
    values = []

    def fake_run(command, *, check, env):
        values.append(env.get(launcher.CI_MANIFEST_DIR_ENV))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(launcher.subprocess, "run", fake_run)
    assert launcher.main([]) == 0
    assert launcher.main(["--host", "localhost", "--ci-manifest-dir", "ci manifests"]) == 0
    assert launcher.main(["--host", "::1", "--ci-manifest-dir", "ci manifests"]) == 0
    with pytest.raises(SystemExit, match="2"):
        launcher.main(["--host", "0.0.0.0", "--ci-manifest-dir", "ci manifests"])
    assert values == [None, str(tmp_path / "ci manifests"), str(tmp_path / "ci manifests")]


def test_web_launcher_reports_shared_version_without_starting_streamlit(
    monkeypatch, capsys
) -> None:
    launcher = load_launcher()

    def unexpected_run(*args, **kwargs):
        raise AssertionError("Streamlit must not start for --version")

    monkeypatch.setattr(launcher.subprocess, "run", unexpected_run)

    with pytest.raises(SystemExit) as raised:
        launcher.main(["--version"])

    assert raised.value.code == 0
    assert capsys.readouterr().out == f"scopeproof-web {__version__}\n"


def test_packaged_web_launcher_uses_current_interpreter_without_shell(monkeypatch) -> None:
    launcher = load_launcher()
    calls: list[tuple[list[str], bool]] = []
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", "/unselected/reviews")
    monkeypatch.setenv("SCOPEPROOF_PILOT_STORE_BINDING", "unselected pilot binding")

    def fake_run(
        command: list[str], *, check: bool, env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        calls.append((command, check))
        assert "SCOPEPROOF_WORKBENCH_STORAGE_DIR" not in env
        assert "SCOPEPROOF_PILOT_STORE_BINDING" not in env
        return subprocess.CompletedProcess(command, 7)

    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    assert (
        launcher.main(
            ["--host", "127.0.0.2", "--port", "8765", "--no-headless"]
        )
        == 7
    )
    assert len(calls) == 1
    command, check = calls[0]
    assert command[:-1] == [
        sys.executable,
        "-P",
        "-m",
        "streamlit",
        "run",
        "--server.address=127.0.0.2",
        "--server.port=8765",
        "--server.headless=false",
        "--server.maxUploadSize=68",
        "--theme.base=dark",
        "--theme.primaryColor=#d8ff63",
        "--theme.backgroundColor=#0d0f12",
        "--theme.secondaryBackgroundColor=#171a1f",
        "--theme.textColor=#f7f7f2",
    ]
    assert Path(command[-1]).resolve() == Path("apps/web/app.py").resolve()
    assert check is False
    assert launcher.os.environ["SCOPEPROOF_PILOT_STORE_BINDING"] == "unselected pilot binding"


def test_packaged_web_launcher_passes_explicit_storage_directory_to_child(
    tmp_path, monkeypatch,
) -> None:
    launcher = load_launcher()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", raising=False)

    def fake_run(
        command: list[str], *, check: bool, env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        assert Path(env["SCOPEPROOF_WORKBENCH_STORAGE_DIR"]) == tmp_path / "recipient reviews"
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(launcher.subprocess, "run", fake_run)
    assert launcher.main(["--storage-dir", "recipient reviews"]) == 0
    assert "SCOPEPROOF_WORKBENCH_STORAGE_DIR" not in launcher.os.environ
    assert not (tmp_path / "recipient reviews").exists()


def test_packaged_launcher_child_does_not_implicitly_import_from_working_directory(
    tmp_path, monkeypatch,
) -> None:
    launcher = load_launcher()
    run = subprocess.run
    module = "scopeproof_workbench_checkout_probe"
    (tmp_path / f"{module}.py").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)

    def probe_imports(command, *, check, env):
        # Use the launcher's interpreter flags without starting a Streamlit server.
        python = command[:command.index("-m")]
        program = f"from importlib.util import find_spec\nprint(find_spec({module!r}))"
        probe = run(
            [*python, "-B", "-c", program],
            env=env, check=True, capture_output=True, text=True, timeout=10,
        )
        assert probe.stdout.strip() == "None"
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(launcher.subprocess, "run", probe_imports)
    assert launcher.main([]) == 0


@pytest.mark.parametrize("value", ["", "  ", "one/../other"])
def test_packaged_web_launcher_rejects_ambiguous_storage_directory(
    monkeypatch, capsys, value: str,
) -> None:
    launcher = load_launcher()

    def unexpected_run(*args, **kwargs):
        raise AssertionError("Streamlit must not start for invalid storage arguments")

    monkeypatch.setattr(launcher.subprocess, "run", unexpected_run)
    with pytest.raises(SystemExit) as raised:
        launcher.main(["--storage-dir", value])
    assert raised.value.code == 2
    assert "storage directory" in capsys.readouterr().err


def test_packaged_web_launcher_exits_cleanly_on_keyboard_interrupt(monkeypatch) -> None:
    launcher = load_launcher()

    def interrupted_run(
        command: list[str], *, check: bool, env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        raise KeyboardInterrupt

    monkeypatch.setattr(launcher.subprocess, "run", interrupted_run)

    assert launcher.main([]) == 130


@pytest.mark.parametrize("port", ["0", "65536"])
def test_packaged_web_launcher_rejects_out_of_range_port_before_launch(
    monkeypatch, capsys, port: str
) -> None:
    launcher = load_launcher()
    launched = False

    def unexpected_run(command: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        nonlocal launched
        launched = True
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(launcher.subprocess, "run", unexpected_run)

    with pytest.raises(SystemExit) as raised:
        launcher.main(["--port", port])

    assert raised.value.code == 2
    stderr = capsys.readouterr().err
    assert "1..65535" in stderr
    assert "Traceback" not in stderr
    assert launched is False


def test_packaged_web_launcher_rejects_unknown_option_before_launch(
    monkeypatch, capsys
) -> None:
    launcher = load_launcher()
    launched = False

    def unexpected_run(command: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        nonlocal launched
        launched = True
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(launcher.subprocess, "run", unexpected_run)

    with pytest.raises(SystemExit) as raised:
        launcher.main(["--unknown-option"])

    assert raised.value.code == 2
    stderr = capsys.readouterr().err
    assert "unrecognized arguments" in stderr
    assert "Traceback" not in stderr
    assert launched is False
