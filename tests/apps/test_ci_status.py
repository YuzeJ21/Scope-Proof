"""Constructed CI manifest display in the local workbench."""

import json

import pytest
from streamlit.testing.v1 import AppTest

from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from scopeproof_core.schemas.models import normalized_criteria_sha256
from tests.junit_audit_fixture import junit_audit_state


def _panel(available: bool = True, exact_head: bool = True) -> None:
    from apps.web.ci_status import render_criterion_ci_status
    from tests.junit_audit_fixture import junit_audit_state

    bundle = junit_audit_state().bundle
    assert bundle is not None
    if not exact_head:
        bundle = bundle.model_copy(update={
            "review": bundle.review.model_copy(update={"head_sha": "legacy-head"}),
        })
    render_criterion_ci_status(bundle, available=available)


@pytest.fixture
def manifest_payload() -> dict:
    bundle = junit_audit_state().bundle
    assert bundle is not None
    return {
        "schema_version": "criterion-ci-status-v1",
        "repository": bundle.review.repository,
        "pr_number": bundle.review.pr_number,
        "criteria_sha256": normalized_criteria_sha256(bundle.criteria),
        "expected_tests": {"AC-01": ["export_rows"], "AC-02": ["row_access"]},
        "runs": [
            {
                "run_id": "previous",
                "head_sha": "b" * 40,
                "source_url": "https://ci.example.invalid/runs/previous",
                "outcomes": {"row_access": "passed"},
            },
            {
                "run_id": "current",
                "head_sha": bundle.review.head_sha,
                "source_url": "https://ci.example.invalid/runs/current",
                "outcomes": {"export_rows": "failed", "row_access": "skipped"},
            },
        ],
    }


def _upload(app: AppTest, payload: bytes) -> AppTest:
    return app.file_uploader[0].set_value(("ci-status.json", payload, "application/json")).run()


def _statuses(app: AppTest) -> list[dict]:
    assert not app.exception
    return app.table[0].value.to_dict(orient="records")


def test_supplied_pass_cannot_displace_the_saved_failure_in_the_plan(manifest_payload):
    from tests.apps.test_ci_comparison import _check_plan, _upload
    from tests.apps.test_junit_audit import reopen

    app, state, _, path = reopen()
    before = path.read_bytes()
    app.selectbox(key="selected_criterion").set_value("AC-02").run()
    plan = _check_plan(app).code[0].value
    assert "Saved JUnit · constructed-junit-import · suite-0001-case-0002 · failure" in plan
    manifest_payload["runs"][-1]["outcomes"]["row_access"] = "passed"
    app = _upload(app, json.dumps(manifest_payload).encode())
    panel = _check_plan(app)
    assert panel.code[0].value == plan and "row_access" not in plan
    assert panel.dataframe[0].value["Mapped test"].tolist() == ["row_access"]
    assert "Passed" in panel.dataframe[0].value["Attempt outcomes"].iloc[0]
    app = _upload(app, None)
    assert _check_plan(app).code[0].value == plan and not _check_plan(app).dataframe
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_ci_display_uses_current_manifest_and_shows_explicit_run_source(
    manifest_payload: dict,
) -> None:
    app = AppTest.from_function(_panel).run()
    assert not app.exception
    assert "Reviewed pull request · constructed/audit-example #17" in [
        node.value for node in app.text
    ]
    assert _statuses(app) == [
        {"Criterion": "AC-01", "CI status": "Unknown"},
        {"Criterion": "AC-02", "CI status": "Unknown"},
    ]
    app = _upload(app, json.dumps(manifest_payload).encode())
    assert _statuses(app) == [
        {"Criterion": "AC-01", "CI status": "Failed"},
        {"Criterion": "AC-02", "CI status": "Explicitly skipped"},
    ]
    app.selectbox[0].select("AC-02").run()
    detail = app.dataframe[0].value.to_dict(orient="records")
    assert len(detail) == 1
    assert detail[0]["Expected test"] == "row_access"
    assert detail[0]["CI status"] == "Explicitly skipped"
    assert detail[0]["CI runs"] == "current"
    assert detail[0]["Why"]
    assert [entry.value for entry in app.text if entry.value.startswith("CI run ")] == [
        "CI run current · " + "a" * 40,
    ]
    assert any("](<https://ci.example.invalid/runs/current>)" in node.value
               for node in app.markdown)


