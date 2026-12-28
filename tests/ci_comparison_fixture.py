"""Frozen constructed CI inputs; no new source analysis or target execution."""

from pathlib import Path

from scopeproof_core.reviews.ci_status import load_ci_status_manifest
from scopeproof_core.storage.json_store import JsonReviewStore

SUMMARY_REPORT_SHA256 = "e19bcab857233fd3f8f07f0badd09328db0b28235a7529c72e2c0ea04665ef7d"


def ci_comparison_inputs():
    root = Path(__file__).resolve().parents[1] / "docs/examples/ci-handoff/source/inputs"
    state = JsonReviewStore.decode_record(
        (root / "B-review.json").read_text(encoding="utf-8"), require_recorded_facts=True,
    )
    previous = (root / "B-scopeproof-manifest.json").read_bytes()
    current = (root / "B-targeted-scopeproof-manifest.json").read_bytes()
    return (
        state, load_ci_status_manifest(previous), load_ci_status_manifest(current),
        previous, current,
    )


def job_check_inputs(previous_job="76/attempts/1/job/42"):
    """Two current jobs with a potentially contradictory earlier citation to the first."""
    state, manifest = ci_comparison_inputs()[:2]
    root = f"https://github.com/{manifest.repository}/actions/runs/"
    first = manifest.runs[-1].model_copy(update={
        "run_id": "header", "source_url": root + "77/job/42#step:2",
        "outcomes": {"csv_header": "passed"},
    })
    second = first.model_copy(update={
        "run_id": "filter", "source_url": root + "77/job/43",
        "outcomes": {"category_filter": "failed"},
    })

    def payload(*runs):
        return manifest.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    previous = payload(first.model_copy(update={"source_url": root + previous_job}))
    return state, previous, payload(first, second), payload(first), payload(second)


def revised_job_inputs(old="skipped", new="passed", job="42", *, move=False):
    """Both inputs claim the same commit, including one unchanged passing sibling."""
    state, source, *_ = ci_comparison_inputs()
    active = source.runs[-1]
    source.runs = [active]
    root = f"https://github.com/{source.repository}/actions/runs/77/"
    active.run_id = "original"
    active.outcomes = dict.fromkeys((t for ids in source.expected_tests.values() for t in ids),
                                    "passed")
    active.outcomes["csv_header"] = old
    active.source_url = root + "attempts/1/job/42#step:1"
    before = source.model_dump_json().encode()
    active.run_id = "replacement"
    active.source_url = root + f"job/{job}#step:2"
    active.outcomes["csv_header"] = new
    if move:
        source.expected_tests["AC-01"].extend(source.expected_tests.pop("AC-03"))
    return state, before, source.model_dump_json().encode()


def disputed_retry_inputs():
    """A middle attempt cites a job previously attributed to a different workflow."""
    state, manifest = ci_comparison_inputs()[:2]
    root = f"https://github.com/{manifest.repository}/actions/runs/"

    def job(run, attempt, number, test):
        return manifest.runs[-1].model_copy(update={
            "run_id": f"report-{number}", "outcomes": {test: "passed"},
            "source_url": f"{root}{run}/attempts/{attempt}/job/{number}",
        })

    def payload(extra):
        runs = [
            job(77, 1, 41, "csv_header"), extra, job(77, 3, 43, "csv_header"),
            job(78, 1, 51, "row_entitlement"),
        ]
        return manifest.model_copy(update={"runs": runs}).model_dump_json().encode()

    return (
        state, payload(job(76, 1, 42, "category_filter")),
        payload(job(77, 2, 42, "category_filter")), payload(job(77, 2, 44, "category_filter")),
    )
