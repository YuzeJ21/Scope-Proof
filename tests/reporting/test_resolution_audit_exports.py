"""Recipient-visible audit metadata and authority distinctions in readable reports."""

import html
import re
from datetime import datetime

import pytest

from scopeproof_core.demo import build_demo_review
from scopeproof_core.reporting.exporters import (
    export_csv,
    export_html,
    export_json,
    export_markdown,
)
from scopeproof_core.reviews.lifecycle import append_resolution, new_review_state
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.resolution_audit_fixture import changed_requirement_history, resolution_audit_state


@pytest.mark.parametrize("revoked", [False, True])
def test_legacy_acceptance_predates_a_later_decision_without_rewriting_history(tmp_path, revoked):
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from tests.resolution_audit_fixture import legacy_decision_after_acceptance

    store = JsonReviewStore(tmp_path)
    original = legacy_decision_after_acceptance(revoked=revoked)
    path = store.save(original)
    state = store.load(original.review.review_id)
    before = path.read_bytes(), export_json(state), export_csv(state)
    message = "Final acceptance at event 2 predates AC-01 at event 3"
    later = "This decision was recorded after final acceptance at event 2"
    for kind, export in (("markdown", export_markdown), ("html", export_html)):
        report = export(state)
        summary = report.split("Criteria Source", 1)[0].replace("\\", "")
        history = audit_text(report, kind)
        assert (message in summary) == (not revoked)
        assert (message in history) == (not revoked)
        assert (later in history) == (not revoked)
    focused = list(resolution_history_rows(state, active_criterion_id="AC-01"))
    assert (later in str(focused[-1][2])) == (not revoked)
    assert state.review.final_acceptance == (not revoked)
    assert state == original
    assert before == (path.read_bytes(), export_json(state), export_csv(state))
    if not revoked:
        withdrawn = append_resolution(state, ResolutionEvent(final_acceptance=False))
        report = export_html(withdrawn)
        assert message not in report.split("<h2>Criteria Source</h2>")[0]
        assert message in audit_text(report, "html")


def test_acceptance_order_is_revision_local_and_resets_at_each_review_decision():
    from scopeproof_core.resolution_events import acceptance_order_notes
    from tests.gates.test_history_event_validation import mixed_history

    events = mixed_history().resolution_events
    assert not acceptance_order_notes(events)
    signed = next(i for i, event in enumerate(events, 1) if event.criteria_revision_number == 1
                  and event.criterion_id is None)
    later = ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED, criteria_revision_number=1,
    )
    events.append(later)
    notes = acceptance_order_notes(events)
    assert set(notes) == {signed, len(events)}
    assert f"AC-01 at event {len(events)}" in notes[signed]
    events.append(ResolutionEvent(final_acceptance=True, criteria_revision_number=1))
    events.append(later.model_copy(update={"event_id": "another"}))
    assert f"after final acceptance at event {len(events) - 1}" in acceptance_order_notes(
        events,
    )[len(events)]


def test_html_links_only_current_decisions_to_their_recorded_event():
    state = resolution_audit_state()
    state.resolution_events[-1].event_id = '">hostile<'
    before = state.model_dump_json(), export_json(state), export_csv(state)
    report = export_html(state)
    summary, rest = report.split("<h2>Criteria Source</h2>")
    assert "Recorded final acceptance:</strong> No" in summary
    assert re.findall(r'href="#resolution-event-([0-9]+)"', summary) == ["8"]
    matrix = rest.split('aria-label="Evidence matrix"', 1)[1].split("</tbody>", 1)[0]
    assert re.findall(r'href="#resolution-event-([0-9]+)"', matrix) == ["3", "4", "5", "6"]
    for i in range(1, 9):
        assert report.count(f'id="resolution-event-{i}"') == 1
    assert '">hostile<' not in report
    assert (state.model_dump_json(), export_json(state), export_csv(state)) == before


def test_html_reused_and_removed_ids_never_inherit_previous_decision_links():
    state = changed_requirement_history()
    report = export_html(state)
    assert re.findall(r'href="#resolution-event-([0-9]+)"', report) == ["9"]
    assert 'id="resolution-event-8"' in report
    assert 'id="resolution-event-9"' in report
    empty = new_review_state(build_demo_review())
    for snapshot in (state.bundle, state.analysis_history[-1], empty):
        assert "resolution-event-" not in export_html(snapshot)


def audit_text(report: str, kind: str) -> str:
    marker = "## Resolution History" if kind == "markdown" else "<h2>Resolution History</h2>"
    assert marker in report
    section = report.split(marker, 1)[1]
    section = section.split("\n## " if kind == "markdown" else "<h2>", 1)[0]
    visible = html.unescape(re.sub(r"<[^>]*>", " ", section))
    return " ".join(re.sub(r"\\(.)", r"\1", visible).replace("**", "").split())


@pytest.mark.parametrize(
    ("kind", "exporter"), [("markdown", export_markdown), ("html", export_html)],
)
def test_readable_history_retains_all_recorded_metadata_in_append_order(kind, exporter):
    state = resolution_audit_state()
    text = audit_text(exporter(state), kind)
    ids = ["r1-old-accept", "r2-old-change", "r2-current-accept", "r2-ac02-accept",
           "r2-ac03-accept", "r2-ac04-accept", "r2-final-true", "r2-final-false"]
    positions = [text.index(event_id) for event_id in ids]
    assert positions == sorted(positions)
    for value in (
        "Event ID", "Event status", "Criteria revision", "Target", "Recorded outcome",
        "Asserted reviewer", "Recorded at (as recorded)", "Reviewer note",
        "Evidence URL (as recorded)", "Claimed evidence level", "Runtime evidence link",
        "Constructed prior reviewer", "Constructed current reviewer", "2027-01-01T00:00:00+00:00",
        "2026-10-31T10:00:00-04:00",
        "https://example.test/current-observation?case=1&mode=recorded",
        "final_acceptance=true", "final_acceptance=false",
    ):
        assert value in text


