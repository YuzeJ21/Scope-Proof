"""Check explicit continuation against exact saved review and CI input bytes."""

import json
from base64 import b64decode, b64encode
from hashlib import sha256

import pytest

from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import (
    MAX_CI_CONTINUATION_BYTES,
    export_ci_continuation,
    load_ci_continuation,
)
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from tests.ci_comparison_fixture import ci_comparison_inputs


@pytest.fixture
def comparison_and_payload():
    state, _, _, previous, current = ci_comparison_inputs()
    comparison = compare_ci_status(state.bundle, previous, current)
    return comparison, export_ci_continuation(comparison).encode()


def test_round_trip_preserves_inputs_report_and_review(comparison_and_payload):
    comparison, payload = comparison_and_payload
    before = comparison.bundle.model_dump(mode="python")
    restored = load_ci_continuation(comparison.bundle, payload)
    assert restored.previous_payload == comparison.previous_payload
    assert restored.current_payload == comparison.current_payload
    assert restored.previous_sha256 == comparison.previous_sha256
    assert restored.current_sha256 == comparison.current_sha256
    assert export_ci_comparison_html(restored) == export_ci_comparison_html(comparison)
    assert export_ci_continuation(restored).encode() == payload
    assert comparison.bundle.model_dump(mode="python") == before
    assert restored.bundle.gate.verdict.value == "blocked"
    assert not restored.bundle.review.final_acceptance
    assert set(json.loads(payload)) == {"schema_version", "review", "previous", "current"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("review_id", "another-review"),
        ("repository", "wrong/repository"),
        ("pr_number", 999),
        ("head_sha", "0" * 40),
        ("criteria_revision_number", 999),
        ("criteria_sha256", "0" * 64),
    ],
)
def test_rejects_each_mismatched_review_identity(comparison_and_payload, field, value):
    comparison, payload = comparison_and_payload
    continuation = json.loads(payload)
    continuation["review"][field] = value
    with pytest.raises(ValueError, match="does not match the selected review"):
        load_ci_continuation(comparison.bundle, json.dumps(continuation).encode())


def test_another_record_with_matching_ci_context_is_not_the_same_review(comparison_and_payload):
    comparison, payload = comparison_and_payload
    different_review = comparison.bundle.review.model_copy(update={"review_id": "another-review"})
    bundle = comparison.bundle.model_copy(update={"review": different_review})
    with pytest.raises(ValueError, match="does not match the selected review"):
        load_ci_continuation(bundle, payload)


def test_unconfirmed_review_cannot_load_the_continuation(comparison_and_payload):
    comparison, payload = comparison_and_payload
    unconfirmed = comparison.bundle.review.model_copy(update={"criteria_confirmed": False})
    bundle = comparison.bundle.model_copy(update={"review": unconfirmed})
    with pytest.raises(ValueError):
        load_ci_continuation(bundle, payload)


@pytest.mark.parametrize("side", ["previous", "current"])
def test_rejects_tampered_manifest_with_original_digest(comparison_and_payload, side):
    comparison, payload = comparison_and_payload
    continuation = json.loads(payload)
    raw = b64decode(continuation[side]["payload_base64"]) + b" "
    continuation[side]["payload_base64"] = b64encode(raw).decode()
    with pytest.raises(ValueError, match="digest differs"):
        load_ci_continuation(comparison.bundle, json.dumps(continuation).encode())


@pytest.mark.parametrize("side", ["previous", "current"])
def test_rejects_stale_only_input_even_with_new_digest(comparison_and_payload, side):
    comparison, payload = comparison_and_payload
    continuation = json.loads(payload)
    manifest = json.loads(b64decode(continuation[side]["payload_base64"]))
    for run in manifest["runs"]:
        run["head_sha"] = "0" * 40
    raw = json.dumps(manifest).encode()
    continuation[side] = {
        "sha256": sha256(raw).hexdigest(), "payload_base64": b64encode(raw).decode(),
    }
    with pytest.raises(ValueError, match="requires an exact-head run"):
        load_ci_continuation(comparison.bundle, json.dumps(continuation).encode())


def test_rejects_noncanonical_base64_independently_of_matching_digest(comparison_and_payload):
    comparison, payload = comparison_and_payload
    continuation = json.loads(payload)
    # The nonzero terminal pad bits still decode to these same original bytes.
    continuation["previous"] = {"sha256": sha256(b"ab").hexdigest(), "payload_base64": "YWJ="}
    with pytest.raises(ValueError, match="encoding is not canonical"):
        load_ci_continuation(comparison.bundle, json.dumps(continuation).encode())


@pytest.mark.parametrize(
    "bad_payload",
    [
        b"\xff",
        b'{"schema_version": "ignored", "schema_version": "scopeproof-ci-continuation-v1"}',
        b'{"previous": {"sha256": "ignored", "sha256": "duplicate"}}',
        b" " * (MAX_CI_CONTINUATION_BYTES + 1),
    ],
)
def test_refuses_malformed_ambiguous_and_oversize_files(comparison_and_payload, bad_payload):
    comparison, _ = comparison_and_payload
    with pytest.raises(ValueError):
        load_ci_continuation(comparison.bundle, bad_payload)


def test_refuses_original_inputs_above_the_manifest_size_limit(comparison_and_payload):
    comparison, payload = comparison_and_payload
    continuation = json.loads(payload)
    raw = b" " * (MAX_CI_STATUS_BYTES + 1)
    continuation["previous"] = {
        "sha256": sha256(raw).hexdigest(), "payload_base64": b64encode(raw).decode(),
    }
    with pytest.raises(ValueError, match="1 MiB limit"):
        load_ci_continuation(comparison.bundle, json.dumps(continuation).encode())


def test_rejects_unknown_schema_version_and_unexpected_fields(comparison_and_payload):
    comparison, payload = comparison_and_payload
    continuation = json.loads(payload)
    continuation["schema_version"] = "scopeproof-ci-continuation-v2"
    with pytest.raises(ValueError, match="schema_version"):
        load_ci_continuation(comparison.bundle, json.dumps(continuation).encode())
    continuation["schema_version"] = "scopeproof-ci-continuation-v1"
    continuation["final_acceptance"] = True
    with pytest.raises(ValueError, match="final_acceptance"):
        load_ci_continuation(comparison.bundle, json.dumps(continuation).encode())


def test_export_revalidates_a_mutated_comparison(comparison_and_payload):
    comparison, _ = comparison_and_payload
    comparison.current_manifest.runs[-1].outcomes["row_entitlement"] = "passed"
    with pytest.raises(ValueError, match="assertions differ from their supplied input bytes"):
        export_ci_continuation(comparison)
