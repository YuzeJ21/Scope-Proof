"""Take selected checks offline and reconcile returned drafts without recording decisions."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Sequence
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    GITHUB_REPOSITORY_PATTERN,
    Criterion,
    EvidenceLevel,
    LocalReviewId,
    ReviewBundle,
    normalized_criteria_sha256,
)
from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.verification.check_ideas import (
    CheckIdea,
    IdeaRequest,
    QuestionFocus,
    ScenarioGuide,
    scenario_guides,
)
from scopeproof_core.verification.interaction_guide import InteractionGuide
from scopeproof_core.verification.plan import VerificationPlan, sentence_spans, verification_plans

MAX_SESSION_BYTES = 512 * 1024
MAX_CHECKS = 50
_Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_Inputs = Annotated[tuple[_Digest, ...], Field(max_length=2)]
_Id = Annotated[str, Field(pattern=r"^AC-\d{2,}$")]
_Line = Annotated[str, Field(max_length=4096, pattern=r"^[^\x00-\x1f\x7f]*$")]
_Text = Annotated[str, Field(max_length=8192, pattern=r"^[^\x00]*$")]


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)


class CaseNote(_Record):
    """An explicit reviewer entry. Only append human text and a local case position."""

    guide: int = Field(ge=1, le=20)
    case: int = Field(ge=1)
    setup: _Line = ""
    result: _Line = ""
    not_run: _Line = ""

    @model_validator(mode="after")
    def distinct_actions(self) -> CaseNote:
        if self.not_run:
            if self.setup or self.result or not self.not_run.strip():
                raise ValueError("Supply only the reason this case was not run.")
        elif not self.setup.strip() or not self.result.strip():
            raise ValueError("Describe both the action and what you observed.")
        return self


class ObservationDraft(_Record):
    artifact_reference: _Line
    scenario: _Text
    environment: _Line
    result: _Line
    limitations: _Text

    def missing(self) -> tuple[str, ...]:
        return tuple(
            key for key, value in self.model_dump().items()
            if key != "limitations" and not value.strip()
        )


_BLANK = ObservationDraft(
    artifact_reference="", scenario="", environment="", result="", limitations="",
)


class _Context(_Record):
    review_id: LocalReviewId
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN, max_length=255)
    pr_number: int = Field(gt=0)
    head_sha: str = Field(pattern=EXACT_HEAD_PATTERN)
    revision: int = Field(gt=0)
    criteria_sha256: _Digest
    reviewer_sha256: _Digest


def _case_label(guide: ScenarioGuide, case: int) -> str:
    return f"Sentence {guide.sentence} · {guide.focus.title()} · Case {case}"


class CaseLabels(_Record):
    """Only the shape of editable note labels. No observation text or execution claim."""

    guide: int = Field(ge=1, le=20)
    case: int = Field(ge=1)
    status: Literal[
        "No label", "Not run label", "Partial labels", "Repeated or mixed labels",
        "Action and result labels",
    ]

    @property
    def revisit(self) -> bool:
        return self.status != "Action and result labels"


def _labels(text: str, separator: str, prefix: str = "") -> Counter[str]:
    counts: Counter[str] = Counter()
    for row in text.split(separator):
        label, _, value = row.partition(" — ")
        if label.startswith(prefix) and value.strip():
            counts[label.removeprefix(prefix)] += 1
    return counts


class _Check(_Record):
    criterion_id: _Id
    requirement: str = Field(min_length=1)
    required_level: EvidenceLevel
    question: str = Field(min_length=1)
    plan_sha256: _Digest
    observation: ObservationDraft
    extra: CheckIdea | None = None
    scenarios: tuple[ScenarioGuide, ...] = Field(default=(), max_length=20)
    interaction: InteractionGuide | None = None

    def matches_definition(self, criterion: Criterion | None) -> bool:
        return (
            criterion is not None and criterion.criterion_id == self.criterion_id
            and criterion.text == self.requirement
            and criterion.required_evidence_level == self.required_level
        )

    def case_notes(self) -> tuple[CaseLabels, ...]:
        """Recompute markers after every edit. Free-form text can never prove case coverage."""
        if not self.scenarios:
            return ()
        draft = self.observation
        setups = _labels(draft.scenario, "\n")
        results = _labels(draft.result, " | ")
        skipped = _labels(draft.limitations, "\n", "Not run · ")
        entries = []
        for i, guide in enumerate(self.scenarios, 1):
            for case in range(1, len(guide.cases) + 1):
                key = _case_label(guide, case)
                a, b, skip = setups[key], results[key], skipped[key]
                if max(a, b, skip) > 1 or (skip and (a or b)):
                    status = "Repeated or mixed labels"
                elif skip:
                    status = "Not run label"
                elif a and b:
                    status = "Action and result labels"
                elif a or b:
                    status = "Partial labels"
                else:
                    status = "No label"
                entries.append(CaseLabels(guide=i, case=case, status=status))
        return tuple(entries)

    @model_validator(mode="after")
    def grounded_question(self) -> _Check:
        if self.extra:
            request = IdeaRequest(context=self.plan_sha256, requirement=self.requirement)
            request.validate_session_idea(self.extra)
        if self.scenarios:
            available = scenario_guides(self.requirement)
            if (
                len(set(self.scenarios)) != len(self.scenarios)
                or tuple(g for g in available if g in self.scenarios) != self.scenarios
            ):
                raise ValueError("The selected cases do not match this requirement.")
        return self


_PLAIN = "scopeproof-verification-session-v1"
_GUIDED = "scopeproof-verification-session-v2"
_PAIRED = "scopeproof-verification-session-v3"
_Version = Literal[
    "scopeproof-verification-session-v1", "scopeproof-verification-session-v2",
    "scopeproof-verification-session-v3",
]


def _version(checks: Sequence[_Check]) -> _Version:
    if any(c.interaction for c in checks):
        return _PAIRED
    return _GUIDED if any(c.scenarios for c in checks) else _PLAIN


class VerificationSheet(_Record):
    schema_version: _Version
    context: _Context
    planned_ci: _Inputs = ()
    checks: tuple[_Check, ...] = Field(min_length=1, max_length=MAX_CHECKS)

    @model_validator(mode="after")
    def distinct(self) -> VerificationSheet:
        if len({c.criterion_id for c in self.checks}) != len(self.checks):
            raise ValueError("Choose each requirement only once.")
        if self.schema_version != _version(self.checks):
            raise ValueError("The sheet version does not match its selected instructions.")
        # A remaining or repeat sheet may contain just one member. When both
        # are present the instructions must agree, including the direction.
        members = {c.criterion_id: c.interaction for c in self.checks}
        for cid, guide in members.items():
            if guide and (cid not in guide.checks or any(
                members[key] != guide for key in guide.checks if key in members
            )):
                raise ValueError("Keep the original interaction with each selected check.")
        return self

    def interaction_text(self, check: _Check) -> str:
        if check.interaction is None:
            return ""
        return check.interaction.instruction({c.criterion_id for c in self.checks})

    def for_reviewer(self, reviewer: str) -> bool:
        return bool(reviewer.strip()) and (
            sha256(reviewer.strip().encode()).hexdigest() == self.context.reviewer_sha256
        )

    @classmethod
    def combine(cls, parts: Sequence[VerificationSheet]) -> VerificationSheet:
        """Preserve complete rows in file order. Never pick a winner for overlapping work."""
        if len(parts) < 2:
            raise ValueError("Select several verification files for one review.")
        first = parts[0]
        if any(p.context != first.context or p.planned_ci != first.planned_ci for p in parts):
            raise ValueError("Keep different review contexts, reviewers and CI plans separate.")
        checks = tuple(c for part in parts for c in part.checks)
        if len(checks) > MAX_CHECKS:
            raise ValueError(f"Combine at most {MAX_CHECKS} checks per review.")
        if len({c.criterion_id for c in checks}) != len(checks):
            raise ValueError("Overlapping checks. Review the original sheets separately.")
        return cls(
            schema_version=_version(checks),
            context=first.context, checks=checks, planned_ci=first.planned_ci,
        )

    def blank_repeat(self, index: int) -> VerificationSheet:
        """Keep a single check's exact instructions and CI context without any observations."""
        check = self.with_observation(index, _BLANK).checks[index]
        return VerificationSheet(
            schema_version=_version((check,)),
            context=self.context, planned_ci=self.planned_ci, checks=(check,),
        )

    def with_observation(self, index: int, draft: ObservationDraft) -> VerificationSheet:
        if not 0 <= index < len(self.checks):
            raise ValueError("Choose a check on this sheet.")
        checks = list(self.checks)
        checks[index] = _Check(
            **checks[index].model_dump(exclude={"observation"}), observation=draft,
        )
        return VerificationSheet(
            schema_version=self.schema_version, context=self.context,
            planned_ci=self.planned_ci, checks=tuple(checks),
        )

    def with_case_note(self, index: int, note: CaseNote) -> VerificationSheet:
        if not 0 <= index < len(self.checks):
            raise ValueError("Choose a check on this sheet.")
        check = self.checks[index]
        if note.guide > len(check.scenarios):
            raise ValueError("Choose a guide included in this check.")
        guide = check.scenarios[note.guide - 1]
        if note.case > len(guide.cases):
            raise ValueError("Choose a case in this guide.")
        label = _case_label(guide, note.case)
        fields = check.observation.model_dump()

        def append(field: str, text: str, separator: str = "\n") -> None:
            fields[field] = separator.join(filter(None, (fields[field], text)))

        if note.not_run:
            append("limitations", f"Not run · {label} — {note.not_run}")
        else:
            append("scenario", f"{label} — {note.setup}")
            append("result", f"{label} — {note.result}", " | ")
        updated = self.with_observation(index, ObservationDraft(**fields))
        updated.export()  # A successful append must still fit in a portable sheet.
        return updated

    def export(self) -> str:
        output = self.model_dump_json(indent=2, exclude_defaults=True)
        if len(output.encode()) > MAX_SESSION_BYTES:
            raise ValueError("The sheet exceeds 512 KiB. Use fewer checks or shorter notes.")
        return output