@pytest.mark.parametrize(
    ("kind", "exporter"), [("markdown", export_markdown), ("html", export_html)],
)
def test_status_follows_target_revision_and_append_order_instead_of_time(kind, exporter):
    text = audit_text(exporter(resolution_audit_state()), kind)
    blocks = re.split(r"Event ID:?\s+", text)[1:]
    assert len(blocks) == 8
    expected = [
        ("r1-old-accept", "Prior revision", "1"),
        ("r2-old-change", "Superseded", "2"),
        ("r2-current-accept", "Current", "2"),
        ("r2-ac02-accept", "Current", "2"),
        ("r2-ac03-accept", "Current", "2"),
        ("r2-ac04-accept", "Current", "2"),
        ("r2-final-true", "Superseded", "2"),
        ("r2-final-false", "Current", "2"),
    ]
    for block, (event_id, status, revision) in zip(blocks, expected, strict=True):
        assert block.startswith(event_id + " ")
        assert re.search(rf"Event status:?\s+{status}\b", block)
        assert re.search(rf"Criteria revision:?\s+{revision}\b", block)


@pytest.mark.parametrize(
    ("kind", "exporter"), [("markdown", export_markdown), ("html", export_html)],
)
def test_empty_saved_history_is_distinct_from_unavailable_bundle_history(kind, exporter):
    state = new_review_state(build_demo_review())
    empty = audit_text(exporter(state), kind)
    unavailable = audit_text(exporter(state.bundle), kind)
    assert "No resolution events were recorded" in empty
    assert "unavailable" not in empty
    assert "Full resolution history is unavailable" in unavailable
    assert "No resolution events were recorded" not in unavailable


@pytest.mark.parametrize(
    ("kind", "exporter"), [("markdown", export_markdown), ("html", export_html)],
)
def test_historical_bundle_does_not_borrow_parent_resolution_history(kind, exporter):
    state = resolution_audit_state()
    text = audit_text(exporter(state.analysis_history[0]), kind)
    assert "Full resolution history is unavailable" in text
    assert "r1-old-accept" not in text
    assert "r2-current-accept" not in text


@pytest.mark.parametrize(
    ("kind", "exporter"), [("markdown", export_markdown), ("html", export_html)],
)
def test_naive_legacy_time_and_explicit_empty_optional_value_remain_visible(kind, exporter):
    state = append_resolution(new_review_state(build_demo_review()), ResolutionEvent(
        event_id="constructed-naive-empty", criterion_id="AC-01",
        decision=HumanDecision.CHANGE_REQUIRED, reviewer="Constructed timezone-unknown actor",
        timestamp=datetime(2025, 1, 2, 3, 4, 5), evidence_url="",
    ))
    text = audit_text(exporter(state), kind)
    assert "2025-01-02T03:04:05 (timezone not recorded)" in text
    assert re.search(r"Evidence URL \(as recorded\):?\s+Empty value recorded", text)
    assert re.search(r"Claimed evidence level:?\s+Not recorded", text)
    assert re.search(r"Runtime evidence link:?\s+Not recorded", text)


def test_prior_decision_explains_the_confirmed_requirement_change_without_carrying_it(tmp_path):
    state = changed_requirement_history()
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes()
    original = state.model_dump_json(), export_json(state), export_csv(state)
    label = "Requirement in confirmed revision 3"
    for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
        text = audit_text(exporter(store.load(state.review.review_id)), kind)
        blocks = re.split(r"Event ID:?\s+", text)[1:]
        assert len(blocks) == 9
        for block in blocks[:3]:
            assert label in block and "Wording changed" in block
            assert "Required evidence E1 → E3" in block
            assert "Reassess AC-01" in block
        assert state.analysis_history[0].criteria[0].text not in text
        assert "AC-02 is absent" in blocks[3] and "No replacement inferred" in blocks[3]
        assert label not in blocks[4]  # An order change alone does not change this requirement.
        assert "Priority should have → must have" in blocks[5]
        assert all(label not in block for block in blocks[6:])
    assert original == (state.model_dump_json(), export_json(state), export_csv(state))
    assert label not in original[1] and label not in original[2]
    assert path.read_bytes() == before


def test_historical_signoff_lists_requirement_ids_new_changed_or_absent_in_current_scope():
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    state = changed_requirement_history()
    before = state.model_dump_json(), export_json(state), export_csv(state)
    label = "Scope from revision 2 to confirmed revision 3"
    summary = "New IDs · AC-05 | Changed definitions · AC-01, AC-04 | Absent IDs · AC-02"
    rows = list(resolution_history_rows(state))
    assert [(pos, dict(fields)[label]) for pos, _, fields in rows if label in dict(fields)] == [
        (7, summary), (8, summary),
    ]
    for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
        blocks = re.split(r"Event ID:?\s+", audit_text(exporter(state), kind))[1:]
        for block in blocks[6:8]:
            assert label in block and summary in block
            assert "AC-03" not in block
        assert "final_acceptance=true" in blocks[6]
        assert "final_acceptance=false" in blocks[7]
        assert label not in blocks[-1]
        # Both pairs have timestamps in reverse order. A reused ID in a newer
        # revision cannot replace the last decision on the earlier definition.
        assert "Replaced by event 3 for this target" in blocks[1]
        assert "Replaced by event 8 for this target" in blocks[6]
        for index in (0, 2, 3, 4, 5, 7):
            assert "Last recorded decision for this target" in blocks[index]
        assert "Decision order in revision 1" in blocks[0]
        assert all("Decision order in revision 2" in block for block in blocks[1:8])
        assert "Decision order" not in blocks[-1]
    assert before == (state.model_dump_json(), export_json(state), export_csv(state))


