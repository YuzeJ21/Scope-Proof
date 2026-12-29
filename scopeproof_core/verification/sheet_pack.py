"""Prepare separate blank worksheets for explicit checks in selected saved reviews."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from scopeproof_core.reporting.ci_snapshot import build_ci_status_snapshot
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    load_ci_status_manifest,
    validate_ci_manifest_context,
)
from scopeproof_core.schemas.models import (
    LocalReviewId,
    ReviewBundle,
    ReviewState,
    normalized_criteria_sha256,
)
from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.requirement_trace import EvidencePair, compare_selected_checks
from scopeproof_core.storage.review_handoff import handoff_from_sources
from scopeproof_core.verification.check_ideas import CheckIdea, scenario_guides
from scopeproof_core.verification.interaction_guide import QUESTIONS, InteractionGuide
from scopeproof_core.verification.interactions import (
    Interaction,
    InteractionMenu,
    InteractionRequest,
    interaction_menu,
)
from scopeproof_core.verification.plan import verification_plans
from scopeproof_core.verification.reassessment import RecheckRow, compare_for_rechecks
from scopeproof_core.verification.recovery import (
    RecoveryChecklist,
    RecoverySource,
    recovery_checklist,
)
from scopeproof_core.verification.replan_returns import ReturnOptions, ReturnOrigin
from scopeproof_core.verification.rule_pairs import RuleComparison, SentencePair
from scopeproof_core.verification.session import (
    MAX_CHECKS,
    QuestionRef,
    ScenarioMenu,
    VerificationSheet,
    export_worksheet,
    read_sheet,
)
from scopeproof_core.verification.session_ideas import SessionIdeaRequest
from scopeproof_core.verification.worksheet_archive import worksheet_zip

MAX_PLAN_BYTES = 1024 * 1024
_Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class _Entry(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class _Review(_Entry):
    review_id: LocalReviewId
    state_fingerprint: _Digest
    available: tuple[str, ...]


class _RecheckLink(_Entry):
    baseline_id: str = Field(pattern=r"^AC-[0-9]{2,}$")
    target_id: str = Field(pattern=r"^AC-[0-9]{2,}$")


class _Reassessment(_Entry):
    links: tuple[_RecheckLink, ...] = Field(
        default=(), max_length=MAX_CHECKS * MAX_CHECKS, exclude_if=lambda v: not v,
    )
    baseline: LocalReviewId
    scope: Literal["analysis", "requirements_only"]
    changes: tuple[RecheckRow, ...] = Field(min_length=1, max_length=MAX_CHECKS)


class _Issued(_Entry):
    interaction: InteractionGuide | None = Field(default=None, exclude_if=lambda v: v is None)
    scenarios: tuple[Annotated[str, Field(pattern=r"^AC-\d{2,}\.[1-9][0-9]*$")], ...] = Field(
        default=(), max_length=20 * MAX_CHECKS, exclude_if=lambda rows: not rows,
    )
    from_return: ReturnOrigin | None = Field(default=None, exclude_if=lambda v: v is None)
    questions: tuple[QuestionRef, ...] = Field(
        default=(), max_length=MAX_CHECKS, exclude_if=lambda rows: not rows,
    )
    reassessment: _Reassessment | None = Field(default=None, exclude_if=lambda v: v is None)
    review_id: LocalReviewId
    filename: str = Field(pattern=r"^checks-[0-9]{2}-pr-[0-9]+-[a-f0-9]{12}\.json$")
    sha256: _Digest
    criteria: tuple[str, ...] = Field(min_length=1, max_length=MAX_CHECKS)
    planned_ci: tuple[_Digest, ...] = Field(
        default=(), max_length=2, exclude_if=lambda digests: not digests,
    )


def _selected_links(
    sheets: Sequence[_Issued], missing: Sequence[tuple[str, str]] | None = None,
) -> list[tuple[str, str, str]]:
    include = set(missing) if missing is not None else None
    return [
        (s.review_id, link.baseline_id, link.target_id)
        for s in sheets if s.reassessment for link in s.reassessment.links
        if include is None or (s.review_id, link.target_id) in include
    ]


class _Worksheet(_Issued):
    sheet: VerificationSheet = Field(exclude=True, repr=False)
    recovery: RecoveryChecklist | None = Field(default=None, exclude=True, repr=False)


class _RuleSelection(_Entry):
    anchor: LocalReviewId
    anchor_id: str = Field(pattern=r"^AC-\d{2,}$")
    other: LocalReviewId
    other_id: str = Field(pattern=r"^AC-\d{2,}$")
    sentences: SentencePair
    side: Literal["anchor", "other"]


class _PlanFields(_Entry):
    rule: _RuleSelection | None = Field(default=None, exclude_if=lambda v: v is None)
    format: Literal["scopeproof-blank-worksheets-v1"] = "scopeproof-blank-worksheets-v1"
    guidance: str = (
        "Private worksheets include selected requirements, questions and review identifiers. "
        "They contain no observations or CI uploads. Check the source before recording results."
    )
    reviewer_sha256: _Digest
    assignment_sha256: _Digest | None = Field(default=None, exclude_if=lambda v: v is None)
    reviews: tuple[_Review, ...] = Field(min_length=1, max_length=DISCOVERY_PAGE_SIZE)


class _Receipt(_PlanFields):
    sheets: tuple[_Issued, ...] = Field(min_length=1, max_length=DISCOVERY_PAGE_SIZE)
    preview_sha256: _Digest


class SheetPlan(_PlanFields):
    sheets: tuple[_Worksheet, ...] = Field(max_length=DISCOVERY_PAGE_SIZE)

    @computed_field
    @property
    def preview_sha256(self) -> str:
        return sha256(self.model_dump_json(exclude_computed_fields=True).encode()).hexdigest()

    def with_return_instructions(
        self, sources: Mapping[str, ReviewState], reviewer: str, menu: ReturnOptions,
        targets: Sequence[str],
    ) -> SheetPlan:
        """Keep each opt-in tied to its selected earlier file and fresh worksheet."""
        if not targets:
            return self
        sheets = {s.review_id: s for s in self.sheets}
        if len(set(targets)) != len(targets) or set(targets) - sheets.keys():
            raise ValueError("Choose each target once from the replanned worksheets.")
        questions = {s.review_id: s.questions for s in self.sheets}
        scenarios = {s.review_id: s.scenarios for s in self.sheets}
        pairs = {s.review_id: s.interaction for s in self.sheets if s.interaction}
        for key in targets:
            row = sheets[key]
            if not row.from_return or row.interaction or row.scenarios or row.questions:
                raise ValueError("Choose new or earlier instructions separately for each target.")
            refs = menu.instructions_for(row.from_return, row.sheet)
            if not refs or len(refs.interactions) > 1:
                raise ValueError("Choose eligible checks with at most one interaction per sheet.")
            questions[key] = refs.questions
            scenarios[key] = refs.scenarios
            if refs.interactions:
                pairs[key] = refs.interactions[0]
        return self._rebuild(sources, reviewer, questions, scenarios, interactions=pairs)

    def pair_request(self, key: str) -> InteractionRequest:
        if self.rule or self.assignment_sha256 or any(s.interaction for s in self.sheets):
            raise ValueError("Choose pairs on the original blank plan.")
        base = self.idea_request(key)
        if len(base.requirements) < 2:
            raise ValueError("Choose at least two checks on this worksheet.")
        return InteractionRequest(
            context=sha256(b"pack-pairs-v1\0" + base.context.encode()).hexdigest(),
            requirements=base.requirements,
        )

    def pair_menu(
        self, sources: Mapping[str, ReviewState], key: str, raw: str,
    ) -> InteractionMenu:
        request = self.pair_request(key)
        if (
            sources.keys() != {r.review_id for r in self.reviews}
            or any(JsonReviewStore.state_fingerprint(sources[r.review_id]) != r.state_fingerprint
                   for r in self.reviews)
            or not sources[key].bundle
        ):
            raise ValueError("Reopen the current worksheet selection before comparing pairs.")
        row = next(r for r in self.sheets if r.review_id == key)
        menu = interaction_menu(
            row.sheet, verification_plans(sources[key].bundle), reply=raw, request=request,
        )
        if not row.recovery:
            return menu
        options = []
        for option in menu.options:
            details = _pair_follow_up(row.recovery, option.checks)
            options.append(Interaction(
                checks=option.checks, focus=option.focus,
                guide="\n".join((option.guide, *details)),
            ))
        return InteractionMenu(context=menu.context, options=tuple(options))

    def with_interactions(
        self, sources: Mapping[str, ReviewState], reviewer: str,
        selections: Sequence[tuple[str, str, str, str]],
    ) -> SheetPlan:
        """Both checks must be selected on this worksheet. Only reissues may be partial."""
        if not selections:
            return self
        if self.rule or self.assignment_sha256 or any(
            s.interaction or s.questions or s.scenarios for s in self.sheets
        ):
            raise ValueError("Choose interactions on the original blank worksheet plan.")
        checks = {s.review_id: set(s.criteria) for s in self.sheets}
        interactions = {}
        for key, first, second, focus in selections:
            if (
                key in interactions or first == second or focus not in QUESTIONS
                or {first, second} - checks.get(key, set())
            ):
                raise ValueError(
                    "Choose one ordered pair of selected checks per worksheet and a focus "
                    "of overlap, order or exception."
                )
            interactions[key] = InteractionGuide.for_pair((first, second), focus)
        return self._rebuild(sources, reviewer, {}, {}, interactions=interactions)

    def idea_request(self, key: str) -> SessionIdeaRequest:
        if any(row.questions or row.scenarios for row in self.sheets):
            raise ValueError("Start with the original worksheet plan.")
        for index, row in enumerate(self.sheets, 1):
            if row.review_id == key:
                request = SessionIdeaRequest.from_sheet(row.sheet)
                binding = f"pack-ideas-v1\0{self.preview_sha256}\0{index}\0{request.context}"
                return SessionIdeaRequest(
                    context=sha256(binding.encode()).hexdigest(), requirements=request.requirements,
                )
        raise ValueError("Choose a worksheet in this plan.")

    def read_ideas(self, key: str, raw: str) -> dict[str, CheckIdea]:
        suggestions = self.idea_request(key).read(raw)
        row = next(s for s in self.sheets if s.review_id == key)
        return {row.criteria[n - 1]: idea for n, idea in suggestions.items()}

    def batch_idea_request(self, keys: Sequence[str]) -> SessionIdeaRequest:
        """Keep the position-to-worksheet routing local and bind the complete ordered selection."""
        if not 2 <= len(keys) <= DISCOVERY_PAGE_SIZE or len(set(keys)) != len(keys):
            raise ValueError("Choose two or more different worksheets for a combined request.")
        requests = [self.idea_request(key) for key in keys]
        requirements = tuple(text for req in requests for text in req.requirements)
        if len(requirements) > MAX_CHECKS:
            raise ValueError(f"Choose up to {MAX_CHECKS} checks across the selected worksheets.")
        binding = "\0".join(["pack-batch-v1", *(req.context for req in requests)])
        request = SessionIdeaRequest(
            context=sha256(binding.encode()).hexdigest(), requirements=requirements,
        )
        if len(request.prompt(independent=True).encode()) > 32 * 1024:
            raise ValueError("Choose fewer worksheets for a combined request up to 32 KiB.")
        return request

    def read_batch_ideas(
        self, keys: Sequence[str], raw: str,
    ) -> dict[tuple[str, str], CheckIdea]:
        ideas = self.batch_idea_request(keys).read(raw)
        criteria = {row.review_id: row.criteria for row in self.sheets}
        positions = [(key, cid) for key in keys for cid in criteria[key]]
        return {positions[n - 1]: idea for n, idea in ideas.items()}

    def with_batch_questions(
        self, sources: Mapping[str, ReviewState], reviewer: str, keys: Sequence[str],
        raw: str, selected: Sequence[tuple[str, str]],
    ) -> SheetPlan:
        ideas = self.read_batch_ideas(keys, raw)
        if len(set(selected)) != len(selected) or set(selected) - ideas.keys():
            raise ValueError("Choose each suggested question once on its original worksheet.")
        return self._add_questions(sources, reviewer, {k: ideas[k] for k in selected})

    def with_questions(
        self, sources: Mapping[str, ReviewState], reviewer: str,
        selected: Mapping[str, tuple[str, Sequence[str]]],
    ) -> SheetPlan:
        """Recheck each reply against the same blank pack before adding selected questions."""
        if not selected:
            return self
        if selected.keys() - {row.review_id for row in self.sheets}:
            raise ValueError("Review the current worksheet selection and reviewer again.")
        chosen = {}
        for key, (raw, ids) in selected.items():
            ideas = self.read_ideas(key, raw)
            if not ids or len(set(ids)) != len(ids) or set(ids) - ideas.keys():
                raise ValueError("Choose each suggested question once on its own worksheet.")
            chosen.update({(key, cid): ideas[cid] for cid in ids})
        return self._add_questions(sources, reviewer, chosen)

    def _add_questions(
        self, sources: Mapping[str, ReviewState], reviewer: str,
        ideas: Mapping[tuple[str, str], CheckIdea],
    ) -> SheetPlan:
        if not ideas:
            return self
        refs = {}
        for row in self.sheets:
            chosen = []
            for check in row.sheet.checks:
                idea = ideas.get((row.review_id, check.criterion_id))
                if idea is None:
                    continue
                chosen.append(QuestionRef.from_idea(check.criterion_id, check.requirement, idea))
            refs[row.review_id] = tuple(chosen)
        return self._rebuild(sources, reviewer, refs, {})

    def scenario_menu(self, key: str) -> ScenarioMenu:
        """Apply choices only to the exact worksheet within this complete plan."""
        if any(row.scenarios for row in self.sheets):
            raise ValueError("Preview scenarios before selecting any cases.")
        for index, row in enumerate(self.sheets, 1):
            if row.review_id == key:
                menu = ScenarioMenu.for_sheet(row.sheet)
                stamp = f"pack-cases-v1\0{self.preview_sha256}\0{index}\0{menu.preview_sha256}"
                return ScenarioMenu(
                    preview_sha256=sha256(stamp.encode()).hexdigest(), options=menu.options,
                )
        raise ValueError("Choose a worksheet in this plan.")

    def with_scenarios(
        self, sources: Mapping[str, ReviewState], reviewer: str,
        choices: Sequence[tuple[str, str, str]],
    ) -> SheetPlan:
        if not choices:
            return self
        selected: dict[str, list[str]] = {}
        menus = {}
        for key, case, pin in choices:
            if key not in menus:
                menus[key] = self.scenario_menu(key)
            if pin != menus[key].preview_sha256:
                raise ValueError("Preview scenarios again for this worksheet and plan.")
            selected.setdefault(key, []).append(case)
        refs = {}
        for key, ids in selected.items():
            menu = menus[key]
            menu.select(menu.preview_sha256, ids)
            refs[key] = tuple(o.key for o in menu.options if o.key in ids)
        return self._rebuild(
            sources, reviewer, {s.review_id: s.questions for s in self.sheets}, refs,
        )

    def match_assignment(
        self, sources: Mapping[str, ReviewState], reviewer: str,
        originals: Mapping[str, VerificationSheet], assignment_sha256: str,
    ) -> SheetPlan:
        """Recover only positions in locally regenerated wording, then require exact blank rows."""
        questions, scenarios, expected, interactions = {}, {}, {}, {}
        for sheet in self.sheets:
            key = sheet.review_id
            previous = originals[key]
            if previous.planned_ci != sheet.planned_ci:
                raise ValueError("Restore each original CI input in order or omit that check.")
            selected = {
                c.criterion_id: c for c in previous.checks if c.criterion_id in sheet.criteria
            }
            if set(selected) != set(sheet.criteria):
                raise ValueError("Choose only checks from the original worksheet.")
            expected[key] = selected
            for check in selected.values():
                if check.interaction:
                    interactions[key] = check.interaction
            refs = []
            for check in selected.values():
                if check.extra:
                    refs.append(QuestionRef.from_idea(
                        check.criterion_id, check.requirement, check.extra,
                    ))
            questions[key] = tuple(refs)
            scenarios[key] = tuple(
                o.key for o in ScenarioMenu.for_sheet(sheet.sheet).options
                if o.guide in selected[o.key.split(".")[0]].scenarios
            )
        rebuilt = self._rebuild(
            sources, reviewer, questions, scenarios, assignment_sha256=assignment_sha256,
            interactions=interactions,
        )
        for row in rebuilt.sheets:
            if (
                row.sheet.context != originals[row.review_id].context
                or row.sheet.checks != tuple(expected[row.review_id].values())
            ):
                raise ValueError("The original worksheet checks changed. Prepare fresh checks.")
        return rebuilt

    def _rebuild(
        self, sources: Mapping[str, ReviewState], reviewer: str,
        questions: Mapping[str, tuple[QuestionRef, ...]], scenarios: Mapping[str, tuple[str, ...]],
        *, assignment_sha256: str | None = None,
        interactions: Mapping[str, InteractionGuide] | None = None,
    ) -> SheetPlan:
        if (
            set(sources) != {r.review_id for r in self.reviews}
            or any(JsonReviewStore.state_fingerprint(sources[r.review_id]) != r.state_fingerprint
                   for r in self.reviews)
            or sha256(reviewer.strip().encode()).hexdigest() != self.reviewer_sha256
        ):
            raise ValueError("Review the current worksheet selection and reviewer again.")
        return _assemble(
            {r.review_id: sources[r.review_id] for r in self.reviews}, reviewer,
            [(s.review_id, cid) for s in self.sheets for cid in s.criteria],
            {s.review_id: s.planned_ci for s in self.sheets},
            questions=questions, scenarios=scenarios, assignment_sha256=assignment_sha256,
            interactions=interactions if interactions is not None else {
                s.review_id: s.interaction for s in self.sheets if s.interaction
            },
            recheck_links=_selected_links(self.sheets),
            reassessments=[(s.reassessment.baseline, s.review_id)
                           for s in self.sheets if s.reassessment],
            recoveries={s.review_id: s.recovery for s in self.sheets if s.recovery},
            origins={s.review_id: s.from_return for s in self.sheets if s.from_return},
        )

    def archive(self, expected: str) -> bytes:
        if not self.sheets or expected != self.preview_sha256:
            raise ValueError("Select checks and preview the current worksheets with this reviewer.")
        members = []
        for row in self.sheets:
            raw = row.sheet.export().encode()
            if sha256(raw).hexdigest() != row.sha256:
                raise ValueError("Worksheet changed. Review the selection again.")
            members.append((row.filename, raw))
        return worksheet_zip(members)


def _pair_follow_up(recovery: RecoveryChecklist, checks: tuple[str, str]) -> list[str]:
    """Project only the selected pair's warnings. Keep the full recovery list on its sheet."""
    lines = [line for line in recovery.current_follow_up if line.partition(" · ")[0] in checks]
    lines.extend(loss.line() for loss in recovery.lost_observations if loss.criterion_id in checks)
    for gap in recovery.missing_attempts:
        affected = [c for c in checks if c in gap.affected]
        if affected:
            lines.append(
                f"{', '.join(affected)} · Run {gap.workflow_run} · "
                f"Missing attempts {gap.first} through {gap.last}"
            )
    return [
        "CI follow-up · Check test mappings separately. This cannot establish execution.",
        *lines[:10],
        *([f"{len(lines) - 10} more entries in the checklist."] if len(lines) > 10 else []),
    ]