class ScenarioOption(_Record):
    key: str
    guide: ScenarioGuide


class ScenarioMenu(_Record):
    preview_sha256: _Digest
    options: tuple[ScenarioOption, ...]

    @classmethod
    def for_sheet(cls, sheet: VerificationSheet) -> ScenarioMenu:
        if any(c.scenarios or c.observation != _BLANK for c in sheet.checks):
            raise ValueError("Choose cases on a fresh session before entering observations.")
        options = tuple(
            ScenarioOption(key=f"{c.criterion_id}.{n}", guide=guide)
            for c in sheet.checks
            for n, guide in enumerate(scenario_guides(c.requirement), 1)
        )
        pin = sha256(b"scenario-menu-v1\0" + sheet.export().encode())
        for option in options:
            pin.update(option.model_dump_json().encode())
        return cls(preview_sha256=pin.hexdigest(), options=options)

    def select(self, digest: str, keys: Sequence[str]) -> dict[str, tuple[ScenarioGuide, ...]]:
        if digest != self.preview_sha256:
            raise ValueError("The verification plan changed. Preview the scenarios again.")
        chosen = set(keys)
        if not chosen or len(chosen) != len(keys) or chosen - {o.key for o in self.options}:
            raise ValueError("Select each scenario once from the current preview.")
        guides: dict[str, list[ScenarioGuide]] = {}
        for option in self.options:
            if option.key in chosen:
                cid = option.key.split(".")[0]
                guides.setdefault(cid, []).append(option.guide)
        return {cid: tuple(items) for cid, items in guides.items()}