def test_prior_final_decisions_distinguish_changed_source_from_changed_criteria(tmp_path):
    from scopeproof_core.reviews.lifecycle import revise_criteria
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from tests.resolution_audit_fixture import unchanged_criteria_history

    state = unchanged_criteria_history(change_source=True)
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes(), state.model_dump_json(), export_json(state), export_csv(state)
    message = (
        "The requirements source text differs between these revisions. "
        "Confirmed criterion definitions and order are unchanged."
    )

    def mentions(review):
        return [(n, key) for n, _, fields in resolution_history_rows(review)
                for key, value in fields if value == message]

    label = "Scope from revision 2 to confirmed revision 3"
    assert mentions(state) == [(7, label), (8, label)]
    for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
        text = audit_text(exporter(state), kind)
        assert text.count(message) == 2
        assert "Changed definitions" not in text and "Reassess AC-" not in text
        assert "Constructed revised requirements" not in text
        assert "A new description" not in text
    assert before == (
        path.read_bytes(), state.model_dump_json(), export_json(state), export_csv(state),
    )
    assert not mentions(unchanged_criteria_history(change_source=False))
    assert not mentions(revise_criteria(state, state.criteria_revision.criteria, "Draft"))
    state.analysis_history[1].criteria_revision_number = "unknown"
    assert not mentions(state)


def test_cited_junit_zero_assertion_warning_follows_only_its_saved_case(tmp_path):
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from tests.reporting.test_junit_correction import CASE1, CASE2, correction_state, moved

    state = correction_state(
        b'<testsuite><testcase name="privateCase" assertions="0"/>'
        b'<testcase name="other" assertions="2"/></testsuite>'
    )
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED, reviewer="Constructed",
        comment=f"Inspect {CASE1} and {CASE2}.",
    ))
    state = moved(state)
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes()
    restored = store.load(state.review.review_id)
    note, = [v for _, _, fields in resolution_history_rows(restored)
             for k, v in fields if k == "Saved JUnit case references"]
    assert "passed · AC-03 · Reported zero assertions" in note
    assert "passed · AC-02" in note and note.count("Reported zero assertions") == 1
    assert "privateCase" not in note
    for kind, export in (("html", export_html), ("markdown", export_markdown)):
        assert note in audit_text(export(restored), kind)
    assert restored.bundle.gate == state.bundle.gate and before == path.read_bytes()


def test_junit_citations_use_saved_links_in_only_the_owning_revision(tmp_path):
    from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
    from scopeproof_core.reviews.lifecycle import confirm_criteria, revise_criteria
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from tests.junit_audit_fixture import overlapping_junit_reports
    from tests.reporting.test_junit_correction import CASE1, CASE2, correct, mappings
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = append_resolution(overlapping_junit_reports(), ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.CHANGE_REQUIRED, reviewer="Constructed",
        comment=f"Inspect {CASE2} and suite-0001-case-0999. Recheck {CASE2}.",
    ))
    state = correct(state, mappings(("AC-01", [CASE1, CASE2])))
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes(), export_csv(state), export_json(state)

    def notices(review, target=None):
        return [v for _, _, fields in resolution_history_rows(review, active_criterion_id=target)
                for k, v in fields if k == "Saved JUnit case references"]

    current, = notices(store.load(state.review.review_id), "AC-02")
    assert "Current revision 1" in current and "at decision time" in current
    assert "Multiple imports" in current and current.count(CASE2) == 1
    assert "constructed-junit-import · failure · AC-01" in current
    assert "additional-report · passed · Unassigned" in current
    assert "suite-0001-case-0999 · No saved case" in current
    assert "CONSTRUCTED failure" not in current and "private" not in current
    assert notices(state, "AC-01") == []
    for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
        assert current in audit_text(exporter(state), kind)
    assert before == (path.read_bytes(), export_csv(state), export_json(state))

    withdrawn = _withdraw(state)
    assert "constructed-junit-import · failure · Withdrawn" in notices(withdrawn)[0]
    revision = revise_criteria(withdrawn, state.criteria_revision.criteria, "New source")
    assert not notices(revision)
    confirmed = confirm_criteria(revision, build_criteria_source_provenance(
        source_uri="https://example.test/requirements", source_revision="2",
        source_text="New source", criteria=revision.criteria_revision.criteria,
        confirmed_by="Constructed owner", confirmed_at=revision.criteria_revision.created_at,
    ))
    historical, = notices(confirmed)
    assert "Retained revision 1" in historical and "Withdrawn" in historical
    assert notices(confirmed, "AC-02") == []