def test_conflict_labels_follow_each_test_and_run_after_replacing_input(manifest_payload):
    older, initial = manifest_payload["runs"]
    older["outcomes"] = {"export_rows": "passed"}
    initial["outcomes"]["row_access"] = "passed"
    retry = {
        **initial, "run_id": "retry", "source_url": "https://ci.example.invalid/runs/retry",
        "outcomes": {"export_rows": "passed", "row_access": "failed"},
    }
    manifest_payload["runs"].append(retry)
    app = AppTest.from_function(_panel).run()
    for _ in range(2):
        app = _upload(app, json.dumps(manifest_payload).encode())
        assert [row["CI status"] for row in _statuses(app)] == ["Unknown", "Unknown"]
        expected = {
            test: f"current ({outcome.title()}), retry ({retry['outcomes'][test].title()})"
            for test, outcome in initial["outcomes"].items()
        }
        assert app.table[1].value.set_index("Expected test")["CI runs"].to_dict() == expected
        for cid, test in [("AC-01", "export_rows"), ("AC-02", "row_access")]:
            app.selectbox[0].select(cid).run()
            assert app.dataframe[0].value.iloc[0]["CI runs"] == expected[test]
        initial["outcomes"], retry["outcomes"] = retry["outcomes"], initial["outcomes"]


def test_follow_up_showing_a_shared_failure_retains_passed_criterion_detail(
    manifest_payload: dict,
) -> None:
    manifest_payload["expected_tests"]["AC-02"].append("export_rows")
    manifest_payload["runs"][-1]["outcomes"]["row_access"] = "passed"
    app = AppTest.from_function(_panel).run()
    app = _upload(app, json.dumps(manifest_payload).encode())

    assert _statuses(app) == [
        {"Criterion": "AC-01", "CI status": "Failed"},
        {"Criterion": "AC-02", "CI status": "Failed"},
    ]
    assert "CI follow-up" in [heading.value for heading in app.subheader]
    assert app.table[1].value.to_dict(orient="records") == [{
        "Expected test": "export_rows",
        "Mapped criteria": "AC-01, AC-02",
        "CI status": "Failed",
        "Why": "CI reports failure for the reviewed build.",
        "CI runs": "current",
    }]
    app.selectbox[0].select("AC-02").run()
    assert [row["CI status"] for row in app.dataframe[0].value.to_dict(orient="records")] == [
        "Passed", "Failed",
    ]


@pytest.mark.parametrize("failure", ["malformed", "different_criteria", "over_limit"])
def test_invalid_upload_leaves_all_statuses_unknown(
    failure: str, manifest_payload: dict,
) -> None:
    app = AppTest.from_function(_panel).run()
    app = _upload(app, json.dumps(manifest_payload).encode())
    assert _statuses(app)[0]["CI status"] == "Failed"
    if failure == "malformed":
        bad_payload = b"{"
    elif failure == "different_criteria":
        manifest_payload["criteria_sha256"] = "f" * 64
        bad_payload = json.dumps(manifest_payload).encode()
    else:
        bad_payload = json.dumps(manifest_payload).encode().ljust(MAX_CI_STATUS_BYTES + 1)
    app = _upload(app, bad_payload)
    assert [row["CI status"] for row in _statuses(app)] == ["Unknown", "Unknown"]
    assert len(app.error) == 1
    assert not app.selectbox


@pytest.mark.parametrize(("available", "exact_head"), [(False, True), (True, False)])
def test_ci_display_has_no_upload_against_conflict_or_legacy_head(
    available: bool, exact_head: bool,
) -> None:
    app = AppTest.from_function(_panel, args=(available, exact_head)).run()
    assert not app.exception
    assert not app.file_uploader
    assert not app.table