class SessionContextChanged(ValueError):
    """The sheet cannot provide observations to the active review."""


class WordingLead(_Record):
    """Same text in a different open check. Never evidence that two rules are equivalent."""

    criterion_id: _Id
    level_changed: bool
    question_changed: bool


class RepeatCheck(_Record):
    criterion_id: _Id
    status: Literal[
        "Matching open check", "No longer open", "Absent from current requirements",
        "Wording changed", "Required level changed", "Question changed",
    ]
    has_notes: bool
    observation_status: Literal["No observation", "Incomplete observation", "Observation supplied"]
    prior_case_count: int = Field(ge=0, le=20)
    same_wording: tuple[WordingLead, ...] = Field(default=(), exclude_if=lambda rows: not rows)


class QuestionRef(_Record):
    """A position in confirmed wording. Receipts never contain the actual quote."""

    criterion_id: _Id
    sentence: int = Field(gt=0)
    focus: QuestionFocus

    @classmethod
    def from_idea(cls, cid: str, text: str, idea: CheckIdea) -> QuestionRef:
        for number, (start, end) in enumerate(sentence_spans(text), 1):
            if text[start:end].strip() == idea.quote:
                return cls(criterion_id=cid, sentence=number, focus=idea.focus)
        raise ValueError("Review the original worksheet question separately.")

    def resolve(self, text: str) -> CheckIdea:
        for number, (start, end) in enumerate(sentence_spans(text), 1):
            if number == self.sentence:
                return CheckIdea(quote=text[start:end].strip(), focus=self.focus)
        raise ValueError("The selected question no longer matches this requirement.")


