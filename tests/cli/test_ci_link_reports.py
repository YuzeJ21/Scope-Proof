"""Attach explicit mapping sources to existing offline CI snapshots without editing them."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import export_ci_continuation
from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.cli.test_ci_snapshot import snapshot_case as snapshot_case
from tests.reviews.test_ci_preparation import INITIAL, TARGETED


@pytest.mark.parametrize("saved", [False, True])
def test_cli_recreates_prepared_link_changes_from_matching_sources(tmp_path, saved):
    state, _, _, template, _ = ci_comparison_inputs()
    record = JsonReviewStore(tmp_path / "reviews").save(state)
    chosen = {"AC-01": ["csv_header"], "AC-02": ["row_entitlement"], "AC-03": ["category_filter"]}
    prepared = prepare_ci_inputs(
        state.bundle, INITIAL, TARGETED, expected_tests=chosen, mapping_source=template,
    )
    pair = compare_ci_status(state.bundle, prepared.initial, prepared.combined)

    def write(name, data):
        path = tmp_path / name
        path.write_bytes(data)
        return str(path)

    if saved:
        inputs = ["--saved-comparison", write("pair.json", export_ci_continuation(pair).encode())]
    else:
        inputs = [write("current.json", prepared.combined),
                  "--previous-manifest", write("before.json", prepared.initial)]
    args = [
        "ci-snapshot", state.review.review_id, *inputs, "--storage-dir", str(record.parent),
        "--link-report", write("second.json", TARGETED.payload),
        "--link-report", write("first.json", INITIAL.payload),
        "--mapping-template", write("template.json", template),
    ]
    before = {p: p.read_bytes() for p in [record, *tmp_path.glob("*.json")]}
    out = tmp_path / "result.html"
    assert main([*args, "--format", "grouped-html", "--output", str(out)]) == 0
    expected = export_ci_comparison_html(
        pair, group_by_requirement=True, mapping_audit=prepared.mapping_audit,
    )
    assert out.read_text() == expected and "Unlinked failed test · category_filter" in expected
    assert "synthetic SQLite" not in expected and "Expected [" not in expected
    assert all(p.read_bytes() == original for p, original in before.items())


def test_cli_template_only_keeps_old_results_and_urls_out_of_the_report(snapshot_case, tmp_path):
    _, _, _, _, data, output, command = snapshot_case
    template = tmp_path / "earlier.json"
    data["expected_tests"] = {"AC-02": ["export"]}
    data["runs"][0].update(
        head_sha="1" * 40, outcomes={"export": "failed"},
        source_url="https://ci.example.org/private-marker",
    )
    template.write_text(json.dumps(data))
    assert main([*command, "--mapping-template", str(template)]) == 0
    html = output.read_text()
    assert "<td>export</td><td>Mappings only</td><td>AC-02</td><td>AC-01</td>" in html
    assert "private-marker" not in html and "1" * 40 not in html and "Failed" not in html


def test_cli_reports_agreement_only_for_the_reattached_source(snapshot_case, capsys):
    _, _, _, manifest, _, output, command = snapshot_case
    assert main([*command, "--link-report", str(manifest)]) == 0
    assert "No link differences in the supplied sources" in capsys.readouterr().out
    assert "Changed test links" not in output.read_text()


def test_cli_single_snapshot_explains_reassigned_test(snapshot_case, tmp_path):
    _, _, _, manifest, data, output, command = snapshot_case
    source = tmp_path / "source.json"
    source.write_bytes(manifest.read_bytes())
    data["expected_tests"]["AC-02"].append("export")
    manifest.write_text(json.dumps(data))
    assert main([*command, "--link-report", str(source)]) == 0
    html = output.read_text()
    assert "<td>export</td><td>Passed</td><td>AC-01</td><td>AC-01, AC-02</td>" in html
    assert sha256(source.read_bytes()).hexdigest() in html


@pytest.mark.parametrize("problem", [
    "outcome", "url", "missing", "extra-test", "commit", "duplicate", "oversize", "too-many",
    "unbound", "wrong-template", "duplicate-template", "json-output",
])
def test_cli_rejects_unmatched_or_ambiguous_link_sources(
    snapshot_case, tmp_path, capsys, problem,
):
    _, _, record, manifest, data, output, command = snapshot_case
    before = record.read_bytes(), manifest.read_bytes()
    path = tmp_path / "source.json"
    args = ["--link-report", str(path)]
    run = data["runs"][0]
    if problem == "outcome":
        run["outcomes"]["export"] = "failed"
    elif problem == "url":
        run["source_url"] = "https://ci.example.org/private-marker"
    elif problem == "missing":
        del run["outcomes"]["error"]
    elif problem == "extra-test":
        data["expected_tests"]["AC-01"].append("private-marker")
    elif problem == "commit":
        run["head_sha"] = "1" * 40
    elif problem in ("duplicate", "too-many"):
        args *= 2 if problem == "duplicate" else 6
    elif problem == "wrong-template":
        data["criteria_sha256"] = "1" * 64
        args = ["--mapping-template", str(path)]
    elif problem == "duplicate-template":
        args = ["--mapping-template", str(path)] * 2
    elif problem == "json-output":
        output = output.with_suffix(".json")
        command[-1] = str(output)
        args.extend(["--previous-manifest", str(manifest), "--format", "comparison-json"])
    path.write_text(json.dumps(data))
    if problem == "oversize":
        path.write_bytes(b" " * (MAX_CI_STATUS_BYTES + 1))
    if problem == "unbound":
        path.write_bytes(b'<testsuite><testcase name="private-marker"/></testsuite>')
    with pytest.raises(SystemExit) as caught:
        main([*command, *args])
    assert caught.value.code == 2 and "private-marker" not in capsys.readouterr().err
    assert not output.parent.exists() and before == (record.read_bytes(), manifest.read_bytes())