def worksheet_manifest_targets(
    selected: Mapping[str, ReviewState], payloads: Sequence[bytes],
) -> tuple[tuple[str, ...], ...]:
    """Suggest only exact matching worksheets. Never assign by name or upload order."""
    if not 1 <= len(selected) <= DISCOVERY_PAGE_SIZE or len(payloads) > 2 * len(selected):
        raise ValueError("Choose at most two CI manifests per selected worksheet.")
    targets = []
    for index, raw in enumerate(payloads, 1):
        try:
            manifest = load_ci_status_manifest(raw)
        except ValueError:
            raise ValueError(f"CI file {index} is not a valid status manifest.") from None
        heads = {run.head_sha for run in manifest.runs}
        eligible = []
        for key, state in selected.items():
            if not state.bundle or state.review.head_sha not in heads:
                continue
            try:
                validate_ci_manifest_context(
                    state.bundle, manifest, normalized_criteria_sha256(state.bundle.criteria),
                )
            except ValueError:
                continue
            eligible.append(key)
        if not eligible:
            raise ValueError(
                f"CI file {index} has no matching PR, reviewed commit and confirmed requirements."
            )
        targets.append(tuple(eligible))
    return tuple(targets)


def _recovery(
    bundle: ReviewBundle, sheet: VerificationSheet, files: Sequence[bytes],
) -> RecoveryChecklist:
    if len(files) == 2:
        comparison = compare_ci_status(bundle, files[0], files[1])
        return recovery_checklist(
            sheet, RecoverySource.from_comparison(comparison), comparison.current_snapshot.criteria,
            comparison.conflicting_observations(),
        )
    current = build_ci_status_snapshot(
        bundle, load_ci_status_manifest(files[0]), manifest_payload=files[0], source="local-file",
    )
    source = RecoverySource.capture(
        current.manifest, current.manifest_sha256, bundle.review.head_sha,
    )
    return recovery_checklist(sheet, (source,), current.criteria, ())


