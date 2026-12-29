"""Carry two explicit CI inputs across sessions without storing review decisions."""

from __future__ import annotations

import json
from base64 import b64decode, b64encode
from collections.abc import Mapping
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.reviews.ci_comparison import CIStatusComparison, compare_ci_status
from scopeproof_core.reviews.ci_status import EXACT_HEAD_PATTERN, MAX_CI_STATUS_BYTES
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    LocalReviewId,
    ReviewBundle,
    ReviewState,
    normalized_criteria_sha256,
)

_MAX_ENCODED_MANIFEST_BYTES = 4 * ((MAX_CI_STATUS_BYTES + 2) // 3)
MAX_CI_CONTINUATION_BYTES = 2 * _MAX_ENCODED_MANIFEST_BYTES + 4096
_SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _CIReviewContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    review_id: LocalReviewId
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN, max_length=255)
    pr_number: int = Field(gt=0)
    head_sha: str = Field(pattern=EXACT_HEAD_PATTERN)
    criteria_revision_number: Annotated[int, Field(gt=0)] | Literal["unknown"]
    criteria_sha256: _SHA256

    @classmethod
    def from_bundle(cls, bundle: ReviewBundle) -> _CIReviewContext:
        review = bundle.review
        return cls(
            review_id=review.review_id,
            repository=review.repository,
            pr_number=review.pr_number,
            head_sha=review.head_sha,
            criteria_revision_number=bundle.criteria_revision_number,
            criteria_sha256=normalized_criteria_sha256(bundle.criteria),
        )


class _CIContinuationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    sha256: _SHA256
    payload_base64: str = Field(min_length=1, max_length=_MAX_ENCODED_MANIFEST_BYTES)

    @classmethod
    def from_payload(cls, payload: bytes) -> _CIContinuationInput:
        return cls(sha256=sha256(payload).hexdigest(), payload_base64=b64encode(payload).decode())

    def decode(self) -> bytes:
        try:
            payload = b64decode(self.payload_base64, validate=True)
        except ValueError:
            raise ValueError("CI continuation manifest encoding is invalid") from None
        if not 0 < len(payload) <= MAX_CI_STATUS_BYTES:
            raise ValueError("CI continuation manifest is empty or exceeds the 1 MiB limit")
        if b64encode(payload).decode() != self.payload_base64:
            raise ValueError("CI continuation manifest encoding is not canonical")
        if sha256(payload).hexdigest() != self.sha256:
            raise ValueError("CI continuation manifest digest differs from its original bytes")
        return payload


class _CIContinuation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    schema_version: Literal["scopeproof-ci-continuation-v1"]
    review: _CIReviewContext
    previous: _CIContinuationInput
    current: _CIContinuationInput


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field in CI continuation")
    return fields


def export_ci_continuation(comparison: CIStatusComparison) -> str:
    """Export versioned, byte-preserving CI inputs for explicit use on the same review."""
    comparison = CIStatusComparison.model_validate(comparison.model_dump(mode="python"))
    continuation = _CIContinuation(
        schema_version="scopeproof-ci-continuation-v1",
        review=_CIReviewContext.from_bundle(comparison.bundle),
        previous=_CIContinuationInput.from_payload(comparison.previous_payload),
        current=_CIContinuationInput.from_payload(comparison.current_payload),
    )
    serialized = continuation.model_dump_json() + "\n"
    if len(serialized.encode()) > MAX_CI_CONTINUATION_BYTES:
        raise ValueError("CI continuation exceeds its maximum size")
    return serialized


def parse_ci_continuation(payload: bytes) -> _CIContinuation:
    """Read the bounded envelope. Callers must still match context and decode both inputs."""
    if len(payload) > MAX_CI_CONTINUATION_BYTES:
        raise ValueError("CI continuation exceeds its maximum size")
    try:
        fields = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("CI continuation must be valid UTF-8 JSON") from None
    return _CIContinuation.model_validate(fields)


def _restore(bundle: ReviewBundle, continuation: _CIContinuation) -> CIStatusComparison:
    if continuation.review != _CIReviewContext.from_bundle(bundle):
        raise ValueError("CI continuation does not match the selected review and criteria revision")
    return compare_ci_status(
        bundle, continuation.previous.decode(), continuation.current.decode(),
    )


def load_ci_continuation(bundle: ReviewBundle, payload: bytes) -> CIStatusComparison:
    """Revalidate an explicit file against a supplied review and both original manifests."""
    return _restore(bundle, parse_ci_continuation(payload))


def selected_ci_continuation(
    sources: Mapping[str, ReviewState], payload: bytes,
) -> CIStatusComparison:
    """Look up the embedded ID only within the already selected records."""
    continuation = parse_ci_continuation(payload)
    state = sources.get(continuation.review.review_id)
    if not state or not state.bundle:
        raise ValueError("Select the original saved review for this comparison.")
    return _restore(state.bundle, continuation)
