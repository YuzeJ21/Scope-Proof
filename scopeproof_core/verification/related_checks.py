"""Recommend common setup for open checks with a directly shared citation."""

from collections import defaultdict
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.reviews.ci_status import CriterionCIStatus
from scopeproof_core.schemas.models import EvidenceType
from scopeproof_core.verification.plan import VerificationPlan


class RelatedChecks(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    criterion_ids: tuple[str, ...] = Field(min_length=2)
    reasons: tuple[str, ...] = Field(min_length=1)


class SetupSuggestions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    groups: tuple[RelatedChecks, ...]
    guidance: str = (
        "Shared citations suggest a possible common setup. Check each requirement separately. "
        "A citation or reported result cannot establish that the requirements are equivalent."
    )


def related_checks(
    plans: dict[str, VerificationPlan], current: Sequence[CriterionCIStatus] = (),
) -> SetupSuggestions:
    """Use one validated review and its current CI projection. Never join via a third check."""
    identities = {(p.review_id, p.head_sha, p.revision) for p in plans.values()}
    if len(identities) > 1 or any(cid != p.criterion_id for cid, p in plans.items()):
        raise ValueError("Choose open checks from the same revision and commit.")
    order = {cid: i for i, cid in enumerate(plans)}
    reasons: dict[tuple[str, ...], list[str]] = defaultdict(list)
    tests: dict[str, dict[str, str]] = defaultdict(dict)
    for row in current:
        if row.criterion_id not in plans:
            continue
        for number, test in enumerate(row.tests, 1):
            if test.run_ids and test.status != "stale":
                tests[test.test_id][row.criterion_id] = (
                    f"{row.criterion_id} #{number} ({test.status})"
                )
    for positions in tests.values():
        if len(positions) >= 2:
            ids = tuple(sorted(positions, key=order.__getitem__))
            reasons[ids].append("Current CI mapping · " + ", ".join(positions[cid] for cid in ids))

    # Keep equal names in different files, scopes and line ranges distinct.
    sources: dict[tuple[str, str, str, int, int], dict[str, list[str]]] = {}
    for cid, plan in plans.items():
        for lead in (*plan.leads, *plan.selected):
            if lead.kind not in (EvidenceType.TEST, EvidenceType.IMPLEMENTATION):
                continue
            key = (lead.kind.value, lead.scope.value, lead.path, lead.start, lead.end)
            sources.setdefault(key, {}).setdefault(cid, []).extend(lead.cautions)
    for (kind, scope, path, start, end), links in sources.items():
        if len(links) < 2:
            continue
        lines = f"L{start}" if start == end else f"L{start}-L{end}"
        label = f"Shared {kind} source · {path} {lines} · {scope.replace('_', ' ')}"
        warnings = dict.fromkeys(w for values in links.values() for w in values)
        reasons[tuple(links)].append(" · ".join((label, *warnings)))
    return SetupSuggestions(groups=tuple(
        RelatedChecks(criterion_ids=ids, reasons=tuple(labels))
        for ids, labels in reasons.items()
    ))