def sheet_plan(
    sources: Mapping[str, ReviewState], reviewer: str, choices: Sequence[tuple[str, str]],
    *, manifests: Mapping[str, Sequence[bytes]] | None = None,
    reassessments: Sequence[tuple[str, str]] = (),
    recheck_links: Sequence[tuple[str, str, str]] = (),
    origins: Mapping[str, ReturnOrigin] | None = None,
    assignment_sha256: str | None = None,
) -> SheetPlan:
    """Validate each chosen report against its worksheet. Discard the bytes before returning."""
    reports = manifests or {}
    selected = {key for key, _ in choices} | {key for key, _, _ in recheck_links}
    if not selected:
        selected = {target for _, target in reassessments}
    if reports.keys() - selected:
        raise ValueError("Choose checks for every review with a supplied CI manifest.")
    pins = {}
    for key, files in reports.items():
        if not 1 <= len(files) <= 2 or any(len(data) > MAX_CI_STATUS_BYTES for data in files):
            raise ValueError("Choose one or two CI manifests up to 1 MiB each per worksheet.")
        pins[key] = tuple(sha256(data).hexdigest() for data in files)
    return _assemble(
        sources, reviewer, choices, pins, reports=reports, reassessments=reassessments,
        recheck_links=recheck_links, origins=origins, assignment_sha256=assignment_sha256,
    )


