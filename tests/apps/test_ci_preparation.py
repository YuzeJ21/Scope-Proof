"""Rehearse making and reopening an exact-commit comparison without editing JSON."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from streamlit.testing.v1 import AppTest

from apps.web.deferred_exports import DeferredExportUnavailable
from apps.web.launcher import CI_MANIFEST_DIR_ENV, WORKBENCH_STORAGE_ENV
from scopeproof_core.reviews.ci_continuation import load_ci_continuation
from scopeproof_core.reviews.ci_status import load_ci_status_manifest
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.apps.test_ci_comparison import (
    APP_PATH,
    _capture_downloads,
    _panel,
    _reopen,
    _resume,
    _upload_resume_file,
)
from tests.ci_comparison_fixture import ci_comparison_inputs

_INPUTS = Path("docs/examples/ci-handoff/reader/inputs")
_CONFIRM = "I confirm the tested commit"


def _by_label(widgets, label):
    item, = [w for w in widgets if w.label.startswith(label)]
    return item


def _upload(app, label, filename, xml=None):
    payload = xml if xml else (_INPUTS / filename).read_bytes()
    mime = "application/xml" if xml else "application/json"
    app = _by_label(app.file_uploader, label).set_value((filename, payload, mime)).run()
    assert not app.exception
    return app


@pytest.fixture
def guided(tmp_path, monkeypatch):
    state = ci_comparison_inputs()[0]
    storage = tmp_path / "store"
    JsonReviewStore(storage).save(state)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    app = _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    assert not app.exception
    return app, storage / f"{state.review.review_id}.json"


def test_duplicate_junit_positions_stay_in_the_original_report_for_both_modes(guided):
    app, record = guided
    before = record.read_bytes()
    xml = (
        b'<testsuite><testcase name="private"><error message="private"/></testcase>'
        b'<testcase name="another"/><testcase name="private"/></testsuite>'
    )
    _upload(app, "Initial results", "results.xml", xml)
    for opaque in (False, True):
        if opaque:
            _by_label(app.checkbox, "Prepare opaque IDs for initial").check().run()
        assert not app.exception
        errors = [e.value for e in app.error]
        assert any("suite-0001-case-0001 (error)" in e and "suite-0001-case-0003 (passed)" in e
                   for e in errors)
        assert not any("private" in e for e in errors)
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
        assert record.read_bytes() == before


def test_embedded_retries_pause_both_junit_workflows_without_disclosing_diagnostics(guided):
    app, record = guided
    before = record.read_bytes()
    xml = (
        b'<testsuite><testcase name="private"><flakyFailure message="private">'
        b'<system-out>private</system-out></flakyFailure></testcase></testsuite>'
    )
    for label in ("Initial results", "Local JUnit XML artifact"):
        _upload(app, label, "results.xml", xml)
        errors = [e.value for e in app.error]
        assert sum("suite-0001-case-0001" in e and "separate reports" in e for e in errors) == (
            1 if label == "Initial results" else 2
        )
        assert not any("private" in e for e in errors)
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
        assert record.read_bytes() == before


def test_guided_parallel_jobs_require_confirmation_and_keep_independent_results(
    guided, monkeypatch,
):
    from tests.reviews.test_ci_preparation import _actions_job

    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download CI comparison file")
    _upload(app, "Initial results", "linux.json", _actions_job(1, 41, "failed").payload)
    assert any("parallel job" in c.value for c in app.caption)
    _by_label(app.checkbox, "Include a targeted").check().run()
    _upload(app, "Rerun results", "mac.json", _actions_job(1, 42, "passed").payload)
    assert not app.error
    assert any("separate GitHub Actions jobs 41, 42" in w.value for w in app.warning)
    assert _source_preview(app)["GitHub Actions link"].tolist() == [
        "Run 91 · Attempt 1 · Job 41", "Run 91 · Attempt 1 · Job 42",
    ]
    confirm = _by_label(app.checkbox, _CONFIRM)
    assert not confirm.value and not downloads
    confirm.check().run()
    assert not app.exception
    pair = load_ci_continuation(ci_comparison_inputs()[0].bundle, downloads[-1]().encode())
    assert [run.run_id for run in pair.current_manifest.runs] == ["job-41", "job-42"]
    changes, = [frame.value for frame in app.dataframe if "Run assertion" in frame.value]
    assert changes.set_index("Run assertion").loc["job-42", "Current GitHub Actions link"] == (
        "Run 91 · Attempt 1 · Job 42"
    )
    assert any(t.test_id == "csv_header" and t.current.status == "unknown"
               for t in pair.test_changes())
    captured = downloads[-1]
    _upload(app, "Rerun results", "changed.json", _actions_job(1, 43, "passed").payload)
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        captured()
    assert record.read_bytes() == before


def test_replacing_prepared_job_link_invalidates_confirmation_and_snapshot(guided, monkeypatch):
    from tests.reviews.test_ci_preparation import prepared_job_report

    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download CI snapshot")
    original = prepared_job_report(ci_comparison_inputs()[0].bundle)
    _upload(app, "Initial results", "job.json", original)
    _by_label(app.checkbox, _CONFIRM).check().run()
    captured = downloads[-1]
    assert sha256(original).hexdigest() in captured().split("Report fingerprints", 1)[1]
    manifest = load_ci_status_manifest(original)
    manifest.runs[0].source_url = f"https://github.com/{manifest.repository}/issues/42"
    _upload(app, "Initial results", "job.json", manifest.model_dump_json().encode())
    assert any("numbered GitHub Actions job link" in msg.value for msg in app.error)
    assert not any(box.label.startswith(_CONFIRM) for box in app.checkbox)
    with pytest.raises(DeferredExportUnavailable):
        captured()
    assert record.read_bytes() == before


def test_visible_artifact_id_cannot_belong_to_another_run_in_the_same_repository():
    from apps.web.ci_preparation import ArchiveReview
    from tests.github.test_actions_discovery import _inspect_artifacts

    digest = "b" * 64
    preview = _inspect_artifacts({"digest": "sha256:" + digest})

    def cite(repo="Sample/Project", artifact=1):
        return ArchiveReview(preview).check_reported_artifact(
            "Initial", artifact, digest, repo, "78",
        )

    # Other repositories and IDs supply no information about this claim.
    assert cite(repo="another/project") is None and cite(artifact=2) is None
    with pytest.raises(ValueError, match=r"artifact #1.*run 77.*run 78"):
        cite()


def test_skipped_attempt_conflict_needs_active_exact_provenance_and_an_execution():
    from apps.web.ci_preparation import ArchiveReview
    from scopeproof_core.reviews.ci_status import CIStatusRun
    from tests.github.test_actions_discovery import _inspect_artifacts

    preview = _inspect_artifacts()
    skipped = preview.attempt.model_copy(update={"conclusion": "skipped"})
    checked = preview.model_copy(update={"attempt": skipped})
    prefix = "https://github.com/SAMPLE/project/actions/runs/77"
    run = CIStatusRun(
        run_id="original", head_sha=skipped.head_sha,
        source_url=prefix + "/attempts/2", outcomes={"first": "failed", "second": "skipped"},
    )
    session = ArchiveReview(checked)
    assert session.conflicts_with_skip(run)
    assert not ArchiveReview(None).conflicts_with_skip(run)
    assert not ArchiveReview(preview).conflicts_with_skip(run)
    assert not ArchiveReview(checked, historical=True).conflicts_with_skip(run)
    for change in [
        {"source_url": prefix}, {"source_url": prefix + "/attempts/1"},
        {"source_url": run.source_url.replace("SAMPLE", "another")},
        {"source_url": run.source_url.replace("/77/", "/78/")},
        {"head_sha": "c" * 40}, {"outcomes": {}}, {"outcomes": {"first": "skipped"}},
    ]:
        assert not session.conflicts_with_skip(run.model_copy(update=change))


@pytest.mark.parametrize("number", [1, 2])
def test_reattached_skipped_attempt_warning_follows_the_cited_attempt_without_a_listing(number):
    from apps.web.ci_links import CheckedArchives
    from apps.web.ci_note import SelectedArchive
    from apps.web.ci_preparation import ArchiveReview
    from tests.github.test_actions_discovery import _inspect_artifacts

    digest = "e" * 64
    preview = _inspect_artifacts()
    skipped = preview.attempt.model_copy(update={"conclusion": "skipped"})
    preview = preview.model_copy(update={"attempt": skipped, "files": None})
    repo = skipped.repository.full_name
    saved = ci_comparison_inputs()[2].model_copy(update={"repository": repo})
    run = saved.runs[0]
    run.run_id = f"77/attempts/{number}"
    run.source_url = f"https://github.com/{repo}/actions/runs/77/attempts/{number}"
    before = saved.model_dump_json()
    checked = CheckedArchives(
        selected=(SelectedArchive(run.run_id, digest, None),), zip_sizes=((digest, 123),),
    )
    result = ArchiveReview(preview).recheck_saved(saved, checked)
    assert (run.run_id in result.checks) == (number == 2)
    assert any("attempt 2 as skipped" in w for w in result.warnings) == (number == 2)
    assert not any("Conflicting artifact metadata" in w for w in result.warnings)
    assert saved.model_dump_json() == before and not checked.checks


def test_reattached_summary_rechecks_the_saved_zip_without_duplicating_its_claim():
    from apps.web.ci_links import CheckedArchives
    from apps.web.ci_note import SelectedArchive
    from apps.web.ci_preparation import ArchiveReview
    from tests.github.test_actions_discovery import _inspect_artifacts

    digest = "d" * 64
    preview = _inspect_artifacts({"digest": "sha256:" + digest, "size_in_bytes": 81})
    saved = ci_comparison_inputs()[2].model_copy(update={
        "repository": preview.attempt.repository.full_name,
    })
    run = saved.runs[0].run_id
    checked = CheckedArchives(
        selected=(SelectedArchive(run, digest, 1),),
        summary_artifacts=((run, 1, "77", digest),), zip_sizes=((digest, 80),),
    )
    session = ArchiveReview(None)
    session.recheck_saved(saved, checked)
    assert tuple(session.summary_artifacts) == checked.summary_artifacts
    with pytest.raises(ValueError, match="different ZIP digest or size"):
        ArchiveReview(preview).recheck_saved(saved, checked)


def test_shared_zip_groups_follow_the_preview_order_across_saved_runs():
    from apps.web.ci_note import SelectedArchive
    from apps.web.ci_preparation import ArchiveReview

    manifest = ci_comparison_inputs()[2]
    run = manifest.runs[0]
    manifest.runs = [run.model_copy(update={"run_id": f"job-{n}"}) for n in range(1, 7)]
    archives = ArchiveReview(None)
    archives.selected = tuple(
        SelectedArchive(f"job-{n}", digest * 64, None)
        for n, digest in ((6, "b"), (5, "a"), (4, "c"), (3, "b"), (2, "a"))
    )
    first, second = archives.shared_sources(manifest).values()
    assert first.startswith("Report rows 2, 5 share the same ZIP in the current input.")
    assert second.startswith("Report rows 3, 6 share the same ZIP in the current input.")


def test_repeated_artifact_id_needs_one_run_and_one_zip_without_a_github_lookup():
    from apps.web.ci_preparation import ArchiveReview

    archives = ArchiveReview(None)
    digest = "a" * 64

    def cite(label, artifact=501, run="77", archive=digest):
        return archives.check_reported_artifact(label, artifact, archive, "sample/project", run)

    # Separate reports within one archive can share the original artifact.
    assert cite("Initial") is None and cite("Rerun") is None
    assert cite("Third", artifact=502, run="78") is None
    with pytest.raises(ValueError, match=r"artifact #501.*Initial.*different runs"):
        cite("Fourth", run="78")
    with pytest.raises(ValueError, match=r"artifact #501.*Initial.*different ZIPs"):
        cite("Fifth", archive="b" * 64)


@pytest.mark.parametrize("summary", [False, True])
def test_prepare_parallel_junit_jobs_from_numbered_links_without_json(guided, monkeypatch, summary):
    app, record = guided
    before = record.read_bytes()
    state = ci_comparison_inputs()[0]
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    root = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/1/job/"
    for label, job, result in (("Initial", "41", "<failure/>"), ("Rerun", "42", "")):
        if label == "Rerun":
            _by_label(app.checkbox, "Include a targeted").check().run()
        xml = f'<testsuite name="ci"><testcase name="csv">{result}</testcase></testsuite>'
        if summary:
            _zip_report(app, label, {"results.xml": xml.encode()})
            _by_label(app.selectbox, label + " report in ZIP").select("results.xml").run()
            raw = _by_label(app.file_uploader, label + " results").value.getvalue()
            _by_label(app.checkbox, "Use GitHub job summary for " + label.lower()).check().run()
            text = (
                f"PR head tested · {state.review.head_sha}\n"
                f"Attempt · {root.removesuffix('/job/')}\n"
                f"ZIP SHA-256 · {sha256(raw).hexdigest()}\n"
                f"Artifact ID · {501 if label == 'Initial' else 502}"
            )
            _by_label(app.text_area, label + " job summary").set_value(text).run()
            _by_label(app.text_input, label + " numbered job URL").set_value(root + job).run()
            assert not app.exception
            continue
        _upload(app, label + " results", job + ".xml", xml.encode())
        _by_label(app.text_input, label + " HTTPS").set_value(root + job).run()
        fill = _by_label(app.button, "Fill from URL")
        assert f"job {job}" in fill.label
        fill.click().run()
        assert _by_label(app.text_input, label + " run ID").value == "77"
        assert _by_label(app.number_input, label + " attempt number").value == 1
        commit = _by_label(app.text_input, label + " tested commit")
        assert not commit.value
        commit.set_value(state.review.head_sha).run()
    links = _by_label(app.multiselect, "Tests for AC-01")
    assert not links.value and not packages
    links.set_value(links.options).run()
    assert not app.exception and not app.error
    assert _source_preview(app)["GitHub Actions link"].tolist() == [
        "Run 77 · Attempt 1 · Job 41", "Run 77 · Attempt 1 · Job 42",
    ]
    if summary:
        assert _source_preview(app)["Reported artifact ID"].tolist() == ["#501", "#502"]
        assert _source_preview(app)["ZIP SHA-256"].tolist() == [
            sha256(_by_label(app.file_uploader, label + " results").value.getvalue()).hexdigest()
            for label in ("Initial", "Rerun")
        ]
    else:
        assert "ZIP SHA-256" not in _source_preview(app)
    confirm = _by_label(app.checkbox, _CONFIRM)
    assert not confirm.value and not packages
    confirm.check().run()
    old = packages[-1]
    pair = load_ci_continuation(state.bundle, old().encode())
    assert pair.current_snapshot.criteria[0].status == "unknown"
    field = "Rerun numbered job URL" if summary else "Rerun HTTPS"
    if summary:
        summary_field = "Rerun job summary"
        valid = _by_label(app.text_area, summary_field).value
        conflicting = valid.replace("Artifact ID · 502", "Artifact ID · 501")
        _by_label(app.text_area, summary_field).set_value(conflicting).run()
        assert any("artifact #501" in e.value and "different ZIPs" in e.value for e in app.error)
        assert not any(box.label.startswith(_CONFIRM) for box in app.checkbox)
        assert _by_label(app.multiselect, "Tests for AC-01").value == links.options
        assert "ci_note_snapshot" not in app.session_state
        with pytest.raises(DeferredExportUnavailable):
            old()
        _by_label(app.text_area, summary_field).set_value(valid).run()
        assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
        _by_label(app.checkbox, _CONFIRM).check().run()
        old = packages[-1]
        _by_label(app.text_input, field).set_value(root.replace("attempts/1", "attempts/2") + "43")
        app.run()
        assert any("numbered job link" in error.value for error in app.error)
        assert not any(box.label.startswith(_CONFIRM) for box in app.checkbox)
        assert "ci_note_snapshot" not in app.session_state
    _by_label(app.text_input, field).set_value(root + "43").run()
    assert _by_label(app.multiselect, "Tests for AC-01").value == links.options
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        old()
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def _review_with_remapped_failure():
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reviews.lifecycle import append_resolution, new_review_state
    from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
    from tests.reviews.test_related_source import changed

    # Build B itself has failing checks and must never allow a new acceptance.
    source, manifest = ci_comparison_inputs()[:2]
    snapshot = load_demo_snapshot()
    snapshot.head_sha = "c" * 40
    snapshot.files = [changed("src/demo.py", f'print("{source.bundle.criteria[0].text}")')]
    state = new_review_state(build_review(snapshot, {
        "source_text": source.bundle.source_text,
        "criteria": [c.model_dump(mode="json") for c in source.bundle.criteria],
    }))
    manifest.repository, manifest.pr_number = snapshot.repository, snapshot.pr_number
    manifest.runs = manifest.runs[-1:]
    manifest.runs[0].head_sha = snapshot.head_sha
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Constructed local exception",
        ))
    return state, manifest


def test_changed_links_bind_draft_history_and_offline_comparison(tmp_path, monkeypatch, capsys):
    from scopeproof_core.cli import main
    from scopeproof_core.reviews.ci_note import NoteReference

    state, manifest = _review_with_remapped_failure()
    storage = tmp_path / "reviews"
    store = JsonReviewStore(storage)
    record = store.save(state)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    files = _capture_downloads(monkeypatch, "Download prepared manifest")
    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    report, prepared = tmp_path / "source.json", tmp_path / "manifest.json"
    report.write_bytes(manifest.model_dump_json().encode())
    _upload(app, "Initial results", "demo.json", report.read_bytes())
    _by_label(app.multiselect, "Tests for AC-01").set_value(["csv_header"])
    _by_label(app.multiselect, "Tests for AC-03").set_value(["category_filter"]).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    prepared.write_text(files[-1]())
    html = snapshots[-1]()
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Check what changed for AC-01.")
    app.button(key="insert_ci_note_reference").click().run()
    note = app.text_area(key="final_acceptance_note").value
    assert "Changed links SHA-256" in note
    assert "category_filter" not in note and "https://" not in note
    reference = NoteReference.from_comment(note)
    assert reference.inputs == (sha256(prepared.read_bytes()).hexdigest(),)
    assert reference.links_sha256 in html and store.load(state.review.review_id) == state
    app.button(key="record_final_acceptance").click().run()
    assert not app.exception and store.load(state.review.review_id).review.final_acceptance
    original = record.read_bytes()
    args = [
        "check-ci-note", state.review.review_id, str(prepared), "--storage-dir", str(storage),
    ]
    capsys.readouterr()
    assert main(args) == 1
    assert "test link fingerprint" in capsys.readouterr().out
    command = [*args, "--link-report", str(report), "--all-decisions"]
    assert main(command) == 0
    assert "match the attached inputs" in capsys.readouterr().out
    reopened = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    reopened = _reopen(reopened, state.review.review_id)
    _upload(reopened, "CI status manifest", "prepared.json", prepared.read_bytes())
    assert any("test link fingerprint" in label.value for label in reopened.caption)
    _by_label(reopened.checkbox, "Compare supplied test links").check().run()
    _by_label(reopened.file_uploader, "Single-run link reports").set_value([
        ("report.json", report.read_bytes(), "application/json"),
    ]).run()
    assert not reopened.exception
    assert any("match the attached inputs" in label.value for label in reopened.caption)
    report.write_bytes(report.read_bytes() + b"\n")
    assert main(command) == 1
    output = capsys.readouterr().out
    assert "test link fingerprint" in output and "category_filter" not in output
    assert record.read_bytes() == original


def test_remapped_failure_stays_visible_in_preview_and_decision_draft(tmp_path, monkeypatch):
    from tests.apps.test_decision_overview import _final_acceptance_panel_text

    state, manifest = _review_with_remapped_failure()
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    files = _capture_downloads(monkeypatch, "Download prepared manifest")
    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    _upload(app, "Initial results", "demo.json", manifest.model_dump_json().encode())
    assert not any("Supplied links" in d.value for d in app.dataframe)
    _by_label(app.multiselect, "Tests for AC-01").set_value(["csv_header"])
    _by_label(app.multiselect, "Tests for AC-03").set_value(["category_filter"]).run()
    table, = [d.value for d in app.dataframe if "Supplied links" in d.value]
    row = table.set_index("Test").loc["category_filter"]
    assert (row["Mapping source"], row["Reported result"]) == ("B", "Failed")
    assert (row["Supplied links"], row["Selected links"]) == ("AC-01", "AC-03")
    assert not files and not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = files[-1]
    snapshot_download = snapshots[-1]
    assert "Changed test links" in snapshot_download()
    assert load_ci_status_manifest(old().encode()).expected_tests["AC-03"] == ["category_filter"]
    assert app.button(key="recheck_queue_AC-01")
    assert any("Unlinked failed test · category_filter" in t.value for t in app.text)
    _by_label(app.toggle, "Inspect AC-01 CI attempts").set_value(True).run()
    moved = [d.value for d in app.dataframe if "Supplied links" in d.value]
    assert len(moved) == 2 and all(frame.equals(table) for frame in moved)
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    assert any("Changed test links" in line for line in _final_acceptance_panel_text(app))
    note, = [e for e in app.expander if e.label.startswith("Inspect CI evidence from")]
    historic, = [d.value for d in note.get("dataframe") if "Supplied links" in d.value]
    assert historic.equals(table)
    rechecks, = [d.value for d in note.get("dataframe") if "Decision to recheck" in d.value]
    old_link = rechecks.set_index("Requirement").loc["AC-01"]
    assert old_link["Current input"] == "Passed"
    assert "Unlinked failed test · category_filter" in old_link["Next action"]
    with pytest.raises(DeferredExportUnavailable):
        old()
    with pytest.raises(DeferredExportUnavailable):
        snapshot_download()
    app.text_area(key="final_acceptance_note").set_value("Check what this failure covers.")
    app.button(key="keep_acceptance_draft").click().run()
    _by_label(app.multiselect, "Tests for AC-01").set_value(["category_filter"])
    _by_label(app.multiselect, "Tests for AC-03").set_value(["csv_header"]).run()
    assert "ci_note_snapshot" not in app.session_state
    assert not any("Supplied links" in d.value for d in app.dataframe)
    assert app.text_area(key="final_acceptance_note").value == "Check what this failure covers."
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_guided_build_b_downloads_and_expiry(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    html = _capture_downloads(monkeypatch, "Download CI comparison")
    package = _capture_downloads(monkeypatch, "Download CI comparison file")
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _upload(app, "Initial results", "B-ci.json")
    app = _by_label(app.checkbox, "Include a targeted").check().run()
    app = _upload(app, "Rerun results", "B-targeted-ci.json")
    assert not html and not prepared and not package
    assert any("Expected []; observed [3]" in x.value for x in app.text)
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    assert "Action required" in html[-1]()
    comparison = load_ci_continuation(ci_comparison_inputs()[0].bundle, package[-1]().encode())
    assert prepared[-1]().encode() == comparison.current_payload
    assert [row.current.status for row in comparison.test_changes()] == [
        "failed", "passed", "failed",
    ]
    assert [r.run_id for r in comparison.current_manifest.runs] == ["B", "B-targeted"]
    old = (html[-1], package[-1], prepared[-1])
    app = _by_label(app.multiselect, "Tests for AC-01").set_value([]).run()
    assert not app.exception
    assert any("Map every" in message.value for message in app.error)
    for callback in old:
        with pytest.raises(DeferredExportUnavailable):
            callback()
    app = _by_label(app.multiselect, "Tests for AC-01").set_value(["category_filter"]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert record.read_bytes() == before


def test_wrong_commit_and_changed_inputs_cancel_preview(guided, monkeypatch):
    app, _ = guided
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _upload(app, "Initial results", "A-ci.json")
    assert any("tested commit differs" in msg.value for msg in app.error)
    assert not downloads
    app = _upload(app, "Initial results", "B-ci.json")
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    single = downloads[-1]
    assert len(load_ci_status_manifest(single().encode()).runs) == 1
    app = _upload(app, "Initial results", "B-targeted-ci.json")
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        single()


def _source_preview(app):
    rows, = [frame.value for frame in app.dataframe if "Report SHA-256" in frame.value]
    return rows.set_index("Run or attempt")


def test_single_junit_has_no_implied_source_or_test_mapping(guided, monkeypatch):
    app, _ = guided
    html = _capture_downloads(monkeypatch, "Download CI snapshot")
    raw = b'<testsuite name="s"><testcase name="visible"/></testsuite>'
    app = _upload(app, "Initial results", "first.xml", raw)
    assert not _by_label(app.text_input, "Initial tested commit").value
    _by_label(app.text_input, "Initial run ID").set_value("run-17")
    _by_label(app.number_input, "Initial attempt number").set_value(1)
    _by_label(app.text_input, "Initial tested commit").set_value(
        ci_comparison_inputs()[0].review.head_sha,
    )
    _by_label(app.text_input, "Initial HTTPS").set_value("https://ci.example.org/run/17")
    app = app.run()
    assert not app.exception
    first = _by_label(app.multiselect, "Tests for AC-01")
    assert not first.value
    app = first.set_value([first.options[0]]).run()
    assert not html
    assert any("remain unknown" in msg.value for msg in app.warning)
    rows, = [frame.value for frame in app.dataframe if "Mapped test" in frame.value]
    assert rows.loc[rows["Requirement"] == "AC-01", "Attempt outcomes"].item() == "#1 Passed"
    unmapped = rows.loc[rows["Requirement"] == "AC-02"].iloc[0]
    assert unmapped["Preview"] == "Unknown" and unmapped["Mapped test"] == "No test mapped"
    assert unmapped["Attempt outcomes"] == ""
    assert _source_preview(app).loc["run-17/attempts/1"].to_dict() == {
        "Report row": 1,
        "Supplied tested commit": ci_comparison_inputs()[0].review.head_sha,
        "Source": "https://ci.example.org/run/17", "Report SHA-256": sha256(raw).hexdigest(),
    }
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    snapshot = html[-1]()
    assert "run-17/attempts/1" in snapshot
    assert "Required evidence · E3" in snapshot
    assert '<a href="#criterion-3">AC-03</a>' in snapshot
    previous = html[-1]
    app = _by_label(app.text_input, "Initial run ID").set_value("run-18").run()
    assert _source_preview(app).index.tolist() == ["run-18/attempts/1"]
    assert _by_label(app.multiselect, "Tests for AC-01").value
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        previous()


def test_replacing_or_removing_template_needs_fresh_confirmation(guided, monkeypatch):
    app, _ = guided
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _upload(app, "Initial results", "B-ci.json")
    app = _by_label(app.checkbox, "Reuse mappings").check().run()
    app = _upload(app, "Previous mappings", "B-scopeproof-manifest.json")
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    previous = downloads[-1]
    app = _upload(app, "Previous mappings", "B-targeted-scopeproof-manifest.json")
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        previous()
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    app = _by_label(app.checkbox, "Reuse mappings").uncheck().run()
    assert not _by_label(app.checkbox, _CONFIRM).value


def test_grouped_report_is_opt_in_and_download_expires_on_change(guided, monkeypatch):
    app, _ = guided
    html = _capture_downloads(monkeypatch, "Download CI comparison")
    app = _upload(app, "Initial results", "B-ci.json")
    app = _by_label(app.checkbox, "Include a targeted").check().run()
    app = _upload(app, "Rerun results", "B-targeted-ci.json")
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    heading = "Confirmed requirements and supplied results"
    default = html[-1]
    assert heading not in default()
    app = _by_label(app.checkbox, "Group test results").check().run()
    assert not app.exception
    detailed = html[-1]
    assert heading in detailed()
    assert "3 awaiting a decision" in detailed()
    preview, = [df.value for df in app.dataframe if "Recorded decision" in df.value]
    header = preview.set_index("Requirement").loc["AC-03"]
    assert header["Reported CI"] == "Passed" and header["Gate effect"] == "Blocking"
    assert header["Recorded decision"] == "Awaiting decision"
    with pytest.raises(DeferredExportUnavailable):
        default()
    app = _by_label(app.checkbox, "Group test results").uncheck().run()
    assert heading not in html[-1]()
    with pytest.raises(DeferredExportUnavailable):
        detailed()
    _by_label(app.multiselect, "Tests for AC-01").set_value(["csv_header"])
    _by_label(app.multiselect, "Tests for AC-03").set_value(["category_filter"]).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert "Changed test links" in html[-1]()
    _by_label(app.checkbox, "Group test results").check().run()
    assert "Unlinked failed test · category_filter" in html[-1]()


def test_constructed_ticket_to_rerun_decision_and_report(tmp_path, monkeypatch):
    """Exercise the product route using a mocked public PR and two ordinary XML files."""
    from functools import partialmethod
    from time import perf_counter

    from scopeproof_core.github.client import GitHubClient
    from scopeproof_core.github.discovery import fetch_linked_issue
    from scopeproof_core.schemas.models import HumanDecision, source_text_sha256
    from tests.github.test_actions_discovery import HEAD, ISSUE, api, public_api, public_snapshot

    start = perf_counter()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(tmp_path / "records"))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    init = partialmethod(GitHubClient.__init__, transport=api())
    monkeypatch.setattr(GitHubClient, "__init__", init)
    monkeypatch.setattr(GitHubClient, "fetch_pull_request", lambda *a, **kw: public_snapshot())
    monkeypatch.setattr(GitHubClient, "fetch_candidate_files", lambda *a, **kw: [])
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    monkeypatch.setattr("apps.web.ci_discovery.fetch_linked_issue", lambda *a: issue)
    reports = _capture_downloads(monkeypatch, "Download CI comparison")
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    app.button(key="fetch_pr").click().run()
    _by_label(app.button, "Read public issue").click().run()
    _by_label(app.button, "Use description").click().run()
    app.toggle(key="checklist_mode").set_value(True).run()
    app.button(key=f"prepare_list_{source_text_sha256(ISSUE['body'])}").click().run()
    assert app.button(key="run_analysis").disabled
    app.text_input(key="criteria_source_confirmer").set_value("Constructed reviewer").run()
    app.button(key="confirm_criteria").click().run()
    app.button(key="run_analysis").click().run()
    assert not app.exception
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    for attempt, label, result in [(1, "Initial", "<skipped/>"), (2, "Rerun", "<failure/>")]:
        xml = f'<testsuite name="s"><testcase name="csv">{result}</testcase></testsuite>'
        _upload(app, f"{label} results", f"attempt-{attempt}.xml", xml.encode())
        _by_label(app.text_input, f"{label} run ID").set_value("77")
        _by_label(app.number_input, f"{label} attempt number").set_value(attempt)
        _by_label(app.text_input, f"{label} tested commit").set_value(HEAD)
        _by_label(app.text_input, f"{label} HTTPS").set_value(
            f"https://github.com/sample/project/actions/runs/77/attempts/{attempt}",
        ).run()
        if attempt == 1:
            _by_label(app.checkbox, "Include a targeted").check().run()
    box = _by_label(app.multiselect, "Tests for AC-01")
    box.set_value([box.options[0]]).run()
    assert not reports
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    issued = reports[-1]
    html = issued()
    assert "New failures 1" in html and "77/attempts/2" in html
    assert not app.session_state["review_state"].resolution_events
    app.text_input(key="decision_reviewer").set_value("Constructed reviewer").run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert not any(b.label == "Download CI comparison" for b in app.get("download_button"))
    with pytest.raises(DeferredExportUnavailable):
        issued()
    _by_label(app.checkbox, _CONFIRM).check().run()
    issued = reports[-1]
    assert "New failures 1" in issued()
    app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED).run()
    app.text_area(key="resolution_note").set_value("Investigate the reported CSV failure.").run()
    assert not any(b.label == "Download CI comparison" for b in app.get("download_button"))
    with pytest.raises(DeferredExportUnavailable):
        issued()
    app.button(key="save_resolution").click().run()
    assert not app.exception
    state = app.session_state["review_state"]
    assert len(state.resolution_events) == 1
    assert state.resolution_events[0].reviewer == "Constructed reviewer"
    assert not state.review.final_acceptance
    with pytest.raises(DeferredExportUnavailable):
        issued()
    assert any(b.label == "Download CI comparison" for b in app.get("download_button"))
    assert "Recorded final acceptance (unchanged): <strong>No" in reports[-1]()
    print(f"Mocked ticket through JUnit, decision and HTML inspection {perf_counter()-start:.2f}s")
    _check_resumed_discovery(app, packages, state)


def _check_resumed_discovery(app, packages, state):
    from unittest.mock import patch

    from scopeproof_core.github.discovery import discover_runs, inspect_attempt
    from tests.github.test_actions_discovery import PR, RUN, api, public_api

    original = state.model_dump_json()
    saved = packages[-1]().encode()
    third = dict(RUN, run_attempt=3)
    runs = discover_runs(state.review, transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [third]},
    ))
    inspected = inspect_attempt(state.review, runs.runs[0], 3, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/3", third),
        ("/actions/runs/77/artifacts", {"total_count": 0, "artifacts": []}), ("/pulls/44", PR),
    ))
    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs) as refresh,
        patch("apps.web.ci_discovery.inspect_attempt", return_value=inspected) as inspect,
    ):
        app = _upload_resume_file(_resume(app), saved)
        assert not any(b.label == "Refresh GitHub runs" for b in app.button)
        _by_label(app.checkbox, "Append a rerun").check().run()
        refresh.assert_not_called()
        _by_label(app.button, "Refresh GitHub runs").click().run()
        inspect.assert_not_called()
        _by_label(app.button, "Inspect later attempt 3 · Run 77").click().run()
        xml = b'<testsuite name="s"><testcase name="csv"/></testsuite>'
        _upload(app, "New rerun results", "third.xml", xml)
        assert not _by_label(app.text_input, "New rerun run ID").value
        _by_label(app.button, "Copy run 77").click().run()
        assert _by_label(app.number_input, "New rerun attempt number").value == 3
        assert not _by_label(app.text_input, "New rerun tested commit").value
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
        _by_label(app.text_input, "New rerun tested commit").set_value(state.review.head_sha).run()
        assert not _by_label(app.checkbox, _CONFIRM).value
        _by_label(app.checkbox, _CONFIRM).check().run()
        assert not app.exception
        refresh.assert_called_once()
        inspect.assert_called_once()
        extended = load_ci_continuation(state.bundle, packages[-1]().encode())
        assert extended.current_manifest.runs[-1].run_id == "77/attempts/3"
        assert extended.test_changes()[0].current.status == "unknown"
        assert app.session_state["review_state"].model_dump_json() == original


def _zip_report(app, label, entries):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    app = _by_label(app.file_uploader, label + " results").set_value(
        ("artifact.zip", buffer.getvalue(), "application/zip"),
    ).run()
    assert not app.exception
    return app


def test_zip_requires_selection_and_reconfirmation_for_identical_member_bytes(guided, monkeypatch):
    app, record = guided
    original = record.read_bytes()
    html = _capture_downloads(monkeypatch, "Download CI comparison")
    package = _capture_downloads(monkeypatch, "Download CI comparison file")
    initial = (_INPUTS / "B-ci.json").read_bytes()
    rerun = (_INPUTS / "B-targeted-ci.json").read_bytes()
    app = _zip_report(app, "Initial", {"attempt/initial.json": initial})
    choose = _by_label(app.selectbox, "Initial report in ZIP")
    assert choose.value is None and not html
    assert not any(item.label.startswith("Tests for ") for item in app.multiselect)
    choose.select("attempt/initial.json").run()
    _by_label(app.checkbox, "Include a targeted").check().run()
    app = _zip_report(app, "Rerun", {"a.json": rerun, "b.json": rerun})
    _by_label(app.selectbox, "Rerun report in ZIP").select("a.json").run()
    assert not html and not package
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    first = html[-1], package[-1]
    assert "New failures 1" in first[0]()
    assert "Retained failures 1" in first[0]()
    assert "artifact.zip" not in first[1]() and "a.json" not in first[1]()
    _by_label(app.selectbox, "Rerun report in ZIP").select("b.json").run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    for old in first:
        with pytest.raises(DeferredExportUnavailable):
            old()
    _by_label(app.checkbox, _CONFIRM).check().run()
    second = html[-1]
    assert "New failures 1" in second()
    app = _zip_report(app, "Rerun", {"b.json": rerun})
    assert _by_label(app.selectbox, "Rerun report in ZIP").value is None
    with pytest.raises(DeferredExportUnavailable):
        second()
    assert original == record.read_bytes()


def test_zip_keeps_wrong_commit_rejected_and_supports_plain_file_recovery(guided):
    app, _ = guided
    app = _zip_report(app, "Initial", {"previous.json": (_INPUTS / "A-ci.json").read_bytes()})
    _by_label(app.selectbox, "Initial report in ZIP").select("previous.json").run()
    assert any("tested commit differs" in msg.value for msg in app.error)
    app = _zip_report(app, "Initial", {"../bad.xml": b"<testsuite/>"})
    assert any("relative paths" in msg.value for msg in app.error)
    assert not any(item.label.startswith(_CONFIRM) for item in app.checkbox)
    app = _upload(app, "Initial results", "B-ci.json")
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value


@pytest.mark.parametrize("opaque", [False, True])
def test_summary_checks_the_selected_xml_before_local_pseudonymization(guided, monkeypatch, opaque):
    app, record = guided
    before = record.read_bytes()
    manifests = _capture_downloads(monkeypatch, "Download prepared manifest")
    review = ci_comparison_inputs()[0].review
    xml = b'<testsuite name="demo"><testcase name="export"/></testsuite>'
    other = xml.replace(b"export", b"filter")
    _zip_report(app, "Initial", {
        "intended.xml": xml, "other.xml": other, "copy/other.XML": other, "other.json": other,
    })
    _by_label(app.selectbox, "Initial report in ZIP").select("intended.xml").run()
    if opaque:
        _by_label(app.checkbox, "Prepare opaque IDs for initial").check().run()
    archive = _by_label(app.file_uploader, "Initial results").value.getvalue()
    _by_label(app.checkbox, "Use GitHub job summary for initial").check().run()
    summary = (
        f"PR head tested · {review.head_sha}\n"
        f"Attempt · https://github.com/{review.repository}/actions/runs/77/attempts/2\n"
        f"ZIP SHA-256 · {sha256(archive).hexdigest()}\nArtifact ID · 88"
    )

    def paste(report):
        extra = "" if report is None else f"\nJUnit XML SHA-256 · {sha256(report).hexdigest()}"
        _by_label(app.text_area, "Initial job summary").set_value(summary + extra).run()
        assert not app.exception

    matches = "other.xml\ncopy/other.XML"
    paste(b"absent")
    assert any("No XML member matches" in item.value for item in app.caption)
    _by_label(app.text_area, "Initial job summary").set_value(
        summary.replace(review.head_sha, "e" * 40)
        + f"\nJUnit XML SHA-256 · {sha256(other).hexdigest()}"
    ).run()
    assert any("reviewed commit" in e.value for e in app.error)
    assert matches not in [item.value for item in app.text]
    paste(other)
    assert any("selected XML" in e.value for e in app.error)
    assert matches in [item.value for item in app.text]
    assert _by_label(app.selectbox, "Initial report in ZIP").value == "intended.xml"
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    links = _by_label(app.multiselect, "Tests for AC-01")
    links.set_value(links.options[:1]).run()
    chosen = _by_label(app.multiselect, "Tests for AC-01").value
    assert len(chosen) == 1 and chosen[0].startswith("junit.")
    paste(xml)
    assert matches not in [item.value for item in app.text]
    assert _by_label(app.multiselect, "Tests for AC-01").value == chosen
    assert not _by_label(app.checkbox, _CONFIRM).value and not manifests
    row = _source_preview(app).loc["77/attempts/2"]
    assert row["Job summary XML"] == "Original XML matches"
    assert (row["Report SHA-256"] == sha256(xml).hexdigest()) == (not opaque)
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = manifests[-1]
    assert sha256(xml).hexdigest() not in old()
    paste(None)
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert _by_label(app.multiselect, "Tests for AC-01").value == chosen
    with pytest.raises(DeferredExportUnavailable):
        old()
    assert record.read_bytes() == before


def _find_xml(app, entries, xml):
    _zip_report(app, "Initial", entries)
    _by_label(app.checkbox, "Find initial XML by GitHub job summary").check().run()
    archive = _by_label(app.file_uploader, "Initial results").value.getvalue()
    review = ci_comparison_inputs()[0].review
    return (
        f"PR head tested · {review.head_sha}\n"
        f"Attempt · https://github.com/{review.repository}/actions/runs/77/attempts/2\n"
        f"ZIP SHA-256 · {sha256(archive).hexdigest()}\nArtifact ID · 88\n"
        f"JUnit XML SHA-256 · {sha256(xml).hexdigest()}"
    )


def test_find_xml_before_selection_reuses_summary_without_choosing_or_confirming(
    guided, monkeypatch,
):
    app, record = guided
    before = record.read_bytes()
    manifests = _capture_downloads(monkeypatch, "Download prepared manifest")
    xml = b'<testsuite name="ci"><testcase name="export"/></testsuite>'
    other = xml.replace(b"export", b"filter")
    summary = _find_xml(app, {
        "a.xml": xml, "copy/a.XML": xml, "unrelated.xml": other, "copy.json": xml,
    }, xml)

    def paste(value):
        _by_label(app.text_area, "Initial job summary").set_value(value).run()
        assert not app.exception

    sha = sha256(xml).hexdigest()
    for bad, message in (
        (summary.rsplit("\n", 1)[0], "No XML digest"),
        (summary.replace(ci_comparison_inputs()[0].review.head_sha, "e" * 40), "reviewed commit"),
        (summary.replace(sha, "0" * 64), "No XML member matches"),
    ):
        paste(bad)
        assert any(message in e.value for e in app.error)
        assert not any(s.label.startswith("Initial report in ZIP") for s in app.selectbox)
    paste(summary)
    select = _by_label(app.selectbox, "Initial report in ZIP")
    assert select.options == ["a.xml", "copy/a.XML"] and select.value is None
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    select.select("copy/a.XML").run()
    _by_label(app.checkbox, "Prepare opaque IDs for initial").check().run()
    assert _by_label(app.text_area, "Initial job summary").value == summary
    links = _by_label(app.multiselect, "Tests for AC-01")
    links.set_value(links.options[:1]).run()
    assert _source_preview(app).loc["77/attempts/2", "Job summary XML"] == "Original XML matches"
    assert not _by_label(app.checkbox, _CONFIRM).value and not manifests
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = manifests[-1]
    assert "copy/a.XML" not in old()
    paste(summary.replace(sha, sha256(other).hexdigest()))
    only = _by_label(app.selectbox, "Initial report in ZIP")
    assert only.options == ["unrelated.xml"] and only.value is None
    with pytest.raises(DeferredExportUnavailable):
        old()
    only.select("unrelated.xml").run()
    links = _by_label(app.multiselect, "Tests for AC-01")
    assert not links.value
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    links.set_value(links.options[:1]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert record.read_bytes() == before


def test_summary_lookup_rejects_json_disguised_as_xml(guided):
    app, _ = guided
    data = (_INPUTS / "B-ci.json").read_bytes()
    summary = _find_xml(app, {"a.xml": data, "other.xml": b"<testsuite/>"}, data)
    _by_label(app.text_area, "Initial job summary").set_value(summary).run()
    _by_label(app.selectbox, "Initial report in ZIP").select("a.xml").run()
    assert not app.exception
    assert any("Choose JUnit results named .xml" in e.value for e in app.error)
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)


def test_zip_job_summary_requires_source_and_mapping_confirmation(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    review = ci_comparison_inputs()[0].review
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    xml = b'<testsuite name="ci"><testcase name="csv"><failure/></testcase></testsuite>'
    _zip_report(app, "Initial", {"results.xml": xml})
    _by_label(app.selectbox, "Initial report in ZIP").select("results.xml").run()
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = sha256(raw).hexdigest()
    url = f"https://github.com/{review.repository}/actions/runs/77/attempts/2"
    summary = f"PR head tested · {review.head_sha}\nAttempt · {url}\nZIP SHA-256 · {digest}"
    _by_label(app.checkbox, "Use GitHub job summary for initial").check().run()

    def paste(text):
        _by_label(app.text_area, "Initial job summary").set_value(text).run()
        assert not app.exception

    for invalid, message in (
        (summary.replace(digest, "0" * 64), "ZIP digest"),
        (summary.replace(review.head_sha, "e" * 40), "reviewed commit"),
        (summary.replace(review.repository, "wrong/project"), "repository"),
    ):
        paste(invalid)
        assert any(message in e.value for e in app.error)
        assert not downloads and not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    paste(summary)
    assert not downloads and len(app.error) == 1
    assert "Map every supplied test" in app.error[0].value
    mapping = _by_label(app.multiselect, "Tests for AC-01")
    assert not mapping.value
    chosen = [mapping.options[0]]
    mapping.set_value(chosen).run()
    assert not _by_label(app.checkbox, _CONFIRM).value and not downloads
    assert _source_preview(app).loc["77/attempts/2", "Source"] == url
    _by_label(app.checkbox, _CONFIRM).check().run()
    first = downloads[-1]
    output = first().encode()
    run, = load_ci_status_manifest(output).runs
    assert run.head_sha == review.head_sha and list(run.outcomes.values()) == ["failed"]
    assert digest.encode() not in output and b"PR head tested" not in output
    paste(summary + "\nArtifact ID · 12345")
    assert any("Reported artifact #12345" in item.value for item in app.text)
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert _by_label(app.multiselect, "Tests for AC-01").value == chosen
    with pytest.raises(DeferredExportUnavailable):
        first()
    _by_label(app.checkbox, _CONFIRM).check().run()
    first = downloads[-1]
    assert first().encode() == output
    paste(summary.replace("attempts/2", "attempts/3") + "\nArtifact ID · 12345")
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert _by_label(app.multiselect, "Tests for AC-01").value == chosen
    with pytest.raises(DeferredExportUnavailable):
        first()
    assert record.read_bytes() == before


def test_summary_tracks_inspected_attempt_hints_and_expiry_even_without_a_zip_match(
    guided, monkeypatch,
):
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, record = guided
    before = record.read_bytes()
    review = ci_comparison_inputs()[0].review
    downloads = _capture_downloads(monkeypatch, "Download CI snapshot")
    _zip_report(app, "Initial", {"private.xml": b'<testsuite><testcase name="csv"/></testsuite>'})
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = sha256(raw).hexdigest()
    entry = {"name": "junit-77-attempt-1", "size_in_bytes": len(raw), "digest": None}

    def inspect(**overrides):
        result = _inspect_artifacts(
            {**entry, **overrides}, {**entry, "name": "junit-999-attempt-8"},
        )
        run = result.attempt
        return result.model_copy(update={"attempt": run.model_copy(update={
            "repository": run.repository.model_copy(update={"full_name": review.repository}),
            "head_sha": review.head_sha,
        })})

    preview = inspect()
    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
    )
    _by_label(app.selectbox, "Initial report in ZIP").select("private.xml").run()
    _by_label(app.checkbox, "Use GitHub job summary for initial").check().run()
    url = f"https://github.com/{review.repository}/actions/runs/77/attempts/2"
    _by_label(app.text_area, "Initial job summary").set_value(
        f"PR head tested · {review.head_sha}\nAttempt · {url}\nZIP SHA-256 · {digest}\n"
        "Artifact ID · 1",
    ).run()
    mapping = _by_label(app.multiselect, "Tests for AC-01")
    choice = mapping.options[:1]
    mapping.set_value(choice).run()
    prior = None
    for inspected, hint in (
        (preview, "suggests run 77, attempt 1"),
        (inspect(expired=True, digest="sha256:" + digest), "listed as expired"),
        (inspect(id=3), "not visible in this listing"),
    ):
        preview = inspected
        app.run()
        assert not app.exception and not _by_label(app.checkbox, _CONFIRM).value
        assert _by_label(app.multiselect, "Tests for AC-01").value == choice
        if prior:
            with pytest.raises(DeferredExportUnavailable):
                prior()
        assert any(hint in w.value for w in app.warning)
        _by_label(app.checkbox, _CONFIRM).check().run()
        prior = downloads[-1]
        html = prior()
        assert hint in html and "Reported artifact #1" in html and digest in html
        assert "ZIP bytes match" not in html and "suggests run 999" not in html
        assert ("suggests run 77" in html) == ("suggests" in hint)
        if "suggests" in hint:
            assert "summary cites attempt 2" in html and "no digest for that ID" in html
    preview = inspect(name="junit-77-attempt-2", digest="sha256:" + digest)
    app.run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert any("ZIP bytes match #1" in s.value for s in app.success)
    with pytest.raises(DeferredExportUnavailable):
        prior()
    assert record.read_bytes() == before


def test_job_summary_checks_the_named_artifact_even_when_other_bytes_match(guided, monkeypatch):
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, record = guided
    before = record.read_bytes()
    review = ci_comparison_inputs()[0].review
    reports = _capture_downloads(monkeypatch, "Download CI snapshot")
    _zip_report(app, "Initial", {"results.xml": b'<testsuite><testcase name="csv"/></testsuite>'})
    _by_label(app.selectbox, "Initial report in ZIP").select("results.xml").run()
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = sha256(raw).hexdigest()
    entry = {"size_in_bytes": len(raw), "digest": "sha256:" + digest}
    result = _inspect_artifacts(
        entry, {**entry, "expired": True}, {**entry, "digest": "sha256:" + "0" * 64},
        {**entry, "size_in_bytes": len(raw) + 1, "digest": None},
    )
    run = result.attempt
    repo = run.repository.model_copy(update={"full_name": review.repository})
    preview = result.model_copy(update={"attempt": run.model_copy(update={
        "repository": repo, "head_sha": review.head_sha,
    })})
    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
    )
    url = f"https://github.com/{review.repository}/actions/runs/77/attempts/2"
    summary = f"PR head tested · {review.head_sha}\nAttempt · {url}\nZIP SHA-256 · {digest}"
    _by_label(app.checkbox, "Use GitHub job summary for initial").check().run()

    def cite(artifact):
        _by_label(app.text_area, "Initial job summary").set_value(
            f"{summary}\nArtifact ID · {artifact}",
        ).run()
        assert not app.exception

    cite(1)
    assert any("ZIP bytes match #1" in item.value for item in app.success)
    mapping = _by_label(app.multiselect, "Tests for AC-01")
    chosen = mapping.options[:1]
    mapping.set_value(chosen).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = reports[-1]
    assert "ZIP source needs review" not in old()
    for artifact in (3, 4):
        cite(artifact)
        assert any(f"artifact #{artifact}" in item.value for item in app.error)
        assert not any("ZIP bytes match" in item.value for item in app.success)
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
        assert _by_label(app.multiselect, "Tests for AC-01").value == chosen
    with pytest.raises(DeferredExportUnavailable):
        old()

    for artifact in (2, 99):
        cite(artifact)
        warning = f"Reported artifact #{artifact} is outside the visible live ZIP matches"
        assert any(warning in item.value for item in app.warning)
        assert not any("ZIP bytes match" in item.value for item in app.success)
        assert not _by_label(app.checkbox, _CONFIRM).value
        _by_label(app.checkbox, _CONFIRM).check().run()
        assert warning in reports[-1]() and digest in reports[-1]()
    latest = reports[-1]
    summary = summary.replace("/runs/77/", "/runs/78/")
    cite(1)
    assert any("artifact #1" in e.value and "run 78" in e.value for e in app.error)
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    assert _by_label(app.multiselect, "Tests for AC-01").value == chosen
    with pytest.raises(DeferredExportUnavailable):
        latest()
    summary = summary.replace("/runs/78/", "/runs/77/")
    cite(1)
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert before == record.read_bytes()


@pytest.mark.parametrize("resume", [False, True])
def test_corrected_summary_keeps_selected_rerun_and_links_but_expires_confirmation(
    guided, monkeypatch, resume,
):
    app, record = guided
    before = record.read_bytes()
    review = ci_comparison_inputs()[0].review
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")

    def supply(label, number, result):
        xml = f'<testsuite name="ci"><testcase name="csv">{result}</testcase></testsuite>'
        _zip_report(app, label, {"results.xml": xml.encode()})
        _by_label(app.selectbox, label + " report in ZIP").select("results.xml").run()
        raw = _by_label(app.file_uploader, label + " results").value.getvalue()
        _by_label(app.checkbox, "Use GitHub job summary for " + label.lower()).check().run()
        url = f"https://github.com/{review.repository}/actions/runs/77/attempts/{number}"
        text = (
            f"PR head tested · {review.head_sha}\nAttempt · {url}\n"
            f"ZIP SHA-256 · {sha256(raw).hexdigest()}"
        )
        _by_label(app.text_area, label + " job summary").set_value(text).run()
        return text

    changes = []
    if resume:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        manifest = ci_comparison_inputs()[1]
        manifest.runs = [manifest.runs[-1]]
        baseline = manifest.model_dump_json().encode()
        _upload(app, "Prepared CI manifest", "baseline.json", baseline)
        rerun_label = "New rerun"
        field = "New tests for AC-01"
    else:
        changes.append(("Initial", supply("Initial", 1, "<failure/>")))
        _by_label(app.checkbox, "Include a targeted").check().run()
        rerun_label = "Rerun"
        field = "Tests for AC-01"
    rerun = supply(rerun_label, 2, "")
    changes.append((rerun_label, rerun))
    mapping = _by_label(app.multiselect, field)
    chosen = [mapping.options[0]]
    mapping.set_value(chosen).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = downloads[-1]
    original = old()
    for label, summary in changes:
        _by_label(app.text_area, label + " job summary").set_value(summary[:-1]).run()
        assert not app.exception and app.error
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
        assert not any(d.label == "Download prepared manifest" for d in app.download_button)
        if resume:
            saved, = app.session_state["ci_note_snapshot"].inputs
            assert saved.digest == sha256(baseline).hexdigest()
        else:
            assert "ci_note_snapshot" not in app.session_state
        with pytest.raises(DeferredExportUnavailable):
            old()
        _by_label(app.text_area, label + " job summary").set_value(summary).run()
        assert not app.exception and not app.error
        assert _by_label(app.text_area, rerun_label + " job summary").value == rerun
        assert _by_label(app.multiselect, field).value == chosen
        assert not _by_label(app.checkbox, _CONFIRM).value
        _by_label(app.checkbox, _CONFIRM).check().run()
        old = downloads[-1]
        assert old() == original
    assert record.read_bytes() == before


def test_junit_zip_uses_only_an_explicit_attempt_url_for_this_repository(guided, monkeypatch):
    app, record = guided
    original = record.read_bytes()
    head = ci_comparison_inputs()[0].review.head_sha
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    xml = b'<testsuite name="ci"><testcase name="csv"><failure/></testcase></testsuite>'
    app = _zip_report(app, "Initial", {"results.xml": xml})
    _by_label(app.selectbox, "Initial report in ZIP").select("results.xml").run()
    url = "https://github.com/constructed/export/actions/runs/77/attempts/2"
    fill = "Fill from URL"
    _by_label(app.text_input, "Initial tested commit").set_value(head)
    for wrong in (
        url.replace("constructed", "other"), url.replace("https", "http"),
        url.replace("github.com", "github.com.example"), url + "/job/0",
        url.split("/attempts")[0] + "/job/123", url + "/job/123/steps",
        url.split("/attempts")[0], url + "?attempt=3", url + "000000",
    ):
        _by_label(app.text_input, "Initial HTTPS").set_value(wrong).run()
        assert not any(b.label.startswith(fill) for b in app.button)
        assert not _by_label(app.text_input, "Initial run ID").value
    _by_label(app.text_input, "Initial HTTPS").set_value(url).run()
    assert _by_label(app.text_input, "Initial tested commit").value == head
    _by_label(app.button, fill).click().run()
    assert not app.exception
    assert _by_label(app.text_input, "Initial run ID").value == "77"
    assert _by_label(app.number_input, "Initial attempt number").value == 2
    assert not _by_label(app.text_input, "Initial tested commit").value
    _by_label(app.text_input, "Initial tested commit").set_value("e" * 40).run()
    assert any("merge commit" in m.value for m in app.error)
    _by_label(app.text_input, "Initial tested commit").set_value(head).run()
    first = _by_label(app.multiselect, "Tests for AC-01")
    assert not first.value
    first.set_value([first.options[0]]).run()
    assert not downloads and not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    earlier = downloads[-1]
    run, = load_ci_status_manifest(earlier().encode()).runs
    assert run.source_url == url and run.run_id == "77/attempts/2"
    assert list(run.outcomes.values()) == ["failed"]
    _by_label(app.text_input, "Initial HTTPS").set_value(url[:-1] + "3").run()
    _by_label(app.button, fill).click().run()
    assert not _by_label(app.text_input, "Initial tested commit").value
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    with pytest.raises(DeferredExportUnavailable):
        earlier()
    assert record.read_bytes() == original


def test_junit_archive_does_not_supply_source_or_reuse_another_members_source(guided):
    app, _ = guided
    xml = b'<testsuite name="ci"><testcase name="csv"/></testsuite>'
    app = _zip_report(app, "Initial", {"x.xml": xml, "y.xml": xml})
    _by_label(app.selectbox, "Initial report in ZIP").select("x.xml").run()
    assert not _by_label(app.text_input, "Initial tested commit").value
    _by_label(app.text_input, "Initial run ID").set_value("77").run()
    _by_label(app.selectbox, "Initial report in ZIP").select("y.xml").run()
    assert not _by_label(app.text_input, "Initial run ID").value
    assert not _by_label(app.text_input, "Initial tested commit").value
    assert not app.exception


def test_five_attempts_keep_conflicts_visible_and_require_reconfirmation(guided, monkeypatch):
    app, record = guided
    original = record.read_bytes()
    package = _capture_downloads(monkeypatch, "Download CI comparison file")
    _, manifest, _, _, _ = ci_comparison_inputs()

    def supply(label, n, test, status, *, swap=False):
        run = manifest.runs[-1].model_copy(update={
            "run_id": f"job-{n}", "outcomes": {test: status},
            "source_url": f"https://ci.example.org/runs/{n}",
        })
        mapping = dict(manifest.expected_tests)
        if swap:
            mapping["AC-01"], mapping["AC-03"] = mapping["AC-03"], mapping["AC-01"]
        data = manifest.model_copy(update={"runs": [run], "expected_tests": mapping})
        _upload(app, label + " results", f"{n}.json", data.model_dump_json().encode())

    supply("Initial", 1, "category_filter", "failed")
    _by_label(app.checkbox, "Include a targeted").check().run()
    supply("Rerun", 2, "csv_header", "passed")
    _by_label(app.checkbox, _CONFIRM).check().run()
    earlier = package[-1]
    _by_label(app.number_input, "Additional reruns").set_value(3).run()
    with pytest.raises(DeferredExportUnavailable):
        earlier()
    supply("Rerun 2", 3, "category_filter", "passed")
    supply("Rerun 3", 4, "csv_header", "skipped")
    assert not any(item.label.startswith(_CONFIRM) for item in app.checkbox)
    supply("Rerun 4", 5, "row_entitlement", "failed", swap=True)
    assert any("Mappings for AC-01 differ" in w.value for w in app.warning)
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    _by_label(app.multiselect, "Tests for AC-01").set_value(["category_filter"]).run()
    _by_label(app.multiselect, "Tests for AC-03").set_value(["csv_header"]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    sources = _source_preview(app)
    assert sources.index.tolist() == [f"job-{n}" for n in range(1, 6)]
    assert sources["Source"].tolist() == [f"https://ci.example.org/runs/{n}" for n in range(1, 6)]
    assert sources["Report SHA-256"].nunique() == 5
    assert sources["Report row"].tolist() == [1, 2, 3, 4, 5]
    assert any("all 5 supplied reports" in c.value for c in app.caption)
    assert "GitHub Actions link" not in sources
    rows, = [frame.value for frame in app.dataframe if "Mapped test" in frame.value]
    mapped = rows.set_index("Mapped test")
    assert mapped.loc["category_filter", "Requirement"] == "AC-01"
    assert mapped.loc["category_filter", "Result"] == "Unknown"
    assert mapped.loc["category_filter", "Supplying attempts"] == "job-1, job-3"
    assert mapped.loc["category_filter", "Attempt outcomes"] == (
        "#1 Failed · #2 No result · #3 Passed · #4 No result · #5 No result"
    )
    assert mapped.loc["csv_header", "Result"] == "Passed"
    assert mapped.loc["csv_header", "Supplying attempts"] == "job-2"
    assert mapped.loc["csv_header", "Attempt outcomes"] == (
        "#1 No result · #2 Passed · #3 No result · #4 Explicitly skipped · #5 No result"
    )
    preview, = [df.value for df in app.dataframe if "Rerun 4" in df.value]
    assert preview.set_index("Test").loc["row_entitlement", "Rerun 4"] == "Failed"
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    final = package[-1]
    saved = load_ci_continuation(ci_comparison_inputs()[0].bundle, final().encode())
    assert len(saved.current_manifest.runs) == 5
    assert {r.test_id: (r.current.status, r.current.run_ids) for r in saved.test_changes()} == {
        "category_filter": ("unknown", ("job-1", "job-3")),
        "csv_header": ("passed", ("job-2",)),
        "row_entitlement": ("failed", ("job-5",)),
    }
    _by_label(app.number_input, "Additional reruns").set_value(0).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        final()
    assert original == record.read_bytes()


@pytest.mark.parametrize("matching", [True, False])
def test_archive_confirmation_tracks_only_relevant_attribution_changes(monkeypatch, matching):
    from apps.web.ci_preparation import ArchiveReview, _archive_confirmation_key
    from scopeproof_core.github.discovery import AttemptPreview
    from tests.github.test_actions_discovery import _inspect_artifacts

    monkeypatch.setattr("apps.web.ci_preparation.st.session_state", {})
    digest = "a" * 64
    source = _inspect_artifacts(
        {"digest": "sha256:" + (digest if matching else "b" * 64)},
        {"digest": "sha256:" + "c" * 64, "expired": True},
    )

    def key(*, artifact=None, expired=None, **changes):
        raw = source.model_dump()
        raw["attempt"].update(changes)
        for item, metadata in zip(raw["files"]["artifacts"], (artifact, expired), strict=True):
            item["workflow_run"] = metadata
        preview = AttemptPreview.model_validate(raw)
        assert preview.files.matches_run(preview.attempt)
        archives = ArchiveReview(preview)
        if matching:
            archives.matches.append((digest, 1, 123, None))
        else:
            archives.unmatched.append((digest, preview.unmatched_zip_digests(digest)))
        return _archive_confirmation_key("same", archives, discovery_hidden=False)

    original = key()
    assert key(status="in_progress", conclusion=None) == original
    assert key(expired={"repository_id": 123}) == original
    for field in ("repository_id", "head_repository_id"):
        assert key(artifact={field: 123}) != key(artifact={field: 456})
    assert key(repository=dict(source.attempt.repository.model_dump(), id=123)) != original
    assert key(head_repository={"id": 456}) != original
    assert key(checked_repository_id=123) != key(checked_repository_id=456)
    assert key(checked_head_repository_id=456) != key(checked_head_repository_id=999)
    assert key(workflow_id=123) != original
    assert key(run_number=23) != original
    assert key(event="pull_request") != original


def test_new_archive_attribution_needs_confirmation_without_losing_manual_links(
    guided, monkeypatch,
):
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    xml = b'<testsuite name="ci"><testcase name="csv"/></testsuite>'
    _zip_report(app, "Initial", {"report.xml": xml})
    _by_label(app.selectbox, "Initial report in ZIP").select("report.xml").run()
    zip_bytes = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = "sha256:" + sha256(zip_bytes).hexdigest()
    preview = None

    def inspect(name, fork=456):
        return _inspect_artifacts({
            "name": name, "digest": digest,
            "workflow_run": {"repository_id": 123, "head_repository_id": fork},
        })

    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
    )
    _by_label(app.text_input, "Initial run ID").set_value("77")
    _by_label(app.number_input, "Initial attempt number").set_value(2)
    _by_label(app.text_input, "Initial HTTPS").set_value("https://ci.example.org/2")
    _by_label(app.text_input, "Initial tested commit").set_value(
        ci_comparison_inputs()[0].review.head_sha,
    ).run()
    mapping = _by_label(app.multiselect, "Tests for AC-01")
    choice = [mapping.options[0]]
    mapping.set_value(choice).run()
    preview = inspect("junit-77-attempt-2")
    app.run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    output = downloads[-1]()
    preview = inspect("junit-77-attempt-2")
    app.run()
    assert _by_label(app.checkbox, _CONFIRM).value
    old = downloads[-1]
    preview = inspect("junit-77-attempt-2", fork=789)
    app.run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert _by_label(app.multiselect, "Tests for AC-01").value == choice
    assert "ci_note_snapshot" not in app.session_state
    with pytest.raises(DeferredExportUnavailable):
        old()
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert downloads[-1]() == output
    old = downloads[-1]
    preview = inspect("junit-77-attempt-1", fork=789)
    app.run()
    assert any("suggests run 77, attempt 1" in w.value for w in app.warning)
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert _by_label(app.multiselect, "Tests for AC-01").value == choice
    assert _by_label(app.number_input, "Initial attempt number").value == 2
    assert not any(b.label == "Download prepared manifest" for b in app.download_button)
    with pytest.raises(DeferredExportUnavailable):
        old()
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert downloads[-1]() == output
    assert record.read_bytes() == before


def test_matching_zip_digest_keeps_manual_source_and_links_but_expires_confirmation(
    guided, monkeypatch,
):
    app, record = guided
    original = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    head = ci_comparison_inputs()[0].review.head_sha
    xml = b'<testsuite name="ci"><testcase name="csv"><failure/></testcase></testsuite>'
    _zip_report(app, "Initial", {"result.xml": xml})
    _by_label(app.selectbox, "Initial report in ZIP").select("result.xml").run()
    digest = sha256(_by_label(app.file_uploader, "Initial results").value.getvalue()).hexdigest()
    url = "https://github.com/constructed/export/actions/runs/77/attempts/1"
    _by_label(app.text_input, "Initial HTTPS").set_value(url).run()
    _by_label(app.button, "Fill from URL").click().run()
    _by_label(app.text_input, "Initial tested commit").set_value(head).run()
    mapping = _by_label(app.multiselect, "Tests for AC-01")
    chosen = [mapping.options[0]]
    mapping.set_value(chosen).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = downloads[-1]
    output = old()
    for expected in ("sha256:" + digest.upper(), ""):
        _by_label(app.text_input, "Initial expected ZIP SHA-256").set_value(expected).run()
        assert not app.exception and not app.error
        assert _by_label(app.text_input, "Initial HTTPS").value == url
        assert _by_label(app.text_input, "Initial tested commit").value == head
        assert _by_label(app.multiselect, "Tests for AC-01").value == chosen
        assert not _by_label(app.checkbox, _CONFIRM).value
        assert "ci_note_snapshot" not in app.session_state
        with pytest.raises(DeferredExportUnavailable):
            old()
        _by_label(app.checkbox, _CONFIRM).check().run()
        old = downloads[-1]
        assert old() == output
    assert record.read_bytes() == original


def test_preparation_keeps_expected_archive_across_replacement_and_plain_upload(
    guided, monkeypatch,
):
    app, record = guided
    original = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    report = (_INPUTS / "B-ci.json").read_bytes()
    _zip_report(app, "Initial", {"B.json": report})
    picker = "Initial report in ZIP"
    _by_label(app.selectbox, picker).select("B.json").run()
    digest = sha256(_by_label(app.file_uploader, "Initial results").value.getvalue()).hexdigest()
    label = "Initial expected ZIP SHA-256"
    _by_label(app.text_input, label).set_value(digest).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = downloads[-1]
    # Identical report bytes inside a different archive cannot satisfy the original check.
    _zip_report(app, "Initial", {"B.json": report, "copy.json": report})
    _by_label(app.selectbox, picker).select("B.json").run()
    assert not app.exception and any("does not match" in e.value for e in app.error)
    assert _by_label(app.text_input, label).value == digest
    assert not any(box.label.startswith(_CONFIRM) for box in app.checkbox)
    with pytest.raises(DeferredExportUnavailable):
        old()
    _by_label(app.file_uploader, "Initial results").set_value(None).run()
    _upload(app, "Initial results", "B-ci.json")
    assert _by_label(app.text_input, label).value == digest
    assert not any(box.label.startswith(_CONFIRM) for box in app.checkbox)
    _by_label(app.text_input, label).set_value("").run()
    assert not app.exception and not _by_label(app.checkbox, _CONFIRM).value
    assert record.read_bytes() == original


def test_expected_zip_digest_stops_mismatches_and_revokes_downloads(guided, monkeypatch):

    app, _ = guided
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _zip_report(app, "Initial", {"B.json": (_INPUTS / "B-ci.json").read_bytes()})
    _by_label(app.selectbox, "Initial report in ZIP").select("B.json").run()
    digest = sha256(_by_label(app.file_uploader, "Initial results").value.getvalue()).hexdigest()
    label = "Initial expected ZIP SHA-256"
    _by_label(app.text_input, label).set_value("sha256:" + digest.upper()).run()
    assert any("matches the supplied SHA-256" in t.value for t in app.success)
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = downloads[-1]
    _by_label(app.text_input, label).set_value("0" * 64).run()
    assert any("does not match" in item.value for item in app.error)
    assert not any(i.label.startswith(_CONFIRM) for i in app.checkbox)
    with pytest.raises(DeferredExportUnavailable):
        old()
    _by_label(app.text_input, label).set_value("bad value").run()
    assert any("64 hexadecimal" in item.value for item in app.error)
    _by_label(app.text_input, label).set_value("").run()
    assert not _by_label(app.checkbox, _CONFIRM).value


def _supply_junit(app, label, number, cases='<testcase name="filter"/>', *, xml=None):
    if xml is None:
        xml = f'<testsuite name="s">{cases}</testsuite>'.encode()
    _upload(app, f"{label} results", f"{number}.xml", xml)
    _by_label(app.text_input, f"{label} run ID").set_value("77")
    _by_label(app.number_input, f"{label} attempt number").set_value(number)
    _by_label(app.text_input, f"{label} HTTPS").set_value(f"https://ci.example.org/{number}")
    _by_label(app.text_input, f"{label} tested commit").set_value(
        ci_comparison_inputs()[0].review.head_sha,
    ).run()
    assert not app.exception


def test_reattached_zero_assertions_stay_with_the_draft_until_report_changes(tmp_path, monkeypatch):
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_decision_overview import _final_acceptance_panel_text
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    state, _ = _review_with_remapped_failure()
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    attempt = _junit_attempt(state.bundle, 1, '<testcase name="header" assertions="0"/>')
    prepared = prepare_ci_inputs(
        state.bundle, attempt, None, expected_tests=_all_mappings(attempt),
    )
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    _upload(app, "Prepared CI manifest", "saved.json", prepared.combined)
    assert not any("zero assertions" in w.value for w in app.warning)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    run = "77/attempts/1"
    _by_label(app.multiselect, "Runs to check").set_value([run]).run()
    _upload(app, f"Report for {run}", "source.xml", attempt.payload)
    assert not app.exception and app.button(key="recheck_queue_AC-01")
    app.button(key="add_final_acceptance_note").click().run()
    assert any("zero assertions" in line for line in _final_acceptance_panel_text(app))
    note, = [e for e in app.expander if e.label.startswith("Inspect CI evidence from")]
    table, = [d.value for d in note.get("dataframe") if "Decision to recheck" in d.value]
    action = table.set_index("Requirement").loc["AC-01", "Next action"]
    assert "zero assertions" in action and "77/attempts/1 · AC-01 #1" in action
    app.text_area(key="final_acceptance_note").set_value("Check the original runner.")
    app.button(key="keep_acceptance_draft").click().run()
    changed = attempt.payload.replace(b'assertions="0"', b'assertions="2"')
    _upload(app, f"Report for {run}", "replacement.xml", changed)
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert not any("zero assertions" in w.value for w in app.warning)
    assert app.text_area(key="final_acceptance_note").value == "Check the original runner."
    assert record.read_bytes() == before


def test_worksheet_warns_about_repeated_bytes_and_zip_without_disclosing_the_source(guided):
    from tests.apps.test_ci_comparison import _check_plan

    app, record = guided
    original = record.read_bytes()
    xml = b'<testsuite name="ci"><testcase name="private_case"/></testsuite>'
    _zip_report(app, "Initial", {"first.xml": xml, "second.xml": xml})
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    for index, label in enumerate(("Initial", "Rerun"), 1):
        if index == 2:
            _by_label(app.checkbox, "Include a targeted").check().run()
            _by_label(app.file_uploader, "Rerun results").set_value(
                ("again.zip", raw, "application/zip"),
            ).run()
        _by_label(app.selectbox, label + " report in ZIP").select(
            "first.xml" if index == 1 else "second.xml",
        ).run()
        _by_label(app.text_input, label + " run ID").set_value("77")
        _by_label(app.number_input, label + " attempt number").set_value(index)
        _by_label(app.text_input, label + " HTTPS").set_value(f"https://ci.example.org/{index}")
        _by_label(app.text_input, label + " tested commit").set_value(
            ci_comparison_inputs()[0].review.head_sha,
        ).run()
    links = _by_label(app.multiselect, "Tests for AC-01")
    links.set_value(links.options).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    _by_label(app.selectbox, "Choose a worksheet focus").select("repeat").run()
    _by_label(app.checkbox, "Include CI rechecks in worksheet").check().run()
    assert not app.exception
    sheet, = [c.value for c in _check_plan(app).get("code") if "CI rechecks" in c.value]
    assert "ZIP source warning" in sheet and "Identical report bytes" in sheet
    for private in ("private_case", "first.xml", "77/attempts", "ci.example.org"):
        assert private not in sheet
    assert record.read_bytes() == original


@pytest.mark.parametrize("assistant", [False, True])
def test_checked_zero_assertion_pass_follows_its_worksheet_position(guided, assistant):
    import json

    from tests.apps.test_ci_comparison import _check_plan

    app, record = guided
    before = record.read_bytes()
    cases = '<testcase name="private_a" assertions="2"/><testcase name="private_b" assertions="0"/>'
    _supply_junit(app, "Initial", 1, cases)
    links = _by_label(app.multiselect, "Tests for AC-01")
    links.set_value(list(links.options)).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    if assistant:
        _by_label(app.toggle, "Explore test ideas").set_value(True).run()
        prompt, = [t.value for t in app.code if "untrusted" in t.value]
        request = json.loads(prompt.splitlines()[-1])
        _by_label(app.text_area, "Assistant reply (JSON)").set_value(json.dumps({
            "context": request["context"],
            "ideas": [{"quote": request["requirement"], "focus": "repeat"}],
        })).run()
        _by_label(app.selectbox, "Prepare a test worksheet").select(1).run()
    else:
        _by_label(app.selectbox, "Choose a worksheet focus").select("repeat").run()

    def sheet():
        assert not app.exception
        text, = [t.value for t in _check_plan(app).get("code") if "Unrun test worksheet" in t.value]
        return text

    assert "zero assertions" not in sheet()
    _by_label(app.checkbox, "Include CI rechecks in worksheet").check().run()
    copy = sheet()
    assert "Current · AC-01 #2 · Passed · Reported pass with zero assertions" in copy
    assert "Current · AC-01 #1 · Passed · Reported pass" not in copy
    assert all(key not in copy for key in ("private_", "77/attempts", "ci.example.org"))
    if assistant:
        assert prompt == next(t.value for t in app.code if "untrusted" in t.value)
        assert "zero assertions" not in prompt and "private_" not in prompt
    assert record.read_bytes() == before


def test_zero_assertion_notice_keeps_confirmation_and_manifest_separate(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    _supply_junit(app, "Initial", 1, '<testcase name="filter" assertions="0"/>')
    links = _by_label(app.multiselect, "Tests for AC-01")
    assert not links.value
    links.set_value([links.options[0]]).run()
    assert not app.exception and any("zero assertions" in w.value for w in app.warning)
    assert not _by_label(app.checkbox, _CONFIRM).value and not downloads
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    saved = downloads[-1]()
    assert "zero assertions" not in str(saved) and "passed" in str(saved)
    assert any("zero assertions" in w.value and "AC-01" in w.value for w in app.warning)
    assert not any("All mapped CI tests" in c.value for c in app.caption)
    assert record.read_bytes() == before


@pytest.mark.parametrize("resume", [False, True])
def test_manual_source_correction_keeps_links_only_as_drafts(guided, monkeypatch, resume):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    state, manifest = ci_comparison_inputs()[:2]
    if resume:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        manifest.runs = [manifest.runs[-1]]
        baseline = manifest.model_dump_json().encode()
        _upload(app, "Prepared CI manifest", "baseline.json", baseline)
        label, field = "New rerun", "New tests for AC-01"
        _supply_junit(app, label, 2)
    else:
        label, field = "Initial", "Tests for AC-01"
        _supply_junit(app, label, 1, '<testcase name="filter"><failure/></testcase>')
        _by_label(app.checkbox, "Include a targeted").check().run()
        _supply_junit(app, "Rerun", 2)
    links = _by_label(app.multiselect, field)
    chosen = [links.options[0]]
    links.set_value(chosen).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = downloads[-1]
    assert old()

    def draft_only():
        assert not app.exception
        assert any("Draft mappings only" in message.value for message in app.info)
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
        assert not any(d.label == "Download prepared manifest" for d in app.download_button)
        with pytest.raises(DeferredExportUnavailable):
            old()
        if resume:
            saved, = app.session_state["ci_note_snapshot"].inputs
            assert saved.digest == sha256(baseline).hexdigest()
        else:
            assert "ci_note_snapshot" not in app.session_state
            assert _by_label(app.text_input, "Rerun run ID").value == "77"
        assert _by_label(app.multiselect, field).value == chosen

    number = 2 if resume else 1
    url = f"https://github.com/{state.review.repository}/actions/runs/88/attempts/{number}"
    _by_label(app.text_input, label + " HTTPS").set_value(url).run()
    assert any("exact GitHub Actions" in e.value for e in app.error)
    draft_only()
    _by_label(app.button, "Fill from URL").click().run()
    assert not _by_label(app.text_input, label + " tested commit").value
    draft_only()
    for invalid in ("abc", "e" * 40):
        _by_label(app.text_input, label + " tested commit").set_value(invalid).run()
        assert app.error
        draft_only()
    _by_label(app.text_input, label + " tested commit").set_value(state.review.head_sha).run()
    assert not app.error and not app.exception
    assert _by_label(app.multiselect, field).value == chosen
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    prepared = load_ci_status_manifest(downloads[-1]().encode())
    assert chosen[0] in prepared.expected_tests["AC-01"]
    assert prepared.runs[-1 if resume else 0].source_url == url
    assert len(prepared.runs) == 2
    assert record.read_bytes() == before


@pytest.mark.parametrize(("extra", "incomplete"), [
    (False, "missing"), (True, "invalid"), (False, "unbound"),
])
def test_cancelling_incomplete_rerun_restores_only_the_unchanged_junit_links(
    guided, monkeypatch, extra, incomplete,
):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")

    def links(cid):
        return _by_label(app.multiselect, f"Tests for {cid}")

    _supply_junit(app, "Initial", 1, '<testcase name="a"/><testcase name="b"/>')
    if extra:
        _by_label(app.checkbox, "Include a targeted").check().run()
        _supply_junit(app, "Rerun", 2, '<testcase name="b"/>')
    first, second = links("AC-01").options
    links("AC-01").set_value([first, second]).run()
    links("AC-02").set_value([second]).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = downloads[-1]
    original = old()
    if extra:
        _by_label(app.number_input, "Additional reruns").set_value(1).run()
    else:
        _by_label(app.checkbox, "Include a targeted").check().run()
    if incomplete == "invalid":
        _upload(app, "Rerun 2 results", "bad.xml", b"<testsuite")
        assert app.error
    elif incomplete == "unbound":
        _upload(app, "Rerun results", "new.xml", b'<testsuite><testcase name="c"/></testsuite>')
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)

    if extra:
        _by_label(app.number_input, "Additional reruns").set_value(0).run()
    else:
        _by_label(app.checkbox, "Include a targeted").uncheck().run()
    assert not app.exception
    assert links("AC-01").value == [first, second]
    assert links("AC-02").value == [second] and not links("AC-03").value
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert "ci_note_snapshot" not in app.session_state and downloads == [old]
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert downloads[-1]() == original
    with pytest.raises(DeferredExportUnavailable):
        old()

    # Live edits take precedence over the suggestion, including removal of a link.
    links("AC-02").set_value([]).run()
    assert not links("AC-02").value and not _by_label(app.checkbox, _CONFIRM).value
    assert record.read_bytes() == before


def test_guided_junit_extension_keeps_manual_links_but_never_confirmation(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    manifests = _capture_downloads(monkeypatch, "Download prepared manifest")

    def links(cid):
        return _by_label(app.multiselect, f"Tests for {cid}")

    _supply_junit(
        app, "Initial", 1, '<testcase name="csv"/><testcase name="header"><failure/></testcase>',
    )
    csv, header = links("AC-01").options
    links("AC-01").set_value([csv, header]).run()
    links("AC-02").set_value([header]).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = manifests[-1]
    _by_label(app.checkbox, "Include a targeted").check().run()
    with pytest.raises(DeferredExportUnavailable):
        old()
    _upload(app, "Rerun results", "invalid.xml", b"<testsuite")
    assert app.error and not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    _upload(
        app, "Rerun results", "retry.xml",
        b'<testsuite><testcase name="csv">FAILED private</testcase></testsuite>',
    )
    assert any("unexpected text" in error.value for error in app.error)
    assert not any("private" in error.value for error in app.error)
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    assert "ci_note_snapshot" not in app.session_state
    assert "ci_junit_mapping_draft" in app.session_state
    _supply_junit(
        app, "Rerun", 2, '<testcase name="csv"><skipped/></testcase><testcase name="permissions"/>',
    )
    assert links("AC-01").value == [csv, header]
    assert links("AC-02").value == [header]
    assert not links("AC-03").value
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    permissions, = set(links("AC-03").options) - {csv, header}
    links("AC-03").set_value([permissions]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    second = manifests[-1]
    _by_label(app.number_input, "Additional reruns").set_value(1).run()
    _supply_junit(app, "Rerun 2", 3, '<testcase name="header"/>')
    assert links("AC-01").value == [csv, header]
    assert links("AC-02").value == [header] and links("AC-03").value == [permissions]
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        second()
    _by_label(app.checkbox, _CONFIRM).check().run()
    supplied = load_ci_status_manifest(manifests[-1]().encode())
    assert supplied.expected_tests == {
        "AC-01": [csv, header], "AC-02": [header], "AC-03": [permissions],
    }
    assert [run.outcomes.get(header) for run in supplied.runs] == ["failed", None, "passed"]

    # Replacing the original upload must not transfer a previous reviewer's mappings.
    _supply_junit(
        app, "Initial", 1, '<testcase name="csv"><failure/></testcase><testcase name="header"/>',
    )
    assert not links("AC-01").value and not links("AC-02").value
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    assert record.read_bytes() == before


@pytest.mark.parametrize("change", [
    "source", "reviewer", "leave", "source-cancel", "reviewer-cancel",
])
def test_pending_junit_extension_drops_links_when_context_changes(guided, change):
    app, record = guided
    before = record.read_bytes()
    _supply_junit(app, "Initial", 1)
    field = _by_label(app.multiselect, "Tests for AC-01")
    field.set_value(field.options).run()
    _by_label(app.checkbox, "Include a targeted").check().run()
    assert "ci_junit_mapping_draft" in app.session_state
    if change == "leave":
        _by_label(app.toggle, "Prepare CI results").set_value(False).run()
    else:
        if change.startswith("source"):
            _by_label(app.text_input, "Initial HTTPS").set_value("https://ci.example.org/alt")
        else:
            app.text_input(key="decision_reviewer").set_value("Another reviewer")
        if change.endswith("-cancel"):
            _by_label(app.checkbox, "Include a targeted").uncheck().run()
        else:
            app.run()
            _supply_junit(app, "Rerun", 2)
        assert not app.exception
        assert not _by_label(app.multiselect, "Tests for AC-01").value
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    assert "ci_junit_mapping_draft" not in app.session_state
    assert record.read_bytes() == before


@pytest.mark.parametrize("resume", [False, True])
def test_junit_suggestions_are_optional_and_outcome_blind(guided, resume):
    app, record = guided
    saved = record.read_bytes()
    label = "Initial"
    if resume:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        manifest = ci_comparison_inputs()[1]
        manifest.runs = [manifest.runs[-1]]
        _upload(app, "Prepared CI manifest", "baseline.json", manifest.model_dump_json().encode())
        label = "New rerun"
    _supply_junit(
        app, label, 2 if resume else 1,
        '<testcase name="csv_header"/><testcase name="csvHeader"><failure/></testcase>'
        '<testcase name="categoryFilter"><skipped/></testcase><testcase name="unknown"/>',
    )
    assert not any("Suggested requirement" in frame.value for frame in app.dataframe)
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    assert not app.exception
    table, = [frame.value for frame in app.dataframe if "Suggested requirement" in frame.value]
    assert list(table["Suggested requirement"]) == ["AC-01", "AC-03", "AC-03", "No suggestion"]
    assert list(table["Shared words"]) == ["category, filter", "csv, header", "csv, header", ""]
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not any(
        field.value for field in app.multiselect if "tests for ac-" in field.label.lower()
    )
    assert not any(c.value for c in app.checkbox if c.label.startswith(_CONFIRM))
    assert not any(b.label.startswith("Assign ") for b in app.button)
    assert record.read_bytes() == saved


@pytest.mark.parametrize("script", [
    None, "test.skip('test category filter', handler)",
    "test.only.failing('test category filter', handler)",
])
def test_junit_suggestion_inspects_saved_source_without_selecting_it(tmp_path, monkeypatch, script):
    from tests.reviews.test_junit_suggestions import declaration_review
    from tests.reviews.test_related_source import changed

    decorated = changed(
        "tests/test_marked.py", '@pytest.mark.xfail(missing(), reason="Needs review")',
        "def test_category_filter():", "    pass",
    )
    state = declaration_review(script=script, extra_file=None if script else decorated)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    _supply_junit(
        app, "Initial", 1, '<testcase name="test_category_filter"/><testcase name="other"/>'
        '<testcase name="test category filter"/><testcase name="module.test_category_filter"/>',
    )
    _by_label(app.text_input, "Initial tested commit").set_value(state.review.head_sha).run()
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    chooser = _by_label(app.selectbox, "Inspect saved test declarations")
    assert chooser.value is None and len(chooser.options) == 1
    table, = [f.value for f in app.dataframe if "Suggested requirement" in f.value]
    source = table.set_index("Test to assign")
    hit = source.loc[chooser.options[0]]
    assert hit["Static source match"] == (
        "Exact title · 1 location" if script else "Exact title · 3 locations"
    )
    assert hit["Cited for"] == "AC-01" and "Check test markers" in hit["Source checks"]
    assert ("Multiple locations" in hit["Source checks"]) == (not script)
    others = source.drop(chooser.options[0])
    assert set(others["Static source match"]) == {"No cited declaration"}
    assert set(others["Cited for"]) == {""}
    assert "hidden_admin_marker" not in source.to_string()
    chooser.select(chooser.options[0]).run()
    assert not app.exception
    # The independent verification plan may cite the same declaration.
    panel, = [e for e in app.expander if e.label.startswith("Map unmapped JUnit tests")]
    if script:
        marker = script.split("(")[0]
        assert any(marker in w.value and "original report" in w.value for w in panel.warning)
        if marker == "test.only.failing":
            assert any("expected failure" in w.value for w in app.warning)
            assert any("limit which other tests" in w.value for w in app.warning)
        assert any("ui/export.spec.ts" in t.value for t in app.text)
        assert any(marker in c.value for c in app.code)
        assert any("Initial" in frame.value and set(frame.value["Initial"]) == {"Passed"}
                   for frame in app.dataframe)
    else:
        assert any("tests/test_admin.py" in t.value for t in app.text)
        assert any("tests/test_orders.py" in t.value for t in app.text)
        assert any("tests/test_marked.py" in t.value for t in app.text)
        warning, = [w.value for w in panel.warning if "pytest.mark.xfail" in w.value]
        assert "expected failure" in warning and "original report" in warning
        assert "Needs review" not in warning
        assert any("hidden_admin_marker" in c.value for c in app.code)
    assert any("original JUnit name" in c.value and "which test ran" in c.value
               for c in app.caption)
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    _by_label(app.selectbox, "Destination requirement").select("AC-01").run()
    _by_label(app.selectbox, "Filter by static source").select("Check test markers")
    _by_label(app.button, "Assign 4 shown to AC-01").click().run()
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    marked, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert marked["Test to assign"].tolist() == [chooser.options[0]]
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not any(b.label.startswith("Assign ") for b in app.button)
    _by_label(app.selectbox, "Filter by static source").select("No cited declaration").run()
    assert not any(s.label == "Inspect saved test declarations" for s in app.selectbox)
    _by_label(app.text_input, "Filter unmapped test IDs").set_value("other").run()
    assert not any(s.label == "Inspect saved test declarations" for s in app.selectbox)
    assert not downloads and record.read_bytes() == before
    assert app.session_state["review_state"] == state


@pytest.mark.parametrize("resume", [False, True])
def test_sibling_pass_cannot_look_like_a_retry_of_a_failed_case(guided, monkeypatch, resume):
    app, record = guided
    before = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    guest = '<testcase name="test_export[guest]"><failure/></testcase>'
    staff = '<testcase name="test_export[staff]"/>'
    skip = '<testcase name="test_export[trial]"><skipped/></testcase>'
    other = '<testcase name="test_export[other]" file="private-unrelated"/>'
    if resume:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        prior = ci_comparison_inputs()[1]
        prior.runs = prior.runs[-1:]
        _upload(app, "Prepared CI manifest", "old.json", prior.model_dump_json().encode())
        _supply_junit(app, "New rerun", 2, guest + staff + skip + other)
    else:
        _supply_junit(app, "Initial", 1, guest + skip + other)
        _by_label(app.checkbox, "Include a targeted").check().run()
        _supply_junit(app, "Rerun", 2, staff)
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Parameter group" in d.value]
    related = table[table["Parameter group"] != ""]
    assert len(related) == 3 and related["Parameter group"].nunique() == 1
    assert "private" not in str(table)
    assert any("different parameter" in w.value for w in app.warning)
    by_case = related.set_index("Test")
    failed, passed, skipped = by_case.index
    assert "guest" in failed and "staff" in passed and "trial" in skipped
    assert "Failed" in by_case.loc[failed, "Case check"]
    assert "Skipped" in by_case.loc[skipped, "Case check"]
    assert by_case.loc[passed, "Case check"] == ""
    if not resume:
        assert by_case.loc[failed, "Rerun"] == "No result"
        assert by_case.loc[passed, "Initial"] == "No result"
        # Retrying the very same case is a conflict, never a sibling-only pass.
        _supply_junit(app, "Rerun", 2, staff + '<testcase name="test_export[guest]"/>')
        table, = [d.value for d in app.dataframe if "Parameter group" in d.value]
        assert "Conflicting" in table.set_index("Test").loc[failed, "Case check"]
    assert not prepared and record.read_bytes() == before
    assert not any(m.value for m in app.multiselect if "tests for ac-" in m.label.lower())


def test_junit_parameter_matching_uses_the_function_without_assigning_any_cases(guided):
    app, record = guided
    before = record.read_bytes()
    _supply_junit(
        app, "Initial", 1,
        '<testcase name="test_check[category_filter]"/>'
        '<testcase name="test_csv_header[0.5]"><failure/></testcase>',
    )
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    table, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert table["Suggested requirement"].tolist() == ["No suggestion", "AC-03"]
    assert "parameter" in table["Why"].iloc[0].lower()
    assert table["Shared words"].tolist() == ["", "csv, header"]
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not any(m.value for m in app.multiselect if m.label.startswith("Tests for AC-"))
    assert record.read_bytes() == before


def test_parameterized_cases_inspect_the_function_without_combining_results(tmp_path, monkeypatch):
    from tests.reviews.test_junit_suggestions import declaration_review

    state = declaration_review()
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    _supply_junit(
        app, "Initial", 1,
        '<testcase name="test_category_filter[guest]"><failure/></testcase>'
        '<testcase name="test_category_filter[staff]"/>',
    )
    _by_label(app.text_input, "Initial tested commit").set_value(state.review.head_sha).run()
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    chooser = _by_label(app.selectbox, "Inspect saved test declarations")
    guest, staff = chooser.options
    table, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert table["Static source match"].tolist() == ["Function only · 2 locations"] * 2
    assert table["Source checks"].tolist() == ["Multiple locations · Check parameter"] * 2
    assert table["Cited for"].tolist() == ["AC-01", "AC-01"]
    assert guest != staff and chooser.value is None
    chooser.select(guest).run()
    assert not app.exception
    assert any("Python function name only" in c.value for c in app.caption)
    assert not any("Matched the original JUnit name" in c.value for c in app.caption)
    assert any("hidden_admin_marker" in c.value for c in app.code)
    assert not _by_label(app.multiselect, "Tests for AC-01").value and not prepared
    _by_label(app.multiselect, "Tests for AC-01").set_value([guest]).run()
    assert _by_label(app.selectbox, "Inspect saved test declarations").options == [staff]
    linked = _by_label(app.selectbox, "Inspect linked test declarations")
    assert linked.options == [guest] and linked.value is None
    linked.select(guest).run()
    assert any("Linked to AC-01" in c.value for c in app.text)
    assert any("Python function name only" in c.value for c in app.caption)
    assert _by_label(app.multiselect, "Tests for AC-01").value == [guest]
    _by_label(app.multiselect, "Tests for AC-01").set_value([guest, staff]).run()
    linked = _by_label(app.selectbox, "Inspect linked test declarations")
    assert linked.options == [guest, staff] and linked.value is None
    assert not prepared
    _by_label(app.checkbox, _CONFIRM).check().run()
    original = prepared[-1]()
    _by_label(app.selectbox, "Inspect linked test declarations").select(staff).run()
    assert not app.exception and _by_label(app.checkbox, _CONFIRM).value
    assert prepared[-1]() == original
    assert any("hidden_admin_marker" in c.value for c in app.code)
    manifest = load_ci_status_manifest(original.encode())
    assert manifest.runs[0].outcomes == {guest: "failed", staff: "passed"}
    assert manifest.expected_tests == {"AC-01": [guest, staff]}
    _by_label(app.text_input, "Initial HTTPS").set_value("https://ci.example.org/corrected").run()
    assert _by_label(app.selectbox, "Inspect linked test declarations").value is None
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert not any("Python function name only" in c.value for c in app.caption)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


def test_junit_suggestions_show_the_confirmed_text_for_a_single_unassigned_test(guided):
    app, record = guided
    before = record.read_bytes()
    _supply_junit(app, "Initial", 1, '<testcase name="category_filter"/>')
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    table, = [frame.value for frame in app.dataframe if "Suggested requirement" in frame.value]
    expected = ci_comparison_inputs()[0].bundle.criteria[0].text
    assert table["Confirmed wording"].tolist() == [expected]
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    _by_label(app.button, "Add suggested link to AC-01").click().run()
    assert not app.exception
    assert _by_label(app.multiselect, "Tests for AC-01").value == table["Test to assign"].tolist()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert not any(b.label.startswith("Add suggested link") for b in app.button)
    assert record.read_bytes() == before


def test_conflicting_report_formats_stay_visible_during_manual_assignment(guided):
    app, record = guided
    before = record.read_bytes()
    _supply_junit(app, "Initial", 1, '<testcase name="test_header_order[pdf]"/>')
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    conflict, = [d.value for d in app.dataframe if "Conflicting requirement" in d.value]
    assert conflict["Conflicting requirement"].item() == "AC-03"
    assert "CSV / PDF" in conflict["Why withheld"].item()
    assert _by_label(app.selectbox, "Destination requirement").value is None
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    pending, = [d.value for d in app.dataframe if "Check before assigning" in d.value]
    assert "CSV / PDF" in pending["Mapping caution"].item()
    assert not _by_label(app.multiselect, "Tests for AC-03").value
    _by_label(app.button, "Assign 1 shown to AC-03").click().run()
    assert not app.exception
    assigned, = [d.value for d in app.dataframe if "Wording to check" in d.value]
    assert "CSV / PDF" in assigned["Wording to check"].item()
    assert not _by_label(app.checkbox, _CONFIRM).value and record.read_bytes() == before


def test_wording_conflict_shows_confirmed_text_without_creating_a_destination(guided):
    app, record = guided
    before = record.read_bytes()
    _supply_junit(
        app, "Initial", 1,
        '<testcase name="import_matching_records"><failure>Private detail</failure></testcase>'
        '<testcase name="csv_header"/>',
    )
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    _by_label(app.selectbox, "Filter by suggestion").select("No suggestion").run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Conflicting requirement" in d.value]
    assert table["Conflicting requirement"].tolist() == ["AC-01"]
    assert table["Confirmed wording"].item() == ci_comparison_inputs()[0].bundle.criteria[0].text
    assert table["Shared terms"].item() == "matching, records"
    assert "import / export" in table["Why withheld"].item()
    assert "Private detail" not in table.to_string()
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not any(b.label.startswith(("Assign ", "Add suggested link")) for b in app.button)
    _by_label(app.selectbox, "Filter by suggestion").select("AC-03").run()
    assert not any("Conflicting requirement" in d.value for d in app.dataframe)
    assert record.read_bytes() == before


def test_ambiguous_name_shows_only_visible_wording_without_a_destination(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    _supply_junit(
        app, "Initial", 1,
        '<testcase name="category_filter_csv_header"><failure/></testcase>'
        '<testcase name="csv_header"/><testcase name="unknown"/>',
    )
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Competing requirement" in d.value]
    assert list(table["Competing requirement"]) == ["AC-01", "AC-03"]
    assert list(table["Shared terms"]) == ["category, filter", "category, csv, header"]
    assert list(table["Distinct terms to check"]) == [
        "export, matching, records, selected", "amount, order",
    ]
    assert list(table["Confirmed wording"]) == [
        c.text for c in ci_comparison_inputs()[0].bundle.criteria if c.criterion_id != "AC-02"
    ]
    assert all("category_filter_csv_header" in name for name in table["Test to inspect"])
    main, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert main["Suggested requirement"].tolist().count("No suggestion") == 2
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not any(b.label.startswith("Assign ") for b in app.button)
    _by_label(app.selectbox, "Filter by suggestion").select("AC-03").run()
    assert not any("Competing requirement" in d.value for d in app.dataframe)
    assert not any(m.value for m in app.multiselect if m.label.startswith("Tests for AC-"))
    assert not downloads and record.read_bytes() == before


@pytest.mark.parametrize("mode", ["initial", "reuse", "resume"])
def test_junit_label_collision_remains_visible_after_filtering_or_mapping_one(
    guided, monkeypatch, mode,
):
    app, record = guided
    before = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    prior = ci_comparison_inputs()[1]
    prior.runs = prior.runs[-1:]
    prior.expected_tests = {"AC-02": ["baseline"]}
    prior.runs[0].outcomes = {"baseline": "skipped"}
    if mode == "resume":
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        _upload(app, "Prepared CI manifest", "old.json", prior.model_dump_json().encode())
    _supply_junit(
        app, "New rerun" if mode == "resume" else "Initial", 2,
        '<testcase name="category_filter" file="private-old"><failure/></testcase>'
        '<testcase name="category_filter" file="private-new"/><testcase name="csv_header"/>',
    )
    if mode == "reuse":
        _by_label(app.checkbox, "Reuse mappings").check().run()
        _upload(app, "Previous mappings", "prior.json", prior.model_dump_json().encode())
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()

    def suggestions():
        assert not app.exception
        table, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
        return table

    table = suggestions()
    assert list(table["Suggested requirement"]) == ["No suggestion", "No suggestion", "AC-03"]
    first, other, _ = table["Test to assign"]
    assert first != other and first[:-24] == other[:-24]
    field = "New tests for AC-01" if mode == "resume" else "Tests for AC-01"
    _by_label(app.multiselect, field).set_value([first]).run()
    _by_label(app.text_input, "Filter unmapped test IDs").set_value(other[-24:]).run()
    selected = suggestions()
    assert selected["Test to assign"].tolist() == [other]
    assert selected["Suggested requirement"].item() == "No suggestion"
    assert "2 distinct" in selected["Why"].item()
    assert not any("private-" in str(frame.value) for frame in app.dataframe)
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not prepared and record.read_bytes() == before


@pytest.mark.parametrize("resume", [False, True])
def test_identical_junit_name_cannot_silently_replace_an_earlier_identity(
    guided, monkeypatch, resume,
):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.ci_status import criterion_ci_statuses

    app, record = guided
    before = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    state, prior = ci_comparison_inputs()[:2]
    prior.runs = prior.runs[-1:]
    old, = parse_ci_attempt(
        b'<testsuite name="s"><testcase name="category_filter" file="private-old"/>'
        b'</testsuite>',
    ).outcomes
    prior.expected_tests = {"AC-02": [old]}
    prior.runs[0].outcomes = {old: "failed"}
    if resume:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        _upload(app, "Prepared CI manifest", "baseline.json", prior.model_dump_json().encode())
    _supply_junit(
        app, "New rerun" if resume else "Initial", 1,
        '<testcase name="category_filter" file="private-new"/>',
    )
    if not resume:
        _by_label(app.checkbox, "Reuse mappings").check().run()
        _upload(app, "Previous mappings", "prior.json", prior.model_dump_json().encode())
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    table, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert table["Suggested requirement"].item() == "No suggestion"
    assert "different ID" in table["Why"].item()
    earlier, = [d.value for d in app.dataframe if "Earlier JUnit ID" in d.value]
    assert earlier["Earlier JUnit ID"].item() == old
    assert earlier["Earlier requirements"].item() == "AC-02"
    assert not any("private-" in str(frame.value) for frame in app.dataframe)
    fresh = table["Test to assign"].item()
    assert fresh != old and fresh[:-24] == old[:-24]
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not prepared
    _by_label(app.selectbox, "Destination requirement").select("AC-01").run()
    preview, = [d.value for d in app.dataframe if "Check before assigning" in d.value]
    assert old in preview["Mapping caution"].item()
    _by_label(app.button, "Assign 1 shown").click().run()
    warning, = [d.value for d in app.dataframe if "Wording to check" in d.value]
    assert warning["Linked test"].item() == fresh and old in warning["Wording to check"].item()
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    manifest = load_ci_status_manifest(prepared[-1]().encode())
    assert manifest.expected_tests == {"AC-01": [fresh], "AC-02": [old]}
    statuses = {r.criterion_id: r.status for r in criterion_ci_statuses(state.bundle, manifest)}
    assert statuses["AC-01"] == "passed"
    assert statuses["AC-02"] == ("failed" if resume else "unknown")
    note = app.session_state["ci_note_snapshot"]
    assert "Check JUnit wording for AC-01" in note.advisory
    case, = [c for c in note.uploaded_cases if c.test_id == fresh]
    assert old in dict(case.cautions)["AC-01"]
    assert any("Check JUnit wording" in c.value for c in app.caption)
    assert not any("private-" in str(frame.value) for frame in app.dataframe)
    assert record.read_bytes() == before


def test_saved_examples_help_a_rerun_only_after_opt_in_and_never_confirm(guided, monkeypatch):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt

    app, record = guided
    original = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    saved = ci_comparison_inputs()[1]
    saved.runs = [saved.runs[-1]]
    cases = parse_ci_attempt(
        b'<testsuite name="s"><testcase name="tenant_grant_guest"/>'
        b'<testcase name="tenant_grant_staff"><failure/></testcase></testsuite>',
    )
    examples = sorted(cases.outcomes)
    saved.expected_tests = {"AC-02": examples}
    saved.runs[0].outcomes = cases.outcomes
    payload = saved.model_dump_json().encode()
    _upload(app, "Prepared CI manifest", "baseline.json", payload)
    _supply_junit(app, "New rerun", 2, '<testcase name="tenant_grant_admin"><skipped/></testcase>')
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    table, = [d.value for d in app.dataframe if "Shared words" in d.value]
    assert table["Suggested requirement"].item() == "No suggestion"
    _by_label(app.toggle, "Use saved JUnit mappings as examples").set_value(True).run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Shared words" in d.value]
    assert table["Suggested requirement"].item() == "AC-02"
    assert table["Shared words"].item() == "grant, tenant"
    assert table["Saved example 1"].item() == examples[0]
    assert table["Saved example 2"].item() == examples[1]
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not _by_label(app.multiselect, "New tests for AC-02").value
    assert not downloads
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert not _by_label(app.toggle, "Use saved JUnit mappings as examples").value
    table, = [d.value for d in app.dataframe if "Shared words" in d.value]
    assert "Saved example 1" not in table
    assert table["Suggested requirement"].item() == "No suggestion"
    _by_label(app.toggle, "Use saved JUnit mappings as examples").set_value(True).run()
    _by_label(app.selectbox, "Destination requirement").select("AC-02").run()
    _by_label(app.button, "Assign 1 shown to AC-02").click().run()
    assert not downloads and not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    prepared = load_ci_status_manifest(downloads[-1]().encode())
    assert prepared.runs[0] == saved.runs[0]
    assert list(prepared.runs[-1].outcomes.values()) == ["skipped"]
    assert set(prepared.expected_tests["AC-02"]) == {*examples, table["Test to assign"].item()}
    assert saved.model_dump_json().encode() == payload and record.read_bytes() == original


def test_filtered_suggestion_explains_ambiguous_saved_examples(guided, monkeypatch):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt

    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    _supply_junit(
        app, "Initial", 1, '<testcase name="tenant_grant_guest" file="private-file"/>'
        '<testcase name="tenant_grant_admin"/>',
    )
    _by_label(app.checkbox, "Reuse mappings").check().run()
    template = ci_comparison_inputs()[1]
    prior = parse_ci_attempt(
        b'<testsuite name="s"><testcase name="tenant_grant_guest"/>'
        b'<testcase name="tenant_grant_staff"/></testsuite>',
    )
    template.expected_tests = {"AC-02": sorted(prior.outcomes)}
    template.runs = template.runs[-1:]
    template.runs[0].outcomes = prior.outcomes
    _upload(app, "Previous mappings", "template.json", template.model_dump_json().encode())
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    _by_label(app.toggle, "Use saved JUnit mappings as examples").set_value(True).run()
    _by_label(app.text_input, "Filter unmapped test IDs").set_value("admin").run()
    assert not app.exception
    hint, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert hint["Suggested requirement"].item() == "No suggestion"
    assert "displayed name" in hint["Why"].item()
    check, = [d.value for d in app.dataframe if "Ambiguous example ID" in d.value]
    assert set(check["Test without suggestion"]) == {hint["Test to assign"].item()}
    assert sorted(check["Saved links"]) == ["AC-02", "No saved link"]
    assert len(set(check["Ambiguous example ID"])) == 2
    assert all("tenant_grant_guest" in name for name in check["Ambiguous example ID"])
    assert not any("private-file" in str(d.value) for d in app.dataframe)
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not downloads and record.read_bytes() == before


def test_reused_junit_examples_exclude_outcomes_and_disputed_draft_assignments(
    guided, monkeypatch,
):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt

    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    _supply_junit(app, "Initial", 1, '<testcase name="tenant_grant_admin"><skipped/></testcase>')
    _by_label(app.checkbox, "Reuse mappings").check().run()
    template = ci_comparison_inputs()[1]
    saved = parse_ci_attempt(
        b'<testsuite name="s"><testcase name="tenant_grant_guest"/>'
        b'<testcase name="tenant_grant_staff"><failure/></testcase></testsuite>',
    )
    examples = sorted(saved.outcomes)
    template.expected_tests = {"AC-02": examples}
    template.runs = template.runs[-1:]
    template.runs[0].outcomes = saved.outcomes
    template.runs[0].head_sha = "1" * 40
    _upload(app, "Previous mappings", "template.json", template.model_dump_json().encode())
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()

    def row():
        assert not app.exception
        table, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
        return table.iloc[0]

    assert row()["Suggested requirement"] == "No suggestion"
    _by_label(app.toggle, "Use saved JUnit mappings as examples").set_value(True).run()
    assert row()["Suggested requirement"] == "AC-02"
    assert (row()["Saved example 1"], row()["Saved example 2"]) == tuple(examples)
    assert _by_label(app.selectbox, "Destination requirement").value is None
    _by_label(app.selectbox, "Destination requirement").select("AC-02").run()
    _by_label(app.multiselect, "Tests for AC-02").set_value(examples[1:]).run()
    assert row()["Suggested requirement"] == "No suggestion" and "edited" in row()["Why"]
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not any(b.label.startswith("Assign ") for b in app.button)
    def edits():
        table, = [d.value for d in app.dataframe if "Edited saved example" in d.value]
        assert table["Test without suggestion"].item() == row()["Test to assign"]
        assert table["Edited saved example"].item() == examples[0]
        assert table["Saved links"].item() == "AC-02"
        return table["Draft links"].item()

    assert edits() == "Unassigned"
    _by_label(app.selectbox, "Destination requirement").select("AC-02").run()
    _by_label(app.multiselect, "Tests for AC-03").set_value(examples[:1]).run()
    assert edits() == "AC-03" and row()["Suggested requirement"] == "No suggestion"
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert record.read_bytes() == before and not downloads
    _by_label(app.multiselect, "Tests for AC-03").set_value([]).run()
    _by_label(app.multiselect, "Tests for AC-02").set_value(examples).run()
    assert not any("Edited saved example" in d.value for d in app.dataframe)
    assert row()["Suggested requirement"] == "AC-02"
    test_id = row()["Test to assign"]
    _by_label(app.selectbox, "Destination requirement").select("AC-02").run()
    _by_label(app.button, "Assign 1 shown").click().run()
    assert not downloads and not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    prepared = load_ci_status_manifest(downloads[-1]().encode())
    assert set(prepared.expected_tests["AC-02"]) == {*examples, test_id}
    assert len(prepared.runs) == 1 and prepared.runs[0].outcomes == {test_id: "skipped"}
    assert record.read_bytes() == before


def test_disputed_examples_explain_why_no_junit_suggestion_is_safe(guided):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt

    app, record = guided
    before = record.read_bytes()
    saved = ci_comparison_inputs()[1]
    saved.runs = [saved.runs[-1]]
    parsed = parse_ci_attempt(
        b'<testsuite name="s"><testcase name="category_filter_guest"/>'
        b'<testcase name="category_filter_staff"/><testcase name="category_filter_partner"/>'
        b'</testsuite>',
    )
    names = sorted(parsed.outcomes)
    saved.expected_tests = {"AC-02": names[:2], "AC-03": names[2:]}
    saved.runs[0].outcomes = parsed.outcomes
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    _upload(app, "Prepared CI manifest", "baseline.json", saved.model_dump_json().encode())
    _supply_junit(app, "New rerun", 2, '<testcase name="category_filter_admin"/>')
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    table, = [d.value for d in app.dataframe if "Shared words" in d.value]
    assert table["Suggested requirement"].item() == "AC-01"
    _by_label(app.selectbox, "Destination requirement").select("AC-01").run()
    _by_label(app.toggle, "Use saved JUnit mappings as examples").set_value(True).run()
    table, = [d.value for d in app.dataframe if "Shared words" in d.value]
    assert table["Suggested requirement"].item() == "No suggestion"
    assert table["Why"].item() == "Similar saved tests point to different requirements"
    links, = [d.value for d in app.dataframe if "Conflicting saved test" in d.value]
    assert links["Test without suggestion"].tolist() == [table["Test to assign"].item()] * 3
    assert links["Conflicting saved test"].tolist() == names
    assert links["Saved requirement"].tolist() == ["AC-02", "AC-02", "AC-03"]
    criteria = {c.criterion_id: c.text for c in app.session_state["review_state"].bundle.criteria}
    assert links["Confirmed wording"].tolist() == [criteria[c] for c in links["Saved requirement"]]
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not any(b.label.startswith("Assign ") for b in app.button)
    _by_label(app.text_input, "Filter unmapped").set_value("not-in-this-report").run()
    assert not any("Conflicting saved test" in d.value for d in app.dataframe)
    _by_label(app.text_input, "Filter unmapped").set_value("").run()
    assert any("Conflicting saved test" in d.value for d in app.dataframe)
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert not app.exception and not any("Conflicting saved test" in d.value for d in app.dataframe)
    assert not _by_label(app.toggle, "Use saved JUnit mappings as examples").value
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert record.read_bytes() == before


def test_changed_group_requires_a_fresh_destination_even_at_the_same_size(guided):
    app, record = guided
    saved = record.read_bytes()
    _supply_junit(app, "Initial", 1, '<testcase name="csv_header"/><testcase name="access"/>')
    _by_label(app.text_input, "Filter unmapped").set_value("header").run()
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    assert _by_label(app.button, "Assign 1 shown to AC-03")
    _by_label(app.text_input, "Filter unmapped").set_value("access").run()
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not any(b.label.startswith("Assign ") for b in app.button)
    assert record.read_bytes() == saved


def _offer_links(app, *, resume=False, full=False):
    from scopeproof_core.reviews.ci_status import MAX_TESTS_PER_CRITERION

    if resume:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        saved = ci_comparison_inputs()[1]
        saved.runs = saved.runs[-1:]
        count = MAX_TESTS_PER_CRITERION if full else 1
        saved.expected_tests = {"AC-01": [f"previous-{i}" for i in range(count)]}
        saved.runs[0].outcomes = {"previous-0": "failed"}
        _upload(app, "Prepared CI manifest", "old.json", saved.model_dump_json().encode())
    _supply_junit(
        app, "New rerun" if resume else "Initial", 2 if resume else 1,
        '<testcase name="category_filter"/><testcase name="csv_header"><failure/></testcase>'
        '<testcase name="other"/><testcase name="testCsvHeader"><skipped/></testcase>',
    )
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    table, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert table["Suggested requirement"].tolist() == [
        "AC-01", "AC-03", "No suggestion", "AC-03",
    ]
    return table["Test to assign"].tolist()


@pytest.mark.parametrize("resume", [False, True])
def test_chosen_junit_links_across_requirements_are_drafts_until_confirmed(
    guided, monkeypatch, resume,
):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    category, header, other, extra = _offer_links(app, resume=resume)
    fields = "New tests for " if resume else "Tests for "
    picker = _by_label(app.multiselect, "Choose suggested links")
    assert not picker.value and len(picker.options) == 3
    assert not any(other in option for option in picker.options)
    _by_label(app.multiselect, fields + "AC-01").set_value([other]).run()
    _by_label(app.multiselect, "Choose suggested links").set_value([category, header]).run()
    assert _by_label(app.multiselect, fields + "AC-01").value == [other]
    assert not _by_label(app.multiselect, fields + "AC-03").value
    assert not any(b.label.startswith("Assign ") for b in app.button)
    preview, = [d.value for d in app.dataframe if "Chosen test" in d.value]
    assert dict(zip(preview["Chosen test"], preview["Draft requirement"], strict=True)) == {
        category: "AC-01", header: "AC-03",
    }
    _by_label(app.button, "Apply 2 chosen links").click().run()
    assert not app.exception and not downloads
    assert set(_by_label(app.multiselect, fields + "AC-01").value) == {category, other}
    assert _by_label(app.multiselect, fields + "AC-03").value == [header]
    _by_label(app.multiselect, fields + "AC-02").set_value([extra]).run()
    assert not downloads and not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    prepared = load_ci_status_manifest(downloads[-1]().encode())
    assert set(prepared.expected_tests["AC-01"]) == (
        {category, other, "previous-0"} if resume else {category, other}
    )
    assert prepared.expected_tests["AC-03"] == [header]
    assert prepared.expected_tests["AC-02"] == [extra]
    assert prepared.runs[-1].outcomes[header] == "failed"
    assert prepared.runs[-1].outcomes[extra] == "skipped"
    assert record.read_bytes() == before


def test_chosen_junit_links_expire_on_filter_reviewer_or_manual_change(guided):
    app, record = guided
    before = record.read_bytes()
    category, header, other, extra = _offer_links(app)

    def choose():
        picker = _by_label(app.multiselect, "Choose suggested links")
        assert not picker.value
        picker.set_value([category, header]).run()
        assert _by_label(app.button, "Apply 2 chosen links")

    choose()
    _by_label(app.text_input, "Filter unmapped").set_value("csv_header").run()
    assert not any("chosen links to draft" in b.label for b in app.button)
    assert not any("Chosen test" in d.value for d in app.dataframe)
    _by_label(app.text_input, "Filter unmapped").set_value("").run()
    choose()
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    choose()
    _by_label(app.multiselect, "Tests for AC-02").set_value([other]).run()
    assert not _by_label(app.multiselect, "Choose suggested links").value
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    assert not _by_label(app.multiselect, "Tests for AC-03").value
    assert extra in _by_label(app.multiselect, "Tests for AC-03").options
    assert record.read_bytes() == before


def test_same_submission_cannot_overwrite_a_manual_link_with_a_batch(guided):
    app, record = guided
    before = record.read_bytes()
    category, header, other, _ = _offer_links(app)
    _by_label(app.multiselect, "Choose suggested links").set_value([category, header]).run()
    _by_label(app.multiselect, "Tests for AC-01").set_value([other])
    _by_label(app.button, "Apply 2 chosen links").click().run()
    assert not app.exception
    assert _by_label(app.multiselect, "Tests for AC-01").value == [other]
    assert not _by_label(app.multiselect, "Tests for AC-03").value
    assert record.read_bytes() == before


def test_a_full_saved_requirement_blocks_the_entire_batch(guided):
    app, _ = guided
    category, header, _, _ = _offer_links(app, resume=True, full=True)
    _by_label(app.multiselect, "Choose suggested links").set_value([category, header]).run()
    assert not app.exception
    assert any("AC-01" in w.value and "512" in w.value for w in app.warning)
    assert not any(b.label.startswith("Apply 2 chosen links") for b in app.button)
    assert not _by_label(app.multiselect, "New tests for AC-03").value


def test_focus_withheld_cases_without_a_single_suggestion_or_stale_assignment(guided):
    app, record = guided
    before = record.read_bytes()
    _supply_junit(
        app, "Initial", 1,
        '<testcase name="unknown"/>'
        '<testcase name="category_filter_csv_header"><failure/></testcase>'
        '<testcase name="import_matching_records"/>',
    )
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    group = "Filter by suggestion"
    select = _by_label(app.selectbox, group)
    assert select.value is None
    assert "Conflicting wording · 1" in select.options
    assert "Competing requirements · 1" in select.options
    select.select("Conflicting wording").run()
    assert not app.exception
    conflict, = _unassigned_rows(app).index
    assert "import_matching_records" in conflict
    assert not any("Competing requirement" in d.value for d in app.dataframe)
    assert _by_label(app.selectbox, "Destination requirement").value is None
    _by_label(app.selectbox, "Destination requirement").select("AC-01").run()
    _by_label(app.selectbox, group).select("Competing requirements")
    _by_label(app.button, "Assign 1 shown to AC-01").click().run()
    assert not app.exception and not _by_label(app.multiselect, "Tests for AC-01").value
    assert _by_label(app.selectbox, "Destination requirement").value is None
    tied, = _unassigned_rows(app).index
    assert "category_filter_csv_header" in tied
    assert not any("Conflicting requirement" in d.value for d in app.dataframe)
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    _by_label(app.button, "Assign 1 shown to AC-03").click().run()
    assert _by_label(app.multiselect, "Tests for AC-03").value == [tied]
    assert not app.exception and not any(c.label.startswith(_CONFIRM) and c.value
                                         for c in app.checkbox)
    assert not any(d.label == "Download prepared manifest" for d in app.get("download_button"))
    assert record.read_bytes() == before


def test_suggestion_filter_limits_assignment_and_allows_reviewer_override(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    _supply_junit(
        app, "Initial", 1,
        '<testcase name="csv_header"/><testcase name="testCSVHeader"><failure/></testcase>'
        '<testcase name="testCategoryFilter"/><testcase name="other"/>',
    )
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    group = _by_label(app.selectbox, "Filter by suggestion")
    assert group.value is None
    group.select("No suggestion").run()
    table, = [d.value for d in app.dataframe if "Shared words" in d.value]
    assert list(table["Suggested requirement"]) == ["No suggestion"]
    _by_label(app.selectbox, "Filter by suggestion").select("AC-03").run()
    table, = [d.value for d in app.dataframe if "Shared words" in d.value]
    assert list(table["Suggested requirement"]) == ["AC-03", "AC-03"]
    tests = list(table["Test to assign"])
    assert _by_label(app.selectbox, "Destination requirement").value is None
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    _by_label(app.text_input, "Filter unmapped").set_value("test").run()
    table, = [d.value for d in app.dataframe if "Shared words" in d.value]
    assert list(table["Test to assign"]) == tests[1:]
    assert _by_label(app.selectbox, "Destination requirement").value is None
    _by_label(app.selectbox, "Destination requirement").select("AC-02").run()
    _by_label(app.button, "Assign 1 shown to AC-02").click().run()
    assert not app.exception and not prepared
    assert _by_label(app.multiselect, "Tests for AC-02").value == tests[1:]
    assert not _by_label(app.multiselect, "Tests for AC-03").value
    assert _by_label(app.selectbox, "Filter by suggestion").value is None
    assert _by_label(app.selectbox, "Destination requirement").value is None
    _by_label(app.selectbox, "Filter by suggestion").select("AC-03").run()
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    _by_label(app.button, "Assign 1 shown to AC-03").click().run()
    assert _by_label(app.multiselect, "Tests for AC-03").value == tests[:1]
    assert record.read_bytes() == before


def test_group_junit_maps_only_unassigned_matches_and_requires_confirmation(guided, monkeypatch):
    app, record = guided
    saved = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _upload(
        app, "Initial results", "export.xml",
        b'<testsuite name="export"><testcase name="csv_header"/><testcase name="csv_rows"/>'
        b'<testcase name="csv_access"/><testcase name="permissions"/></testsuite>',
    )
    _by_label(app.text_input, "Initial run ID").set_value("run-41")
    _by_label(app.number_input, "Initial attempt number").set_value(1)
    _by_label(app.text_input, "Initial tested commit").set_value(
        ci_comparison_inputs()[0].review.head_sha,
    )
    _by_label(app.text_input, "Initial HTTPS").set_value("https://ci.example.org/run/41")
    app.run()
    first = _by_label(app.multiselect, "Tests for AC-01")
    access, header, rows, permissions = first.options
    first.set_value([access]).run()
    _by_label(app.multiselect, "Tests for AC-02").set_value([permissions]).run()
    _by_label(app.text_input, "Filter unmapped").set_value("unrelated").run()
    assert not any(b.label.startswith("Assign ") for b in app.button)
    _by_label(app.text_input, "Filter unmapped").set_value("CSV_").run()
    destination = _by_label(app.selectbox, "Destination requirement")
    assert destination.value is None
    destination.select("AC-02").run()
    _by_label(app.button, "Assign 2 shown to AC-02").click().run()
    assert not app.exception and not prepared
    assert _by_label(app.multiselect, "Tests for AC-01").value == [access]
    assert _by_label(app.multiselect, "Tests for AC-02").value == [header, rows, permissions]
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = prepared[-1]
    manifest = load_ci_status_manifest(old().encode())
    assert manifest.expected_tests == {"AC-01": [access], "AC-02": [header, rows, permissions]}
    _by_label(app.multiselect, "Tests for AC-02").set_value([permissions]).run()
    with pytest.raises(DeferredExportUnavailable):
        old()
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    _by_label(app.button, "Assign 2 shown to AC-03").click().run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert record.read_bytes() == saved


def test_new_reviewer_must_confirm_the_same_ci_inputs_again(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    _upload(app, "Initial results", "B-ci.json")
    _by_label(app.checkbox, _CONFIRM).check().run()
    first = prepared[-1]
    payload = first()
    assert "ci_note_snapshot" in app.session_state
    next_name = "Second reviewer"
    app.text_input(key="decision_reviewer").set_value(next_name).run()
    assert not app.exception
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert next_name not in _by_label(app.checkbox, _CONFIRM).key
    assert "ci_note_snapshot" not in app.session_state
    assert prepared == [first]
    assert _by_label(app.multiselect, "Tests for AC-01").value == ["category_filter"]
    with pytest.raises(DeferredExportUnavailable):
        first()
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert prepared[-1]() == payload
    assert next_name not in payload
    assert app.session_state["ci_note_snapshot"].context[1] == next_name
    app.text_input(key="decision_reviewer").set_value("Local reviewer").run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert record.read_bytes() == before


def test_pending_rerun_keeps_saved_conflict_visible_and_downloads_expired(guided, monkeypatch):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, record = guided
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, first, last, _, _ = ci_comparison_inputs()
    first.runs.pop(0)
    last.runs.pop(0)
    last.runs[-1].outcomes["category_filter"] = "passed"
    pair = compare_ci_status(
        state.bundle, first.model_dump_json().encode(), last.model_dump_json().encode(),
    )
    app = _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    saved_download = packages[-1]
    app = _by_label(app.checkbox, "Append a rerun").check().run()
    label = "Saved comparison · Rerun pending confirmation"

    def pending():
        assert not app.exception
        assert any(label in item.value for item in app.markdown)
        assert sum(w.value.startswith("1 test has conflicting pass") for w in app.warning) == 1
        conflicts, = [d.value for d in app.dataframe if "Conflicting test" in d.value]
        assert set(conflicts["Run"]) == {"B", "B-targeted"}
        assert not any(b.key in {"download_ci_continuation", "download_ci_comparison"}
                       for b in app.download_button)
        with pytest.raises(DeferredExportUnavailable):
            saved_download()

    pending()
    app = _upload(app, "New rerun results", "B-targeted-ci.json")
    assert any("distinct run attempts" in e.value for e in app.error)
    pending()
    retry = last.runs[-1].model_copy(update={
        "run_id": "third", "source_url": "https://ci.example.org/third",
        "outcomes": {"csv_header": "failed"},
    })
    last.runs = [retry]
    app = _upload(app, "New rerun results", "third.json", last.model_dump_json().encode())
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    pending()
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception and not any(label in item.value for item in app.markdown)
    assert sum(w.value.startswith("2 tests have conflicting pass") for w in app.warning) == 1
    assert packages[-1] is not saved_download
    approved = packages[-1]
    combined = approved()
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    pending()
    with pytest.raises(DeferredExportUnavailable):
        approved()
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert packages[-1]() == combined
    assert record.read_bytes() == original


@pytest.mark.parametrize("pair", [True, False])
def test_reattached_link_reports_follow_the_saved_history_through_a_rerun(
    guided, monkeypatch, pair,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.reviews.test_ci_preparation import INITIAL, TARGETED

    app, record = guided
    original = record.read_bytes()
    state = ci_comparison_inputs()[0]
    html = _capture_downloads(monkeypatch, "Download CI comparison")
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    chosen = {"AC-01": ["csv_header"], "AC-02": ["row_entitlement"], "AC-03": ["category_filter"]}
    saved = prepare_ci_inputs(state.bundle, INITIAL, TARGETED, expected_tests=chosen)
    baseline = compare_ci_status(state.bundle, saved.initial, saved.combined)
    if pair:
        data = export_ci_continuation(baseline).encode()
        app = _upload_resume_file(_resume(app), data)
    else:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        _upload(app, "Prepared CI manifest", "baseline.json", saved.combined)
    _by_label(app.checkbox, "Compare supplied test links").check().run()
    reports = [("B.json", INITIAL.payload, "application/json"),
               ("T.json", TARGETED.payload, "application/json")]
    _by_label(app.file_uploader, "Single-run link reports").set_value(reports).run()
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["B-targeted"]).run()
    _by_label(app.file_uploader, "Report for B-targeted").set_value(reports[1]).run()
    assert not app.exception
    if pair:
        assert "Changed test links" in html[-1]() and packages[-1]().encode() == data
        _by_label(app.checkbox, "Append a rerun").check().run()
    prior, = [d.value for d in _panel(app).dataframe if "Supplied links" in d.value]
    assert set(prior["Mapping source"]) == {"B", "B-targeted"}
    run = baseline.current_manifest.runs[0].model_copy(update={
        "run_id": "retry", "source_url": "https://ci.example.org/retry",
        "outcomes": {"csv_header": "passed"},
    })
    retry = baseline.current_manifest.model_copy(update={
        "runs": [run], "expected_tests": {"AC-01": ["csv_header"]},
    })
    _upload(app, "New rerun results", "retry.json", retry.model_dump_json().encode())
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    final = html[-1]
    assert sha256(INITIAL.payload).hexdigest() in final()
    section = final().split("Report fingerprints", 1)[1].split("</section>", 1)[0]
    assert sha256(TARGETED.payload).hexdigest() in section
    assert section.count("Saved manifest only") == 1
    table, = [d.value for d in _panel(app).dataframe if "Supplied links" in d.value]
    assert table.equals(prior)
    assert set(table["Link source SHA-256"]) == {
        sha256(report.payload).hexdigest() for report in (INITIAL, TARGETED)
    }
    updated = load_ci_continuation(state.bundle, packages[-1]().encode())
    assert updated.previous_payload == saved.combined
    assert updated.current_manifest.expected_tests == chosen
    assert updated.current_manifest.runs == [*baseline.current_manifest.runs, run]
    _by_label(app.file_uploader, "Single-run link reports").set_value(reports[:1]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        final()
    assert record.read_bytes() == original


def test_resume_then_append_preserves_earlier_failure_and_original_file(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    bundle = ci_comparison_inputs()[0].bundle
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    _upload(app, "Initial results", "B-ci.json")
    _by_label(app.checkbox, "Include a targeted").check().run()
    _upload(app, "Rerun results", "B-targeted-ci.json")
    _by_label(app.checkbox, _CONFIRM).check().run()
    original = packages[-1]().encode()
    baseline = load_ci_continuation(bundle, original)
    reopened = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(reopened, bundle.review.review_id)
    app = _upload_resume_file(_resume(app), original)
    previous = packages[-1]
    _by_label(app.checkbox, "Append a rerun").check().run()
    with pytest.raises(DeferredExportUnavailable):
        previous()
    assert not any(i.label.startswith("Initial results") for i in app.file_uploader)
    _upload(app, "New rerun results", "B-targeted-ci.json")
    assert any("distinct run attempts" in e.value for e in app.error)
    assert not any(i.label.startswith(_CONFIRM) for i in app.checkbox)
    run = baseline.current_manifest.runs[0].model_copy(update={
        "run_id": "retry", "source_url": "https://ci.example.org/retry",
        "outcomes": {"category_filter": "passed", "new_check": "skipped"},
    })
    retry = baseline.current_manifest.model_copy(update={
        "runs": [run], "expected_tests": {"AC-01": ["category_filter", "new_check"]},
    })
    _upload(app, "New rerun results", "retry.json", retry.model_dump_json().encode())
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    new = _by_label(app.multiselect, "New tests for AC-01")
    assert new.options == new.value == ["new_check"]
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    extended = packages[-1]
    manifest = prepared[-1]
    saved = extended().encode()
    after = load_ci_continuation(bundle, saved)
    assert after.previous_payload == baseline.current_payload
    assert after.current_payload == manifest().encode()
    assert after.current_manifest.runs == [*baseline.current_manifest.runs, run]
    assert after.current_manifest.expected_tests["AC-01"] == ["category_filter", "new_check"]
    results = {r.test_id: r.current for r in after.test_changes()}
    assert results["category_filter"].status == "unknown"
    assert results["category_filter"].run_ids == ("B", "retry")
    assert sum(w.value.startswith("1 test has conflicting pass") for w in app.warning) == 1
    assert results["row_entitlement"].status == "failed"
    _upload_resume_file(app, saved)
    assert not _by_label(app.checkbox, "Append a rerun").value
    for callback in (extended, manifest):
        with pytest.raises(DeferredExportUnavailable):
            callback()
    assert packages[-1]().encode() == saved
    _upload_resume_file(app, original)
    assert packages[-1]().encode() == original
    assert record.read_bytes() == before


def test_reuse_requires_a_choice_for_disagreements_and_separates_missing_from_skips(
    guided, monkeypatch,
):
    app, record = guided
    before = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    source = ci_comparison_inputs()[1]
    mapping = {
        "AC-01": ["csv_header"], "AC-02": ["row_entitlement"],
        "AC-03": ["category_filter", "old_header"],
    }
    template = source.model_copy(update={"expected_tests": mapping})
    _upload(app, "Initial results", "B-ci.json")
    _by_label(app.checkbox, "Reuse mappings").check().run()
    _upload(app, "Previous mappings", "old.json", template.model_dump_json().encode())
    table, = [d.value for d in app.dataframe if "Previous requirements" in d.value]
    rows = table.set_index("Test ID")
    assert rows.loc["csv_header", "Previous requirements"] == "AC-01"
    assert rows.loc["csv_header", "Initial requirements"] == "AC-03"
    assert rows.loc["csv_header", "Mapping"] == "Changed"
    assert rows.loc["row_entitlement", "Results in uploads"] == "Explicitly skipped"
    assert rows.loc["old_header", "Results in uploads"] == "No result"
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    assert _by_label(app.multiselect, "Tests for AC-03").value == ["old_header"]
    assert not any(w.label.startswith(_CONFIRM) for w in app.checkbox)
    _by_label(app.multiselect, "Tests for AC-01").set_value(["category_filter"]).run()
    _by_label(app.multiselect, "Tests for AC-03").set_value(["csv_header", "old_header"]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value and not prepared
    _by_label(app.checkbox, _CONFIRM).check().run()
    result = load_ci_status_manifest(prepared[-1]().encode())
    assert len(result.runs) == 1 and result.runs[0].outcomes["category_filter"] == "failed"
    assert "old_header" not in result.runs[0].outcomes
    assert result.expected_tests["AC-03"] == ["csv_header", "old_header"]
    assert record.read_bytes() == before


def test_guided_manifest_shows_attempt_gap_before_confirmation_and_rechecks_replacement(
    guided, monkeypatch,
):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    manifest = ci_comparison_inputs()[1]
    manifest.runs = manifest.runs[-1:]
    run = manifest.runs[0]
    run.outcomes = dict.fromkeys(run.outcomes, "passed")
    url = f"https://github.com/{manifest.repository}/actions/runs/91/attempts/"
    run.source_url = url + "3"
    app = _upload(app, "Initial results", "third.json", manifest.model_dump_json().encode())
    notice = "Run 91 is missing attempts 1 through 2 for this commit."
    assert not any("parallel job" in c.value for c in app.caption)
    assert any(notice in w.value for w in app.warning)
    assert not downloads and not _by_label(app.checkbox, _CONFIRM).value
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    assert any("CI attempt history is incomplete." in w.value for w in app.warning)
    old = downloads[-1]
    run.source_url = url + "1"
    app = _upload(app, "Initial results", "first.json", manifest.model_dump_json().encode())
    assert not any(notice in w.value for w in app.warning)
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        old()
    assert record.read_bytes() == before


@pytest.mark.parametrize("move_header", [False, True])
def test_partial_rerun_keeps_undisputed_links_and_the_earlier_failure(
    guided, monkeypatch, move_header,
):
    app, record = guided
    before = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, manifest, _, _, _ = ci_comparison_inputs()

    def supply(label, mapping, outcomes):
        run = manifest.runs[-1].model_copy(update={
            "run_id": label, "source_url": f"https://ci.example.org/{label}",
            "outcomes": outcomes,
        })
        data = manifest.model_copy(update={"runs": [run], "expected_tests": mapping})
        _upload(app, label + " results", label + ".json", data.model_dump_json().encode())

    original = {"AC-01": ["category_filter", "csv_header"]}
    supply("Initial", original, {"category_filter": "passed", "csv_header": "failed"})
    _by_label(app.checkbox, "Include a targeted").check().run()
    targeted = {"AC-01": ["category_filter"]}
    if move_header:
        targeted["AC-03"] = ["csv_header"]
    supply("Rerun", targeted, {"category_filter": "skipped"})
    stable = _by_label(app.multiselect, "Tests for AC-01")
    if move_header:
        assert stable.value == ["category_filter"]
        assert not _by_label(app.multiselect, "Tests for AC-03").value
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
        assert not packages
        stable.set_value(original["AC-01"]).run()
    else:
        assert stable.value == original["AC-01"]
        assert not any("Mappings for AC-01 differ" in w.value for w in app.warning)
    assert not _by_label(app.checkbox, _CONFIRM).value and not packages
    preview, = [frame.value for frame in app.dataframe if "Mapped test" in frame.value]
    rows = preview.loc[preview["Requirement"] == "AC-01"].set_index("Mapped test")
    assert rows.loc["category_filter", "Result"] == "Passed"
    assert rows.loc["category_filter", "Attempt outcomes"] == "#1 Passed · #2 Explicitly skipped"
    assert rows.loc["csv_header", "Attempt outcomes"] == "#1 Failed · #2 No result"
    assert set(rows["Preview"]) == {"Failed"}
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    saved = load_ci_continuation(state.bundle, packages[-1]().encode())
    assert saved.current_manifest.expected_tests == original
    assert saved.current_manifest.runs[1].outcomes == {"category_filter": "skipped"}
    assert record.read_bytes() == before


def test_partial_manifests_cannot_silently_combine_different_assignments(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, manifest, _, _, _ = ci_comparison_inputs()

    def report(label, requirement):
        name = label.replace(" ", "-")
        run = manifest.runs[-1].model_copy(update={
            "run_id": name, "source_url": f"https://ci.example.org/{name}",
            "outcomes": {"category_filter": "passed"},
        })
        mapping = {requirement: ["category_filter"]}
        if label == "Initial":
            mapping[requirement].append("csv_header")
            run.outcomes["csv_header"] = "passed"
        data = manifest.model_copy(update={"runs": [run], "expected_tests": mapping})
        _upload(app, label + " results", label + ".json", data.model_dump_json().encode())

    report("Initial", "AC-01")
    _by_label(app.checkbox, "Include a targeted").check().run()
    report("Rerun", "AC-03")
    assert _by_label(app.multiselect, "Tests for AC-01").value == ["csv_header"]
    assert not _by_label(app.multiselect, "Tests for AC-03").value
    assert not any(item.label.startswith(_CONFIRM) for item in app.checkbox)
    differences, = [d.value for d in app.dataframe if "Initial requirements" in d.value]
    assert differences.iloc[0]["Initial requirements"] == "AC-01"
    assert differences.iloc[0]["Rerun requirements"] == "AC-03"
    for cid in ("AC-01", "AC-03"):
        field = _by_label(app.multiselect, f"Tests for {cid}")
        field.set_value([*field.value, "category_filter"]).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    saved = packages[-1]().encode()
    assert load_ci_continuation(state.bundle, saved).current_manifest.expected_tests == {
        "AC-01": ["category_filter", "csv_header"], "AC-03": ["category_filter"],
    }
    app = _upload_resume_file(_resume(app), saved)
    _by_label(app.checkbox, "Append a rerun").check().run()
    report("New rerun", "AC-01")
    assert any("saved mapping" in e.value for e in app.error)
    assert not any(item.label.startswith(_CONFIRM) for item in app.checkbox)
    conflicts, = [d.value for d in app.dataframe if "Rerun requirements" in d.value]
    assert conflicts.iloc[0]["Saved requirements"] == "AC-01, AC-03"
    assert conflicts.iloc[0]["Rerun requirements"] == "AC-01"
    assert record.read_bytes() == before


def test_duplicate_link_requires_correction_before_preparing_an_extendable_pair(
    guided, monkeypatch,
):
    app, record = guided
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, source, _, _, _ = ci_comparison_inputs()
    source.runs = source.runs[-1:]
    _upload(app, "Initial results", "first.json", source.model_dump_json().encode())
    _by_label(app.checkbox, "Include a targeted").check().run()
    run = source.runs[0]
    run.run_id = "second"
    run.outcomes = {"row_entitlement": "failed"}
    _upload(app, "Rerun results", "second.json", source.model_dump_json().encode())
    assert any("distinct source" in e.value for e in app.error)
    assert not packages and not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    run.source_url = "https://ci.example.org/runs/second"
    _upload(app, "Rerun results", "corrected.json", source.model_dump_json().encode())
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    pair = packages[-1]().encode()
    reopened = load_ci_continuation(state.bundle, pair)
    assert reopened.current_manifest.runs[-1].source_url == run.source_url
    app = _upload_resume_file(_resume(app), pair)
    assert not _by_label(app.checkbox, "Append a rerun").value
    assert record.read_bytes() == original


@pytest.mark.parametrize("resume", [False, True])
def test_restore_parallel_failure_to_an_earlier_attempt(guided, monkeypatch, resume):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.reviews.test_ci_preparation import _actions_job

    app, record = guided
    before = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, source, _, _, _ = ci_comparison_inputs()
    saved = prepare_ci_inputs(
        state.bundle, _actions_job(1, 41, "passed"), _actions_job(2, 44, "passed"),
        expected_tests=source.expected_tests,
    )
    if resume:
        pair = compare_ci_status(state.bundle, saved.initial, saved.combined)
        app = _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    else:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        _upload(app, "Prepared CI manifest", "saved.json", saved.combined)
    assert not any(c.label.startswith("Fill a missing") for c in app.checkbox)
    _by_label(app.checkbox, "Add parallel jobs").check().run()
    selection = _by_label(app.selectbox, "Saved attempt")
    assert selection.options == ["Run 91 · Attempt 1 · Jobs 41", "Run 91 · Attempt 2 · Jobs 44"]
    _upload(app, "Parallel job results", "wrong.json", _actions_job(2, 47, "failed").payload)
    assert any("selected attempt" in e.value for e in app.error)
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    _upload(app, "Parallel job results", "late.json", _actions_job(1, 42, "failed").payload)
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    assert _source_preview(app).index.tolist() == ["job-41", "job-42", "job-44"]
    rows, = [f.value for f in app.dataframe if {"Preview", "Mapped test"} <= set(f.value)]
    test = rows.set_index("Mapped test").loc["csv_header"]
    assert test["Result"] == "Unknown"
    assert test["Attempt outcomes"] == "#1 Passed · #2 Failed · #3 Passed"
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    latest = packages[-1]
    pair = load_ci_continuation(state.bundle, latest().encode())
    assert pair.previous_payload == saved.combined
    assert [r.run_id for r in pair.current_manifest.runs] == ["job-41", "job-42", "job-44"]
    _by_label(app.selectbox, "Saved attempt").select_index(1).run()
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    with pytest.raises(DeferredExportUnavailable):
        latest()
    assert record.read_bytes() == before


def test_recover_two_missing_attempts_from_one_zip_with_separate_member_choices(
    guided, monkeypatch,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.importers.test_ci_artifact import archive

    app, record = guided
    before = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, source, _, _, _ = ci_comparison_inputs()

    def attempt(n, status="passed"):
        return source.runs[-1].model_copy(update={
            "run_id": f"report-{n}", "outcomes": {"csv_header": status},
            "source_url": f"https://github.com/constructed/export/actions/runs/12/attempts/{n}",
        })

    def payload(*runs):
        return source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    one, two, three, four = attempt(1), attempt(2, "failed"), attempt(3), attempt(4)
    baseline = payload(one, four)
    pair = compare_ci_status(state.bundle, payload(one), baseline)
    app = _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    _by_label(app.checkbox, "Fill a missing attempt").check().run()
    original_download = packages.pop()
    with pytest.raises(DeferredExportUnavailable):
        original_download()
    members = (("b.json", payload(three)), ("a.json", payload(two)), ("old.json", payload(one)))
    data = archive(*members)
    _upload(app, "Missing attempt results", "matrix.zip", data)
    _by_label(app.toggle, "Find mapped tests in missing attempt").set_value(True).run()
    assert _by_label(app.selectbox, "Missing attempt report in ZIP").value is None
    assert not any(b.label.startswith("Choose member 3") for b in app.button)
    _by_label(app.button, "Choose member 2 · Run 12 · Attempt 2").click().run()
    assert _by_label(app.selectbox, "Missing attempt report in ZIP").value == "a.json"
    assert not _by_label(app.checkbox, _CONFIRM).value and not packages
    _by_label(app.number_input, "Additional reports").set_value(1).run()
    _by_label(app.checkbox, "Use the first ZIP for additional report 2").check().run()
    assert not any(u.label == "Additional report 2 results" for u in app.file_uploader)
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    _by_label(app.toggle, "Find mapped tests in additional report 2").set_value(True).run()
    assert not any(b.label.startswith("Choose member 2 ·") and not b.disabled for b in app.button)
    _by_label(app.button, "Choose member 1 · Run 12 · Attempt 3 for additional").click().run()
    assert not app.error and not app.exception
    assert any("Report rows 2, 3 share the same ZIP" in w.value for w in app.warning)
    assert _source_preview(app).index.tolist() == [f"report-{i}" for i in range(1, 5)]
    rows, = [d.value for d in app.dataframe if {"Preview", "Mapped test"} <= set(d.value)]
    header = rows.set_index("Mapped test").loc["csv_header"]
    assert header["Result"] == "Unknown"
    assert header["Attempt outcomes"] == "#1 Passed · #2 Failed · #3 Passed · #4 Passed"
    assert not _by_label(app.checkbox, _CONFIRM).value and not packages
    _by_label(app.checkbox, _CONFIRM).check().run()
    download = packages[-1]
    returned = load_ci_continuation(state.bundle, download().encode())
    assert returned.previous_payload == baseline
    assert returned.current_manifest.runs == [one, two, three, four]
    assert "a.json" not in download() and "matrix.zip" not in download()
    _upload(app, "Missing attempt results", "matrix.zip", archive(*reversed(members)))
    assert _by_label(app.selectbox, "Missing attempt report in ZIP").value is None
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert record.read_bytes() == before


def test_restore_multiple_missing_reports_with_one_preview_and_a_single_confirmation(
    guided, monkeypatch,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, record = guided
    before = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, source, _, _, _ = ci_comparison_inputs()

    def attempt(number, status):
        return source.runs[-1].model_copy(update={
            "run_id": f"report-{number}", "outcomes": {"csv_header": status},
            "source_url": f"https://github.com/constructed/export/actions/runs/12/attempts/{number}",
        })

    def payload(*runs):
        return source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    one, four = attempt(1, "passed"), attempt(4, "passed")
    two, three = attempt(2, "failed"), attempt(3, "passed")
    baseline = payload(one, four)
    pair = compare_ci_status(state.bundle, payload(one), baseline)
    app = _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    _by_label(app.checkbox, "Fill a missing attempt").check().run()
    _upload(app, "Missing attempt results", "two.json", payload(two))
    _by_label(app.number_input, "Additional reports").set_value(1).run()
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    _upload(app, "Additional report 2 results", "three.json", payload(three))
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    assert _source_preview(app).index.tolist() == [f"report-{i}" for i in range(1, 5)]
    rows, = [f.value for f in app.dataframe if {"Preview", "Mapped test"} <= set(f.value)]
    header = rows.set_index("Mapped test").loc["csv_header"]
    assert header["Result"] == "Unknown"
    assert header["Attempt outcomes"] == "#1 Passed · #2 Failed · #3 Passed · #4 Passed"
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    download = packages[-1]
    restored = load_ci_continuation(state.bundle, download().encode())
    assert restored.previous_payload == baseline
    assert restored.current_manifest.runs == [one, two, three, four]
    _upload(app, "Additional report 2 results", "other.json", payload(attempt(3, "skipped")))
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert record.read_bytes() == before


def test_reopen_fill_missing_attempt_preserves_saved_bytes_and_requires_confirmation(
    guided, monkeypatch,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, record = guided
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    html = _capture_downloads(monkeypatch, "Download CI comparison")
    state, source, _, _, _ = ci_comparison_inputs()

    def attempt(number, status):
        return source.runs[-1].model_copy(update={
            "run_id": f"job-{number}", "outcomes": {"csv_header": status},
            "source_url": f"https://github.com/constructed/export/actions/runs/9/attempts/{number}",
        })

    def payload(*runs):
        return source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    one, three = attempt(1, "passed"), attempt(3, "passed")
    baseline = payload(one, three)
    pair = compare_ci_status(state.bundle, payload(one), baseline)
    saved = export_ci_continuation(pair).encode()
    app = _upload_resume_file(_resume(app), saved)
    previous = packages[-1]
    _by_label(app.checkbox, "Fill a missing attempt").check().run()
    with pytest.raises(DeferredExportUnavailable):
        previous()
    _upload(app, "Missing attempt results", "four.json", payload(attempt(4, "failed")))
    assert any("missing" in e.value for e in app.error)
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    two = attempt(2, "failed")
    _upload(app, "Missing attempt results", "two.json", payload(two))
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    sources = _source_preview(app)
    assert sources.index.tolist() == ["job-1", "job-2", "job-3"]
    rows, = [f.value for f in app.dataframe if {"Preview", "Mapped test"} <= set(f.value)]
    header = rows.set_index("Mapped test").loc["csv_header"]
    assert header["Attempt outcomes"] == "#1 Passed · #2 Failed · #3 Passed"
    assert header["Result"] == "Unknown"
    assert sources["Report SHA-256"].tolist() == [
        "Saved manifest only", sha256(payload(two)).hexdigest(), "Saved manifest only",
    ]
    assert sources["Source"].tolist() == [run.source_url for run in (one, two, three)]
    assert any("CI attempt history is incomplete" in w.value for w in app.warning)
    assert not any("conflicting pass" in w.value for w in app.warning)
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    extended = packages[-1]
    report = html[-1]
    section = report().split("Report fingerprints", 1)[1].split("</section>", 1)[0]
    digest = sha256(payload(two)).hexdigest()
    assert section.count("Saved manifest only") == 2
    assert section.index("job-1") < section.index("job-2") < section.index(digest)
    assert section.index(digest) < section.index("job-3")
    result = extended().encode()
    assert digest.encode() not in result
    restored = load_ci_continuation(state.bundle, result)
    assert restored.previous_payload == baseline
    assert restored.current_manifest.runs == [one, two, three]
    assert any("conflicting pass" in w.value for w in app.warning)
    assert not any("CI attempt history is incomplete" in w.value for w in app.warning)
    assert any(
        "Earlier gap filled · Previous · Run 9 is missing attempt 2" in item.value
        for item in app.info
    )
    assert not any("Check the missing attempt reports" in item.value for item in app.text)
    assert any("Only the previous CI input" in c.value for c in app.caption)
    _upload_resume_file(app, result)
    assert not any(c.label.startswith("Fill a missing attempt") for c in app.checkbox)
    assert not _by_label(app.checkbox, "Append a rerun").value
    assert packages[-1]().encode() == result
    _upload_resume_file(app, saved)
    assert packages[-1]().encode() == saved
    with pytest.raises(DeferredExportUnavailable):
        extended()
    with pytest.raises(DeferredExportUnavailable):
        report()
    assert record.read_bytes() == original


def test_unextendable_saved_manifest_keeps_exact_commit_evidence_read_only(guided, monkeypatch):
    app, record = guided
    original = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    state, source, *_ = ci_comparison_inputs()
    stale, first = source.runs
    first.run_id = "linux"
    retry = first.model_copy(update={"run_id": "retry", "outcomes": {"category_filter": "passed"}})
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()

    def attach(*runs):
        data = source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()
        _upload(app, "Prepared CI manifest", "baseline.json", data)
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
        assert not downloads
        return data

    data = attach(first, retry)
    assert any("distinct source" in item.value for item in app.error)
    assert not any(w.label.startswith("New rerun") for w in app.file_uploader)
    notice = "Reports linux, retry cite the same source link."
    assert any(notice in item.value for item in app.warning)
    summary, = [d.value for d in app.dataframe if "Saved test" in d.value]
    status = summary.set_index("Saved test").loc["category_filter"]
    assert status["Result"] == "Unknown" and status["Requirement"] == "AC-01"
    assert status["Attempt outcomes"] == "#1 Failed · #2 Passed"
    snapshot = app.session_state["ci_note_snapshot"]
    assert notice in snapshot.notices
    assert [item.digest for item in snapshot.inputs] == [sha256(data).hexdigest()]

    attach(first, retry, stale)
    assert app.error and "ci_note_snapshot" not in app.session_state
    assert not any("Saved test" in d.value for d in app.dataframe)
    assert not any(w.label.startswith("New rerun") for w in app.file_uploader)
    retry.source_url += "/retry"
    attach(first, retry)
    assert not app.error and not any(notice in item.value for item in app.warning)
    assert _by_label(app.file_uploader, "New rerun results").value is None
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == original


def test_add_first_rerun_from_prepared_manifest_without_recreating_original(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    bundle = ci_comparison_inputs()[0].bundle
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    _upload(app, "Initial results", "B-ci.json")
    _by_label(app.checkbox, _CONFIRM).check().run()
    original = prepared[-1]().encode()
    assert not packages
    saved = load_ci_status_manifest(original)
    first, = saved.runs
    assert first.outcomes["category_filter"] == "failed"

    app = _reopen(AppTest.from_file(str(APP_PATH), default_timeout=30).run(),
                  bundle.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    assert not any(i.label.startswith("Initial results") for i in app.file_uploader)

    def attach(payload):
        uploader = _by_label(app.file_uploader, "Prepared CI manifest")
        uploader.set_value(("baseline.json", payload, "application/json")).run()
        assert not app.exception

    for update in (
        {"criteria_sha256": "f" * 64}, {"pr_number": 22},
        {"runs": [first.model_copy(update={"head_sha": "e" * 40})]},
    ):
        attach(saved.model_copy(update=update).model_dump_json().encode())
        assert app.error
        assert not any(i.label.startswith("New rerun") for i in app.file_uploader)
    attach(original)
    retry = first.model_copy(update={
        "run_id": "retry", "source_url": "https://ci.example.org/retry",
        "outcomes": {"category_filter": "passed"},
    })
    new = saved.model_copy(update={"runs": [retry]})
    _upload(app, "New rerun results", "retry.json", new.model_dump_json().encode())
    assert not packages and not _by_label(app.checkbox, _CONFIRM).value
    assert not any(w.label.startswith("New tests") for w in app.multiselect)
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    pair, manifest = packages[-1], prepared[-1]
    comparison = load_ci_continuation(bundle, pair().encode())
    assert comparison.previous_payload == original
    assert comparison.current_payload == manifest().encode()
    assert comparison.current_manifest.expected_tests == saved.expected_tests
    assert comparison.current_manifest.runs == [first, retry]
    conflict, = [r for r in comparison.test_changes() if r.test_id == "category_filter"]
    assert conflict.current.status == "unknown" and conflict.current.run_ids == ("B", "retry")
    attach(original + b" ")
    assert not any(w.label.startswith(_CONFIRM) for w in app.checkbox)
    for callback in (pair, manifest):
        with pytest.raises(DeferredExportUnavailable):
            callback()
    assert record.read_bytes() == before


def test_prepared_manifest_can_fill_a_gap_without_a_stale_current_warning(guided, monkeypatch):
    app, record = guided
    original = record.read_bytes()
    state, source, _, _, _ = ci_comparison_inputs()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")

    def attempt(number, result):
        run = source.runs[-1].model_copy(update={
            "run_id": f"job-{number}", "outcomes": {"csv_header": result},
            "source_url": f"https://github.com/constructed/export/actions/runs/9/attempts/{number}",
        })
        return source.model_copy(update={"runs": [run]}).model_dump_json().encode()

    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    baseline = attempt(2, "passed")
    _upload(app, "Prepared CI manifest", "second.json", baseline)
    assert any("Incomplete attempt history" in w.value for w in app.warning)
    from tests.apps.test_streamlit_app import _criterion_card

    card = _criterion_card(app, "inspect_queue_AC-03")
    assert any("Baseline results only" in c.value for c in card.caption)
    assert any("Incomplete CI attempt history" in c.value for c in card.caption)
    _by_label(app.checkbox, "Fill a missing attempt").check().run()
    _upload(app, "Missing attempt results", "first.json", attempt(1, "failed"))
    assert not packages
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    comparison = load_ci_continuation(state.bundle, packages[-1]().encode())
    assert comparison.previous_payload == baseline
    assert [r.run_id for r in comparison.current_manifest.runs] == ["job-1", "job-2"]
    assert any("Earlier gap filled" in item.value for item in app.info)
    assert not any("Incomplete attempt history" in w.value for w in app.warning)
    assert any("conflicting pass" in w.value for w in app.warning)
    card = _criterion_card(app, "inspect_queue_AC-03")
    assert not any("Incomplete CI attempt history" in c.value for c in card.caption)
    assert any("Conflicting CI results" in c.value for c in card.caption)
    assert record.read_bytes() == original


@pytest.mark.parametrize("resume", [False, True])
def test_opaque_cases_use_each_open_reports_order_only_as_a_locator(guided, monkeypatch, resume):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt, prepare_junit_report

    app, record = guided
    saved = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    a, b = b'<testcase name="private/path"/>', b'<testcase name="private/next"/>'
    report = b"<testsuite>%s</testsuite>"
    first = prepare_junit_report(report % (a + b), opaque_ids=True).encode()
    retry = prepare_junit_report(
        report % (b + a.replace(b"/>", b"><failure/></testcase>")), opaque_ids=True,
    ).encode()
    one, two = parse_ci_attempt(first).outcomes
    if resume:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        manifest = ci_comparison_inputs()[1]
        manifest.runs = [manifest.runs[-1]]
        _upload(app, "Prepared CI manifest", "baseline.json", manifest.model_dump_json().encode())
        _supply_junit(app, "New rerun", 2, xml=retry)
        field = "New tests for AC-01"
    else:
        _supply_junit(app, "Initial", 1, xml=first)
        _by_label(app.checkbox, "Include a targeted").check().run()
        _supply_junit(app, "Rerun", 2, xml=retry)
        field = "Tests for AC-01"
    table, = [d.value.set_index("Test") for d in app.dataframe if "XML case" in d.value]
    location = "Rerun #2" if resume else "Initial #1 · Rerun #2"
    assert table.loc[one, "XML case"] == location
    assert table.loc[two, "XML case"] == ("Rerun #1" if resume else "Initial #2 · Rerun #1")
    assert table.loc[one, "Rerun"] == "Failed"
    links = _by_label(app.multiselect, field)
    assert not links.value and f"{location} · {one}" in links.options
    assert not any(t.label.startswith("Suggest requirements") for t in app.toggle)
    assert not any(s.label.startswith("Destination requirement") for s in app.selectbox)
    links.set_value([one]).run()
    assert not app.exception and not downloads
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    assert any("Map every" in e.value for e in app.error)
    _by_label(app.multiselect, field.replace("AC-01", "AC-02")).set_value([two]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    data = downloads[-1]().encode()
    assert b"private" not in data and b"Rerun #" not in data
    result = load_ci_status_manifest(data)
    assert one in result.expected_tests["AC-01"] and two not in result.expected_tests["AC-01"]
    assert result.runs[-1].outcomes[one] == "failed"
    assert record.read_bytes() == saved


@pytest.mark.parametrize("zipped", [False, True])
def test_prepare_opaque_junit_in_memory_binds_original_and_requires_new_confirmation(
    guided, monkeypatch, zipped,
):
    from scopeproof_core.importers.ci_artifact import JUnitPreparationFingerprints
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt, prepare_junit_report
    from scopeproof_core.reviews.ci_report_check import check_ci_report

    app, record = guided
    before = record.read_bytes()
    manifest = _capture_downloads(monkeypatch, "Download prepared manifest")
    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    xml = (
        b'<testsuite name="private/path"><testcase name="private/item">'
        b'<failure>private text</failure></testcase></testsuite>'
    )
    report = prepare_junit_report(xml, opaque_ids=True).encode()
    test, = parse_ci_attempt(report).outcomes
    original_hash = sha256(xml).hexdigest()
    if zipped:
        _zip_report(app, "Initial", {"a.xml": xml, "b.xml": xml})
        _by_label(app.selectbox, "Initial report in ZIP").select("a.xml").run()
    else:
        _upload(app, "Initial results", "original.xml", xml)
    assert any("redacted" in e.value for e in app.error)

    def receipts():
        return [c.value for c in app.code if '"original_xml_sha256"' in c.value]

    option = "Prepare opaque IDs for initial"
    assert not _by_label(app.checkbox, option).value and not receipts()
    _by_label(app.checkbox, option).check().run()
    assert not app.exception
    receipt, = receipts()
    assert "private" not in receipt and "a.xml" not in receipt and test not in receipt
    supplied = _by_label(app.file_uploader, "Initial results").value.getvalue()
    assert JUnitPreparationFingerprints.from_receipt(receipt.encode()) == (
        JUnitPreparationFingerprints(
            archive_sha256=sha256(supplied).hexdigest() if zipped else None,
            original_xml_sha256=original_hash, report_sha256=sha256(report).hexdigest(),
            opaque_ids=True,
        )
    )
    assert f"Original XML SHA-256 · {original_hash}" in [t.value for t in app.text]
    assert f"Prepared XML SHA-256 · {sha256(report).hexdigest()}" in [t.value for t in app.text]
    if zipped:
        _by_label(app.text_input, "Initial expected ZIP").set_value("1" * 64).run()
        assert any("does not match" in e.value for e in app.error)
        assert not any(w.label.startswith("Tests for ") for w in app.multiselect)
        assert not receipts() and _by_label(app.checkbox, option).value
        _by_label(app.text_input, "Initial expected ZIP").set_value(
            sha256(supplied).hexdigest(),
        ).run()
        assert receipts() == [receipt]
    assert not _by_label(app.text_input, "Initial tested commit").value
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    _by_label(app.text_input, "Initial run ID").set_value("77")
    _by_label(app.number_input, "Initial attempt number").set_value(1)
    _by_label(app.text_input, "Initial tested commit").set_value(
        ci_comparison_inputs()[0].review.head_sha,
    )
    _by_label(app.text_input, "Initial HTTPS").set_value("https://ci.example.org/77")
    _by_label(app.multiselect, "Tests for AC-01").set_value([test]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value and not manifest
    assert _source_preview(app).loc["77/attempts/1", "Report SHA-256"] == sha256(report).hexdigest()
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = manifest[-1], snapshots[-1]
    assert "private" not in old[0]() + old[1]()
    assert original_hash not in old[0]() + old[1]()
    assert "--check-junit-wording" not in old[1]() and "AC-01 #1" in old[1]()
    saved = load_ci_status_manifest(old[0]().encode())
    assert saved.runs[0].outcomes == {test: "failed"}
    replay = check_ci_report(
        ci_comparison_inputs()[0].bundle, saved, "77/attempts/1", supplied,
        member="a.xml" if zipped else None, preparation_receipt=receipt.encode(),
    )
    assert replay.matches and replay.rebuilt_opaque
    if zipped:
        _by_label(app.selectbox, "Initial report in ZIP").select("b.xml").run()
    else:
        _upload(app, "Initial results", "original.xml", xml.replace(b"private text", b"new text"))
    assert not _by_label(app.checkbox, option).value and not receipts()
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    for callback in old:
        with pytest.raises(DeferredExportUnavailable):
            callback()
    _by_label(app.checkbox, option).check().run()
    assert not _by_label(app.text_input, "Initial tested commit").value
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    assert before == record.read_bytes()


@pytest.mark.parametrize("mode", ["draft", "reuse", "resume"])
def test_assigned_name_caution_tracks_live_links_without_changing_confirmation(
    guided, monkeypatch, mode,
):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt

    app, record = guided
    original = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    xml = b'<testsuite name="s"><testcase name="without_category_filter"/></testsuite>'
    cases = parse_ci_attempt(xml)
    test, = cases.outcomes
    saved = ci_comparison_inputs()[1]
    saved.runs = [saved.runs[-1]]
    saved.expected_tests = {"AC-01": [test]}
    saved.runs[0].outcomes = cases.outcomes
    payload = saved.model_dump_json().encode()
    if mode == "resume":
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        _upload(app, "Prepared CI manifest", "baseline.json", payload)
        _supply_junit(app, "New rerun", 2, xml=xml)
    else:
        _supply_junit(app, "Initial", 1, xml=xml)
        if mode == "reuse":
            _by_label(app.checkbox, "Reuse mappings").check().run()
            _upload(app, "Previous mappings", "previous.json", payload)
        else:
            _by_label(app.multiselect, "Tests for AC-01").set_value([test]).run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Wording to check" in d.value]
    assert table["Linked test"].item() == test
    assert table["Requirement"].item() == "AC-01"
    assert table["Shared words"].item() == "category, filter"
    assert "negation" in table["Wording to check"].item()
    assert table["Confirmed wording"].item() == ci_comparison_inputs()[0].bundle.criteria[0].text
    assert not any(c.value for c in app.checkbox if c.label.startswith(_CONFIRM))
    assert not downloads
    if mode != "resume":
        assert _by_label(app.multiselect, "Tests for AC-01").value == [test]
        _by_label(app.checkbox, _CONFIRM).check().run()
        download = downloads[-1]
        assert load_ci_status_manifest(download().encode()).expected_tests == {"AC-01": [test]}
        assert "Check JUnit wording for AC-01" in app.session_state["ci_note_snapshot"].advisory
        _by_label(app.multiselect, "Tests for AC-01").set_value([]).run()
        assert "ci_note_snapshot" not in app.session_state
        assert not any("Wording to check" in d.value for d in app.dataframe)
        with pytest.raises(DeferredExportUnavailable):
            download()
    assert record.read_bytes() == original


def test_inspect_linked_test_on_rerun_without_adding_any_assignments(tmp_path, monkeypatch):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.ci_preparation import SuppliedAttempt, prepare_ci_inputs
    from scopeproof_core.reviews.ci_status import CIStatusRunReference
    from tests.reviews.test_junit_suggestions import declaration_review

    state = declaration_review(script="test.skip('category filter', handler)")
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    xml = b'<testsuite><testcase name="category filter"/></testsuite>'
    test, = parse_ci_attempt(xml).outcomes
    attempt = SuppliedAttempt(
        payload=xml, attempt_number=1,
        reference=CIStatusRunReference(
            run_id="77", source_url="https://ci.example.org/1", head_sha=state.review.head_sha,
        ),
    )
    saved = prepare_ci_inputs(state.bundle, attempt, None, expected_tests={"AC-01": [test]})
    _upload(app, "Prepared CI manifest", "baseline.json", saved.combined)
    _supply_junit(app, "New rerun", 2, xml=xml)
    _by_label(app.text_input, "New rerun tested commit").set_value(state.review.head_sha).run()
    chooser = _by_label(app.selectbox, "Inspect linked test declarations")
    assert chooser.options == [test] and chooser.value is None
    chooser.select(test).run()
    assert not app.exception
    assert any("Linked to AC-01" in c.value for c in app.text)
    assert any("test.skip" in w.value and "original report" in w.value for w in app.warning)
    assert not any(c.value for c in app.checkbox if c.label.startswith(_CONFIRM))
    assert not any(m.label.startswith("New tests for") for m in app.multiselect)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


@pytest.mark.parametrize("revoke", [False, True])
def test_confirmed_junit_trace_preserves_original_name_evidence_without_retaining_xml(
    tmp_path, monkeypatch, revoke,
):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from tests.apps.test_decision_overview import _final_acceptance_panel_text
    from tests.reviews.test_junit_suggestions import declaration_review
    from tests.saved_comparison_fixture import _with_recorded_acceptance

    state = _with_recorded_acceptance(declaration_review(), accepted=revoke)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    xml = (
        b'<testsuite><testcase name="test category filter" file="private-path"/>'
        b'<testcase name="test_category_filter[guest]"><failure/></testcase>'
        b'<testcase name="Without. category filter"/>'
        b'<testcase name="category filter != 10" file="private-path"/></testsuite>'
    )
    parsed = parse_ci_attempt(xml)
    alias, guest, negative, signed = parsed.outcomes
    _supply_junit(app, "Initial", 1, xml=xml)
    _by_label(app.text_input, "Initial tested commit").set_value(state.review.head_sha).run()
    _by_label(app.multiselect, "Tests for AC-01").set_value([alias, guest, negative, signed]).run()
    preview, = [d.value for d in app.dataframe if "Mapped test" in d.value]
    rows = preview.set_index("Mapped test")
    assert rows.loc[alias, "Static source match"] == "No cited declaration"
    assert "Check parameter" in rows.loc[guest, "Source checks"]
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    toggle = _by_label(app.toggle, "Inspect AC-01 CI attempts")
    toggle.set_value(True).run()
    picker = _by_label(app.selectbox, "Inspect saved test declarations")
    assert picker.options == [guest]
    queue = [d.value for d in app.dataframe if "Mapped test" in d.value and "Input" in d.value]
    assert queue and all(
        rows.set_index("Mapped test").loc[guest, "Static source match"] ==
        "Function only · 2 locations" for rows in queue
    )
    toggle = _by_label(app.toggle, "Inspect AC-01 CI attempts")
    toggle.set_value(False).run()
    app.button(key="add_final_acceptance_note").click().run()
    table, = [d.value for d in app.dataframe if "Cited test" in d.value]
    rows = table.set_index("Cited test")
    assert rows.loc[guest, "Static source match"] == "Function only · 2 locations"
    assert rows.loc[alias, "Static source match"] == "No cited declaration"
    assert rows.loc[guest, "Cited for"] == "AC-01"
    assert "negation" in rows.loc[negative, "Mapping caution"]
    assert "numeric exclusions" in rows.loc[signed, "Mapping caution"]
    assert "Title signs · !=" in rows.loc[signed, "Mapping caution"]
    assert rows.loc[guest, "Mapping caution"] == ""
    assert "Check parameter" in rows.loc[guest, "Source checks"]
    draft = "Check the parameter separately.\nDo not carry forward."
    app.text_area(key="final_acceptance_note").set_value(draft)
    for test in (guest, negative, alias, signed):
        _by_label(app.selectbox, "Trace a test in this draft").select(test)
        app.button(key="keep_acceptance_draft").click().run()
        assert not app.exception and app.text_area(key="final_acceptance_note").value == draft
        panel = "\n".join(_final_acceptance_panel_text(app))
        assert f"Last submitted test · {test}" in panel
        assert ("Python function name only" in panel) == (test == guest)
        assert ("tests/test_admin.py · line" in panel) == (test == guest)
        assert ("No cited declaration matched" in panel) == (test != guest)
        trace, = [d.value for d in app.dataframe if "Traced requirement" in d.value]
        assert trace["Traced requirement"].tolist() == ["AC-01"]
        for column in ("Mapping caution", "Static source match", "Cited for", "Source checks"):
            assert trace[column].item() == rows.loc[test, column]
        assert ("negation" in trace["Mapping caution"].item()) == (test == negative)
        assert "Saved JUnit labels" not in panel
        snapshot = repr(app.session_state["ci_note_snapshot"])
        assert all(value not in snapshot for value in (
            "private-path", "hidden_admin_marker", "test category filter", "<testcase",
            "category filter != 10",
            *parsed.junit_name_sha256.values(),
        ))
    assert record.read_bytes() == before and app.session_state["review_state"] == state


def test_long_confirmed_conditions_remain_readable_before_and_after_manual_mapping(
    tmp_path, monkeypatch,
):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.lifecycle import new_review_state

    text = (
        "The CSV export action in the detailed report should preserve each filter the "
        "reviewer selected and keep the requested column order when a saved view is reopened. "
        "The final confirmation flag must be true."
    )
    other = "Exclude suspended accounts from this report. " * 5
    snapshot = load_demo_snapshot()
    snapshot.head_sha = ci_comparison_inputs()[0].review.head_sha
    state = new_review_state(build_review(snapshot, {
        "source_text": text + "\n" + other.strip(),
        "criteria": [{"criterion_id": "AC-01", "text": text},
                     {"criterion_id": "AC-02", "text": other.strip()}],
    }))
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    xml = (
        b'<testsuite><testcase name="test_csv_export[true]"/>'
        b'<testcase name="test_csv_export[false]"/><testcase name="test_csv_export_view"/>'
        b'</testsuite>'
    )
    good, negative, view = parse_ci_attempt(xml).outcomes
    _supply_junit(app, "Initial", 1, xml=xml)
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    rows, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    rows = rows.set_index("Test to assign")
    assert rows.loc[negative, "Suggested requirement"] == "No suggestion"
    assert "true / false" in rows.loc[negative, "Why"]
    assert rows.loc[[good, view], "Suggested requirement"].tolist() == ["AC-01", "AC-01"]
    assert len(rows.loc[good, "Confirmed wording"]) == 160

    def inspect(prefix):
        section = _by_label(app.expander, prefix)
        assert [t.value for t in section.get("text")] == [f"AC-01 · {text}"]
        assert not any(c.value for c in app.checkbox if c.label.startswith(_CONFIRM))
        assert app.session_state["review_state"] == state and record.read_bytes() == before

    inspect("Full wording for suggested or competing requirements")
    _by_label(app.selectbox, "Destination requirement").select("AC-02").run()
    assert not app.exception
    destination = f"Check against AC-02 · {other.strip()}"
    assert [t.value for t in app.text].count(destination) == 1
    pending, = [f.value for f in app.dataframe if "Check before assigning" in f.value]
    assert pending["Destination"].tolist() == ["AC-02"] * 3
    assert not _by_label(app.multiselect, "Tests for AC-02").value
    _by_label(app.selectbox, "Destination requirement").select("AC-01").run()
    assert destination not in [t.value for t in app.text]
    assert [t.value for t in app.text].count(f"Check against AC-01 · {text}") == 1
    pending, = [f.value for f in app.dataframe if "Check before assigning" in f.value]
    assert pending["Check before assigning"].tolist() == [negative]
    assert "true / false" in pending["Mapping caution"].item()
    pick = _by_label(app.multiselect, "Tests for AC-01")
    assert not pick.value
    pick.set_value([negative, good, view]).run()
    assert not app.exception
    assert _by_label(app.multiselect, "Tests for AC-01").value == [negative, good, view]
    table, = [d.value for d in app.dataframe if "Wording to check" in d.value]
    assert "true / false" in table["Wording to check"].item()
    inspect("Full wording for links to check")


def test_ambiguous_bracketed_words_stay_manual_before_and_after_a_link(guided):
    app, record = guided
    original = record.read_bytes()
    _supply_junit(app, "Initial", 1, '<testcase name="batch[role][category_filter]"/>')
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    row, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert row["Suggested requirement"].item() == "No suggestion"
    assert "Bracketed inputs" in row["Why"].item()
    pick = _by_label(app.multiselect, "Tests for AC-01")
    assert not pick.value
    pick.set_value([pick.options[0]]).run()
    table, = [d.value for d in app.dataframe if "Wording to check" in d.value]
    assert "Bracketed inputs" in table["Wording to check"].item()
    assert not _by_label(app.checkbox, _CONFIRM).value and not app.exception
    assert record.read_bytes() == original


def test_sentence_before_a_junit_title_is_checked_before_and_after_linking(guided):
    app, record = guided
    original = record.read_bytes()
    _supply_junit(app, "Initial", 1, '<testcase name="Without. category filter"/>')
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    row, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert row["Suggested requirement"].item() == "No suggestion"
    assert "negation" in row["Why"].item()
    pick = _by_label(app.multiselect, "Tests for AC-01")
    assert not pick.value
    pick.set_value([pick.options[0]]).run()
    table, = [d.value for d in app.dataframe if "Wording to check" in d.value]
    assert "negation" in table["Wording to check"].item()
    assert not any(c.value for c in app.checkbox if c.label.startswith(_CONFIRM))
    assert record.read_bytes() == original


@pytest.mark.parametrize("resume", [False, True])
def test_pick_one_case_from_single_destination_suggestions(guided, monkeypatch, resume):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    _, header, _, extra = _offer_links(app, resume=resume)
    _by_label(app.selectbox, "Filter by suggestion").select("AC-03").run()
    picker = _by_label(app.multiselect, "Choose suggested links")
    assert not picker.value and len(picker.options) == 2
    picker.set_value([header]).run()
    preview, = [d.value for d in app.dataframe if "Chosen test" in d.value]
    assert preview["Chosen test"].tolist() == [header]
    assert preview["Draft requirement"].tolist() == ["AC-03"]
    _by_label(app.button, "Apply 1 chosen link").click().run()
    field = "New tests for " if resume else "Tests for "
    assert _by_label(app.multiselect, field + "AC-03").value == [header]
    assert extra not in _by_label(app.multiselect, field + "AC-03").value
    assert not downloads and not any(c.value for c in app.checkbox if c.label.startswith(_CONFIRM))
    assert record.read_bytes() == before


def test_bulk_override_exposes_every_link_without_a_matching_suggestion(guided):
    app, record = guided
    before = record.read_bytes()
    category, header, other, extra = _offer_links(app)
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    review, = [d.value for d in app.dataframe if "Check before assigning" in d.value]
    assert review["Check before assigning"].tolist() == [category, other]
    assert review["Name suggestion"].tolist() == ["AC-01", "No suggestion"]
    assert review["Destination"].tolist() == ["AC-03", "AC-03"]
    assert not _by_label(app.multiselect, "Tests for AC-03").value
    _by_label(app.selectbox, "Filter by suggestion").select("AC-03").run()
    assert not any("Check before assigning" in d.value for d in app.dataframe)
    assert not any(b.label.startswith("Assign ") for b in app.button)
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    assert not any("Check before assigning" in d.value for d in app.dataframe)
    _by_label(app.button, "Assign 2 shown to AC-03").click().run()
    assert _by_label(app.multiselect, "Tests for AC-03").value == [header, extra]
    assert record.read_bytes() == before


def _bounded_upload_panel(requirement="Upload invoice files ≤ 10 MB"):
    from apps.web.ci_preparation import render_ci_preparation
    from tests.ci_comparison_fixture import ci_comparison_inputs

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = requirement
    render_ci_preparation(
        bundle, widget_suffix="bounds", prepare_download=lambda x: x, review_saved=True,
    )


def test_rate_scope_conflict_stays_visible_after_a_reviewer_links_the_case():
    requirement = "Process batch uploads max 30 requests per minute per account"
    app = AppTest.from_function(_bounded_upload_panel, args=(requirement,)).run()
    _supply_junit(
        app, "Initial", 1,
        '<testcase name="process_batch_uploads_max_30_requests_per_min_per_user"/>',
    )
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    row, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert row["Suggested requirement"].item() == "No suggestion"
    assert "rate scopes" in row["Why"].item()
    _by_label(app.selectbox, "Destination requirement").select("AC-01").run()
    pending, = [f.value for f in app.dataframe if "Check before assigning" in f.value]
    assert "rate scopes" in pending["Mapping caution"].item()
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    _by_label(app.button, "Assign 1 shown to AC-01").click().run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Wording to check" in d.value]
    assert "rate scopes" in table["Wording to check"].item()


@pytest.mark.parametrize("limit", ["&gt; 10", "&lt;= 10.5", "== 20"])
def test_uploaded_numeric_operator_blocks_suggestion_and_flags_manual_link(limit):
    app = AppTest.from_function(_bounded_upload_panel).run()
    _supply_junit(app, "Initial", 1, f'<testcase name="Upload files {limit} MB"/>')
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    row, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert row["Suggested requirement"].item() == "No suggestion"
    assert "numeric limits" in row["Why"].item()
    conflict, = [d.value for d in app.dataframe if "Conflicting requirement" in d.value]
    assert conflict["Conflicting requirement"].item() == "AC-01"
    symbol = {"&gt; 10": ">", "&lt;= 10.5": "<=", "== 20": "=="}[limit]
    assert conflict["Title signs"].item() == symbol
    pick = _by_label(app.multiselect, "Tests for AC-01")
    assert not pick.value
    _by_label(app.selectbox, "Destination requirement").select("AC-01").run()
    pending, = [f.value for f in app.dataframe if "Check before assigning" in f.value]
    assert "numeric limits" in pending["Mapping caution"].item()
    assert pending["Mapping caution"].item().endswith("Title signs · " + symbol)
    assert pending["Static source match"].item() == "No cited declaration"
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    _by_label(app.button, "Assign 1 shown to AC-01").click().run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Wording to check" in d.value]
    assert "numeric limits" in table["Wording to check"].item()
    preview, = [d.value for d in app.dataframe if "Mapped test" in d.value]
    positions = preview.set_index("Requirement")["Mapping position"]
    assert positions.loc["AC-01"] == "AC-01 #1" and not positions.drop("AC-01").any()
    cautions = preview.set_index("Requirement")["Mapping caution"]
    assert cautions.loc["AC-01"] == pending["Mapping caution"].item()
    assert not cautions.drop("AC-01").any()
    assert not _by_label(app.checkbox, _CONFIRM).value


def test_opposite_transfer_stays_unselected_and_visible_on_reviewer_override():
    app = AppTest.from_function(_bounded_upload_panel).run()
    _supply_junit(app, "Initial", 1, '<testcase name="Download invoice files &lt;= 10 MB"/>')
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    row, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
    assert row["Suggested requirement"].item() == "No suggestion"
    assert "upload / download" in row["Why"].item()
    assert _by_label(app.selectbox, "Destination requirement").value is None
    _by_label(app.selectbox, "Destination requirement").select("AC-01").run()
    pending, = [d.value for d in app.dataframe if "Check before assigning" in d.value]
    assert "upload / download" in pending["Mapping caution"].item()
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    _by_label(app.button, "Assign 1 shown to AC-01").click().run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Wording to check" in d.value]
    assert "upload / download" in table["Wording to check"].item()
    assert not _by_label(app.checkbox, _CONFIRM).value


def test_attempt_rows_distinguish_other_citations_and_unchecked_names():
    from apps.web.ci_source import SourceMatch, attempt_source_columns

    sources = {"case": SourceMatch("Exact title", 1, ("AC-02",), ("Check test markers",))}
    row = attempt_source_columns(sources, "case", "AC-01")
    assert row["Cited for"] == "AC-02"
    assert row["Source checks"] == "Only cited elsewhere · Check test markers"
    assert attempt_source_columns(sources, "case", "AC-02")["Source checks"] == "Check test markers"
    assert attempt_source_columns(sources, "other", "AC-01")["Static source match"] == (
        "Name not checked"
    )
    assert not attempt_source_columns(sources, None, "AC-01")["Static source match"]
    assert not attempt_source_columns({}, "case", "AC-01")
    shared = {"case": SourceMatch(
        "Exact title", 1, ("AC-01", "AC-02"), (), (("AC-01", "Check negation"),),
    )}
    assert attempt_source_columns(shared, "case", "AC-01")["Mapping caution"] == "Check negation"
    assert not attempt_source_columns(shared, "case", "AC-02")["Mapping caution"]


@pytest.mark.parametrize("resume", [False, True])
def test_one_filtered_suggestion_can_enter_a_draft_but_never_overrides_a_changed_selection(
    guided, monkeypatch, resume,
):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    category, header, other, extra = _offer_links(app, resume=resume)
    assert not any(b.label.startswith("Add suggested link") for b in app.button)
    _by_label(app.text_input, "Filter unmapped").set_value("other").run()
    assert not any(b.label.startswith("Add suggested link") for b in app.button)
    _by_label(app.text_input, "Filter unmapped").set_value("csv_header").run()
    stale = _by_label(app.button, "Add suggested link to AC-03")
    _by_label(app.selectbox, "Destination requirement").select("AC-02")
    stale.click().run()
    assert not app.exception
    assert not any(b.label.startswith("Add suggested link") for b in app.button)
    field = "New tests for " if resume else "Tests for "
    assert not _by_label(app.multiselect, field + "AC-03").value
    assert not _by_label(app.multiselect, field + "AC-02").value
    _by_label(app.selectbox, "Destination requirement").set_value(None).run()
    _by_label(app.button, "Add suggested link to AC-03").click().run()
    assert not app.exception
    assert _by_label(app.multiselect, field + "AC-03").value == [header]
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    _by_label(app.multiselect, field + "AC-01").set_value([category, other])
    _by_label(app.multiselect, field + "AC-03").set_value([header, extra]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert not downloads and record.read_bytes() == before


def _unassigned_rows(app):
    table, = [d.value for d in app.dataframe if "Test to assign" in d.value]
    return table.set_index("Test to assign")


@pytest.mark.parametrize("resume", [False, True])
def test_focus_unassigned_results_is_independent_of_suggestions_and_blocks_stale_clicks(
    guided, resume,
):
    app, record = guided
    before = record.read_bytes()
    category, header, _, extra = _offer_links(app, resume=resume)
    original = _unassigned_rows(app)
    control = "Filter by reported outcome"
    field = "New tests for " if resume else "Tests for "
    assert _by_label(app.selectbox, control).value is None
    assert "Open reports" not in original
    _by_label(app.multiselect, "Choose suggested links").set_value([category, header]).run()
    _by_label(app.selectbox, control).select("Failed")
    _by_label(app.button, "Apply 2 chosen links").click().run()
    assert not app.exception
    assert not _by_label(app.multiselect, field + "AC-01").value
    assert not _by_label(app.multiselect, field + "AC-03").value
    visible = _unassigned_rows(app)
    assert visible.index.tolist() == [header]
    label = "Rerun" if resume else "Initial"
    assert visible.loc[header, "Open reports"] == f"{label} · Failed"
    assert visible[original.columns].equals(original.loc[[header]])
    _by_label(app.selectbox, control).select("Explicitly skipped").run()
    assert _unassigned_rows(app).index.tolist() == [extra]
    _by_label(app.text_input, "Filter unmapped").set_value("other").run()
    assert not any("Test to assign" in d.value for d in app.dataframe)
    assert not any(b.label.startswith("Add suggested link") for b in app.button)
    _by_label(app.text_input, "Filter unmapped").set_value("").run()
    _by_label(app.button, "Add suggested link to AC-03").click().run()
    assert _by_label(app.multiselect, field + "AC-03").value == [extra]
    assert not any(box.label.startswith(_CONFIRM) for box in app.checkbox)
    assert record.read_bytes() == before


def test_focus_uses_all_open_reports_and_distinguishes_skips_from_absence(guided):
    app, record = guided
    before = record.read_bytes()
    _supply_junit(
        app, "Initial", 1, '<testcase name="category_filter"/><testcase name="csv_header">'
        '<failure/></testcase><testcase name="skipped"><skipped/></testcase>',
    )
    _by_label(app.checkbox, "Include a targeted").check().run()
    _supply_junit(
        app, "Rerun", 2, '<testcase name="csv_header"/><testcase name="skipped"><skipped/>'
        '</testcase><testcase name="other"><failure/></testcase>',
    )
    control = "Filter by reported outcome"
    _by_label(app.selectbox, control).select("Pass and failure").run()
    rows = _unassigned_rows(app)
    assert rows["Open reports"].tolist() == ["Initial · Failed | Rerun · Passed"]
    assert "csv_header" in rows.index[0] and "Suggested requirement" not in rows
    _by_label(app.selectbox, control).select("No result in a report").run()
    assert _unassigned_rows(app)["Open reports"].tolist() == [
        "Initial · Passed | Rerun · No result", "Initial · No result | Rerun · Failed",
    ]
    _by_label(app.selectbox, control).select("Failed").run()
    assert len(_unassigned_rows(app)) == 2
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    _by_label(app.selectbox, "Filter by suggestion").select("AC-03").run()
    assert _unassigned_rows(app).index.tolist() == rows.index.tolist()
    assert not _by_label(app.multiselect, "Tests for AC-03").value
    assert not app.exception and record.read_bytes() == before


@pytest.mark.parametrize("resume", [False, True])
def test_suggestions_focus_on_unlinked_requirements_without_counting_results(guided, resume):
    app, record = guided
    before = record.read_bytes()
    category, header, other, extra = _offer_links(app, resume=resume)
    fields = "New tests for " if resume else "Tests for "

    def table():
        rows, = [d.value for d in app.dataframe if "Suggested requirement" in d.value]
        return rows.set_index("Test to assign")

    assert table().loc[category, "Already linked"] == ("1" if resume else "0")
    assert table().loc[other, "Already linked"] == ""
    _by_label(app.multiselect, fields + "AC-01").set_value([other]).run()
    assert table().loc[category, "Already linked"] == ("2" if resume else "1")
    assert any("No linked tests · AC-02, AC-03" in c.value for c in app.caption)
    _by_label(app.selectbox, "Filter by suggestion").select("Requirements without links").run()
    assert table().index.tolist() == [header, extra]
    assert table()["Already linked"].tolist() == ["0", "0"]
    _by_label(app.multiselect, "Choose suggested links").set_value([header]).run()
    _by_label(app.button, "Apply 1 chosen link").click().run()
    assert table().loc[extra, "Already linked"] == "1"
    assert any("No remaining suggestions for AC-02" in c.value for c in app.caption)
    assert not any("Requirements without links" in option for option in
                   _by_label(app.selectbox, "Filter by suggestion").options)
    assert _by_label(app.multiselect, fields + "AC-01").value == [other]
    assert _by_label(app.multiselect, fields + "AC-03").value == [header]
    assert not app.exception
    assert not any(c.value for c in app.checkbox if c.label.startswith(_CONFIRM))
    assert record.read_bytes() == before


def test_same_submission_cannot_apply_a_batch_after_narrowing_to_unlinked_requirements(guided):
    app, record = guided
    before = record.read_bytes()
    category, header, _, _ = _offer_links(app, resume=True)
    _by_label(app.multiselect, "Choose suggested links").set_value([category, header]).run()
    _by_label(app.selectbox, "Filter by suggestion").select("Requirements without links")
    _by_label(app.button, "Apply 2 chosen links").click().run()
    assert not app.exception
    assert not _by_label(app.multiselect, "New tests for AC-01").value
    assert not _by_label(app.multiselect, "New tests for AC-03").value
    assert record.read_bytes() == before


def test_wrong_requirement_citation_is_visible_before_assigning_a_suggestion(tmp_path, monkeypatch):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_related_source import changed

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "d" * 40
    snapshot.files = [changed(
        "ui/export.spec.ts", "test.skip('category filter', hidden_admin_marker)",
        "test('module details', hidden_admin_marker)",
    )]
    criteria = [
        {"criterion_id": "AC-01", "text": "Check category filter with catalog_entry"},
        {"criterion_id": "AC-02", "text": "Track hidden_admin_marker"},
    ]
    state = new_review_state(build_review(snapshot, {
        "source_text": "\n".join(c["text"] for c in criteria), "criteria": criteria,
    }))
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    _supply_junit(
        app, "Initial", 1, '<testcase name="category filter"/><testcase name="module details"/>',
    )
    _by_label(app.text_input, "Initial tested commit").set_value(state.review.head_sha).run()
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    table, = [f.value for f in app.dataframe if "Suggested requirement" in f.value]
    assert table["Cited for"].tolist() == ["AC-02", "AC-02"]
    assert table["Suggested requirement"].tolist() == ["AC-01", "No suggestion"]
    assert table["Source checks"].tolist() == ["Only cited elsewhere · Check test markers", ""]
    test = table["Test to assign"].iloc[0]
    _by_label(app.multiselect, "Choose suggested links").set_value([test]).run()
    preview, = [f.value for f in app.dataframe if "Chosen test" in f.value]
    assert preview["Chosen test"].tolist() == [test]
    assert preview["Draft requirement"].item() == "AC-01"
    assert preview["Cited for"].item() == "AC-02"
    assert preview["Source checks"].item() == "Only cited elsewhere · Check test markers"
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    assert not any(widget.value for widget in app.checkbox if widget.label.startswith(_CONFIRM))
    assert record.read_bytes() == original
    _by_label(app.selectbox, "Filter by static source").select("Only cited elsewhere").run()
    row, = [f.value for f in app.dataframe if "Suggested requirement" in f.value]
    assert row["Test to assign"].tolist() == [test]
    assert not any("Chosen test" in f.value for f in app.dataframe)
    pending, = [f.value for f in app.dataframe if "Check before assigning" in f.value]
    assert pending["Check before assigning"].item() == test
    assert pending["Destination"].item() == pending["Name suggestion"].item() == "AC-01"
    assert pending["Source checks"].item() == "Only cited elsewhere · Check test markers"
    assert not any("without a matching suggestion" in w.value for w in app.warning)
    assert _by_label(app.button, "Add suggested link to AC-01")
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    _by_label(app.selectbox, "Destination requirement").select("AC-02").run()
    pending, = [f.value for f in app.dataframe if "Check before assigning" in f.value]
    assert pending["Destination"].item() == pending["Cited for"].item() == "AC-02"
    assert pending["Source checks"].item() == "Check test markers"
    assert pending["Name suggestion"].item() == "AC-01"
    assert not _by_label(app.multiselect, "Tests for AC-02").value
    _by_label(app.button, "Assign 1 shown to AC-02").click().run()
    assert not app.exception and not _by_label(app.multiselect, "Tests for AC-01").value
    assert _by_label(app.multiselect, "Tests for AC-02").value == [test]
    assert record.read_bytes() == original


@pytest.mark.parametrize("repeated", [True, False])
def test_repeated_saved_test_names_with_opposed_limits_cannot_teach_a_link(guided, repeated):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt

    app, record = guided
    before = record.read_bytes()
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    saved = ci_comparison_inputs()[1]
    saved.runs = [saved.runs[-1]]
    pairs = (
        '<testcase name="test_bulk_import_guest &gt;10 MB"/>'
        '<testcase name="test_bulk_import_staff &lt;=10 MB"/>'
    )
    if not repeated:
        pairs = (
            '<testcase name="test_bulk_import_guest_max_10"/>'
            '<testcase name="test_bulk_import_staff_max_20"/>'
        )
    attempt = parse_ci_attempt(f'<testsuite name="s">{pairs}</testsuite>'.encode())
    saved.expected_tests = {"AC-02": sorted(attempt.outcomes)}
    saved.runs[0].outcomes = attempt.outcomes
    _upload(app, "Prepared CI manifest", "baseline.json", saved.model_dump_json().encode())
    current = pairs + '<testcase name="test_bulk_import_admin"/>' if repeated else (
        '<testcase name="test_bulk_import &lt;=10"/>'
    )
    _supply_junit(app, "New rerun", 2, current)
    _by_label(app.toggle, "Suggest requirements").set_value(True).run()
    _by_label(app.toggle, "Use saved JUnit mappings as examples").set_value(True).run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Shared words" in d.value]
    assert table["Suggested requirement"].item() == "No suggestion"
    assert "numeric limits" in table["Why"].item()
    rows, = [d.value for d in app.dataframe if "Saved example to inspect" in d.value]
    assert rows["Test without suggestion"].tolist() == [table["Test to assign"].item()] * 2
    assert rows["Saved example to inspect"].tolist() == sorted(attempt.outcomes)
    assert rows["Saved requirement"].tolist() == ["AC-02", "AC-02"]
    signs = [">", "<="] if repeated else ["Saved label only"] * 2
    assert rows["Saved case signs"].tolist() == signs
    assert rows["New case signs"].tolist() == ["None detected" if repeated else "<="] * 2
    expected = ci_comparison_inputs()[0].bundle.criteria[1].text
    assert rows["Confirmed wording"].tolist() == [expected, expected]
    assert not any("outcome" in c.lower() for c in rows.columns)
    _by_label(app.text_input, "Filter unmapped").set_value("unrelated").run()
    assert not any("Saved example to inspect" in d.value for d in app.dataframe)
    _by_label(app.text_input, "Filter unmapped").set_value("").run()
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert not any("Saved example to inspect" in d.value for d in app.dataframe)
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not _by_label(app.multiselect, "New tests for AC-02").value
    assert not any(widget.label.startswith(_CONFIRM) for widget in app.checkbox)
    assert record.read_bytes() == before


@pytest.mark.parametrize(("compare", "unmatched"), [(False, False), (True, False), (True, True)])
def test_zip_attribution_warnings_travel_only_in_the_matching_html_handoff(
    guided, monkeypatch, compare, unmatched,
):
    from tests.github.test_actions_discovery import _inspect_artifacts
    from tests.reviews.test_ci_preparation import _actions_job

    app, record = guided
    before = record.read_bytes()
    output = _capture_downloads(
        monkeypatch, "Download CI comparison" if compare else "Download CI snapshot",
    )
    manifests = _capture_downloads(monkeypatch, "Download prepared manifest")
    initial = _actions_job(1, 41, "passed")
    _zip_report(app, "Initial", {"local/report.json": initial.payload})
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = sha256(raw).hexdigest()
    review = ci_comparison_inputs()[0].review
    inspected = _inspect_artifacts({
        "digest": "sha256:" + ("9" * 64 if unmatched else digest), "name": "junit-77-attempt-1",
    })
    run = inspected.attempt
    inspected = inspected.model_copy(update={"attempt": run.model_copy(update={
        "head_sha": review.head_sha, "id": 91 if unmatched else 77,
        "repository": run.repository.model_copy(update={"full_name": review.repository}),
    })})
    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: inspected,
    )
    _by_label(app.selectbox, "Initial report in ZIP").select("local/report.json").run()
    if compare:
        _by_label(app.checkbox, "Include a targeted").check().run()
        _upload(app, "Rerun results", "mac.json", _actions_job(1, 42, "passed").payload)
    warning = "No live artifact digest matches" if unmatched else "suggests run 77, attempt 1"
    assert any(warning in w.value for w in app.warning)
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    if compare:
        _by_label(app.checkbox, "Group test results by requirement").check().run()
    previous = output[-1]
    text = previous()
    assert "ZIP source needs review" in text
    if compare:
        assert text.count("ZIP source for report row 1") == 1
        assert "ZIP source for report row 2" not in text
    assert warning in text
    if not unmatched:
        assert "report cites GitHub run 91" in text
    assert inspected.retrieved_at.isoformat() in text and digest in text
    assert "local/report.json" not in text
    assert "All mapped CI tests reported a pass" not in text
    assert "All mapped current tests report a pass" not in text
    plain = manifests[-1]()
    assert "suggests run" not in plain and digest not in plain
    inspected = None
    app.run()
    with pytest.raises(DeferredExportUnavailable):
        previous()
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert "ZIP source needs review" not in output[-1]()
    assert manifests[-1]() == plain
    assert record.read_bytes() == before


@pytest.mark.parametrize(("resume", "suggest"), [(False, True), (True, False)])
def test_manual_subset_can_include_unsuggested_cases_without_linking_the_whole_list(
    guided, monkeypatch, resume, suggest,
):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    category, header, other, extra = _offer_links(app, resume=resume)
    if not suggest:
        _by_label(app.toggle, "Suggest requirements").set_value(False).run()
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    _by_label(app.toggle, "Choose specific tests").set_value(True).run()
    assert not any(b.label.startswith("Assign ") for b in app.button)
    picked = _by_label(app.multiselect, "Tests to assign to AC-03")
    assert picked.options == [category, header, other, extra]
    picked.set_value([other, header]).run()
    preview, = [d.value for d in app.dataframe if "Check before assigning" in d.value]
    if suggest:
        assert preview["Check before assigning"].tolist() == [other]
        assert preview["Name suggestion"].tolist() == ["No suggestion"]
    else:
        assert preview["Check before assigning"].tolist() == [other, header]
        assert "Name suggestion" not in preview
        assert preview["Destination"].tolist() == ["AC-03", "AC-03"]
        assert "Static source match" in preview
    _by_label(app.button, "Assign 2 selected to AC-03").click().run()
    assert not app.exception
    prefix = "New tests for " if resume else "Tests for "
    assert _by_label(app.multiselect, prefix + "AC-03").value == sorted([other, header])
    assert not _by_label(app.multiselect, prefix + "AC-01").value
    remaining, = [d.value for d in app.dataframe if "Test to assign" in d.value]
    assert remaining["Test to assign"].tolist() == [category, extra]
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    assert not downloads and record.read_bytes() == before


def test_a_stale_manual_subset_cannot_assign_hidden_tests_or_revert_to_bulk(guided):
    app, record = guided
    before = record.read_bytes()
    category, header, other, extra = _offer_links(app)
    _by_label(app.selectbox, "Destination requirement").select("AC-02").run()
    _by_label(app.toggle, "Choose specific tests").set_value(True).run()
    for changed in ([], [category, extra]):
        _by_label(app.multiselect, "Tests to assign to AC-02").set_value([other, header]).run()
        _by_label(app.multiselect, "Tests to assign to AC-02").set_value(changed)
        _by_label(app.button, "Assign 2 selected").click().run()
        assert not app.exception
        assert not _by_label(app.multiselect, "Tests for AC-02").value
        assert not any("shown to" in b.label for b in app.button)
    _by_label(app.text_input, "Filter unmapped").set_value("other")
    _by_label(app.button, "Assign 2 selected").click().run()
    assert not app.exception
    assert not _by_label(app.multiselect, "Tests for AC-02").value
    assert _by_label(app.selectbox, "Destination requirement").value is None
    assert not any(m.label.startswith("Tests to assign to") for m in app.multiselect)
    assert record.read_bytes() == before


@pytest.mark.parametrize("parallel", [False, True])
def test_choose_rerun_or_parallel_job_from_mixed_zip(guided, monkeypatch, parallel):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.importers.test_ci_artifact import archive
    from tests.reviews.test_ci_preparation import _actions_job

    app, record = guided
    before = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, source, *_ = ci_comparison_inputs()
    saved = prepare_ci_inputs(
        state.bundle, _actions_job(1, 41, "passed"), _actions_job(2, 44, "passed"),
        expected_tests=source.expected_tests,
    )
    if parallel:
        pair = compare_ci_status(state.bundle, saved.initial, saved.combined)
        app = _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
        _by_label(app.checkbox, "Add parallel jobs").check().run()
        label, member = "Parallel job", 2
    else:
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        _upload(app, "Prepared CI manifest", "saved.json", saved.combined)
        label, member = "New rerun", 1
    entries = (
        ("later.json", _actions_job(3, 45, "failed").payload),
        ("sibling.json", _actions_job(1, 42, "failed").payload),
        ("old.json", _actions_job(2, 44, "passed").payload),
    )
    _upload(app, f"{label} results", "bundle.zip", archive(*entries))
    _by_label(app.toggle, f"Find mapped tests in {label.lower()} ZIP").set_value(True).run()
    assert not app.exception and not app.error
    choices = [b for b in app.button if b.label.startswith("Choose member")]
    assert [b.label.split(" · ")[0] for b in choices] == [f"Choose member {member}"]
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    choices[0].click().run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    rows, = [f.value for f in app.dataframe if {"Preview", "Mapped test"} <= set(f.value)]
    assert rows.set_index("Mapped test").loc["csv_header", "Result"] == "Unknown"
    _by_label(app.checkbox, _CONFIRM).check().run()
    download = packages[-1]
    result = load_ci_continuation(state.bundle, download().encode())
    assert result.previous_payload == saved.combined
    assert [r.run_id for r in result.current_manifest.runs] == (
        ["job-41", "job-42", "job-44"] if parallel else ["job-41", "job-44", "job-45"]
    )
    assert "bundle.zip" not in download() and "sibling.json" not in download()
    _upload(app, f"{label} results", "bundle.zip", archive(*reversed(entries)))
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert record.read_bytes() == before


def test_find_renamed_cases_before_choosing_rerun_member(guided):
    import json

    from scopeproof_core.verification.plan import sentence_spans
    from tests.importers.test_ci_artifact import archive
    from tests.reviews.test_junit_lookup import report

    app, record = guided
    before = record.read_bytes()
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    source = ci_comparison_inputs()[1]
    source.runs = source.runs[-1:]
    saved = source.model_dump_json().encode()
    _upload(app, "Prepared CI manifest", "saved.json", saved)
    entries = (("team.xml", report()), ("later.xml", report(1)))

    def attach(files):
        _upload(app, "New rerun results", "bundle.zip", archive(*files))
        _by_label(app.toggle, "Search JUnit titles in new rerun ZIP").set_value(True).run()
        _by_label(app.selectbox, "Search titles for requirement").set_value("AC-01").run()
        _by_label(app.toggle, "Suggest alternate names locally").set_value(True).run()
        prompt = next(c.value for c in app.code if "alternative identifiers" in c.value)
        assert all(t not in prompt for t in ("team.xml", "testIdempotencyKey", "Private"))
        return json.loads(prompt.splitlines()[-1])

    request = attach(entries)
    text = request["requirement"]
    a, b = next(iter(sentence_spans(text)))
    raw = json.dumps({
        "context": request["context"],
        "names": [{"quote": text[a:b].strip(), "term": "idempotency_key"}],
    })
    _by_label(app.text_area, "Suggested ZIP search names (JSON)").set_value(raw).run()
    assert not app.exception
    assert any("Member 1" in t.value and "Cases 1, 2, 6" in t.value for t in app.text)
    assert _by_label(app.selectbox, "New rerun report in ZIP").value is None
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    _by_label(app.button, "Inspect JUnit member 2").click().run()
    assert _by_label(app.selectbox, "New rerun report in ZIP").value == "later.xml"
    assert not any(c.value for c in app.checkbox if c.label.startswith(_CONFIRM))
    assert attach(entries[::-1])["context"] != request["context"]
    _by_label(app.text_area, "Suggested ZIP search names (JSON)").set_value(raw).run()
    assert any("current request" in w.value for w in app.warning)
    assert _by_label(app.selectbox, "New rerun report in ZIP").value is None
    assert record.read_bytes() == before
