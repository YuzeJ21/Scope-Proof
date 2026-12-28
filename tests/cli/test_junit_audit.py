"""Headless saved-import recovery is explicit, locked and fingerprint-bound."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import revise_criteria
from scopeproof_core.schemas.models import Criterion
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.junit_audit_fixture import junit_audit_state


def saved(tmp_path):
    state = junit_audit_state()
    store = JsonReviewStore(tmp_path / "reviews")
    path = store.save(state)
    return state, store, path


def arguments(state, store, fingerprint):
    return [
        "withdraw-junit",
        state.review.review_id,
        "--storage-dir",
        str(store.directory),
        "--import-id",
        "constructed-junit-import",
        "--reviewer",
        "Constructed CLI reviewer",
        "--reason",
        "Constructed mistaken mapping",
        "--expected-state-fingerprint",
        fingerprint,
    ]


def test_catalog_and_withdrawal_are_typed_complete_and_preserve_gate(tmp_path, capsys):
    state, store, path = saved(tmp_path)
    before = path.read_bytes()
    assert (
        main(["junit-imports", state.review.review_id, "--storage-dir", str(store.directory)]) == 0
    )
    catalog = json.loads(capsys.readouterr().out)
    assert catalog["state_fingerprint"] == store.state_fingerprint(state)
    assert catalog["active_analysis_available"] is True
    entry = catalog["imports"][0]
    assert entry["import_id"] == "constructed-junit-import"
    assert entry["status"] == "active" and entry["withdrawal_event"] is None
    assert entry["mapped_criterion_ids"] == ["AC-01", "AC-02"]
    assert path.read_bytes() == before
    assert main(arguments(state, store, catalog["state_fingerprint"])) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["event"]["import_id"] == "constructed-junit-import"
    assert receipt["event"]["reviewer"] == "Constructed CLI reviewer"
    assert receipt["verdict"] == state.bundle.gate.verdict.value
    assert receipt["final_acceptance"] == state.review.final_acceptance
    updated = store.load(state.review.review_id)
    assert updated.bundle.junit_evidence_imports == state.bundle.junit_evidence_imports
    assert updated.bundle.gate == state.bundle.gate
    assert updated.bundle.active_junit_import_ids == []
    assert receipt["state_fingerprint"] == store.state_fingerprint(updated)
    assert (
        main(["junit-imports", state.review.review_id, "--storage-dir", str(store.directory)]) == 0
    )
    after = json.loads(capsys.readouterr().out)
    assert after["imports"][0]["status"] == "withdrawn"
    assert after["imports"][0]["withdrawal_event"] == receipt["event"]


@pytest.mark.parametrize("failure", ["stale", "unknown", "blank", "repeat", "deleted"])
def test_failed_cli_withdrawal_does_not_create_or_modify_record(tmp_path, capsys, failure):
    state, store, path = saved(tmp_path)
    args = arguments(state, store, store.state_fingerprint(state))
    if failure == "stale":
        args[-1] = "0" * 64
    elif failure == "unknown":
        args[args.index("--import-id") + 1] = "unknown-import"
    elif failure == "blank":
        args[args.index("--reason") + 1] = " "
    elif failure == "repeat":
        assert main(args) == 0
        capsys.readouterr()
        args[-1] = store.state_fingerprint(store.load(state.review.review_id))
    else:
        path.unlink()
    before = path.read_bytes() if path.exists() else None
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2
    assert (path.read_bytes() if path.exists() else None) == before
    captured = capsys.readouterr()
    assert not captured.out
    assert "invalid choice" not in captured.err


def test_result_view_is_active_only_and_keeps_names_and_reviewers_private(tmp_path, capsys):
    from tests.junit_audit_fixture import overlapping_junit_reports
    from tests.reporting.test_junit_correction import CASE1, CASE2, correct, mappings
    from tests.reviews.test_junit_audit_comparison import _withdraw

    store = JsonReviewStore(tmp_path / "reviews")
    state = correct(overlapping_junit_reports(), mappings(("AC-01", [CASE1, CASE2])))
    args = ["junit-imports", state.review.review_id, "--storage-dir", str(store.directory)]

    def load(current):
        path = store.save(current)
        before = path.read_bytes()
        assert main([*args, "--results"]) == 0
        output = capsys.readouterr().out
        from scopeproof_core.cli_junit_audit import JUnitResultView

        view = JUnitResultView.model_validate_json(output)
        assert view.review_id == current.review.review_id
        assert view.state_fingerprint == store.state_fingerprint(current)
        assert view.evidence_boundary == "externally_supplied_non_gating"
        for private in ("private-unassigned-title", "CONSTRUCTED", "Second reviewer",
                        "case_name", "test_name", "imported_by", "mapping_correction_events"):
            assert private not in output
        assert path.read_bytes() == before
        return view

    first, second = load(state).imports
    assert first.cases[1].criterion_id == "AC-01"
    assert second.cases[1].criterion_id is None
    assert first.cases[1].case_id == second.cases[1].case_id == CASE2
    assert first.cases[1].cross_import_group == second.cases[1].cross_import_group == 1
    assert first.cases[1].repeated_label_group is None
    assert first.cases[1].status.value == "failure" and second.cases[1].status.value == "passed"
    assert second.cases[2].cross_import_group is None
    assert second.cases[2].status.value == "error" and second.cases[3].status.value == "skipped"
    assert second.totals.total == 4 and second.head_sha == state.review.head_sha
    assert second.artifact_sha256 == state.bundle.junit_evidence_imports[1].artifact_sha256
    assert main(args) == 0
    assert "cases" not in json.loads(capsys.readouterr().out)["imports"][0]
    remaining, = load(_withdraw(state)).imports
    assert remaining.import_id == second.import_id and remaining.cases[1].cross_import_group is None
    pending = revise_criteria(state, [Criterion(criterion_id="AC-01", text="Changed")], "Changed")
    view = load(pending)
    assert not view.active_analysis_available and not view.imports


def test_active_results_surface_parser_limits_without_echoing_warning_text(tmp_path, capsys):
    from tests.reporting.test_junit_correction import correction_state

    state = correction_state(
b'<testsuite name="same" tests="9" failures="5">'
        b'<testcase name="private/path" assertions="0"/>'
        b'<testcase name="case"><system-out>discarded body</system-out></testcase></testsuite>'
    )
    state.bundle.junit_evidence_imports[0].parser_warnings.append("Private legacy diagnostic")
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    assert main(["junit-imports", state.review.review_id, "--results",
                 "--storage-dir", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    item, = json.loads(output)["imports"]
    assert item["totals"]["passed"] == 3 and item["totals"]["failures"] == 0
    assert item["warning_codes"] == [
        "output_discarded", "declared_counts_differ", "names_redacted",
        "pass_without_assertions", "other_warning",
    ]
    assert "Private legacy diagnostic" not in output and "discarded body" not in output
    assert "private/path" not in output and path.read_bytes() == before


def test_result_view_preserves_only_valid_reported_zero_assertions(tmp_path, capsys):
    from pydantic import ValidationError

    from scopeproof_core.cli_junit_audit import JUnitResultView
    from tests.reporting.test_junit_correction import CASE1, correction_state, moved

    state = moved(correction_state(
        b'<testsuite><testcase name="privateCase" assertions="0"/>'
        b'<testcase name="other"><failure/></testcase></testsuite>'
    ))
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    assert main(["junit-imports", state.review.review_id, "--results",
                 "--storage-dir", str(tmp_path)]) == 0
    raw = capsys.readouterr().out
    assert "privateCase" not in raw and "Constructed" not in raw
    data = json.loads(raw)
    assert JUnitResultView.model_validate_json(raw).model_dump(mode="json") == data
    item, = data["imports"]
    marked, failed, other = item["cases"]
    assert marked["case_id"] == CASE1 and marked["criterion_id"] == "AC-03"
    assert marked["zero_assertions_reported"] is True and marked["status"] == "passed"
    assert "zero_assertions_reported" not in failed and "zero_assertions_reported" not in other
    item["warning_codes"] = []
    with pytest.raises(ValidationError):
        JUnitResultView.model_validate_json(json.dumps(data))
    item["warning_codes"] = ["pass_without_assertions"]
    marked.pop("zero_assertions_reported")
    assert JUnitResultView.model_validate_json(json.dumps(data)).model_dump(mode="json") == data
    for row, value in ((marked, 1), (failed, True)):
        row["zero_assertions_reported"] = value
        with pytest.raises(ValidationError):
            JUnitResultView.model_validate_json(json.dumps(data))
        row.pop("zero_assertions_reported")
    assert path.read_bytes() == before


def test_result_view_distinguishes_repeated_labels_from_separate_imports(tmp_path, capsys):
    from tests.reporting.test_junit_correction import correction_state

    state = correction_state(
        b'<testsuite name="same"><testcase name="secret-title"/>'
        b'<testcase name="secret-title"><skipped/></testcase></testsuite>'
    )
    JsonReviewStore(tmp_path).save(state)
    assert main(["junit-imports", state.review.review_id, "--results",
                 "--storage-dir", str(tmp_path)]) == 0
    raw = capsys.readouterr().out
    assert "secret-title" not in raw
    rows = json.loads(raw)["imports"][0]["cases"]
    assert [row["repeated_label_group"] for row in rows] == [1, 1, None]
    assert rows[2]["criterion_id"] is None
    assert all(row["cross_import_group"] is None for row in rows)


@pytest.mark.parametrize("field, value", [
    ("case_id", "suite-0001-case-0001"), ("status", "passed"), ("test_name", "unwanted"),
])
def test_result_schema_rejects_changed_counts_duplicate_cases_and_extra_fields(
    tmp_path, capsys, field, value,
):
    from pydantic import ValidationError

    from scopeproof_core.cli_junit_audit import JUnitResultView

    state, store, _ = saved(tmp_path)
    assert main(["junit-imports", state.review.review_id, "--storage-dir", str(store.directory),
                 "--results"]) == 0
    contents = json.loads(capsys.readouterr().out)
    contents["imports"][0]["cases"][1][field] = value
    with pytest.raises(ValidationError):
        JUnitResultView.model_validate_json(json.dumps(contents))


def test_catalog_pending_review_does_not_present_archived_import_as_active(tmp_path, capsys):
    state, store, _ = saved(tmp_path)
    state = revise_criteria(state, [Criterion(criterion_id="AC-01", text="Changed")], "Changed")
    path = store.save(state)
    before = path.read_bytes()
    assert (
        main(["junit-imports", state.review.review_id, "--storage-dir", str(store.directory)]) == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["active_analysis_available"] is False and payload["imports"] == []
    assert path.read_bytes() == before