def rule_sheet_plan(
    sources: Mapping[str, ReviewState], reviewer: str, pair: EvidencePair,
    sentences: SentencePair, side: Literal["anchor", "other"],
) -> SheetPlan:
    """Prepare just the chosen side. Never use the opposite rule as worksheet content."""
    rule = _RuleSelection(
        anchor=pair.anchor.review_id, anchor_id=pair.anchor.check.criterion_id,
        other=pair.other.review_id, other_id=pair.other.check.criterion_id,
        sentences=sentences, side=side,
    )
    if any(
        row.local is None or row.review_id not in sources
        or JsonReviewStore.state_fingerprint(sources[row.review_id]) != row.fingerprint
        for row in (pair.anchor, pair.other)
    ):
        raise ValueError("Compare the two current saved requirements again.")
    rules = RuleComparison.for_selection(
        pair.anchor.local.requirement, pair.other.local.requirement,
        selection=sha256(pair.export().encode()).hexdigest(), reviewer=reviewer,
    )
    rules.label(sentences)
    target, number = (
        (pair.anchor, sentences.anchor) if side == "anchor" else (pair.other, sentences.other)
    )
    key, cid = target.review_id, target.check.criterion_id
    cases = tuple(
        f"{cid}.{n}" for n, guide in enumerate(scenario_guides(target.local.requirement), 1)
        if guide.sentence == number
    )
    # An unsupported sentence keeps the full requirement and blank observation.
    # Never substitute examples from a different sentence or the other build.
    return _assemble(sources, reviewer, [(key, cid)], {}, scenarios={key: cases}, rule=rule)