class SessionReplan(_Record):
    """Compare only the supplied checklist with current work. Exclude all note content."""

    previous: _Context
    current: _Context
    checks: tuple[RepeatCheck, ...] = Field(min_length=1, max_length=MAX_CHECKS)
    matches: tuple[_Id, ...]
    unfinished_matches: tuple[_Id, ...]
    repeatable_cases: tuple[ScenarioOption, ...]
    repeatable_questions: tuple[QuestionRef, ...] = Field(default=(), exclude_if=lambda v: not v)
    repeatable_interactions: tuple[InteractionGuide, ...] = Field(
        default=(), exclude_if=lambda v: not v,
    )
    other_open: tuple[_Id, ...]
    current_ci: _Inputs
    preview_sha256: _Digest
    guidance: str

    def select_checks(
        self, matching: Sequence[str], moved: Sequence[tuple[str, str]], *, unfinished: bool,
    ) -> tuple[str, ...]:
        if unfinished and (matching or moved):
            raise ValueError("Choose unfinished matches or select fresh checks individually.")
        if set(matching) - set(self.matches):
            raise ValueError("Select matching open checks or start with --criterion.")
        leads = {
            (row.criterion_id, target.criterion_id)
            for row in self.checks for target in row.same_wording
        }
        if any((old, new) not in leads for old, new in moved):
            raise ValueError("Choose an earlier ID and current ID listed together in same_wording.")
        selected = (*matching, *(new for _, new in moved))
        if not selected:
            selected = self.unfinished_matches if unfinished else self.matches
        if not selected or len(set(selected)) != len(selected):
            raise ValueError("Choose at least one open check and select each current ID once.")
        return selected

    def fresh_session(
        self, bundle: ReviewBundle, reviewer: str, digest: str, checks: Sequence[str], *,
        cases: Sequence[str], questions: Sequence[str], interaction: int | None,
    ) -> str:
        """Recreate instructions only from a freshly computed preview and current wording."""
        guides = self.select_cases(digest, checks, cases)
        if self.current != session_context(bundle, reviewer):
            raise ValueError("The current review changed. Preview again.")
        refs = {q.criterion_id: q for q in self.repeatable_questions}
        if len(set(questions)) != len(questions) or set(questions) - (refs.keys() & set(checks)):
            raise ValueError("Choose each listed question once on a selected matching check.")
        pair = None
        if interaction is not None:
            if not 1 <= interaction <= len(self.repeatable_interactions):
                raise ValueError("Choose an interaction listed in the current preview.")
            pair = self.repeatable_interactions[interaction - 1]
        wording = {c.criterion_id: c.text for c in bundle.criteria}
        return export_session(
            bundle, reviewer, checks, planned_ci=self.current_ci, guides=guides, interaction=pair,
            extras={cid: refs[cid].resolve(wording[cid]) for cid in questions},
        )

    def select_cases(
        self, digest: str, checks: Sequence[str], cases: Sequence[str],
    ) -> dict[str, tuple[ScenarioGuide, ...]]:
        if digest != self.preview_sha256:
            raise ValueError("The sheet, review or CI inputs changed. Preview again.")
        if not cases:
            return {}
        menu = ScenarioMenu(
            preview_sha256=self.preview_sha256, options=self.repeatable_cases,
        )
        guides = menu.select(digest, cases)
        if guides.keys() - set(checks):
            raise ValueError("Choose repeat cases only for selected checks.")
        return guides


