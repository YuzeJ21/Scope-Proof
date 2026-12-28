"""Optional editable note text is a comparison aid only."""

import pytest

from scopeproof_core.reviews.ci_note import NoteReference, compare_latest_note
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import ResolutionEvent
from tests.saved_comparison_fixture import saved_comparison_states


def test_draft_requirement_check_only_counts_complete_ids_in_the_confirmed_revision():
    from scopeproof_core.reviews.ci_note import check_draft_requirements
    from tests.ci_comparison_fixture import ci_comparison_inputs

    bundle = ci_comparison_inputs()[0].bundle
    original = bundle.model_dump_json()
    text = "For ac-02, AC-02. test_AC-01_extra XAC-01 AC-01-thing AC-010, AC-99 and ac-99."
    check = check_draft_requirements(bundle, text, ("AC-01", "AC-02", "AC-01", "AC-99"))
    assert check.outside_revision == ("AC-010", "AC-99")
    assert check.unnamed_rechecks == ("AC-01",)
    assert bundle.model_dump_json() == original
    fingerprints = NoteReference.for_inputs(bundle, ("a" * 64,)).text()
    for draft in (" ", fingerprints):
        assert not check_draft_requirements(bundle, draft, ("AC-01",)).unnamed_rechecks
    bundle.review.criteria_confirmed = False
    assert not check_draft_requirements(bundle, text, ("AC-01",)).outside_revision


def test_url_segments_are_not_explicit_note_references():
    from scopeproof_core.reviews.ci_note import check_draft_requirements
    from scopeproof_core.reviews.junit_audit import junit_case_mentions
    from tests.ci_comparison_fixture import ci_comparison_inputs

    bundle = ci_comparison_inputs()[0].bundle
    draft = (
        "See <HTTPS://ci.example.org/AC-01?ref=EV-AC-01-01#suite-0001-case-0040>.\n"
        "[ac-02](https://example.org/AC-99) and http://example.org/EV-AC-01-50 "
        "EV-AC-01-98. Inspect suite-0001-case-0041."
    )
    check = check_draft_requirements(bundle, draft, ("AC-01", "AC-02"))
    assert check.unnamed_rechecks == ("AC-01",)
    assert check.missing_candidates == ("EV-AC-01-98",)
    assert not check.candidate_ids and not check.outside_revision
    assert junit_case_mentions(draft) == ("suite-0001-case-0041",)


def test_candidate_mentions_must_resolve_to_cited_lines_in_the_current_review():
    from scopeproof_core.reviews.ci_note import check_draft_requirements
    from tests.resolution_audit_fixture import changed_requirement_history

    state = changed_requirement_history()
    bundle = state.bundle
    before = state.model_dump_json()
    note = (
        "EV-AC-01-02, EV-AC-02-01, EV-AC-01-02 and EV-AC-01-99. "
        "test_EV-AC-01-04_extra XEV-AC-01-09 EV-AC-01-06-more EV-AC-01-1."
    )
    check = check_draft_requirements(bundle, note, ("AC-01",))
    assert check.candidate_ids == ("EV-AC-01-02",)
    assert check.missing_candidates == ("EV-AC-02-01", "EV-AC-01-99")
    assert not check.outside_revision and check.unnamed_rechecks == ("AC-01",)
    assert state.model_dump_json() == before
    bundle.findings[1].evidence_ids.remove("EV-AC-01-02")
    assert check_draft_requirements(bundle, note, ()).missing_candidates[0] == "EV-AC-01-02"
    bundle.review.criteria_confirmed = False
    paused = check_draft_requirements(bundle, note, ())
    assert not paused.candidate_ids and not paused.missing_candidates