def _recheck(
    sources: Mapping[str, ReviewState], baseline: str, target: str, requested: list[str],
    links: tuple[_RecheckLink, ...],
) -> _Reassessment:
    before, after = sources[baseline], sources[target]
    if (
        not before.bundle or not after.bundle or after.review.final_acceptance
        or not before.review.can_analyze or not after.review.can_analyze
        or before.review.input_origin != after.review.input_origin
        or before.review.repository.casefold() != after.review.repository.casefold()
        or before.review.pr_number != after.review.pr_number
    ):
        raise ValueError("Choose a comparable baseline and an open target on the same PR.")
    brief = compare_for_rechecks(before.bundle, after.bundle)
    eligible = {
        row.criterion_id: row for row in brief.changes
        if row.previous_decision is not None and row.criterion_id in brief.open_checks
    }
    # Preserve earlier receipts and default selections. Matching words under a new
    # ID can add a blank check only when the reviewer explicitly selects that ID.
    decisions = {r.criterion_id: r.decision for r in after.bundle.resolutions}
    for cid in requested:
        if cid in eligible:
            continue
        reasons = tuple(lead.summary() for lead in brief.wording_leads if cid in lead.open_ids)
        if reasons:
            eligible[cid] = RecheckRow(
                criterion_id=cid, reasons=(*reasons, "Confirm the target independently"),
                previous_decision=None, current_decision=decisions.get(cid),
                disposition="Open check",
            )
    if links:
        prior = {row.criterion_id: row.previous_decision for row in brief.changes}
        old = {c.criterion_id: c.text for c in before.bundle.criteria}
        new = {c.criterion_id: c.text for c in after.bundle.criteria}
        open_ids = set(brief.open_checks) | set(brief.other_open_checks)
        reasons_by_target: dict[str, list[str]] = {}
        for link in links:
            origin, cid = link.baseline_id, link.target_id
            decision = prior.get(origin)
            if (
                brief.scope != "requirements_only" or decision is None or cid not in open_ids
                or old[origin] == new[cid]
            ):
                raise ValueError(
                    "Link an affected earlier decision to an open check with different wording."
                )
            label = decision.value.replace("_", " ")
            reasons_by_target.setdefault(cid, []).append(
                f"Reviewer selected baseline {origin} ({label}) for comparison with {cid}"
            )
        for cid, reasons in reasons_by_target.items():
            # A selected link records a question, never a reassignment of an earlier decision.
            existing = eligible.get(cid)
            eligible[cid] = RecheckRow(
                criterion_id=cid, disposition="Open check",
                previous_decision=existing.previous_decision if existing else None,
                current_decision=decisions.get(cid),
                reasons=(
                    *(existing.reasons if existing else ()), *reasons,
                    "Wording differs. Verify the target independently.",
                ),
            )
    if not eligible or set(requested) - eligible.keys():
        raise ValueError("Choose open checks tied to affected decisions on this baseline.")
    chosen = requested or list(eligible)
    if len(chosen) > MAX_CHECKS:
        raise ValueError(f"Select up to {MAX_CHECKS} affected checks per target.")
    return _Reassessment(
        baseline=baseline, scope=brief.scope, links=links,
        changes=tuple(eligible[cid] for cid in chosen),
    )


