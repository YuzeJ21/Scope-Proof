from datetime import UTC, datetime

from scopeproof_core.retrieval.engine import retrieve_evidence, retrieve_evidence_with_diagnostics
from scopeproof_core.schemas.models import (
    ChangedFile,
    ChangedLine,
    CheckState,
    Criterion,
    EvidenceSourceScope,
    IngestionState,
    LineChangeType,
    PullRequestSnapshot,
    RetrievedFile,
)


def test_unchanged_candidate_evidence_is_labeled_and_immutable() -> None:
    snapshot = PullRequestSnapshot(
        repository="acme/widget",
        pr_number=1,
        title="Export",
        html_url="https://github.com/acme/widget/pull/1",
        base_sha="base",
        head_sha="head",
        check_state=CheckState.PASSING,
        fetched_at=datetime.now(UTC),
    )
    candidate = RetrievedFile(
        path="src/export.py",
        content="def export_csv(rows):\n    return rows\n",
        commit_sha="head",
        retrieval_reason="Matched criterion identifier export_csv",
    )
    evidence = retrieve_evidence(
        snapshot,
        [Criterion(criterion_id="AC-01", text="Export CSV")],
        unchanged_files=[candidate],
    )
    assert evidence[0].source_scope == "unchanged_candidate"
    assert evidence[0].commit_sha == "head"
    assert "unchanged candidate" in evidence[0].limitations[0].lower()


def test_retrieval_searches_only_eligible_unchanged_candidates() -> None:
    head = "a" * 40
    changed_excerpt = "audit_counters += 1"
    snapshot = PullRequestSnapshot(
        repository="acme/widget",
        pr_number=1,
        title="Record audit counters",
        html_url="https://github.com/acme/widget/pull/1",
        base_sha="b" * 40,
        head_sha=head,
        files=[
            ChangedFile(path="src/changed.py", status="modified", lines=[
                ChangedLine(
                    change_type=LineChangeType.ADDED, line_number=3, content=changed_excerpt,
                ),
            ]),
            ChangedFile(
                path="src/renamed.py", previous_path="src/old.py", status="renamed", lines=[
                    ChangedLine(
                        change_type=LineChangeType.ADDED, line_number=1, content="unrelated()",
                    ),
                ],
            ),
        ],
        skipped_files=["src/skipped.py"],
        ingestion_state=IngestionState.PARTIAL,
    )
    good_candidate = RetrievedFile(
        path="src/untouched.py",
        content="# Existing helper\naudit_counters = 0\n",
        commit_sha=head,
        retrieval_reason="Explicit source request",
    )
    duplicate = good_candidate.model_copy(update={"path": "src/duplicate.py"})
    stored_candidates = [
        good_candidate.model_copy(update={
            "path": "src/changed.py",
            "content": f"audit_counters = 0\n\n{changed_excerpt}\n",
        }),
        good_candidate.model_copy(update={"path": "src/skipped.py"}),
        good_candidate.model_copy(update={"path": "src/old.py"}),
        good_candidate.model_copy(update={"path": "src/stale.py", "commit_sha": "c" * 40}),
        good_candidate.model_copy(update={
            "path": "src/wrong_scope.py", "source_scope": EvidenceSourceScope.CHANGED_FILE,
        }),
        duplicate,
        duplicate.model_copy(),
        good_candidate,
    ]

    result = retrieve_evidence_with_diagnostics(
        snapshot,
        [Criterion(criterion_id="AC-01", text="Record audit_counters")],
        unchanged_files=stored_candidates,
    )

    assert [(item.file_path, item.source_scope, item.line_start) for item in result.evidence] == [
        ("src/changed.py", EvidenceSourceScope.CHANGED_FILE, 3),
        ("src/untouched.py", EvidenceSourceScope.UNCHANGED_CANDIDATE, 2),
    ]
    assert result.evidence[1].permalink == (
        f"https://github.com/acme/widget/blob/{head}/src/untouched.py#L2-L2"
    )
    diagnostic, = result.diagnostics
    assert diagnostic.searched_paths == ["src/changed.py", "src/renamed.py", "src/untouched.py"]
    assert diagnostic.changed_file_count == 2
    assert diagnostic.unchanged_candidate_file_count == 1
    assert diagnostic.inspectable_line_count == 4
    assert diagnostic.eligible_candidate_count == diagnostic.accepted_candidate_count == 2