class CheckProgress(_Record):
    criterion_id: _Id
    status: Literal[
        "Open", "Incomplete", "Inspect observation", "Context changed", "No longer open",
        "Restore CI inputs",
    ]
    missing: tuple[str, ...] = ()
    case_notes: tuple[CaseLabels, ...] = Field(default=(), exclude_if=lambda v: not v)

    def case_reminders(self) -> str:
        return "\n".join(
            f"Guide {row.guide} · Case {row.case} · {row.status}"
            for row in self.case_notes if row.revisit
        )


class ReviewedCheck(CheckProgress):
    ci_recheck: str = ""
    additional_question: str = ""
    draft: ObservationDraft | None = Field(default=None, exclude=True)


class SessionSummary(_Record):
    """Inspection prints only progress and missing field names, never returned notes."""

    context: _Context
    planned_ci: _Inputs
    supplied_ci: _Inputs
    ci_alignment: str
    checks: tuple[ReviewedCheck, ...] = Field(min_length=1, max_length=MAX_CHECKS)
    remaining_sha256: _Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    remaining: VerificationSheet | None = Field(default=None, exclude=True, repr=False)

    unfinished_sha256: _Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    resumable: VerificationSheet | None = Field(default=None, exclude=True, repr=False)

    def export_unfinished(self, expected: str) -> str:
        if not self.resumable or self.unfinished_sha256 != expected:
            raise ValueError("Inspect the unfinished checks, review and original inputs again.")
        rows = tuple(c for c in self.resumable.checks if c.observation.missing())
        return VerificationSheet(
            schema_version=_version(rows),
            context=self.context, checks=rows, planned_ci=self.planned_ci,
        ).export()

    def export_remaining(self, expected: str) -> str:
        if not self.remaining or self.remaining_sha256 != expected:
            raise ValueError("Inspect the current sheet, review and CI inputs again.")
        return self.remaining.export()


_RESTORE = "Restore the original CI inputs"


def _alignment(planned: tuple[str, ...], supplied: tuple[str, ...]) -> str:
    if not planned:
        return "CI supplied on return only" if supplied else "No CI inputs attached"
    if planned == supplied:
        return "Original CI inputs match in order"
    if len(planned) == 1 and len(supplied) == 2 and planned[0] == supplied[0]:
        return "Planned input matches the previous report"
    return _RESTORE


def session_context(bundle: ReviewBundle, reviewer: str) -> _Context:
    review = bundle.review
    if (
        not reviewer.strip() or not review.criteria_confirmed or review.final_acceptance
        or not review.criteria_source_provenance or bundle.criteria_revision_number == "unknown"
    ):
        raise ValueError("Choose a reviewer and a confirmed review without final acceptance.")
    return _Context(
        review_id=review.review_id, repository=review.repository, pr_number=review.pr_number,
        head_sha=review.head_sha, revision=bundle.criteria_revision_number,
        criteria_sha256=normalized_criteria_sha256(bundle.criteria),
        reviewer_sha256=sha256(reviewer.strip().encode()).hexdigest(),
    )


