"""Synthetic public metadata only. No polling or live connections."""

import json
from unittest.mock import patch

import httpx
import pytest

from scopeproof_core.cli import main
from scopeproof_core.criteria.confirmation import pr_description_revision
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent, ReviewState
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.ci_comparison_fixture import ci_comparison_inputs


def public_state(name="public-a", number=1, tracked=True):
    state = ci_comparison_inputs()[0]
    review = state.review
    for row in (review, state.bundle.review):
        row.review_id = name
        row.pr_number = number
    if tracked:
        old = review.criteria_source_provenance
        new = old.model_copy(update={
            "source_uri": f"https://github.com/{review.repository}/pull/{number}",
            "source_revision": pr_description_revision("Original body"),
        })
        raw = state.model_dump_json().replace(old.model_dump_json(), new.model_dump_json())
    else:
        raw = state.model_dump_json()
    current = ReviewState.model_validate_json(
        raw.replace('"local_fixture"', '"live_public_github"')
        .replace('"unverified"', '"verified_public"')
    )
    return append_resolution(current, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
        reviewer="PRIVATE reviewer", comment="PRIVATE comment",
    ))


def metadata(state, *, head=None, private=False, body="Original body"):
    review = state.review
    return {
        "number": review.pr_number, "head": {"sha": head or review.head_sha}, "body": body,
        "base": {"sha": review.base_sha, "repo": {
            "full_name": review.repository, "private": private,
            "visibility": "private" if private else "public",
        }},
    }


def ticket_review(name, pr, *, revision="2026-12-02T09:00:00Z", ticket=12):
    state = public_state(name, pr)
    source = state.review.criteria_source_provenance
    amended = source.model_copy(update={
        "source_uri": f"https://github.com/{state.review.repository}/issues/{ticket}",
        "source_revision": revision,
    })
    return ReviewState.model_validate_json(
        state.model_dump_json().replace(source.model_dump_json(), amended.model_dump_json())
    )


def linked_reader(state, calls, *, before="Fixes #12", after="Fixes #12", issue=None):
    wording = state.criteria_revision.source_text.replace(
        state.bundle.criteria[0].text, "PRIVATE revised obligation",
    )
    current = {
        "number": 12, "updated_at": "2026-12-02T09:00:00Z", "state": "closed",
        "state_reason": "completed", "title": "PRIVATE title", "body": wording,
    }
    replies = iter([metadata(state, body=before), issue or current, metadata(state, body=after)])

    def handle(request):
        assert "authorization" not in request.headers and request.method == "GET"
        calls.append(request.url.path)
        return httpx.Response(200, json=next(replies))

    return httpx.MockTransport(handle)


def test_issue_recheck_across_prs_distinguishes_local_wording_and_newer_revision(tmp_path, capsys):
    from scopeproof_core.github.public_sources import check_issue_source

    store = JsonReviewStore(tmp_path)
    a = ticket_review("a", 1)
    b = ticket_review("b", 2, revision="2026-11-30T00:00:00Z")
    other = ticket_review("other", 3, ticket=13)
    for state in [a, b, other]:
        store.save(state)
    calls = []
    transport = linked_reader(a, calls)
    with patch("scopeproof_core.cli.check_issue_source", side_effect=lambda sources, selected:
               check_issue_source(sources, selected, transport=transport)):
        assert main(["handoff", "a", "b", "other", "--storage-dir", str(tmp_path),
                     "--check-issue-source", "a"]) == 0
    raw = capsys.readouterr().out
    assert len(calls) == 3 and calls[0] == calls[2] == "/repos/constructed/export/pulls/1"
    assert calls[1] == "/repos/constructed/export/issues/12"
    assert "PRIVATE" not in raw and a.bundle.criteria[1].text not in raw
    result = json.loads(raw)
    assert result["state_reason"] == "completed"
    one, two = result["reviews"]
    assert one["revision"] == "Same timestamp" and one["wording_differs"]
    assert two["revision"] == "Newer issue" and two["review_id"] == "b"
    assert one["not_found_verbatim"] == ["AC-01"]
    assert two["recorded_decisions"] == ["AC-01"]
    assert store.load("a") == a and store.load("b") == b


def test_issue_reads_require_a_live_matching_pr_reference_before_and_after():
    from scopeproof_core.github.client import GitHubIngestionError
    from scopeproof_core.github.public_sources import check_issue_source

    state = ticket_review("a", 1)
    for before, after, count in [
        ("Does not fix #12", "Fixes #12", 1), ("Fixes #12", "Fixes #13", 3),
    ]:
        calls = []
        with pytest.raises(GitHubIngestionError):
            check_issue_source(
                {"a": state}, "a",
                transport=linked_reader(state, calls, before=before, after=after),
            )
        assert len(calls) == count
    for review in (public_state("a"), ticket_review("a", 1, revision="manual")):
        calls = []
        with pytest.raises(ValueError):
            check_issue_source({"a": review}, "a", transport=linked_reader(state, calls))
        assert not calls