def test_decision_check_distinguishes_revocation_from_an_earlier_identical_acceptance():
    from scopeproof_core.reviews.ci_note import check_decision_note

    _, state = saved_comparison_states(final_acceptance_context=True)
    inputs = ("f" * 64,)
    note = NoteReference.for_inputs(state.bundle, inputs).text()
    for accepted in (True, False):
        state = append_resolution(
            state, ResolutionEvent(final_acceptance=accepted, comment=note),
        )
    original = state.model_dump_json()
    number = len(state.resolution_events)
    current = check_decision_note(state, inputs, covers_commit=True)
    older = check_decision_note(state, inputs, covers_commit=True, decision_event=number - 1)
    assert current.status == older.status == "match"
    assert "Latest revocation" in current.message
    assert "Superseded acceptance" in older.message
    for invalid in (True, -1, 0, 1, number + 1):
        with pytest.raises(ValueError, match="final decision"):
            check_decision_note(state, inputs, covers_commit=True, decision_event=invalid)
    assert state.model_dump_json() == original

    # Earlier revision events stay outside this comparison even if the text matches.
    prior = state.resolution_events[-2].model_copy(update={"criteria_revision_number": 0})
    changed = state.model_copy(update={
        "resolution_events": [*state.resolution_events[:-2], prior, state.resolution_events[-1]],
    })
    with pytest.raises(ValueError, match="active criteria revision"):
        check_decision_note(changed, inputs, covers_commit=True, decision_event=number - 1)


def test_history_checks_follow_recorded_order_and_exclude_other_revisions():
    from scopeproof_core.reviews.ci_note import check_decision_history

    _, state = saved_comparison_states(final_acceptance_context=True)
    inputs = ("f" * 64,)
    assert not check_decision_history(state, inputs, covers_commit=True)
    for accepted, digest in ((True, "d"), (False, "e"), (True, "f")):
        note = NoteReference.for_inputs(state.bundle, (digest * 64,)).text()
        state = append_resolution(state, ResolutionEvent(final_acceptance=accepted, comment=note))
    original = state.model_dump_json()
    results = check_decision_history(state, inputs, covers_commit=True)
    assert [r.status for r in results] == ["match", "different", "different"]
    assert "Latest acceptance" in results[0].message
    assert "Superseded revocation" in results[1].message
    assert "Superseded acceptance" in results[2].message
    stale = check_decision_history(state, inputs, covers_commit=False)
    assert all(r.status == "different" and "No supplied run" in r.message for r in stale)
    assert state.model_dump_json() == original
    events = list(state.resolution_events)
    events[-3] = events[-3].model_copy(update={"criteria_revision_number": 0})
    changed = state.model_copy(update={"resolution_events": events})
    active = check_decision_history(changed, inputs, covers_commit=True)
    assert len(active) == 2 and active[0] == results[0]
    assert active[1].status == results[1].status
    assert "Superseded final acceptance flag set to false" in active[1].message
    assert "revocation" not in active[1].message


@pytest.mark.parametrize("inputs", [("a" * 64,), ("a" * 64, "b" * 64)])
def test_changed_link_fingerprints_do_not_match_a_manifest_alone(inputs):
    from scopeproof_core.reviews.ci_note import (
        check_decision_history,
        check_decision_note,
        describe_note_changes,
    )

    _, state = saved_comparison_states(final_acceptance_context=True)
    plain = NoteReference.for_inputs(state.bundle, inputs)
    linked = NoteReference.for_inputs(state.bundle, inputs, links_sha256="c" * 64)
    assert NoteReference.from_comment(plain.text()) == plain
    assert NoteReference.from_comment(linked.text()) == linked
    assert NoteReference.from_comment(linked.text()[:-1]) is None
    duplicate = linked.text() + "\nChanged links SHA-256 · " + "d" * 64
    assert NoteReference.from_comment(duplicate) is None
    assert describe_note_changes(plain.text(), linked.text()) == "Changed · test link fingerprint"
    state = append_resolution(state, ResolutionEvent(final_acceptance=True, comment=linked.text()))
    missing = check_decision_note(state, inputs, covers_commit=True)
    assert missing.status == "different" and "Reattach" in missing.message
    assert check_decision_note(
        state, inputs, covers_commit=True, links_sha256="d" * 64,
    ).status == "different"
    same, = check_decision_history(state, inputs, covers_commit=True, links_sha256="c" * 64)
    assert same.status == "match"


