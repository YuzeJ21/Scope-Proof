"""Optional local inspection of one failed manual check on a saved PR baseline."""

from dataclasses import dataclass

import streamlit as st

from scopeproof_core.reviews.saved_comparison import SavedComparisonSelection
from scopeproof_core.schemas.models import ReviewState, RuntimeEvidence, source_text_sha256
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.repeat_build import baseline_failure, inspect_baseline_failure


@dataclass(frozen=True)
class RepeatDraft:
    selection: SavedComparisonSelection
    criterion_id: str
    reviewer: str
    form_id: str

    def save(self, store: JsonReviewStore, proposed: ReviewState) -> ReviewState:
        """Check both records again under the same locks used to commit the human decision."""
        def apply(current: ReviewState, baseline: ReviewState) -> ReviewState:
            baseline_failure(current, baseline, self.selection, self.criterion_id)
            return proposed

        updated, _ = store.mutate_with_baseline(
            self.selection.current_review_id, self.selection.baseline_review_id, apply,
        )
        return updated


def render_failure_setup(
    store: JsonReviewStore, context: RepeatDraft, *, active: bool,
) -> tuple[RuntimeEvidence | None, bool]:
    try:
        previous = inspect_baseline_failure(store, context.selection, context.criterion_id)
    except (OSError, ValueError):
        return None, False
    key = source_text_sha256(repr(context))
    if active:
        st.caption("Repeating a failed baseline check. Confirm the setup on the target build.")
    else:
        if not st.toggle("Inspect failed setup from baseline", key=f"inspect_repeat_{key}"):
            return None, False
        st.caption("Private setup from the selected baseline. Only these two fields will copy.")
        st.text(f"Scenario · {previous.scenario}")
        st.text(f"Environment · {previous.environment}")
    st.text(f"Baseline commit · {previous.head_sha}")
    st.caption("Supply a fresh artifact, observation and reviewer for the target commit.")
    return previous, not active and st.button(
        "Use setup from baseline", key=f"start_repeat_{key}",
    )