def public_builds(*, same_head=False):
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_comparison import bundle_with, evidence

    def build(head, base):
        bundle = bundle_with(evidence("EV-csv", sha=head), head_sha=head)
        raw = new_review_state(bundle).model_dump_json()
        return ReviewState.model_validate_json(
            raw.replace('"constructed_demo"', '"live_public_github"')
            .replace('"unverified"', '"verified_public"').replace('"base"', f'"{base}"')
        )

    before = build("a" * 40, "c" * 40)
    baseline = append_resolution(before, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED, comment="PRIVATE rationale",
    ))
    target = build(("a" if same_head else "b") * 40, "d" * 40)
    return baseline, target


def test_public_check_identifies_only_comparable_targets_with_matching_metadata(tmp_path, capsys):
    from scopeproof_core.github.public_sources import inspect_public_sources

    before, target = public_builds(same_head=True)
    unrelated = public_state("other", 23)
    store = JsonReviewStore(tmp_path)
    for s in (before, target, unrelated):
        store.save(s)
    ids = [s.review.review_id for s in (before, target, unrelated)]
    matching = metadata(target)

    def inspect(sources):
        transport = httpx.MockTransport(lambda request: httpx.Response(
            200, json=metadata(unrelated) if request.url.path.endswith("/23") else matching,
        ))
        return inspect_public_sources(sources, transport=transport)

    with patch("scopeproof_core.cli.inspect_public_sources", side_effect=inspect):
        args = ["handoff", *ids, "--storage-dir", str(tmp_path), "--check-public"]
        assert main(args) == 0
        raw = capsys.readouterr().out
        assert "PRIVATE" not in raw
        report = json.loads(raw)
        assert report["matching_targets"] == {ids[0]: [ids[1]]}
        assert report["reviews"][0]["changes"] == ["PR base changed"]
        for response in (metadata(target, head="e" * 40), metadata(target, private=True), {}):
            matching = response
            assert main(args) == 0
            assert not json.loads(capsys.readouterr().out)["matching_targets"]


def test_selected_public_source_check_once_per_pr_without_loading_content(tmp_path, capsys):
    from scopeproof_core.github.public_sources import inspect_public_sources

    store = JsonReviewStore(tmp_path)
    a = public_state()
    b = public_state("public-b", tracked=False)
    local = ci_comparison_inputs()[0]
    records = [a, b, local]
    paths = [store.save(s) for s in records]
    before = [p.read_bytes() for p in paths]
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET" and "authorization" not in request.headers
        assert str(request.url) == "https://api.github.com/repos/constructed/export/pulls/1"
        return httpx.Response(200, json=metadata(a, body="PRIVATE new description"))

    transport = httpx.MockTransport(handler)
    with patch("scopeproof_core.cli.inspect_public_sources",
               side_effect=lambda sources: inspect_public_sources(sources, transport=transport)):
        args = ["handoff", *(s.review.review_id for s in records), "--storage-dir", str(tmp_path)]
        assert main(args) == 0
        capsys.readouterr()
        assert not requests
        assert main([*args, "--check-public"]) == 0
    raw = capsys.readouterr().out
    assert len(requests) == 1 and "PRIVATE" not in raw
    changed, same, skipped = json.loads(raw)["reviews"]
    assert changed["changes"] == ["PR description changed"]
    assert changed["recorded_decisions"] == ["AC-01"]
    assert same["status"] == "No observed change" and same["description"] == "Not tracked"
    assert skipped["status"] == "Not eligible"
    assert before == [p.read_bytes() for p in paths]


def test_batch_never_turns_a_failed_lookup_into_a_match_or_keeps_reading_after_rate_limit():
    from scopeproof_core.github.public_sources import inspect_public_sources

    states = [public_state(f"review-{i}", i, tracked=False) for i in range(1, 5)]
    # A non-public signal also suppresses later requests to that repository.
    states[0] = ReviewState.model_validate_json(
        states[0].model_dump_json().replace("constructed/export", "constructed/hidden")
    )
    states.append(ReviewState.model_validate_json(
        public_state("review-5", 5, tracked=False).model_dump_json().replace(
            "constructed/export", "constructed/hidden",
        )
    ))
    replies = iter([
        httpx.Response(200, json=metadata(states[0], private=True)),
        httpx.Response(200, json=metadata(states[1], head="bad")),
        httpx.Response(403, headers={"x-ratelimit-remaining": "0"}),
    ])
    result = inspect_public_sources(
        {s.review.review_id: s for s in states},
        transport=httpx.MockTransport(lambda _: next(replies)),
    )
    assert [row.status for row in result.reviews] == [
        "Visibility conflict", "Unavailable", "Rate limited", "Rate limited", "Visibility conflict",
    ]
    assert all(row.observed_head is None for row in result.reviews)
    with pytest.raises(ValueError):
        inspect_public_sources({"other": states[0]}, transport=httpx.MockTransport(lambda _: None))