@pytest.mark.parametrize("same,changed,expected", [
    (False, False, "Different set of JUnit artifacts since retained revision 1"),
    (True, True, "JUnit assignment changed since retained revision 1"),
    (True, False, ""),
])
def test_reused_case_warnings_stay_with_the_decision_after_export_and_revision(
    tmp_path, monkeypatch, same, changed, expected,
):
    from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
    from scopeproof_core.reviews.junit_audit import locate_junit_cases
    from scopeproof_core.reviews.lifecycle import confirm_criteria, revise_criteria
    from scopeproof_core.reviews.resolution_history import SAVED_CASES, resolution_history_rows
    from tests.junit_audit_fixture import revised_junit_state
    from tests.reporting.test_junit_correction import CASE1, CASE2

    state = revised_junit_state(same_report=same, changed_link=changed)
    case = CASE1 if changed else CASE2
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment=f"Inspect {case}." if criterion.criterion_id == "AC-02" else "No case cited.",
        ))
    state = append_resolution(state, ResolutionEvent(
        final_acceptance=True, comment=f"Review {case} and recheck {case}.",
    ))
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes(), export_csv(state), export_json(state)

    def notes(review, target=None):
        return [dict(fields)[SAVED_CASES] for _, _, fields in resolution_history_rows(
            review, active_criterion_id=target,
        ) if SAVED_CASES in dict(fields)]

    scans = []

    def track(bundle, keys):
        scans.append((bundle.criteria_revision_number, keys))
        return locate_junit_cases(bundle, keys)

    monkeypatch.setattr("scopeproof_core.reviews.resolution_history.locate_junit_cases", track)
    restored = store.load(state.review.review_id)
    first, last = notes(restored)
    assert scans == [(1, (case,)), (2, (case,))]
    assert notes(restored, "AC-02") == [first] and first == last
    assert first.count(case) == 1 and "current-report" in first
    assert ("since retained revision" in first) == bool(expected)
    if expected:
        assert expected in first
    if not same:
        assert "current-report · passed · AC-02" in first
        assert "cannot establish a rerun" in first
        assert "replacement" not in first and "failure" not in first
    for kind, export in (("html", export_html), ("markdown", export_markdown)):
        assert audit_text(export(restored), kind).count(first) == 2
    assert before == (path.read_bytes(), export_csv(restored), export_json(restored))

    draft = revise_criteria(restored, restored.bundle.criteria, restored.bundle.source_text)
    assert not notes(draft)
    third = confirm_criteria(draft, build_criteria_source_provenance(
        source_uri="https://example.test/requirements", source_revision="3",
        source_text=draft.criteria_revision.source_text, criteria=draft.criteria_revision.criteria,
        confirmed_by="Constructed owner", confirmed_at=draft.criteria_revision.created_at,
    ))
    assert notes(third) == [first.replace("Current revision", "Retained revision")] * 2
    third.analysis_history[0].criteria_revision_number = "unknown"
    assert all("since retained revision" not in n for n in notes(third))


def test_prior_junit_mentions_cannot_borrow_imports_from_a_later_revision():
    from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
    from scopeproof_core.importers.junit import JUnitMappingSelection, build_junit_evidence_import
    from scopeproof_core.reviews.lifecycle import (
        append_junit_evidence_import,
        attach_analysis,
        confirm_criteria,
        revise_criteria,
    )
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from tests.junit_audit_fixture import JUNIT_AUDIT_XML, junit_audit_state
    from tests.reporting.test_junit_correction import CASE2

    base = junit_audit_state().bundle.model_copy(update={"junit_evidence_imports": []})
    note = " ".join([CASE2, *(f"suite-0002-case-000{i}" for i in range(1, 7))])

    def decide(review):
        return append_resolution(review, ResolutionEvent(
            criterion_id="AC-02", decision=HumanDecision.CHANGE_REQUIRED,
            reviewer="Constructed", comment=note,
        ))

    prior = decide(new_review_state(base))
    draft = revise_criteria(prior, base.criteria, base.source_text)
    confirmed = confirm_criteria(draft, build_criteria_source_provenance(
        source_uri="https://example.test/requirements", source_revision="2",
        source_text=base.source_text, criteria=base.criteria, confirmed_by="Constructed owner",
        confirmed_at=draft.criteria_revision.created_at,
    ))
    state = decide(attach_analysis(confirmed, base.model_copy(update={"review": confirmed.review})))
    state = append_junit_evidence_import(state, build_junit_evidence_import(
        state, JUNIT_AUDIT_XML, [JUnitMappingSelection(scope_id=CASE2, criterion_id="AC-02")],
        importer="Constructed", import_id="later-import",
    ))
    notices = {i: v for i, _, fields in resolution_history_rows(state)
               for k, v in fields if k == "Saved JUnit case references"}
    assert set(notices) == {1, 2}
    assert "later-import" not in notices[1] and "No saved case" in notices[1]
    assert "later-import · failure · AC-02" in notices[2]
    assert "2 more case IDs" in notices[2] and "suite-0002-case-0006" not in notices[2]
    state.analysis_history[0].criteria_revision_number = "unknown"
    assert "revision unavailable" in dict(next(resolution_history_rows(state))[2])[
        "Saved JUnit case references"
    ]