@pytest.mark.parametrize("field", [
    "Reviewed commit", "Criteria SHA-256", "Previous input SHA-256", "Current input SHA-256",
    "Supplied input SHA-256",
])
def test_detached_fingerprint_fields_cannot_hide_inside_another_reference(field):
    ref = NoteReference(head="a" * 40, revision=2, criteria="b" * 64, inputs=("c" * 64,))
    detached = f"  {field} · " + "d" * 64
    assert NoteReference.has_marker(detached)
    for text in (ref.text() + "\n\n" + detached, detached + "\r\n\r\n" + ref.text()):
        assert NoteReference.from_comment(text) is None
    prose = f"Compare the {field} · with the earlier report."
    assert not NoteReference.has_marker(prose)
    assert NoteReference.from_comment(prose + "\n\n" + ref.text()) == ref


@pytest.mark.parametrize("extra", [
    "Reviewed commit · " + "e" * 40, "  Reviewed commit ·", "Changed links SHA-256 ·",
    "Historical CI inputs · criteria revision",
    "  Historical CI inputs · criteria revision\t4",
    "Historical CI inputs · criteria revision\r\nPasted context",
])
def test_detached_review_context_prevents_a_false_history_match(extra):
    from scopeproof_core.reviews.ci_note import (
        check_decision_history,
        check_decision_note,
        describe_note_changes,
    )

    _, state = saved_comparison_states(final_acceptance_context=True)
    inputs = ("b" * 64,)
    original = NoteReference.for_inputs(state.bundle, inputs).text()
    assert NoteReference.has_marker(extra)
    assert NoteReference.from_comment(extra + "\n\n" + original) is None
    comment = original + "\n\n" + extra
    state = append_resolution(state, ResolutionEvent(final_acceptance=True, comment=comment))
    before = state.model_dump_json()
    assert not describe_note_changes(original, comment)
    assert check_decision_note(state, inputs, covers_commit=True).status == "unavailable"
    result, = check_decision_history(state, inputs, covers_commit=True)
    assert result.status == "unavailable" and extra not in result.message
    assert state.model_dump_json() == before


def test_only_one_intact_fingerprint_paragraph_can_be_compared():
    ref = NoteReference(head="a" * 40, revision=2, criteria="b" * 64, inputs=("c" * 64, "d" * 64))
    text = ref.text()
    assert NoteReference.from_comment(f"Rationale\n\n\n{text}") == ref
    prose = "Look for Historical CI inputs · criteria revision"
    assert not NoteReference.has_marker(prose)
    assert NoteReference.from_comment(prose + "\n\n" + text) == ref
    comment = f"Reviewer rationale\n\n{text}\n\nMore context"
    assert NoteReference.from_comment(comment.replace("\n", "\r\n")) == ref
    for invalid in (
        "", "Ordinary legacy note", text[:-1], text + "\nInjected line", f"{text}\n\n{text}",
        text.replace("Previous", "Current"), text.replace("revision 2", "revision 0"),
        text.replace("revision 2", "revision " + "9" * 5000),
        text.replace("b" * 64, "not a digest"), "Pasted inline " + text,
    ):
        assert NoteReference.from_comment(invalid) is None


@pytest.mark.parametrize("field, value, label", [
    ("head", "c" * 40, "reviewed commit"),
    ("revision", 2, "criteria revision"),
    ("criteria", "d" * 64, "criteria fingerprint"),
    ("inputs", ("e" * 64, "f" * 64), "previous input, current input"),
])
def test_compare_note_checks_each_field_and_never_falls_back_to_an_older_note(field, value, label):
    _, state = saved_comparison_states(final_acceptance_context=True)
    inputs = ("f" * 64, "e" * 64)
    ref = NoteReference.for_inputs(state.bundle, inputs)
    note = ref.model_copy(update={field: value}).text()
    state = append_resolution(state, ResolutionEvent(final_acceptance=True, comment=note))
    before = state.model_dump_json()
    assert label in compare_latest_note(state, inputs, covers_commit=True)
    assert state.model_dump_json() == before
    revoked = append_resolution(state, ResolutionEvent(final_acceptance=False, comment="Recheck"))
    assert not compare_latest_note(revoked, inputs, covers_commit=True)