def _check(
    bundle: ReviewBundle, plan: VerificationPlan, context: _Context, planned_ci: tuple[str, ...],
    extra: CheckIdea | None, scenarios: tuple[ScenarioGuide, ...] = (),
    interaction: InteractionGuide | None = None,
) -> _Check:
    # A decision on another requirement must not retire unrelated work. Bind the
    # original plan, evidence and decision context even if the wording stays fixed.
    cid = plan.criterion_id
    finding = next(item for item in bundle.findings if item.criterion_id == cid)
    cited = set(finding.evidence_ids)
    parts = [
        context, bundle.review.criteria_source_provenance, plan, finding,
        *(e for e in bundle.evidence if e.evidence_id in cited),
        *(r for r in bundle.resolutions if r.criterion_id == cid),
        *(r for r in bundle.runtime_evidence if r.criterion_id == cid),
        *bundle.junit_import_events,
    ]
    identity = [p.model_dump(mode="json") for p in parts]
    if planned_ci:
        identity.append({"planned_ci": planned_ci})
    if extra:
        identity.append({"additional_question": extra.text()})
    if scenarios:
        identity.append({"scenarios": [g.model_dump(mode="json") for g in scenarios]})
    if interaction:
        identity.append({"interaction": interaction.model_dump(mode="json")})
    raw = json.dumps(identity, sort_keys=True)
    return _Check(
        criterion_id=cid, requirement=plan.requirement, required_level=plan.level, extra=extra,
        question=plan.question, plan_sha256=sha256(raw.encode()).hexdigest(), observation=_BLANK,
        scenarios=scenarios, interaction=interaction,
    )


def export_session(
    bundle: ReviewBundle, reviewer: str, selected: Sequence[str], *,
    planned_ci: tuple[str, ...] = (), extras: dict[str, CheckIdea] | None = None,
    guides: dict[str, tuple[ScenarioGuide, ...]] | None = None,
    interaction: InteractionGuide | None = None,
) -> str:
    if interaction and interaction.checks != tuple(selected):
        raise ValueError("Choose the same two checks in the reviewed order.")
    return export_worksheet(
        bundle, reviewer, selected, planned_ci=planned_ci, extras=extras, guides=guides,
        interaction=interaction,
    )


def export_worksheet(
    bundle: ReviewBundle, reviewer: str, selected: Sequence[str], *,
    planned_ci: tuple[str, ...] = (), extras: dict[str, CheckIdea] | None = None,
    guides: dict[str, tuple[ScenarioGuide, ...]] | None = None,
    interaction: InteractionGuide | None = None,
) -> str:
    """An assignment can include other checks or reissue a single remaining member."""
    plans = verification_plans(bundle)
    if not 1 <= len(selected) <= MAX_CHECKS or any(cid not in plans for cid in selected):
        raise ValueError(f"Choose 1 to {MAX_CHECKS} open checks from the current review.")
    extras = extras or {}
    guides = guides or {}
    if (extras.keys() | guides.keys()) - set(selected):
        raise ValueError("Choose questions only for the selected requirements.")
    members = set(interaction.checks) if interaction else set()
    if interaction and (
        members.isdisjoint(selected) or members - {c.criterion_id for c in bundle.criteria}
    ):
        raise ValueError("Check the original interaction against these requirements.")
    context = session_context(bundle, reviewer)
    checks = tuple(
        _check(
            bundle, plans[cid], context, planned_ci, extras.get(cid), guides.get(cid, ()),
            interaction if cid in members else None,
        ) for cid in selected
    )
    sheet = VerificationSheet(
        schema_version=_version(checks), context=context, planned_ci=planned_ci, checks=checks,
    )
    return sheet.export()


def read_sheet(payload: bytes) -> VerificationSheet:
    """Read untrusted offline input as data only, without reopening a saved review."""
    if len(payload) > MAX_SESSION_BYTES:
        raise ValueError("The verification session exceeds 512 KiB.")
    try:
        require_unique_json_fields(payload, artifact="Verification session")
        return VerificationSheet.model_validate_json(payload)
    except ValueError:
        raise ValueError("Invalid verification session. Keep the original JSON fields.") from None