def _assemble(
    sources: Mapping[str, ReviewState], reviewer: str, choices: Sequence[tuple[str, str]],
    pins: Mapping[str, tuple[str, ...]], *, reports: Mapping[str, Sequence[bytes]] | None = None,
    reassessments: Sequence[tuple[str, str]] = (),
    recheck_links: Sequence[tuple[str, str, str]] = (),
    questions: Mapping[str, tuple[QuestionRef, ...]] | None = None,
    scenarios: Mapping[str, tuple[str, ...]] | None = None,
    interactions: Mapping[str, InteractionGuide] | None = None,
    assignment_sha256: str | None = None,
    recoveries: Mapping[str, RecoveryChecklist] | None = None,
    origins: Mapping[str, ReturnOrigin] | None = None,
    rule: _RuleSelection | None = None,
) -> SheetPlan:
    """Only original planning reads manifests. Reissues repeat pins without asserting results."""
    reviewer = reviewer.strip()
    if not reviewer or not 1 <= len(sources) <= DISCOVERY_PAGE_SIZE:
        raise ValueError("Choose saved reviews and enter the decision reviewer.")
    selected: dict[str, list[str]] = {key: [] for key in sources}
    for key, cid in choices:
        if key not in selected or cid in selected[key]:
            raise ValueError("Choose a check only once from a selected review.")
        selected[key].append(cid)
    if origins and (
        reassessments or {key for key, _ in choices} != origins.keys()
        or len({r.file_number for r in origins.values()}) != len(origins)
        or len({r.batch_sha256 for r in origins.values()}) != 1
    ):
        raise ValueError("Choose distinct earlier files from one return selection.")
    baselines = {}
    for baseline, target in reassessments:
        if (
            target in baselines or baseline == target or baseline not in sources
            or target not in sources
        ):
            raise ValueError("Choose one distinct saved baseline per selected target.")
        baselines[target] = baseline
    links: dict[str, list[_RecheckLink]] = {}
    seen = set()
    for key, origin, cid in recheck_links:
        if key not in baselines or (key, origin, cid) in seen:
            raise ValueError("Use distinct rewrite links on selected reassessment targets.")
        seen.add((key, origin, cid))
        links.setdefault(key, []).append(_RecheckLink(baseline_id=origin, target_id=cid))
        if cid not in selected[key]:
            selected[key].append(cid)
    chosen = {key for key, ids in selected.items() if ids}
    if baselines and chosen and chosen != baselines.keys():
        raise ValueError("Select affected checks for each requested target only.")
    reviews = []
    sheets = []
    for index, (key, state) in enumerate(sources.items(), 1):
        if key != state.review.review_id:
            raise ValueError("Reload the saved reviews.")
        plans = verification_plans(state.bundle) if state.bundle else {}
        reviews.append(_Review(
            review_id=key, state_fingerprint=JsonReviewStore.state_fingerprint(state),
            available=tuple(plans),
        ))
        reassessment = None
        if key in baselines:
            reassessment = _recheck(
                sources, baselines[key], key, selected[key], tuple(links.get(key, ())),
            )
            selected[key] = [row.criterion_id for row in reassessment.changes]
        if not selected[key]:
            continue
        if not state.bundle or set(selected[key]) - plans.keys():
            raise ValueError("Choose only eligible open checks from each current review.")
        planned_ci = pins.get(key, ())
        if len(set(planned_ci)) != len(planned_ci):
            raise ValueError("Supply each distinct manifest only once per worksheet.")
        refs = (questions or {}).get(key, ())
        ids = [ref.criterion_id for ref in refs]
        if ids != [cid for cid in selected[key] if cid in ids]:
            raise ValueError("Select each question once in the original worksheet order.")
        extras = {r.criterion_id: r.resolve(plans[r.criterion_id].requirement) for r in refs}
        interaction = (interactions or {}).get(key)
        raw = export_worksheet(
            state.bundle, reviewer, selected[key], planned_ci=planned_ci, extras=extras,
            interaction=interaction,
        ).encode()
        sheet = read_sheet(raw)
        cases = (scenarios or {}).get(key, ())
        if cases:
            menu = ScenarioMenu.for_sheet(sheet)
            guides = menu.select(menu.preview_sha256, cases)
            if cases != tuple(o.key for o in menu.options if o.key in cases):
                raise ValueError("Keep the original scenario order for this worksheet.")
            raw = export_worksheet(
                state.bundle, reviewer, selected[key], planned_ci=planned_ci,
                extras=extras, guides=guides, interaction=interaction,
            ).encode()
            sheet = read_sheet(raw)
        checklist = (recoveries or {}).get(key)
        if reports is not None and planned_ci:
            try:
                checklist = _recovery(state.bundle, sheet, reports[key])
            except ValueError:
                raise ValueError(
                    f"Check the CI files for {key} against its PR, reviewed commit "
                    "and confirmed requirements."
                ) from None
        digest = sha256(raw).hexdigest()
        sheets.append(_Worksheet(
            review_id=key, criteria=tuple(selected[key]), sha256=digest, sheet=sheet,
            planned_ci=planned_ci, recovery=checklist, reassessment=reassessment, questions=refs,
            from_return=(origins or {}).get(key), scenarios=cases, interaction=interaction,
            filename=f"checks-{index:02d}-pr-{sheet.context.pr_number}-{digest[:12]}.json",
        ))
    return SheetPlan(
        reviewer_sha256=sha256(reviewer.encode()).hexdigest(),
        reviews=tuple(reviews), sheets=tuple(sheets), assignment_sha256=assignment_sha256,
        rule=rule,
    )