def test_history_compares_observation_details_only_by_explicit_links(tmp_path):
    from scopeproof_core.gates.validation import validated_review_state
    from scopeproof_core.reviews.lifecycle import revise_criteria
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from tests.resolution_audit_fixture import repeated_observation_history

    state = repeated_observation_history()
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes(), export_csv(state), export_json(state)

    def changes(review):
        return [(i, k, v) for i, _, fields in resolution_history_rows(review)
                for k, v in fields if k.startswith("Observation comparison")]

    first, second = changes(store.load(state.review.review_id))
    assert first[:2] == (3, "Observation comparison with event 1")
    assert first[2] == "Changed details · environment, result, evidence level, limitations"
    assert second[:2] == (4, "Observation comparison with event 3")
    assert "Same recorded details" in second[2] and "separate execution" in second[2]
    for kind, exporter in (("markdown", export_markdown), ("html", export_html)):
        text = audit_text(exporter(state), kind)
        assert all(k in text and v in text for _, k, v in (first, second))
        assert "Private" not in text and "example.test/run" not in text
    assert before == (path.read_bytes(), export_csv(state), export_json(state))
    assert not changes(revise_criteria(state, state.criteria_revision.criteria, "Draft"))
    state.resolution_events[2].runtime_evidence_id = state.resolution_events[3].runtime_evidence_id
    assert "same observation" in changes(validated_review_state(state))[-1][2]
    state.resolution_events[2].runtime_evidence_id = None
    legacy = validated_review_state(state)
    assert len(changes(legacy)) == 2
    assert all("missing observation link" in v for _, _, v in changes(legacy))


def test_historical_note_ids_require_the_exact_recorded_revision(tmp_path):
    from scopeproof_core.reviews.lifecycle import revise_criteria
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    state = changed_requirement_history()
    state.resolution_events[1].comment = "AC-02, AC-06 and EV-AC-99-01"
    state.resolution_events[6].comment = (
        "Reviewed AC-01 AC-02 ac-05 AC-91 AC-05 https://example.org/AC-97"
    )
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes(), export_csv(state), export_json(state)
    label = "IDs outside recorded revision 2"

    def notices(review):
        return [(i, value) for i, _, fields in resolution_history_rows(review)
                for key, value in fields if key == label]

    saved = store.load(state.review.review_id)
    assert notices(saved) == [(2, "AC-06"), (7, "AC-05, AC-91")]
    for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
        text = audit_text(exporter(saved), kind)
        assert text.count(label) == 2
        assert "AC-05, AC-91" in text
    assert before == (path.read_bytes(), export_csv(saved), export_json(saved))
    assert not notices(revise_criteria(saved, saved.criteria_revision.criteria, "Draft"))
    saved.analysis_history[1].criteria_revision_number = "unknown"
    assert not notices(saved)


def test_active_revision_checks_only_missing_note_ids_against_current_findings(tmp_path):
    from scopeproof_core.reviews.lifecycle import revise_criteria
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    state = resolution_audit_state()
    state.resolution_events[0].comment = "EV-AC-01-70 AC-91"
    state.analysis_history[0].resolutions[0].comment = state.resolution_events[0].comment
    state.resolution_events[1].comment = "EV-AC-01-01 EV-AC-01-99 EV-AC-01-99 AC-89"
    state.resolution_events[6].comment = "AC-01 EV-AC-01-01"
    state.resolution_events[7].comment = "AC-90 EV-AC-01-77 EV-AC-01-66"
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes(), export_csv(state), export_json(state)
    missing = "Candidate IDs absent from current findings"
    outside = "IDs outside this criteria revision"

    def notices(review):
        return [(i, key, value) for i, _, fields in resolution_history_rows(review)
                for key, value in fields if key in (missing, outside)]

    assert notices(store.load(state.review.review_id)) == [
        (2, outside, "AC-89"), (2, missing, "EV-AC-01-99"),
        (8, outside, "AC-90"), (8, missing, "EV-AC-01-77, EV-AC-01-66"),
    ]
    for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
        text = audit_text(exporter(state), kind)
        assert text.count(missing) == text.count(outside) == 2
        assert "EV-AC-01-77, EV-AC-01-66" in text
    assert before == (path.read_bytes(), export_csv(state), export_json(state))
    assert not notices(revise_criteria(state, state.criteria_revision.criteria, "Draft"))


@pytest.mark.parametrize("direction", ["added", "removed", "unavailable", "unchanged"])
def test_cited_line_reports_changed_context_and_static_marker_without_old_source(
    tmp_path, direction,
):
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from tests.resolution_audit_fixture import unchanged_criteria_history

    state = unchanged_criteria_history(change_source=True)
    eid = "EV-AC-01-02"
    state.resolution_events[6].comment = f"Inspect {eid}"
    earlier = state.analysis_history[1]
    old, new = [
        next(e for e in b.evidence if e.evidence_id == eid) for b in (earlier, state.bundle)
    ]
    assert old.excerpt == new.excerpt
    if direction == "added":
        old.context_excerpt = "# private old context\n" + old.excerpt
        new.context_excerpt = "@pytest.mark.skipif(condition)\n" + new.excerpt
    elif direction == "removed":
        old.context_excerpt = "@pytest.mark.xfail(reason='private old context')\n" + old.excerpt
    elif direction == "unavailable":
        old.context_excerpt = None

    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes(), export_json(state), export_csv(state)
    saved = store.load(state.review.review_id)

    def changes(review):
        return [value for pos, _, fields in resolution_history_rows(review) if pos == 7
                for label, value in fields if label.startswith("Candidate references")]

    notices = changes(saved)
    if direction == "unchanged":
        assert not notices
    else:
        notice, = notices
        assert notice.startswith(f"{eid} · Changed recorded context")
        assert ("@pytest.mark.skipif can indicate a skip" in notice) == (direction == "added")
        assert ("earlier test warning" in notice) == (direction == "removed")
        for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
            text = audit_text(exporter(saved), kind)
            assert notice in text
            assert "private old context" not in text
    assert before == (path.read_bytes(), export_json(saved), export_csv(saved))
    saved.analysis_history[1].criteria_revision_number = "unknown"
    assert not changes(saved)


