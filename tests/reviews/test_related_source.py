"""Constructed retrieval exercises. None supply labels to automatic retrieval or the gate."""

import pytest

from scopeproof_core.demo import build_review, load_demo_snapshot
from scopeproof_core.reviews.lifecycle import new_review_state
from scopeproof_core.reviews.related_source import find_related_source
from scopeproof_core.schemas.models import ChangedFile, ChangedLine, RetrievedFile


def changed(path, *lines):
    return ChangedFile(
        path=path, status="modified",
        lines=[ChangedLine(change_type="added", line_number=number, content=content)
               for number, content in enumerate(lines, 1)],
    )


def review(text, *files):
    snapshot = load_demo_snapshot()
    snapshot.files = list(files)
    bundle = build_review(snapshot, {
        "source_text": text,
        "criteria": [{"criterion_id": "AC-01", "text": text}],
    })
    return new_review_state(bundle), snapshot


@pytest.mark.parametrize(("text", "path", "lines", "reason"), [
    ("Record checkout_declined after rejection", "src/pay.py",
     ["    emit(checkoutDeclined)"], "checkout_declined"),
    ("Apply locale to customer invoices before calculating taxes and currency rounding",
     "src/invoices.py", ["    return selectLocale()"], "file name"),
    ("Recover cancelled invoice totals after a missing client response",
     "src/ledger.py", ["def restoreInvoice():", "    process()", "    return readTotals()"],
     "declaration on line 1"),
    ("Require permission checks for team downloads before starting any background work",
     "src/tasks.py", ["class TeamController:", "    checks = validatePermission()"],
     "declaration on line 1"),
    ("Failed export shows an error message", "tests/test_download.py",
     ["    assert displaysExportError()"], "error"),
])
def test_constructed_static_gaps(text, path, lines, reason):
    state, snapshot = review(text, changed(path, *lines))
    assert not state.bundle.evidence
    before = state.model_dump_json(), snapshot.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01")
    assert result == find_related_source(state, snapshot, "AC-01")
    assert len(result.suggestions) == 1
    hint = result.suggestions[0]
    assert (hint.line.file_path, hint.line.line_number, hint.line.excerpt) == (
        path, len(lines), lines[-1],
    )
    assert reason in hint.explanation
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize(("text", "path", "lines"), [
    ("Record checkout_declined after rejection", "src/pay.py", ["declinedCheckout()"]),
    ("Record checkout_declined after rejection", "src/pay.py", ["checkoutDeclinedTomorrow()"]),
    ("Failed export shows an error message", "src/exportError.py", ["return ignored()"]),
    ("Failed export shows an error message", "src/pay.py",
     ["def handleExport():", "def unrelated():", "    logError()"]),
    ("Failed export shows an error message", "src/pay.py",
     ["def handleExport():", "", "    logError()"]),
    ("Failed export shows an error message", "src/pay.py", ["# reportExportError()"]),
    ("Failed export shows an error message", "docs/readme.md", ["reportExportError()"]),
])
def test_weak_or_ambiguous_match_abstains(text, path, lines):
    state, snapshot = review(text, changed(path, *lines))
    assert not state.bundle.evidence
    assert not find_related_source(state, snapshot, "AC-01").suggestions


def test_explicit_identifier_bridges_implementation_and_test_definition_only():
    implementation = changed("src/pay.py", "    emit(checkoutDeclined)")
    tests = changed("tests/test_fee.py", "def testCheckoutDeclined():")
    state, snapshot = review("Record checkout_declined after rejection", tests, implementation)
    assert not state.bundle.evidence
    result = find_related_source(state, snapshot, "AC-01")
    assert [(hint.line.evidence_type.value, hint.line.evidence_level.value)
            for hint in result.suggestions] == [("implementation", "E1"), ("test", "E2")]
    assert result.shared_names == ("checkout_declined",)
    snapshot.files.reverse()
    assert find_related_source(state, snapshot, "AC-01") == result


def test_advisory_lookup_requires_an_active_matching_review_and_known_criterion():
    state, snapshot = review("Record checkout_declined", changed("a.py", "checkoutDeclined()"))
    with pytest.raises(ValueError):
        find_related_source(state, snapshot, "AC-07")
    with pytest.raises(ValueError):
        find_related_source(state, snapshot.model_copy(update={"head_sha": "b" * 40}), "AC-01")
    state.criteria_revision.confirmed = False
    with pytest.raises(ValueError):
        find_related_source(state, snapshot, "AC-01")


def test_reuses_source_exclusions_and_never_resurfaces_ambiguous_coordinates():
    duplicate = changed("dup.py", "checkoutDeclined()")
    duplicate.lines *= 2
    truncated = changed("truncated.py", "checkoutDeclined()")
    truncated.truncated = True
    removed = changed("r.py", "checkoutDeclined()")
    removed.status = "removed"
    state, snapshot = review("Record checkout_declined", duplicate, truncated, removed)
    stale = RetrievedFile(path="other.py", content="checkoutDeclined()", commit_sha="c" * 40,
                          retrieval_reason="Constructed")
    assert not find_related_source(state, snapshot, "AC-01", [stale]).suggestions
    fresh = stale.model_copy(update={"commit_sha": snapshot.head_sha})
    assert not find_related_source(state, snapshot, "AC-01", [fresh, fresh]).suggestions
    hint, = find_related_source(state, snapshot, "AC-01", [fresh]).suggestions
    assert hint.line.file_path == "other.py"


def test_never_replaces_automatic_candidates():
    state, snapshot = review("Record checkout_declined", changed(
        "a.py", "checkout_declined()", "checkoutDeclined()",
    ))
    assert state.bundle.evidence
    assert not find_related_source(state, snapshot, "AC-01").suggestions