class AssignmentCheck(_Entry):
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    files: tuple[int, ...] = Field(max_length=DISCOVERY_PAGE_SIZE)
    status: Literal[
        "Missing", "Unrequested", "Repeated", "Changed plan", "Open", "Incomplete",
        "Inspect observation",
    ]


class AssignmentComparison(_Entry):
    guidance: str = (
        "Compare with the original worksheet plan. This checks correspondence only. "
        "Inspect observations individually before deciding. File numbers follow input order."
    )
    checks: tuple[AssignmentCheck, ...]
    preview_sha256: _Digest
    missing: SheetPlan | None = Field(exclude=True, repr=False)

    def missing_archive(self, expected: str) -> bytes:
        if not self.missing or expected != self.preview_sha256:
            raise ValueError("Preview the original plan and current returns with missing checks.")
        return self.missing.archive(self.missing.preview_sha256)


def restore_sheet_plan(
    sources: Mapping[str, ReviewState], reviewer: str, payload: bytes,
) -> SheetPlan:
    """Rebuild from selected local reviews. A receipt cannot select paths or supply wording."""
    if not 0 < len(payload) <= MAX_PLAN_BYTES:
        raise ValueError("Choose a worksheet plan up to 1 MiB.")
    try:
        require_unique_json_fields(payload, artifact="Worksheet plan")
        receipt = _Receipt.model_validate_json(payload)
        ids = [r.review_id for r in receipt.reviews]
        if len(ids) != len(sources) or set(ids) != sources.keys():
            raise ValueError
        ordered = {key: sources[key] for key in ids}
        if rule := receipt.rule:
            pair = compare_selected_checks(
                handoff_from_sources(ordered), ordered,
                rule.anchor, rule.anchor_id, rule.other, rule.other_id,
            )
            plan = rule_sheet_plan(ordered, reviewer, pair, rule.sentences, rule.side)
        else:
            choices = [(entry.review_id, cid) for entry in receipt.sheets for cid in entry.criteria]
            pins = {entry.review_id: entry.planned_ci for entry in receipt.sheets}
            plan = _assemble(
                ordered, reviewer, choices, pins,
                assignment_sha256=receipt.assignment_sha256,
                questions={s.review_id: s.questions for s in receipt.sheets},
                scenarios={s.review_id: s.scenarios for s in receipt.sheets},
                interactions={s.review_id: s.interaction for s in receipt.sheets if s.interaction},
                origins={s.review_id: s.from_return for s in receipt.sheets if s.from_return},
                recheck_links=_selected_links(receipt.sheets),
                reassessments=[(s.reassessment.baseline, s.review_id)
                               for s in receipt.sheets if s.reassessment],
            )
        if _Receipt.model_validate_json(plan.model_dump_json()) != receipt:
            raise ValueError
        return plan
    except ValueError:
        raise ValueError(
            "Use the original worksheet plan, decision reviewer and unchanged saved reviews."
        ) from None