def test_draft_citation_check_uses_only_the_last_known_analysis_and_confirmed_ids():
    from scopeproof_core.reviews.resolution_history import draft_candidate_changes

    state = changed_requirement_history()
    ids = ("EV-AC-01-01", "EV-AC-01-02", "EV-AC-01-99")
    before = state.model_dump_json()
    messages = draft_candidate_changes(state, ids)
    assert messages[0] == "Candidate changes since retained revision 2 · Current revision 3"
    assert any("EV-AC-01-02 · Changed line range, excerpt" in text for text in messages)
    assert any("Wording changed" in text for text in messages)
    assert all("EV-AC-01-99" not in text for text in messages)
    assert state.model_dump_json() == before
    assert not draft_candidate_changes(state, ())
    from tests.resolution_audit_fixture import unchanged_criteria_history
    unchanged = unchanged_criteria_history(change_source=False)
    assert not draft_candidate_changes(unchanged, ids)
    state.analysis_history[-1].criteria_revision_number = "unknown"
    assert not draft_candidate_changes(state, ids)


def test_saved_candidate_warning_follows_the_cited_revision_pair_not_the_latest_analysis(tmp_path):
    from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
    from scopeproof_core.reviews.lifecycle import confirm_criteria, revise_criteria
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    state = append_resolution(changed_requirement_history(), ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED,
        comment="Compare EV-AC-01-02 and EV-AC-01-02. See https://example.test/EV-AC-01-03",
    ))
    state.analysis_history[-1].evidence[1].excerpt = "private prior text"
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    state = store.load(state.review.review_id)
    before = path.read_bytes(), export_csv(state), export_json(state)
    label = "Candidate changes from retained revision 2 to decision revision 3"

    def notices(review, target=None):
        return [v for _, _, fields in resolution_history_rows(review, active_criterion_id=target)
                for k, v in fields if k == label]

    notice, = notices(state)
    assert notices(state, "AC-01") == [notice] and not notices(state, "AC-02")
    assert notice.count("EV-AC-01-02") == 1 and "EV-AC-01-03" not in notice
    assert "Changed line range, excerpt" in notice and "Wording changed" in notice
    assert "Required evidence" in notice
    for kind, export in (("html", export_html), ("markdown", export_markdown)):
        text = audit_text(export(state), kind)
        assert text.count(label) == 1 and notice in text
        assert "private prior text" not in text
    assert before == (path.read_bytes(), export_csv(state), export_json(state))

    draft = revise_criteria(state, state.criteria_revision.criteria, "New requirements")
    assert not notices(draft)
    revised = confirm_criteria(draft, build_criteria_source_provenance(
        source_uri="https://example.test/requirements", source_revision="4",
        source_text=draft.criteria_revision.source_text, criteria=draft.criteria_revision.criteria,
        confirmed_by="Constructed owner", confirmed_at=draft.criteria_revision.created_at,
    ))
    assert notices(revised) == [notice]
    revised.analysis_history[-2].criteria_revision_number = "unknown"
    assert not notices(revised)


@pytest.mark.parametrize("revoke", [False, True])
def test_reused_candidate_appears_in_recorded_acceptance_and_revocation(revoke):
    from tests.saved_comparison_fixture import saved_comparison_states

    accepted, pending = saved_comparison_states(final_acceptance_context=True, foreign_history=True)
    state = accepted if revoke else pending
    state.analysis_history[0].evidence[0].excerpt = "private previous source"
    state = append_resolution(state, ResolutionEvent(
        final_acceptance=not revoke, comment="Check EV-AC-01-01.",
    ))
    before = state.model_dump_json()
    for kind, export in (("html", export_html), ("markdown", export_markdown)):
        text = audit_text(export(state), kind)
        assert "Candidate changes from retained revision 1 to decision revision 2" in text
        assert "EV-AC-01-01 · Changed commit, excerpt" in text
        assert "private previous source" not in text
    assert state.model_dump_json() == before and state.review.final_acceptance is not revoke


def test_history_flags_shifted_or_missing_candidate_references_without_exporting_old_code(tmp_path):
    from scopeproof_core.reviews.lifecycle import revise_criteria
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    state = changed_requirement_history()
    old = state.analysis_history[1]
    old.evidence[1].excerpt = "private prior candidate excerpt"
    state.resolution_events[1].comment = "Compare EV-AC-01-02 to EV-AC-01-01."
    state.resolution_events[6].comment = "EV-AC-01-03 EV-AC-02-01 EV-AC-01-99 EV-AC-01-03"
    record = JsonReviewStore(tmp_path)
    path = record.save(state)
    before = path.read_bytes(), export_csv(state), export_json(state)
    label = "Candidate references from revision 2 to confirmed revision 3"

    def changes(saved):
        return {i: value for i, _, fields in resolution_history_rows(saved)
                for key, value in fields if key == label}

    notices = changes(record.load(state.review.review_id))
    assert set(notices) == {2, 7}
    assert "EV-AC-01-02 · Changed line range, excerpt" in notices[2]
    assert "EV-AC-01-01" not in notices[2]
    assert notices[7].count("EV-AC-01-03") == 1
    assert "Changed type, level, file, line range, excerpt" in notices[7]
    assert "EV-AC-02-01 · Absent from current findings" in notices[7]
    assert "EV-AC-01-99 · Absent from retained findings" in notices[7]
    for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
        text = audit_text(exporter(state), kind)
        assert text.count(label) == 2
        assert all(value in text for value in notices.values())
        assert "private prior candidate excerpt" not in text
    assert before == (path.read_bytes(), export_csv(state), export_json(state))
    assert not changes(revise_criteria(state, state.criteria_revision.criteria, "Draft"))
    old.criteria_revision_number = "unknown"
    assert not changes(state)


