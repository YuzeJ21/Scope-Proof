"""Match earlier checklists to explicitly selected local targets, never load uploaded IDs."""

from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.schemas.models import LocalReviewId, ReviewState
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.verification.interaction_guide import InteractionGuide
from scopeproof_core.verification.session import (
    MAX_CHECKS,
    QuestionRef,
    RepeatCheck,
    VerificationSheet,
    read_sheet,
    replan_session,
)

_Number = Annotated[int, Field(gt=0, le=DISCOVERY_PAGE_SIZE)]
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class ReturnOrigin(_Row):
    file_number: _Number
    batch_sha256: _Digest


class RepeatInstructions(_Row):
    """Only references regenerated from unchanged criteria. Never carry private text."""

    context_sha256: _Digest
    questions: tuple[QuestionRef, ...] = Field(max_length=MAX_CHECKS)
    scenarios: tuple[Annotated[str, Field(pattern=r"^AC-\d{2,}\.[1-9][0-9]*$")], ...] = Field(
        max_length=MAX_CHECKS * 20,
    )
    interactions: tuple[InteractionGuide, ...] = Field(max_length=MAX_CHECKS // 2)

    def selected(self, checks: Sequence[str]) -> "RepeatInstructions | None":
        questions = tuple(q for cid in checks for q in self.questions if q.criterion_id == cid)
        scenarios = tuple(k for cid in checks for k in self.scenarios if k.startswith(cid + "."))
        pairs = tuple(p for p in self.interactions if set(p.checks).issubset(checks))
        if not (questions or scenarios or pairs):
            return None
        return RepeatInstructions(
            context_sha256=self.context_sha256, questions=questions, scenarios=scenarios,
            interactions=pairs,
        )


class RepeatTarget(_Row):
    file_number: _Number
    earlier_head: str
    earlier_revision: int = Field(gt=0)
    target: LocalReviewId
    target_head: str
    target_revision: int = Field(gt=0)
    checks: tuple[RepeatCheck, ...] = Field(min_length=1, max_length=MAX_CHECKS)
    matches: tuple[str, ...]
    unfinished_matches: tuple[str, ...]
    other_open: tuple[str, ...]
    repeatable: RepeatInstructions | None = Field(default=None, exclude_if=lambda v: v is None)


class ReturnOptions(_Row):
    format: Literal["scopeproof-replan-returns-v1"] = "scopeproof-replan-returns-v1"
    batch_sha256: _Digest
    options: tuple[RepeatTarget, ...]
    unpaired_files: tuple[_Number, ...]
    guidance: str = (
        "File numbers follow the earlier sheets in order. Compare each build yourself. "
        "Only matching open checks are proposed. Select changed requirements separately. "
        "Choose instructions again only for matching checks. Interactions need both checks. "
        "Earlier observations, CI and decisions stay on the earlier build. "
        "Inspect the original return separately."
    )

    def instructions_for(
        self, origin: ReturnOrigin, sheet: VerificationSheet,
    ) -> RepeatInstructions | None:
        if origin.batch_sha256 == self.batch_sha256:
            for option in self.options:
                if (
                    option.file_number != origin.file_number
                    or option.target != sheet.context.review_id
                ):
                    continue
                if not option.repeatable:
                    return None
                digest = sha256(sheet.context.model_dump_json().encode()).hexdigest()
                if digest != option.repeatable.context_sha256:
                    break
                return option.repeatable.selected(tuple(c.criterion_id for c in sheet.checks))
        raise ValueError("Review the earlier files and target builds again.")

    def select(
        self, pairs: Sequence[tuple[int, str]], choices: Sequence[tuple[str, str]], *,
        unfinished: bool = False,
    ) -> tuple[list[tuple[str, str]], dict[str, ReturnOrigin]]:
        if not pairs or (choices and unfinished):
            raise ValueError("Choose targets and either specific checks or unfinished matches.")
        options = {(o.file_number, o.target): o for o in self.options}
        if (
            len({n for n, _ in pairs}) != len(pairs)
            or len({key for _, key in pairs}) != len(pairs)
            or any(type(n) is not int or (n, key) not in options for n, key in pairs)
        ):
            raise ValueError("Choose each listed file and target at most once.")
        if choices and {key for key, _ in choices} != {key for _, key in pairs}:
            raise ValueError("Choose checks only for the requested targets, at least one each.")
        origins = {}
        checks = []
        for n, key in pairs:
            option = options[n, key]
            selected = (
                tuple(cid for target, cid in choices if target == key)
                if choices else option.unfinished_matches if unfinished else option.matches
            )
            if (
                not selected or len(set(selected)) != len(selected)
                or set(selected) - set(option.matches) - set(option.other_open)
            ):
                raise ValueError(f"Choose open checks explicitly for file {n} or omit it.")
            origins[key] = ReturnOrigin(file_number=n, batch_sha256=self.batch_sha256)
            checks.extend((key, cid) for cid in selected)
        return checks, origins


def return_options(
    sources: Mapping[str, ReviewState], reviewer: str, payloads: Sequence[bytes],
) -> ReturnOptions:
    if not (
        1 <= len(payloads) <= DISCOVERY_PAGE_SIZE and 1 <= len(sources) <= DISCOVERY_PAGE_SIZE
    ):
        raise ValueError("Choose up to ten earlier sheets and ten saved reviews.")
    binding = sha256(b"replan-returns-v1\0")
    options = []
    unpaired = []
    for n, raw in enumerate(payloads, 1):
        sheet = read_sheet(raw)
        if not sheet.for_reviewer(reviewer):
            raise ValueError(f"Use the original reviewer for file {n}.")
        binding.update(sha256(raw).digest())
        start = len(options)
        for key, state in sources.items():
            review = state.review
            if (
                not state.bundle or review.final_acceptance or not review.can_analyze
                or key != review.review_id or review.pr_number != sheet.context.pr_number
                or review.repository.casefold() != sheet.context.repository.casefold()
            ):
                continue
            try:
                plan = replan_session(state.bundle, reviewer, raw)
            except ValueError:
                continue
            repeatable = RepeatInstructions(
                context_sha256=sha256(plan.current.model_dump_json().encode()).hexdigest(),
                questions=plan.repeatable_questions,
                scenarios=tuple(option.key for option in plan.repeatable_cases),
                interactions=plan.repeatable_interactions,
            )
            options.append(RepeatTarget(
                repeatable=repeatable.selected(plan.matches),
                file_number=n, earlier_head=plan.previous.head_sha,
                earlier_revision=plan.previous.revision, target=key,
                target_head=plan.current.head_sha, target_revision=plan.current.revision,
                checks=plan.checks, matches=plan.matches,
                unfinished_matches=plan.unfinished_matches, other_open=plan.other_open,
            ))
        if start == len(options):
            unpaired.append(n)
    return ReturnOptions(
        batch_sha256=binding.hexdigest(), options=tuple(options), unpaired_files=tuple(unpaired),
    )
