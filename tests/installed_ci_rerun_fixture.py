"""Constructed, offline Streamlit journey executed by the installed interpreter only."""

import os
import runpy
import sys
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import streamlit as st
from streamlit.testing.v1 import AppTest

import apps.web
import scopeproof_core
from apps.web.deferred_exports import DeferredExportUnavailable
from apps.web.launcher import CI_MANIFEST_DIR_ENV, WORKBENCH_STORAGE_ENV
from scopeproof_core.reviews.ci_continuation import load_ci_continuation
from scopeproof_core.reviews.ci_note import NoteReference
from scopeproof_core.reviews.ci_status import CIStatusManifest, CIStatusRun
from scopeproof_core.storage.json_store import JsonReviewStore


def run() -> None:
    for module in (apps.web, scopeproof_core):
        assert Path(module.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    fixture = runpy.run_path("saved_comparison_fixture.py")
    _, state = fixture["saved_comparison_states"](
        final_acceptance_context=True, selected_references=True,
    )
    selected, = state.bundle.reviewer_selected_references
    directory = Path.cwd() / "reviews"
    os.environ[WORKBENCH_STORAGE_ENV] = str(directory)
    os.environ.pop(CI_MANIFEST_DIR_ENV, None)
    original = JsonReviewStore(directory).save(state)
    before = original.read_bytes()

    def report(attempt, results):
        return CIStatusManifest(
            schema_version="criterion-ci-status-v1", repository=state.review.repository,
            pr_number=state.review.pr_number,
            criteria_sha256=state.review.criteria_source_provenance.normalized_criteria_sha256,
            expected_tests={"AC-01": ["export", "header"]},
            runs=[CIStatusRun(
                run_id=f"88/attempts/{attempt}", head_sha=state.review.head_sha,
                source_url=f"https://ci.example.invalid/attempts/{attempt}", outcomes=results,
            )],
        ).model_dump_json().encode()

    def widget(items, label):
        match, = [item for item in items if item.label.startswith(label)]
        return match

    downloads = {}
    button = st.download_button

    def capture(label, data, *args, **kwargs):
        if callable(data) and not kwargs.get("disabled"):
            downloads[label] = data
        return button(label, data, *args, **kwargs)

    baseline = report(1, {"export": "passed", "header": "passed"})
    retry = report(2, {"export": "failed", "header": "skipped"})
    with patch.object(st, "download_button", capture):
        app = AppTest.from_file(str(Path(apps.web.__file__).with_name("app.py")),
                                default_timeout=30).run()
        app.selectbox(key="saved_reopen_review_id").set_value(state.review.review_id).run()
        app.button(key="reopen_review").click().run()
        widget(app.toggle, "Prepare CI results").set_value(True).run()
        widget(app.checkbox, "Start from a prepared manifest").check().run()
        for label, payload in (("Prepared CI manifest", baseline), ("New rerun results", retry)):
            widget(app.file_uploader, label).set_value(
                ("input.json", payload, "application/json"),
            ).run()
            assert not app.exception
        sources, = [frame.value for frame in app.dataframe if "Report SHA-256" in frame.value]
        assert sources["Run or attempt"].tolist() == ["88/attempts/1", "88/attempts/2"]
        assert sources["Report SHA-256"].tolist() == [
            "Saved manifest only", sha256(retry).hexdigest(),
        ]
        assert set(sources["Supplied tested commit"]) == {state.review.head_sha}
        preview, = [frame.value for frame in app.dataframe if "Mapped test" in frame.value]
        proposed = preview.loc[preview["Requirement"] == "AC-01"].set_index("Mapped test")
        assert proposed.loc["header", "Supplying attempts"] == "88/attempts/1"
        confirm = widget(app.checkbox, "I confirm the tested commit")
        assert not confirm.value and "Download CI comparison file" not in downloads
        assert not any(b.key == "recheck_queue_AC-01" for b in app.button)
        confirm.check().run()
        prior_download = downloads["Download CI comparison file"]
        app.text_input(key="decision_reviewer").set_value("Next reviewer").run()
        assert not widget(app.checkbox, "I confirm the tested commit").value
        try:
            prior_download()
        except DeferredExportUnavailable:
            pass
        else:
            raise AssertionError("A changed reviewer retained the earlier download")
        widget(app.checkbox, "I confirm the tested commit").check().run()
        widget(app.checkbox, "Group test results by requirement").check().run()
        assert not app.exception
        labels = ("Download CI comparison file", "Download CI comparison",
                  "Download prepared manifest")
        before_inspection = [downloads[label]().encode() for label in labels]
        assert any(b.key == "recheck_queue_AC-01" for b in app.button)
        widget(app.toggle, "Inspect AC-01 CI attempts").set_value(True).run()
        assert not app.exception
        mapped, = [
            item.value for item in app.dataframe
            if {"Input", "Mapped test"}.issubset(item.value.columns)
        ]
        queued = mapped.loc[mapped["Input"] == "Current"].set_index("Mapped test")
        assert queued.loc["export", "Result"] == "Unknown"
        assert queued.loc["header", "Attempt outcomes"] == "#1 Passed · #2 Explicitly skipped"
        for column in ("Result", "Attempt outcomes"):
            assert proposed[column].to_dict() == queued[column].to_dict()
        assert app.session_state["review_state"] == state
        # Rerendering retires old callbacks. Compare the newly offered downloads.
        callbacks = [downloads[label] for label in labels]
        pair, grouped, combined = [action().encode() for action in callbacks]
        assert [pair, grouped, combined] == before_inspection
        restored = load_ci_continuation(state.bundle, pair)
        assert restored.previous_payload == baseline and restored.current_payload == combined
        assert b'<nav aria-label="Decisions to recheck">' in grouped
        assert state.resolution_events[-1].comment.encode() not in grouped
        Path("pair.json").write_bytes(pair)
        assert sha256(retry).hexdigest().encode() in grouped and b"Saved manifest only" in grouped
        Path("retry.json").write_bytes(retry)
        Path("workbench.html").write_bytes(grouped)

        app.button(key="add_final_acceptance_note").click().run()
        assert not app.exception
        for payload in (baseline, combined):
            assert any(sha256(payload).hexdigest() in text.value for text in app.text)
        note, = [
            e for e in app.expander if e.label == "Inspect CI evidence from when this note opened"
        ]
        frames = [item.value for item in note.get("dataframe")]
        rechecks, = [table for table in frames if "Decision to recheck" in table]
        assert all(
            item.value.equals(rechecks) for item in app.dataframe
            if "Decision to recheck" in item.value
        )
        transition = "export · Passed → Conflicting results"
        assert rechecks["Test changes"].tolist() == [transition]
        assert transition.encode() in grouped
        summary, = [table for table in frames if "Confirmed requirement" in table]
        assert summary["Confirmed requirement"].tolist() == ["Export CSV"]
        assert "src/export.py:L1" in summary["Candidate citations"].item()
        assert "notes.md:L1" in summary["Reviewer-selected context"].item()
        assert selected.reference_id in summary["Reviewer-selected context"].item()
        assert "Reconcile conflicting results" in summary["Reviewer check"].item()
        assert "Evidence at required level E2" in summary["Outstanding evidence"].item()
        rows, = [table for table in frames if "Cited test" in table]
        current = rows.loc[rows["Input"] == "Current"].set_index("Cited test")
        assert current["Result"].to_dict() == queued["Result"].to_dict()
        assert current["Attempt outcomes"].to_dict() == queued["Attempt outcomes"].to_dict()
        assert current.loc["export", "Result"] == "Unknown"
        assert current.loc["header", "Attempt outcomes"] == "#1 Passed · #2 Explicitly skipped"
        rationale = "Review the disputed result"
        prior = NoteReference.for_inputs(state.bundle, (sha256(baseline).hexdigest(),))
        original_draft = f"{rationale}\n\n{prior.text()}"
        app.text_area(key="final_acceptance_note").set_value(original_draft)
        app.button(key="insert_ci_note_reference").click().run()
        assert not app.exception
        assert app.text_area(key="final_acceptance_note").value == original_draft
        assert any("No fingerprints were added" in w.value for w in app.warning)
        assert app.session_state["review_state"] == state
        assert original.read_bytes() == before

        app.text_area(key="final_acceptance_note").set_value(rationale)
        app.button(key="insert_ci_note_reference").click().run()
        assert not app.exception
        draft = app.text_area(key="final_acceptance_note").value
        assert draft.startswith(rationale)
        assert NoteReference.from_comment(draft) == NoteReference.for_inputs(
            state.bundle, (restored.previous_sha256, restored.current_sha256),
        )
        for payload in (baseline, combined):
            assert draft.count(sha256(payload).hexdigest()) == 1
        assert "https://" not in draft
        for private in (selected.reference_id, selected.rationale, selected.reviewer):
            assert private not in draft
            assert all(private.encode() not in payload for payload in (pair, grouped, combined))
        for action in callbacks:
            try:
                action()
            except DeferredExportUnavailable:
                continue
            raise AssertionError("Pending acceptance left an earlier CI download active")
        assert app.session_state["review_state"] == state
        assert original.read_bytes() == before


if __name__ == "__main__":
    run()