def test_order_only_fingerprint_change_is_explained_at_signoff_without_changed_definitions():
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from scopeproof_core.schemas.models import normalized_criteria_sha256
    from tests.resolution_audit_fixture import reordered_requirement_history

    state = reordered_requirement_history()
    original = state.model_dump_json(), export_json(state), export_csv(state)
    earlier = state.analysis_history[1].criteria
    assert normalized_criteria_sha256(earlier) != normalized_criteria_sha256(state.bundle.criteria)
    label = "Scope from revision 2 to confirmed revision 3"
    message = (
        "Criterion definitions are unchanged. The new order changes the criteria fingerprint. "
        "Position 2 previously held AC-02 and now holds AC-03."
    )
    rows = list(resolution_history_rows(state))
    assert [(n, value) for n, _, fields in rows for k, value in fields if k == label] == [
        (7, message), (8, message),
    ]
    for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
        text = audit_text(exporter(state), kind)
        assert text.count(message) == 2
        assert "Reassess AC-" not in text and "Changed definitions" not in text
        assert message not in audit_text(exporter(changed_requirement_history()), kind)
    assert original == (state.model_dump_json(), export_json(state), export_csv(state))


def test_historical_reference_checks_only_its_retained_criteria_fingerprint(tmp_path):
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from scopeproof_core.schemas.models import normalized_criteria_sha256
    from tests.resolution_audit_fixture import prior_note_history

    state = prior_note_history()
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes(), export_json(state), export_csv(state)
    digest = normalized_criteria_sha256(state.analysis_history[1].criteria)

    def notices(record):
        return [(pos, value) for pos, _, fields in resolution_history_rows(record)
                for label, value in fields if label == "CI reference check"]

    warning = (
        "The cited criteria fingerprint differs from retained revision 2. "
        f"Retained SHA-256 · {digest}"
    )
    assert notices(store.load(state.review.review_id)) == [(8, warning)]
    for kind, exporter in (("html", export_html), ("markdown", export_markdown)):
        blocks = re.split(r"Event ID:?\s+", audit_text(exporter(state), kind))[1:]
        assert "CI reference check" not in blocks[6]
        assert warning in blocks[7] and "Differs from the active review" not in blocks[7]
    assert before == (path.read_bytes(), export_json(state), export_csv(state))
    state.analysis_history[1].criteria_revision_number = "unknown"
    assert not notices(state)
    assert warning not in export_html(state)


def test_historical_scope_comparison_requires_a_known_revision_and_confirmed_current_set():
    from scopeproof_core.gates.validation import validated_review_state
    from scopeproof_core.reviews.lifecycle import revise_criteria
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    def comparisons(state):
        return [value for _, _, fields in resolution_history_rows(validated_review_state(state))
                for label, value in fields if label.startswith("Scope from revision")]

    state = changed_requirement_history()
    draft = revise_criteria(state, state.criteria_revision.criteria[:1], "Unconfirmed edit")
    assert comparisons(draft) == []
    state.analysis_history[1].criteria_revision_number = "unknown"
    unavailable = "Earlier requirement set unavailable. No comparison inferred."
    assert comparisons(state) == [unavailable, unavailable]


def test_requirement_comparison_never_guesses_revision_or_uses_unconfirmed_changes():
    from scopeproof_core.gates.validation import validated_review_state
    from scopeproof_core.reviews.lifecycle import revise_criteria
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    state = changed_requirement_history()
    state.analysis_history[0].criteria_revision_number = "unknown"
    state = validated_review_state(state)
    rows = list(resolution_history_rows(state))
    label = "Requirement in confirmed revision 3"
    assert "Earlier definition unavailable" in dict(rows[0][2])[label]
    assert "Wording changed" in dict(rows[1][2])[label]
    assert state.resolution_events[-1] == rows[-1][1]
    active, = list(resolution_history_rows(state, active_criterion_id="AC-01"))
    assert active == rows[-1]
    draft = revise_criteria(state, state.criteria_revision.criteria[:1], "Unconfirmed edit")
    assert not any(
        key.startswith("Requirement in confirmed revision")
        for _, _, fields in resolution_history_rows(draft) for key, _ in fields
    )


def test_readable_exports_preserve_full_state_machine_formats_and_saved_bytes(tmp_path):
    state = resolution_audit_state()
    store = JsonReviewStore(tmp_path)
    store.save(state)
    path = tmp_path / f"{state.review.review_id}.json"
    before = state.model_dump(mode="json")
    saved = path.read_bytes()
    json_text, csv_text = export_json(state), export_csv(state)
    export_markdown(state)
    export_html(state)
    assert state.model_dump(mode="json") == before
    assert path.read_bytes() == saved
    assert export_json(state) == json_text
    assert export_csv(state) == csv_text


