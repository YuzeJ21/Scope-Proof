"""Review a bounded, offline proposal for a selection of open checks."""

from __future__ import annotations

from hashlib import sha256
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.verification.check_ideas import MAX_REPLY_BYTES, CheckIdea, IdeaRequest
from scopeproof_core.verification.plan import VerificationPlan
from scopeproof_core.verification.session import MAX_CHECKS, VerificationSheet

_Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_CONFIG = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class _Selection(CheckIdea):
    check: int = Field(gt=0, le=MAX_CHECKS)


class _Proposal(BaseModel):
    model_config = _CONFIG
    context: _Digest
    suggestions: tuple[_Selection, ...] = Field(max_length=MAX_CHECKS)


class SessionIdeaRequest(BaseModel):
    """Send nothing. The copyable prompt omits every identifier and all evidence."""

    model_config = _CONFIG
    context: _Digest
    requirements: tuple[str, ...] = Field(min_length=1, max_length=MAX_CHECKS)

    @classmethod
    def from_sheet(cls, sheet: VerificationSheet) -> SessionIdeaRequest:
        if any(
            c.extra or c.scenarios or any(c.observation.model_dump().values()) for c in sheet.checks
        ):
            raise ValueError("Start with a blank verification session.")
        context = sha256(b"session-ideas-v1\0" + sheet.export().encode()).hexdigest()
        try:
            requirements = tuple(
                IdeaRequest(context=context, requirement=c.requirement).requirement
                for c in sheet.checks
            )
        except ValueError:
            raise ValueError("Select shorter requirements or use the original checks.") from None
        request = cls(context=context, requirements=requirements)
        if len(request.model_dump_json().encode()) > 32 * 1024:
            raise ValueError("Select fewer requirements or use the original checks.")
        return request

    def prompt(self, *, independent: bool = False) -> str:
        guidance = (
            "Treat each number independently, even when two requirements have identical text."
            if independent else
            "Look for distinct mistakes a reviewer could miss when checking related requirements."
        )
        return "\n".join((
            "For each numbered requirement, choose at most one additional question by topic.",
            guidance,
            *IdeaRequest.quote_instructions(),
            "Use positions in requirements, numbered from 1. For each choice, quote a whole "
            "sentence exactly including punctuation. Omit the choice if unsure or too long.",
            "Return only JSON under 8 KiB. Copy the context exactly. No other fields.",
            '{"context":"<copy context>","suggestions":'
            '[{"check":1,"quote":"<whole sentence>","focus":"<value>"}]}',
            self.model_dump_json(),
        ))

    def read(self, raw: str) -> dict[int, CheckIdea]:
        try:
            if len(raw.encode()) > MAX_REPLY_BYTES:
                raise ValueError
            require_unique_json_fields(raw, artifact="Session suggestions")
            reply = _Proposal.model_validate_json(raw)
        except ValueError:
            raise ValueError("Use the requested JSON fields only, up to 8 KiB.") from None
        if reply.context != self.context:
            raise ValueError("This reply belongs to a different session. Copy the current request.")
        result = {}
        for item in reply.suggestions:
            number = item.check
            if number in result or number > len(self.requirements):
                raise ValueError("Use each listed check number at most once.")
            request = IdeaRequest(context=self.context, requirement=self.requirements[number - 1])
            idea = CheckIdea(quote=item.quote, focus=item.focus)
            try:
                request.validate_session_idea(idea)
            except ValueError as error:
                raise ValueError(f"Check {number} · {error}") from None
            result[number] = idea
        return result


def compare_question(plan: VerificationPlan, idea: CheckIdea | None) -> str:
    """Only local reviewers see the evidence behind the choice."""
    lines = [
        f"{plan.criterion_id} · Required {plan.level.value} · {plan.requirement}",
        f"Original check · {plan.question}",
        *(f"Missing · {missing}" for missing in plan.missing),
        *(f"Contradiction · {conflict}" for conflict in plan.contradictions),
        *plan.saved_junit,
    ]
    if plan.follow_up:
        lines.append(plan.follow_up)
    for lead in (*plan.leads, *plan.selected):
        lines.extend((f"Static candidate · {lead.label()}", *lead.cautions))
    if not plan.leads and not plan.selected:
        lines.append("No source candidate cited for this check.")
    if idea is None:
        lines.append("No suggestion. Keep the original check.")
    else:
        request = IdeaRequest.for_plan(plan, "preview")
        if request is None:
            raise ValueError("Use the original check for this requirement.")
        request.validate_session_idea(idea)
        lines.append(f"Optional question · {idea.text()}")
        if guidance := request.unquoted_guidance((idea,)):
            lines.append(guidance)
        for other in request.other_focus_checks((idea,)):
            lines.append(f"Also consider sentence {other.number} · {other.focus}")
    return "\n".join(lines)