def replan_session(
    bundle: ReviewBundle, reviewer: str, payload: bytes, *, supplied_ci: tuple[str, ...] = (),
) -> SessionReplan:
    """Suggest blank work for the same PR. Never use an uploaded ID to load a review."""
    sheet = read_sheet(payload)
    previous = sheet.context
    current = session_context(bundle, reviewer)
    if (
        not sheet.for_reviewer(reviewer)
        or previous.repository.casefold() != current.repository.casefold()
        or previous.pr_number != current.pr_number
    ):
        raise ValueError("Replanning requires the same PR and reviewer as the supplied sheet.")
    if previous == current:
        raise ValueError("This is the same review context. Inspect the returned sheet instead.")
    plans = verification_plans(bundle)
    criteria = {c.criterion_id: c for c in bundle.criteria}
    by_wording: dict[str, list[VerificationPlan]] = {}
    for plan in plans.values():
        by_wording.setdefault(plan.requirement, []).append(plan)
    checks = []
    matches = []
    unfinished = []
    options = []
    questions = []
    same_criteria = previous.criteria_sha256 == current.criteria_sha256
    for row in sheet.checks:
        cid = row.criterion_id
        criterion = criteria.get(cid)
        if not criterion:
            status = "Absent from current requirements"
        elif cid not in plans:
            status = "No longer open"
        elif row.requirement != criterion.text:
            status = "Wording changed"
        elif row.required_level != criterion.required_evidence_level:
            status = "Required level changed"
        elif row.question != plans[cid].question:
            status = "Question changed"
        else:
            status = "Matching open check"
            matches.append(cid)
            if row.observation.missing():
                unfinished.append(cid)
            # Regenerate instructions from confirmed wording, even for an exact match.
            # Other changed requirements can change the meaning of a selected case.
            if row.extra and same_criteria:
                questions.append(QuestionRef.from_idea(cid, criterion.text, row.extra))
            if row.scenarios and same_criteria:
                options.extend(
                    ScenarioOption(key=f"{cid}.{n}", guide=guide)
                    for n, guide in enumerate(scenario_guides(criterion.text), 1)
                    if guide in row.scenarios
                )
        notes = any(v.strip() for v in row.observation.model_dump().values())
        checks.append(RepeatCheck(
            criterion_id=cid, status=status, has_notes=notes, prior_case_count=len(row.scenarios),
            same_wording=tuple(
                WordingLead(
                    criterion_id=target.criterion_id,
                    level_changed=target.level != row.required_level,
                    question_changed=target.question != row.question,
                )
                for target in by_wording.get(row.requirement, ()) if target.criterion_id != cid
            ),
            observation_status=(
                "No observation" if not notes else
                "Incomplete observation" if row.observation.missing() else "Observation supplied"
            ),
        ))

    pairs = tuple(
        InteractionGuide.for_pair(guide.checks, guide.focus)
        for row in sheet.checks
        if same_criteria and (guide := row.interaction) and row.criterion_id == guide.checks[0]
        and all(cid in matches for cid in guide.checks)
    )
    binding = json.dumps({
        "sheet": sha256(payload).hexdigest(), "current": current.model_dump(mode="json"),
        "questions": [q.model_dump(mode="json") for q in questions],
        "interactions": [g.model_dump(mode="json") for g in pairs],
        "analysis": sha256(bundle.model_dump_json().encode()).hexdigest(),
        "plans": [plan.model_dump(mode="json") for plan in plans.values()],
        "matches": matches, "current_ci": supplied_ci, "unfinished": unfinished,
        "options": [option.model_dump(mode="json") for option in options],
    }, sort_keys=True)
    return SessionReplan(
        previous=previous, current=current, checks=tuple(checks), matches=tuple(matches),
        unfinished_matches=tuple(unfinished), repeatable_cases=tuple(options),
        repeatable_questions=tuple(questions), repeatable_interactions=pairs,
        other_open=tuple(cid for cid in plans if cid not in matches), current_ci=supplied_ci,
        preview_sha256=sha256(binding.encode()).hexdigest(),
        guidance=(
            "The supplied sheet describes a different review context. Check IDs, wording, "
            "required levels and questions against the current review. A match only suggests "
            "a check to repeat. Same wording under another ID is a lead only. "
            "Earlier notes and CI stay behind. Select questions, ordered pairs and cases "
            "again only after reviewing the current requirements. All checks start blank."
        ),
    )


