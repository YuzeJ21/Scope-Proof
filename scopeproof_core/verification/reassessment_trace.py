"""Relate issued checks to earlier decisions without replaying an expired worksheet plan."""

from collections.abc import Mapping
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from scopeproof_core.schemas.models import (
    HumanDecision,
    LocalReviewId,
    ReviewState,
    normalized_criteria_sha256,
)
from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.reassessment import compare_for_rechecks
from scopeproof_core.verification.session import VerificationSheet
from scopeproof_core.verification.sheet_pack import MAX_PLAN_BYTES, _Issued, _Receipt
from scopeproof_core.verification.worksheet_archive import WorksheetArchive, worksheet_zip

_Check = Annotated[str, Field(pattern=r"^AC-[0-9]{2,}$")]
_Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_Link = Literal["Reviewer link", "Same ID", "Reused ID", "Same wording"]


class EarlierDecision(BaseModel, strict=True, frozen=True, extra="forbid"):
    baseline: LocalReviewId
    baseline_fingerprint: _Digest
    criterion_id: _Check
    decision: HumanDecision
    target: LocalReviewId
    target_at_issue: _Digest
    targets: dict[_Check, _Link]


class ReassessmentTrace(BaseModel, strict=True, frozen=True, extra="forbid"):
    plan_sha256: _Digest
    decisions: tuple[EarlierDecision, ...] = Field(min_length=1)
    guidance: str = (
        "Use the target review and check IDs to read responses and current decisions together. "
        "The plan is an unauthenticated reference. Links, wording and IDs cannot establish "
        "equivalence or coverage. An unassigned decision has no linked check in this ZIP. "
        "No earlier decision applies to a new definition."
    )


def _decisions(
    sources: Mapping[str, ReviewState], fingerprints: dict[str, str],
    entry: _Issued, sheet: VerificationSheet,
) -> list[EarlierDecision]:
    ref = entry.reassessment
    ctx = sheet.context
    if ref is None or ref.baseline == entry.review_id:
        raise ValueError
    old, new = sources[ref.baseline], sources[entry.review_id]
    before, after = old.bundle, new.bundle
    if (
        not before or not after or not old.review.can_analyze or not new.review.can_analyze
        or JsonReviewStore.state_fingerprint(old) != fingerprints[ref.baseline]
        or old.review.review_id != ref.baseline or new.review.review_id != entry.review_id
        or old.review.input_origin != new.review.input_origin
        or old.review.repository.casefold() != new.review.repository.casefold()
        or old.review.pr_number != new.review.pr_number or ctx.review_id != entry.review_id
        or ctx.repository != new.review.repository or ctx.pr_number != new.review.pr_number
        or ctx.head_sha != new.review.head_sha or ctx.revision != after.criteria_revision_number
        or ctx.criteria_sha256 != normalized_criteria_sha256(after.criteria)
        or entry.planned_ci != sheet.planned_ci
        or entry.criteria != tuple(c.criterion_id for c in sheet.checks)
        or entry.criteria != tuple(c.criterion_id for c in ref.changes)
    ):
        raise ValueError
    # Decisions can change on the target. Never read decisions, reasons, wording or
    # evidence from the receipt. Resolve IDs only against the two selected saved records.
    brief = compare_for_rechecks(before, after)
    if ref.scope != brief.scope:
        raise ValueError
    prior = {
        c.criterion_id: c.previous_decision for c in brief.changes
        if c.previous_decision is not None
    }
    original = {c.criterion_id: c.text for c in before.criteria}
    current = {c.criterion_id: c for c in after.criteria}
    linked: dict[str, dict[str, _Link]] = {cid: {} for cid in prior}
    explicit = set()
    for link in ref.links:
        src, dst = link.baseline_id, link.target_id
        if (
            ref.scope != "requirements_only" or src not in prior or dst not in entry.criteria
            or original[src] == current[dst].text or dst in linked[src]
        ):
            raise ValueError
        explicit.add(dst)
        linked[src][dst] = "Reviewer link"
    for check in sheet.checks:
        cid = check.criterion_id
        if (
            check.requirement != current[cid].text
            or check.required_level != current[cid].required_evidence_level
        ):
            raise ValueError
        # An ID can be reused while the wording comes from a different decision.
        # Keep both leads. An explicit comparison still takes precedence over ID inference.
        matches = [lead for lead in brief.wording_leads if cid in lead.target_ids]
        if cid not in explicit and cid not in prior and not matches:
            raise ValueError
        if cid not in explicit and cid in prior:
            linked[cid][cid] = "Same ID" if original[cid] == check.requirement else "Reused ID"
        for lead in matches:
            linked[lead.baseline_id][cid] = "Same wording"
    return [
        EarlierDecision(
            baseline=ref.baseline, criterion_id=cid, decision=decision,
            baseline_fingerprint=fingerprints[ref.baseline], target=entry.review_id,
            target_at_issue=fingerprints[entry.review_id], targets=linked[cid],
        )
        for cid, decision in prior.items()
    ]


def trace_reassessment(
    sources: Mapping[str, ReviewState], reviewer: str, raw: bytes, issued: bytes,
    book: WorksheetArchive,
) -> ReassessmentTrace:
    """Display references only. The original restore and reissue checks remain separate."""
    try:
        if not 0 < len(raw) <= MAX_PLAN_BYTES:
            raise ValueError
        require_unique_json_fields(raw, artifact="Reassessment plan")
        plan = _Receipt.model_validate_json(raw)
        body = plan.model_dump_json(exclude={"preview_sha256"}).encode()
        fingerprints = {r.review_id: r.state_fingerprint for r in plan.reviews}
        if (
            plan.rule or len(fingerprints) != len(plan.reviews)
            or sources.keys() != fingerprints.keys()
            or sha256(body).hexdigest() != plan.preview_sha256
            or plan.reviewer_sha256 != sha256(reviewer.strip().encode()).hexdigest()
        ):
            raise ValueError
        groups, members = [], []
        for entry, sheet in zip(plan.sheets, book.sheets, strict=True):
            data = sheet.export().encode()
            if (
                entry.from_return or entry.sha256 != sha256(data).hexdigest()
                or sheet.context.reviewer_sha256 != plan.reviewer_sha256
            ):
                raise ValueError
            members.append((entry.filename, data))
            groups.extend(_decisions(sources, fingerprints, entry, sheet))
        if worksheet_zip(members) != issued:
            raise ValueError
        return ReassessmentTrace(plan_sha256=plan.preview_sha256, decisions=tuple(groups))
    except (KeyError, ValueError, RecursionError):
        raise ValueError(
            "Choose the matching reassessment plan, original ZIP and reviewer. Select the "
            "unchanged baselines and the same target builds and confirmed definitions."
        ) from None
