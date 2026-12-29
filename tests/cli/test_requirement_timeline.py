"""Constructed history, including a changed and a removed requirement."""

import pytest

from scopeproof_core.cli import main
from scopeproof_core.schemas.models import ReviewState
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.resolution_audit_fixture import changed_requirement_history


def timeline_state():
    state = changed_requirement_history()
    return ReviewState.model_validate_json(
        state.model_dump_json().replace("head-demo-002", "a" * 40)
        .replace("Earlier request for changes", "PRIVATE </pre><script>bad()</script>")
    )


def test_final_decision_export_separates_later_events_and_reused_ids(tmp_path, capsys):
    state = timeline_state()
    state.resolution_events[6].comment = "Private final </pre><script>no()</script>"
    store = JsonReviewStore(tmp_path / "saved")
    path = store.save(state)
    before = path.read_bytes()
    dest = tmp_path / "basis.html"
    args = ["decision-history", state.review.review_id, "--storage-dir", str(store.directory)]
    pin = ["--expected-state-fingerprint", store.state_fingerprint(state)]
    target = ["--decision-event", "7"]
    output = ["--output", str(dest)]
    for options in (target, [*pin, "--decision-event", "3"], [*target, *pin, "--include-note", "8"],
                    [*target, pin[0], "b" * 64]):
        with pytest.raises(SystemExit):
            main([*args, *options, *output])
        assert not dest.exists()
    assert main([*args, *target, *pin, *output]) == 0
    html = dest.read_text()
    basis, later = html.split("After event 7")
    assert "Event 7 · acceptance" in basis and "Revision 2" in basis
    assert "AC-01 · Event 3 · accepted" in basis and "AC-02 · Event 4 · accepted" in basis
    assert all(f"Event {i} ·" not in basis for i in [1, 2, 8, 9])
    assert "Event 8 · revocation" in later and "Event 9 · AC-01" in later
    assert "AC-02 is absent" in later and "AC-05" in later and "Wording changed" in later
    assert "Historical heads are unknown" in html and store.state_fingerprint(state) in html
    for secret in ("Constructed prior reviewer", "example.test", "Private final", "PRIVATE",
                   "Current candidate accepted", "Constructed final flag false"):
        assert secret not in html
    with pytest.raises(SystemExit):
        main([*args, *target, *pin, *output, "--include-note", "7"])
    assert dest.read_text() == html
    private = tmp_path / "private.html"
    assert main([*args, *target, *pin, "--output", str(private), "--include-note", "7"]) == 0
    content = private.read_text()
    assert "Private final &lt;/pre&gt;" in content and "<script" not in content
    revoke = tmp_path / "revocation.html"
    assert main([*args, *pin, "--decision-event", "8", "--output", str(revoke)]) == 0
    assert "Previous final decision · Event 7 · acceptance" in revoke.read_text()
    assert "Private final" not in revoke.read_text()
    assert "Private final" not in str(capsys.readouterr())
    assert path.read_bytes() == before


def test_legacy_final_flags_and_later_exceptions_do_not_rewrite_history():
    from scopeproof_core.reporting.final_decision import export_final_decision
    from tests.resolution_audit_fixture import (
        legacy_decision_after_acceptance,
        mixed_legacy_resolution_audit_state,
    )

    old = legacy_decision_after_acceptance()
    html = export_final_decision(
        old, decision_event=2, expected_state_fingerprint=JsonReviewStore.state_fingerprint(old),
    )
    initial, after = html.split("After event 2")
    assert "AC-01 · Event 1 · accepted exception" in initial
    assert "Event 3 ·" not in initial and "Event 3 · AC-01 · accepted" in after
    flag = mixed_legacy_resolution_audit_state()
    html = export_final_decision(
        flag, decision_event=1, expected_state_fingerprint=JsonReviewStore.state_fingerprint(flag),
    )
    assert "final acceptance flag set to false" in html and "revocation" not in html
    assert "No preceding decision" in html


def test_export_one_timeline_and_only_the_explicit_note(tmp_path, capsys):
    state = timeline_state()
    store = JsonReviewStore(tmp_path / "saved")
    path = store.save(state)
    before = path.read_bytes()
    dest = tmp_path / "brief.html"
    args = [
        "decision-history", state.review.review_id, "--storage-dir", str(path.parent),
        "--criterion", "AC-01", "--expected-state-fingerprint", store.state_fingerprint(state),
        "--output",
    ]
    assert main([*args, str(dest)]) == 0
    html = dest.read_text()
    assert "Current saved evidence" in html and "Finding gap" in html
    assert "Static sources only" in html and "No final acceptance recorded" in html
    assert "Wording changed" in html and "Required evidence E1 → E3" in html
    assert state.analysis_history[0].criteria[0].text in html
    assert html.index("Event 1 ·") < html.index("Event 2 ·") < html.index("Event 9 ·")
    assert "Historical heads are unknown" in html and store.state_fingerprint(state) in html
    for secret in (
        "AC-02", "PRIVATE", "Constructed prior reviewer", "example.test", "Event 7 ·",
        "Current candidate accepted with note", "Check the selected rows separately",
    ):
        assert secret not in html
    with pytest.raises(SystemExit) as rejected:
        main([*args, str(dest), "--include-note", "2"])
    assert rejected.value.code == 2
    assert dest.read_text() == html
    explicit = tmp_path / "one.html"
    assert main([*args, str(explicit), "--include-note", "2"]) == 0
    text = explicit.read_text()
    assert "PRIVATE &lt;/pre&gt;&lt;script&gt;" in text and "<script" not in text
    assert "Current candidate accepted with note" not in text and "example.test" not in text
    assert "PRIVATE" not in str(capsys.readouterr())
    assert path.read_bytes() == before


def test_removed_requirement_and_mismatched_disclosure(tmp_path):
    state = timeline_state()
    store = JsonReviewStore(tmp_path / "saved")
    path = store.save(state)
    dest = tmp_path / "removed.html"
    args = ["decision-history", state.review.review_id, "--storage-dir", str(path.parent)]
    pin = ["--expected-state-fingerprint", store.state_fingerprint(state)]
    row = ["--criterion", "AC-02"]
    save = ["--output", str(dest)]
    for flags in [
        [*row, *save], [*pin, *save], [*row, *pin, "--include-note", "4"],
        [*row, *pin, *save, "--include-note", "2"],
        [*row, *pin, *save, "--include-note", "8"],
        [*row, pin[0], "b" * 64, *save],
    ]:
        with pytest.raises(SystemExit) as rejected:
            main([*args, *flags])
        assert rejected.value.code == 2
        assert not dest.exists()
    assert main([*args, *row, *pin, *save]) == 0
    html = dest.read_text()
    assert "AC-02 is absent" in html and "No replacement inferred" in html
    assert "Decision brief" not in html and "Event 4 ·" in html