def review_session(
    bundle: ReviewBundle, reviewer: str, payload: bytes, *,
    supplied_ci: tuple[str, ...] = (), recheck: Callable[[str], str] | None = None,
) -> SessionSummary:
    sheet = read_sheet(payload)
    context = session_context(bundle, reviewer)
    if context != sheet.context:
        raise SessionContextChanged(
            "Check the saved review, reviewer, commit and confirmed revision."
        )
    plans = verification_plans(bundle)
    alignment = _alignment(sheet.planned_ci, supplied_ci)
    definitions = {c.criterion_id: c for c in bundle.criteria}
    items = []
    for check in sheet.checks:
        cid = check.criterion_id
        plan = plans.get(cid)
        draft = check.observation
        if not check.matches_definition(definitions.get(cid)):
            item = ReviewedCheck(criterion_id=cid, status="Context changed")
        elif not plan:
            item = ReviewedCheck(criterion_id=cid, status="No longer open")
        elif check.model_copy(update={"observation": _BLANK}) != _check(
            bundle, plan, context, sheet.planned_ci, check.extra, check.scenarios,
            check.interaction,
        ):
            item = ReviewedCheck(criterion_id=cid, status="Context changed")
        elif alignment == _RESTORE:
            item = ReviewedCheck(criterion_id=cid, status="Restore CI inputs")
        elif not any(v.strip() for v in draft.model_dump().values()):
            item = ReviewedCheck(criterion_id=cid, status="Open")
        elif missing := draft.missing():
            item = ReviewedCheck(criterion_id=cid, status="Incomplete", missing=missing)
        else:
            item = ReviewedCheck(criterion_id=cid, status="Inspect observation", draft=draft)
        if plan and item.status not in {"Context changed", "Restore CI inputs"}:
            item = ReviewedCheck(
                criterion_id=cid, status=item.status, missing=item.missing, draft=item.draft,
                case_notes=check.case_notes(),
                ci_recheck=recheck(cid) if recheck else "",
                additional_question="\n\n".join([
                    *([sheet.interaction_text(check)] if check.interaction else []),
                    *([check.extra.text()] if check.extra else []),
                    *(guide.text() for guide in check.scenarios),
                ]),
            )
        items.append(item)
    # Retain only unchanged work in the original order. Never move a draft to a new
    # requirement or silently adopt CI that was first supplied on return.
    eligible = tuple(
        check for check, item in zip(sheet.checks, items, strict=True)
        if item.status in {"Open", "Incomplete", "Inspect observation"}
    )
    remaining = pin = resumable = unfinished_pin = None
    subset = 0 < len(eligible) < len(items)
    unfinished = any(c.observation.missing() for c in eligible)
    if subset or unfinished:
        active = VerificationSheet(
            schema_version=_version(eligible),
            context=context, checks=eligible, planned_ci=sheet.planned_ci,
        )
        binding = [
            sha256(payload).hexdigest(), sha256(bundle.model_dump_json().encode()).hexdigest(),
            supplied_ci,
        ]
        if subset:
            remaining = active
            pin = sha256(json.dumps(["remaining-v1", *binding]).encode()).hexdigest()
        if unfinished:
            resumable = active
            unfinished_pin = sha256(json.dumps(["unfinished-v1", *binding]).encode()).hexdigest()
    return SessionSummary(
        remaining=remaining, remaining_sha256=pin,
        resumable=resumable, unfinished_sha256=unfinished_pin,
        context=context, checks=tuple(items), planned_ci=sheet.planned_ci,
        supplied_ci=supplied_ci, ci_alignment=alignment,
    )