def assignment_checks(
    originals: Sequence[VerificationSheet], sources: Mapping[str, ReviewState], reviewer: str,
    files: Sequence[bytes],
) -> tuple[AssignmentCheck, ...]:
    """Compare supplied fields against blank checks, independent of current review status."""
    expected = {
        (item.context.review_id, check.criterion_id): (item, check)
        for item in originals for check in item.checks
    }
    origins: dict[tuple[str, str], list[int]] = {}
    results: dict[tuple[str, str], AssignmentCheck] = {}
    for index, raw in enumerate(files, 1):
        sheet = read_sheet(raw)
        key = sheet.context.review_id
        if key not in sources or not sheet.for_reviewer(reviewer):
            raise ValueError(f"File {index} is outside the selected reviews or reviewer.")
        for check in sheet.checks:
            target = key, check.criterion_id
            visits = origins.setdefault(target, [])
            visits.append(index)
            if target not in expected:
                status = "Unrequested"
            elif len(visits) > 1:
                status = "Repeated"
            else:
                issued, original = expected[target]
                draft = check.observation
                if (
                    sheet.context != issued.context or sheet.planned_ci != issued.planned_ci
                    or check.model_copy(update={"observation": original.observation}) != original
                ):
                    status = "Changed plan"
                elif not any(v.strip() for v in draft.model_dump().values()):
                    status = "Open"
                else:
                    status = "Incomplete" if draft.missing() else "Inspect observation"
            results[target] = AssignmentCheck(
                review_id=key, criterion_id=check.criterion_id, files=tuple(visits), status=status,
            )
    missing = [target for target in expected if target not in results]
    for key, cid in missing:
        results[key, cid] = AssignmentCheck(
            review_id=key, criterion_id=cid, status="Missing", files=(),
        )
    ordered = [*expected, *(key for key in results if key not in expected)]
    return tuple(results[key] for key in ordered)


def compare_sheet_plan(
    sources: Mapping[str, ReviewState], reviewer: str, receipt: bytes, files: Sequence[bytes],
) -> AssignmentComparison:
    if not 1 <= len(files) <= DISCOVERY_PAGE_SIZE:
        raise ValueError(f"Choose 1 to {DISCOVERY_PAGE_SIZE} returned worksheets.")
    plan = restore_sheet_plan(sources, reviewer, receipt)
    checks = assignment_checks([row.sheet for row in plan.sheets], sources, reviewer, files)
    missing = [(c.review_id, c.criterion_id) for c in checks if c.status == "Missing"]
    pin = sha256(b"worksheet-reconciliation-v1\0" + sha256(receipt).digest())
    for raw in files:
        pin.update(sha256(raw).digest())
    return AssignmentComparison(
        checks=checks, preview_sha256=pin.hexdigest(),
        missing=_assemble(
            {r.review_id: sources[r.review_id] for r in plan.reviews}, reviewer, missing,
            {row.review_id: row.planned_ci for row in plan.sheets},
            assignment_sha256=plan.assignment_sha256,
            interactions={
                s.review_id: s.interaction for s in plan.sheets if s.interaction
                and any((s.review_id, cid) in missing for cid in s.interaction.checks)
            },
            origins={
                s.review_id: s.from_return for s in plan.sheets
                if s.from_return and any(key == s.review_id for key, _ in missing)
            },
            scenarios={
                s.review_id: tuple(
                    case for case in s.scenarios if (s.review_id, case.split(".")[0]) in missing
                )
                for s in plan.sheets
            },
            questions={
                s.review_id: tuple(
                    q for q in s.questions if (s.review_id, q.criterion_id) in missing
                )
                for s in plan.sheets
            },
            recheck_links=_selected_links(plan.sheets, missing),
            reassessments=[
                (row.reassessment.baseline, row.review_id) for row in plan.sheets
                if row.reassessment and any(key == row.review_id for key, _ in missing)
            ],
        ) if missing else None,
    )
