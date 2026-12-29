"""Repeat the setup of an unresolved manual failure on a different saved build."""

import re

from scopeproof_core.reviews.comparison import validate_comparison_relationship
from scopeproof_core.reviews.resolution_history import current_change_observation
from scopeproof_core.reviews.saved_comparison import SavedComparisonSelection
from scopeproof_core.schemas.models import EXACT_HEAD_PATTERN, ReviewState, RuntimeEvidence
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.plan import verification_plan


def baseline_failure(
    target: ReviewState, baseline: ReviewState,
    selection: SavedComparisonSelection, criterion_id: str,
) -> RuntimeEvidence:
    """Require two pinned records. The returned observation is private historical context."""
    if (
        selection.history_index is not None
        or target.review.review_id != selection.current_review_id
        or baseline.review.review_id != selection.baseline_review_id
        or JsonReviewStore.state_fingerprint(target) != selection.current_fingerprint
        or JsonReviewStore.state_fingerprint(baseline) != selection.baseline_fingerprint
    ):
        raise ValueError("Saved review changed. Inspect both builds and refresh the fingerprints.")
    if (
        target.bundle is None or baseline.bundle is None
        or not target.criteria_revision.confirmed or not baseline.criteria_revision.confirmed
        or not baseline.review.can_analyze
        or baseline.review.input_origin != target.review.input_origin
        or baseline.review.head_sha == target.review.head_sha
        or not re.fullmatch(EXACT_HEAD_PATTERN, baseline.review.head_sha)
        or baseline.review.review_id == target.review.review_id
    ):
        raise ValueError("Choose confirmed analyses of two different commits from the same PR.")
    previous, current = validate_comparison_relationship(baseline.bundle, target.bundle)
    failure = current_change_observation(previous, criterion_id)
    if failure is None:
        raise ValueError("No observation linked to an open change request on the baseline.")
    if (
        any(r.criterion_id == criterion_id for r in current.resolutions)
        or verification_plan(current, criterion_id) is None
    ):
        raise ValueError("Choose an open check without a decision on the target build.")
    return failure


def inspect_baseline_failure(
    store: JsonReviewStore, selection: SavedComparisonSelection, criterion_id: str,
) -> RuntimeEvidence:
    ids = selection.current_review_id, selection.baseline_review_id
    with store.locked_load_many(ids) as (target, baseline):
        return baseline_failure(target, baseline, selection, criterion_id)