@pytest.mark.parametrize("roles,advice", [
    ("11", "Replace the current file"),
    ("22", "Replace the previous file"),
    ("33", "Check both original files"),
    ("21", "Check the order"),
    ("2", "Add the previous report"),
    ("1", "attach the current one"),
])
def test_identify_the_missing_input_before_requesting_unavailable_link_sources(roles, advice):
    from scopeproof_core.reviews.ci_note import check_decision_note, describe_note_changes

    _, state = saved_comparison_states(final_acceptance_context=True)
    cited = NoteReference.for_inputs(state.bundle, ("1" * 64, "2" * 64), links_sha256="c" * 64)
    state = append_resolution(state, ResolutionEvent(final_acceptance=True, comment=cited.text()))
    attached = tuple(c * 64 for c in roles)
    check = check_decision_note(state, attached, covers_commit=True)
    assert check.status == "different" and advice in check.message
    assert "test link fingerprint" in check.message and "Reattach the reports" not in check.message
    if len(roles) == 2 and roles[0] == roles[1]:
        summary = describe_note_changes(
            cited.text(), NoteReference.for_inputs(state.bundle, attached).text(),
        )
        assert "same file fingerprint" in summary and "now the baseline" not in summary
        assert advice not in summary
    stale = check_decision_note(state, attached, covers_commit=False)
    assert "No supplied run" in stale.message and advice not in stale.message


@pytest.mark.parametrize("before, after, relationship", [
    ("12", "1", "the single file matches the previous report in the pair"),
    ("12", "2", "the single file matches the current report in the pair"),
    ("12", "3", "the single file matches neither report in the pair"),
    ("11", "1", "the single file matches both reports in the pair"),
    ("1", "12", "the previous input matches the earlier single input"),
    ("1", "21", "the current input matches the earlier single input"),
    ("1", "11", "both inputs match the earlier single input"),
    ("1", "23", "neither input matches the earlier single input"),
    ("12", "21", "previous and current inputs switched places"),
    ("12", "23", "earlier current input is now the baseline"),
])
def test_single_and_paired_inputs_preserve_the_matching_roles(before, after, relationship):
    from scopeproof_core.reviews.ci_note import describe_note_changes

    _, state = saved_comparison_states(final_acceptance_context=True)
    previous = NoteReference.for_inputs(state.bundle, tuple(c * 64 for c in before))
    attached = NoteReference.for_inputs(state.bundle, tuple(c * 64 for c in after))
    state = append_resolution(
        state, ResolutionEvent(final_acceptance=True, comment=previous.text()),
    )
    saved = state.model_dump_json()
    assert relationship in describe_note_changes(previous.text(), attached.text())
    check = compare_latest_note(state, attached.inputs, covers_commit=True)
    assert relationship in check and "match the attached inputs" not in check
    assert all(digest not in check for digest in (*previous.inputs, *attached.inputs))
    assert state.model_dump_json() == saved


@pytest.mark.parametrize("change", [{"head": "b" * 40}, {"revision": 70}, {"criteria": "f" * 64}])
def test_input_roles_do_not_recommend_attachments_for_a_different_review_context(change):
    _, state = saved_comparison_states(final_acceptance_context=True)
    pair = ("1" * 64, "2" * 64)
    note = NoteReference.for_inputs(state.bundle, pair).model_copy(update=change)
    saved = append_resolution(state, ResolutionEvent(final_acceptance=True, comment=note.text()))
    for covers in (True, False):
        feedback = compare_latest_note(saved, pair[1:], covers_commit=covers)
        assert "Add the previous report" not in feedback
        assert "differ" in feedback
        expected = "Check the commit and criteria" if covers else "No supplied run covers"
        assert expected in feedback


@pytest.mark.parametrize("before, after, expected", [
    ("12", "21", "previous and current inputs switched places"),
    ("12", "23", "earlier current input is now the baseline"),
    ("12", "13", "Changed · current input"),
    ("1", "12", "input count (1 → 2)"),
    ("12", "1", "input count (2 → 1)"),
])
def test_history_distinguishes_reordered_pairs_from_a_new_baseline(before, after, expected):
    from scopeproof_core.reviews.ci_note import describe_note_changes

    def comment(order):
        return NoteReference(
            head="c" * 40, revision=2, criteria="d" * 64,
            inputs=tuple(name * 64 for name in order),
        ).text()

    assert expected in describe_note_changes(comment(before), comment(after))
    assert not describe_note_changes("Legacy note", comment(after))