@pytest.mark.parametrize(
    ("kind", "exporter"), [("markdown", export_markdown), ("html", export_html)],
)
def test_history_explains_changed_decisions_within_each_revision_and_target(kind, exporter):
    state = resolution_audit_state()
    previous = state.resolution_events[2]
    state = append_resolution(state, previous.model_copy(update={
        "event_id": "same-outcome", "comment": "Revised explanation",
    }))
    before = state.model_dump_json()
    text = audit_text(exporter(state), kind)
    assert text.count("Changes since event") == 3
    assert "Changes since event 1" not in text
    assert re.search(
        r"Changes since event 2:? change_required → accepted · reviewer, note, evidence URL", text,
    )
    assert re.search(
        r"Changes since event 7:? final_acceptance=true → final_acceptance=false · note", text,
    )
    assert re.search(r"Changes since event 3:? Outcome unchanged · note", text)
    assert state.model_dump_json() == before


@pytest.mark.parametrize(
    ("kind", "exporter"), [("markdown", export_markdown), ("html", export_html)],
)
def test_final_decision_history_compares_only_explicit_note_fingerprints(kind, exporter):
    from scopeproof_core.reviews.ci_note import NoteReference
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from tests.saved_comparison_fixture import saved_comparison_states

    _, state = saved_comparison_states(final_acceptance_context=True)
    first, second, third = (digit * 64 for digit in "123")
    ref = NoteReference.for_inputs(state.bundle, (first, second))
    updated = ref.model_copy(update={"inputs": (second, third)})
    for accepted, note in (
        (True, ref.text()),
        (False, updated.text()),
        (True, "New rationale\n\n" + updated.text()),
        (False, updated.text() + "\n\n" + ref.text()),
    ):
        state = append_resolution(state, ResolutionEvent(final_acceptance=accepted, comment=note))
    before = state.model_dump_json()
    rows = list(resolution_history_rows(state))
    first_number = rows[-4][0]
    label = f"CI fingerprints in notes since event {first_number}"
    changed = dict(rows[-3][2])[label]
    assert "previous input, current input" in changed
    assert "earlier current input is now the baseline" in changed
    same = dict(rows[-2][2])[f"CI fingerprints in notes since event {first_number + 1}"]
    assert "Unchanged" in same
    assert not any(k.startswith("CI fingerprints") for k, _ in rows[-1][2])
    report = exporter(state)
    text = audit_text(report, kind)
    # Copying a note must retain the exact paragraph boundaries and the role of each input.
    blocks = [html.unescape(note) for note in re.findall(
        r"<pre><code>(.*?)</code></pre>", report, re.DOTALL,
    )]
    assert blocks[-4:] == [event.comment for event in state.resolution_events[-4:]]
    assert NoteReference.from_comment(blocks[-2]) == updated
    assert NoteReference.from_comment(blocks[-1]) is None
    assert text.count("CI fingerprints in notes since event") == 2
    assert label in text and changed in text and same in text
    assert state.model_dump_json() == before


def test_focus_preserves_positions_without_another_revision_or_final_flags():
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    rows = list(resolution_history_rows(resolution_audit_state(), active_criterion_id="AC-01"))
    assert [(position, event.event_id) for position, event, _ in rows] == [
        (2, "r2-old-change"), (3, "r2-current-accept"),
    ]
    assert "Changes since event 1" not in dict(rows[0][2])
    assert "Changes since event 2" in dict(rows[1][2])


@pytest.mark.parametrize(
    ("kind", "exporter"), [("markdown", export_markdown), ("html", export_html)],
)
def test_history_identifies_unusable_and_missing_note_references(kind, exporter):
    from scopeproof_core.reviews.ci_note import NoteReference
    from scopeproof_core.reviews.resolution_history import resolution_history_rows
    from tests.saved_comparison_fixture import saved_comparison_states

    _, state = saved_comparison_states(final_acceptance_context=True)
    current = NoteReference.for_inputs(state.bundle, ("1" * 64,))
    old = current.model_copy(update={"head": "d" * 40, "criteria": "f" * 64})
    for decision, note in (
        (True, current.text()),
        (False, "Revoke for a separate reason."),
        (True, old.text()),
        (False, old.text() + "\n\n" + current.text()),
        (True, current.model_copy(update={"revision": 999}).text()),
    ):
        state = append_resolution(state, ResolutionEvent(final_acceptance=decision, comment=note))
    before = state.model_dump_json(), export_json(state), export_csv(state)
    rows = list(resolution_history_rows(state))[-5:]
    warnings = [dict(fields).get("CI reference check", "") for _, _, fields in rows]
    assert not warnings[0]
    assert f"No CI fingerprints in this note. See event {rows[0][0]}" in warnings[1]
    assert "Differs from the active review · reviewed commit, criteria fingerprint" in warnings[2]
    assert "partial or repeated" in warnings[3]
    assert "criteria revision" in warnings[4]
    assert not any(
        label.startswith("CI fingerprints in notes since") for _, _, fields in rows
        for label, _ in fields
    )
    text = audit_text(exporter(state), kind)
    assert all(warning in text for warning in warnings[1:])
    assert text.count("CI inputs to locate") == text.count("One original manifest.") == 3
    assert before == (state.model_dump_json(), export_json(state), export_csv(state))

    from scopeproof_core.reviews.lifecycle import revise_criteria

    revised = revise_criteria(state, state.bundle.criteria, "New revision pending review")
    prior = list(resolution_history_rows(revised))[-5:]
    assert "CI reference check" not in dict(prior[2][2])
    assert "differs from this decision event" in dict(prior[4][2])["CI reference check"]
