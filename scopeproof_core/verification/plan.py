"""Ground a proposed reviewer check in one confirmed requirement and its static citations."""

import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from textwrap import indent

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.gates.validation import validated_review_bundle
from scopeproof_core.presentation import linked_verification_level
from scopeproof_core.reviews.criteria_comparison import CriterionRecordChange, RecordedCriteriaDiff
from scopeproof_core.reviews.junit_audit import active_junit_results, repeated_label_passes
from scopeproof_core.reviews.reference_audit import active_references
from scopeproof_core.reviews.related_source import saved_test_cautions
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    Criterion,
    CriterionType,
    EvidenceItem,
    EvidenceLevel,
    EvidenceSourceScope,
    EvidenceType,
    Finding,
    HumanDecision,
    HumanResolution,
    IngestionState,
    ReviewBundle,
    ReviewerSelectedReference,
)

_QUESTIONS = {
    CriterionType.BEHAVIOR: (
        "Which input or action triggers the requirement? Compare the observable result "
        "with the exact wording. If a boundary is specified, check both sides."
    ),
    CriterionType.ERROR_STATE: (
        "What conditions trigger this state? Compare what the user sees there and after "
        "the condition clears."
    ),
    CriterionType.PERMISSION: (
        "Which roles and resources are in scope? Compare an allowed case with a denied "
        "case and check what each user can see or change."
    ),
    CriterionType.ANALYTICS: (
        "Which action should emit the event? Check its fields and count, then compare "
        "with an action outside the stated trigger."
    ),
    CriterionType.DOCUMENTATION: (
        "Can a reader follow the documented example for this revision? Compare the "
        "documented inputs and result with the cited behavior."
    ),
    CriterionType.MIGRATION: (
        "Which records must change or stay intact? Compare representative synthetic "
        "records before and after the migration in a disposable environment."
    ),
    CriterionType.NON_FUNCTIONAL: (
        "Under what conditions is the behavior observable? Record the measurement or "
        "visible state. Apply a threshold only if the requirement supplies one."
    ),
}


_WHOLE_COUNT = r"0|[1-9][0-9]{0,8}"
_COUNT_BOUNDARY = re.compile(
    rf"(?<!\S)(?P<operator>between +(?P<lower>{_WHOLE_COUNT}) +and +|"
    r"(?:at most|at least|up to|above|below|under|over|exactly|"
    r"(?:less|greater) than or equal to|(?:(?:no|not) +)?(?:more|less|fewer) +than|greater than|"
    r"limit(?:ed)? to|limit of) +|(?:[<>]=?|[≤≥]) *)?"
    rf"(?P<count>{_WHOLE_COUNT}) +(?:(?P<middle>or +(?:more|fewer|less)) +)?"
    r"(?P<unit>items?|rows?|files?|records?|characters?|entry|entries|attachments?|selections?)"
    r"(?: +(?P<trailing>or +(?:more|fewer|less)))?"
    r"(?=$|[.,;:!?](?:\s|$))",
    re.IGNORECASE,
)


class CountExamples(BaseModel, frozen=True, extra="forbid"):
    description: str
    endpoints: tuple[int, ...]
    values: tuple[int, ...]

    def scenarios(self) -> tuple[str, ...]:
        def label(value: int) -> str:
            low, high = self.endpoints[0], self.endpoints[-1]
            if value < low:
                return "Just below the limit" if low == high else "Below the lower endpoint"
            if value > high:
                return "Just above the limit" if low == high else "Above the upper endpoint"
            if low == high:
                return "At the limit"
            if value == low:
                return "At the lower endpoint"
            if value == high:
                return "At the upper endpoint"
            return "Between the endpoints"

        return tuple(f"Count {n} · {label(n)}" for n in self.values)


def ends_with_negation(prefix: str) -> bool:
    """Avoid presenting an excerpt that drops an adjacent negation."""
    return bool(re.search(r"(?:\b(?:not|never|no|cannot)|n['\u2019]t)\s+\Z", prefix, re.IGNORECASE))


_COUNT_MARKUP = ("`", "~", "<!--", "</")


def _count_phrase(text: str) -> tuple[re.Match[str], CountExamples] | None:
    """Suggest adjacent synthetic counts only for a single explicit whole-count phrase."""
    if any(marker in text for marker in _COUNT_MARKUP):
        return None
    match = _COUNT_BOUNDARY.search(text)
    if not match or re.search(r"\d", text[:match.start()] + text[match.end():]):
        return None
    if ends_with_negation(text[:match.start()]):
        return None
    # Reject bare counts and multiple operators such as "at least 5 files or fewer".
    if sum(bool(match[key]) for key in ("operator", "middle", "trailing")) != 1:
        return None
    count = int(match["count"])
    endpoints = [count]
    instruction = ""
    if match["lower"] is not None:
        lower = int(match["lower"])
        if lower >= count:
            return None
        endpoints.insert(0, lower)
        instruction = "Confirm whether each endpoint is included. "
    nearby = sorted({
        n for endpoint in endpoints for n in (endpoint - 1, endpoint, endpoint + 1) if n >= 0
    })
    examples = ", ".join(map(str, nearby[:-1])) + f" and {nearby[-1]}"
    return match, CountExamples(
        description=(
            f"Proposed counts for “{match[0]}” · {examples}. {instruction}"
            "Use the full confirmed requirement to determine the expected behavior at each count."
        ),
        endpoints=tuple(endpoints), values=tuple(nearby),
    )


def unique_phrase_span(text: str, quote: str) -> tuple[int, int] | None:
    # A lookahead advances one character even when two phrases share a word.
    matches = re.finditer(rf"(?=(?<!\w){re.escape(quote)}(?!\w))", text)
    match = next(matches, None)
    if match is None or next(matches, None) is not None:
        return None
    return match.start(), match.start() + len(quote)


def sentence_spans(text: str) -> Iterator[tuple[int, int]]:
    """Keep worksheet limits and quoted conditions within the same sentence boundaries."""
    left = 0
    for stop in re.finditer(r"[.!?](?=\s|$)", text):
        yield left, stop.end()
        left = stop.end()
    if left < len(text):
        yield left, len(text)


def boundary_choices(text: str) -> tuple[tuple[str, CountExamples], ...]:
    """Offer separate limits only where complete sentences give distinct choices."""
    if any(marker in text for marker in _COUNT_MARKUP):
        return ()
    options = {}
    for left, right in sentence_spans(text):
        sentence = text[left:right].strip()
        if sentence.isprintable() and (phrase := _count_phrase(sentence)):
            if sentence in options:
                return ()
            options[sentence] = phrase[1]
    return tuple(options.items()) if len(options) > 1 else ()


def count_examples(text: str, *, quote: str | None = None) -> CountExamples | None:
    if quote is None:
        phrase = _count_phrase(text)
        return phrase[1] if phrase else None

    # Use the original sentence so a shorter quote cannot drop a rate or negation.
    span = unique_phrase_span(text, quote)
    if span is None or any(marker in text for marker in _COUNT_MARKUP):
        return None
    start, end = span
    for left, right in sentence_spans(text):
        if left <= start and end <= right:
            break
    else:
        return None
    phrase = _count_phrase(text[left:right])
    if not phrase:
        return None
    match, examples = phrase
    first = "lower" if match["lower"] is not None else "count"
    if start <= left + match.start(first) and left + match.end("count") <= end:
        return examples
    return None


CONDITION_MARKER = re.compile(
    r"\b(?:only\s+(?:if|when|before|after|until|during|while|with|for|by|to)"
    r"|unless|except\s+(?:when|if|for)"
    r"|(?P<trigger>(?<![-\u2010\u2011])(?:if|when|whenever|while|until|provided\s+that)"
    r"(?![-\u2010\u2011])))\b",
    re.IGNORECASE,
)


def _condition_parts(sentence: str) -> tuple[str, str] | None:
    """Split one explicit trailing condition without interpreting its truth value."""
    body = sentence.rstrip(".!?").strip()
    markers = list(CONDITION_MARKER.finditer(body))
    if not markers:
        return body, ""
    marker = markers[0]
    if len(markers) != 1 or not marker.start() or not body[marker.start() - 1].isspace():
        return None
    action = body[:marker.start()].rstrip().removesuffix(",").rstrip()
    if not action or not body[marker.end():].strip() or not body[marker.end()].isspace():
        return None
    # In "check if the file exists", the clause is what the reviewer checks,
    # not a condition on performing the check.
    if marker["trigger"] and re.search(
        r"\b(?:ask|check|confirm|determine|detect|discover|know|see|tell|test|verify|what)$",
        action, re.I,
    ):
        return None
    return action, body[marker.start():]


TIMING_CASES = (
    "Immediately before the boundary", "At the boundary", "Immediately after the boundary",
)


def timing_boundary(sentence: str) -> str | None:
    """Keep a single explicit event or time verbatim. Never infer which side is allowed."""
    parts = _condition_parts(sentence)
    if not parts:
        return None
    marker = re.fullmatch(r"only\s+(?:before|after|until)\s+(.+)", parts[1], re.I)
    if not marker or re.search(
        r"[,;]|\b(?:and|or|if|when|unless|while|before|after|until|during|except)\b",
        marker[1], re.I,
    ):
        return None
    return marker[1]


def distinct_sentences(text: str, eligible: Callable[[str], bool]) -> dict[int, str]:
    """Number complete sentences consistently with the local quote reminders."""
    if any(marker in text for marker in _COUNT_MARKUP):
        return {}
    options = {}
    seen = set()
    for number, (start, end) in enumerate(sentence_spans(text), 1):
        sentence = text[start:end].strip()
        if not sentence.isprintable() or ";" in sentence or not eligible(sentence):
            continue
        rule = sentence.rstrip(".!?")
        if rule in seen:
            return {}
        seen.add(rule)
        options[number] = sentence
    return options


def condition_choices(text: str) -> dict[int, str]:
    def eligible(sentence: str) -> bool:
        parts = _condition_parts(sentence)
        return bool(parts and parts[1])

    return distinct_sentences(text, eligible)


_RATE_SCOPE = r"account|user|client|tenant|device|workspace|project|key"
_RATE = re.compile(
    r"(?<!\S)(?P<count>[1-9][0-9]{0,8}) +(?P<action>request|call|attempt|upload|message|file)s? +"
    rf"(?:per +(?P<before>{_RATE_SCOPE}) +)?per +(?P<window>second|minute|hour|day)"
    rf"(?: +per +(?P<after>{_RATE_SCOPE}))?$",
    re.IGNORECASE,
)


def _rates(text: str) -> dict[int, tuple[str, re.Match[str]]]:
    """Keep one explicit count, window and scope together. Never convert a rate."""
    if any(marker in text for marker in _COUNT_MARKUP):
        return {}
    choices = {}
    seen = set()
    for number, (start, end) in enumerate(sentence_spans(text), 1):
        sentence = text[start:end].strip()
        rule = sentence.rstrip(".!?")
        match = _RATE.search(rule)
        if not match or (match["before"] and match["after"]):
            continue
        if not sentence.isprintable() or ";" in sentence:
            continue
        prefix = rule[:match.start()].rstrip()
        if re.search(r"\d|[+\-\u2212.,/]\Z|\bper\b", prefix, re.IGNORECASE):
            continue
        if rule in seen:
            return {}
        seen.add(rule)
        choices[number] = sentence, match
    return choices


def rate_choices(text: str) -> dict[int, tuple[str, CountExamples]]:
    choices = {}
    for number, (sentence, match) in _rates(text).items():
        count = int(match["count"])
        choices[number] = sentence, CountExamples(
            description=(
                "Compare independent synthetic counts in one window under the selected "
                "rule. Confirm whether the endpoint is included."
            ),
            endpoints=(count,), values=(count - 1, count, count + 1),
        )
    return choices


class RequirementChangeCheck(BaseModel, frozen=True, extra="forbid"):
    prompt: str
    scenarios: tuple[str, ...] = Field(min_length=1)
    evidence_only: bool = False


def _level_check(previous: EvidenceLevel, current: EvidenceLevel) -> RequirementChangeCheck:
    guidance = {
        EvidenceLevel.E0: "Document any missing evidence before deciding.",
        EvidenceLevel.E1: (
            "Check the implementation, contract or documentation for this commit. "
            "These sources cannot establish test execution."
        ),
        EvidenceLevel.E2: (
            "Inspect the test assertions against the requirement. "
            "Test source alone cannot establish execution."
        ),
    }
    return RequirementChangeCheck(
        prompt=(
            f"Required evidence changed from {previous.value} to {current.value}. "
            "Reassess the unchanged wording on the current commit. "
            "Earlier acceptance does not carry over. "
            + guidance.get(current, " ".join(external_verification_steps(current)))
        ),
        scenarios=("Check the current evidence for the same requirement",),
        evidence_only=True,
    )


def _rate_change(previous: str, current: str, number: int) -> RequirementChangeCheck | None:
    old, new = _rates(previous).get(number), _rates(current).get(number)
    if not old or not new:
        return None
    a, b = old[1], new[1]
    if (a.string[:a.start()], a["action"].lower()) != (b.string[:b.start()], b["action"].lower()):
        return None
    counts = [int(m["count"]) for m in (a, b)]
    windows = [m["window"].lower() for m in (a, b)]
    scopes = [(m["before"] or m["after"] or "").lower() for m in (a, b)]
    if sum(x != y for x, y in (counts, windows, scopes)) != 1:
        return None
    if counts[0] != counts[1]:
        values = sorted({n + offset for n in counts for offset in (-1, 0, 1)})
        prompt = "Compare counts around both limits in the same window with the same scope."
        scenarios = tuple(f"Count {value}" for value in values)
    elif windows[0] != windows[1]:
        prompt = (
            f"Compare the {windows[0]} and {windows[1]} windows. Confirm fixed or rolling rules. "
            "Repeat the same sequence just before, at and after each boundary."
        )
        scenarios = (f"Earlier {windows[0]} window", f"Current {windows[1]} window")
    elif all(scopes):
        prompt = (
            f"Compare counters per {scopes[0]} and per {scopes[1]}. "
            "Where possible, vary one identity at a time within the same window."
        )
        scenarios = (
            f"Same {scopes[0]}, different {scopes[1]}", f"Different {scopes[0]}, same {scopes[1]}",
        )
    else:
        return None
    return RequirementChangeCheck(
        prompt=(
            f"Rate check · Sentence {number} · {prompt} Use a simulated clock and synthetic "
            "counters. Do not generate live traffic. Define the expected result for each "
            "version separately."
        ),
        scenarios=scenarios,
    )


_NEGATED_MODAL = re.compile(
    r"(?<= )(?:(must|shall|should|may|can|will) (?:not|never)|"
    r"(can)(?:not|['\u2019]t)|(must|should)n['\u2019]t)(?= [a-z])", re.IGNORECASE,
)
_OTHER_QUALIFIER = re.compile(
    r"\b(?:must|shall|should|may|can|will|no|not|never|cannot|only|necessarily|"
    r"always|and|or|but|if|unless|except|without)\b|n['\u2019]t\b", re.IGNORECASE,
)


def _negation_change(previous: str, current: str, number: int) -> RequirementChangeCheck | None:
    """Locate one literal wording change without inferring that the expected result reversed."""
    for negative, other, edit in (
        (current, previous, "Added"), (previous, current, "Removed"),
    ):
        match = _NEGATED_MODAL.search(negative)
        if not match:
            continue
        modal = match[1] or match[2] or match[3]
        subject, action = negative[:match.start()], negative[match.end():]
        if (
            subject + modal + action != other or not negative.isprintable()
            or not re.fullmatch(r"[\w -]+[.!]?", subject + action)
            or _OTHER_QUALIFIER.search(subject + action)
        ):
            continue
        return RequirementChangeCheck(
            prompt=(
                f"Negation check · Sentence {number} · {edit} negative wording. "
                "Define the expected result for each version separately. Use an isolated "
                "control to confirm you can detect the effect. If the control fails or the "
                "observation window is incomplete, absence is inconclusive."
            ),
            scenarios=("Synthetic positive control", "Same action under both versions"),
        )
    return None


def _condition_check(previous: str, current: str) -> RequirementChangeCheck | None:
    old, new = _condition_parts(previous), _condition_parts(current)
    if not old or not new or old[0] != new[0] or old[1] == new[1]:
        return None
    boundary = timing_boundary(previous)
    if boundary and boundary == timing_boundary(current):
        if old[1].casefold().split() == new[1].casefold().split():
            return None
        scenarios = TIMING_CASES
        prompt = (
            "Changed timing for the same boundary. Try the action immediately before and after "
            "the event. At the boundary, confirm the ordering rule or record why it is unknown."
        )
    elif not old[1]:
        scenarios = ("Current condition met", "Current condition unmet")
        prompt = "Added condition. Try the same action with the new condition met and unmet."
    elif not new[1]:
        scenarios = ("Earlier condition met", "Earlier condition unmet")
        prompt = "Removed condition. Repeat the action with the earlier condition met and unmet."
    else:
        scenarios = (
            "Only earlier condition met", "Only current condition met", "Both met", "Neither met",
        )
        prompt = (
            "Edited condition. Where possible, try the same action with only the earlier "
            "condition met, only the current one met, both conditions met and neither met."
        )
    return RequirementChangeCheck(
        prompt=f"Condition check · {prompt} "
               "Define the expected result for each version separately.",
        scenarios=scenarios,
    )


def changed_requirement_check(diff: RecordedCriteriaDiff, change: CriterionRecordChange) -> str:
    check = requirement_change_cases(diff, change)
    return check.prompt if check else ""


def requirement_change_cases(
    diff: RecordedCriteriaDiff, change: CriterionRecordChange,
) -> RequirementChangeCheck | None:
    """Propose a check for a single change in wording or required evidence."""
    if (
        not diff.previous.confirmed or not diff.current.confirmed
        or not change.previous or not change.current
    ):
        return None
    if change.changed_fields == ["required_evidence_level"]:
        return _level_check(
            change.previous.required_evidence_level, change.current.required_evidence_level,
        )
    if "text" not in change.changed_fields:
        return None
    previous, current = change.previous.text, change.current.text
    if any(marker in previous or marker in current for marker in _COUNT_MARKUP):
        return None
    earlier = [previous[a:b].strip() for a, b in sentence_spans(previous)]
    later = [current[a:b].strip() for a, b in sentence_spans(current)]
    if len(earlier) != len(later):
        return None
    edits = [i for i, sentence in enumerate(earlier) if sentence != later[i]]
    if len(edits) != 1:
        return None
    index, = edits
    if check := _rate_change(previous, current, index + 1):
        return check
    previous, current = earlier[index], later[index]
    if check := _negation_change(previous, current, index + 1):
        return check
    if check := _condition_check(previous, current):
        return check
    old = _count_phrase(previous)
    new = _count_phrase(current)
    if not old or not new:
        return None

    def subject(match: re.Match[str]) -> tuple[str, str, str]:
        unit = match["unit"].casefold()
        return (
            match.string[:match.start()], match.string[match.end():],
            "entry" if unit == "entries" else unit.removesuffix("s"),
        )

    if subject(old[0]) != subject(new[0]):
        return None
    counts = sorted(set(old[1].values) | set(new[1].values))
    if old[1].endpoints == new[1].endpoints:
        def operator(match: re.Match[str]) -> str:
            wording = match["operator"] or match["middle"] or match["trailing"]
            return " ".join(wording.casefold().split())

        if operator(old[0]) == operator(new[0]):
            return None
        prompt = (
            f"Compare the result at count {new[1].endpoints[0]}. "
            "Check whether each version includes that count."
        )
    else:
        examples = ", ".join(map(str, counts[:-1])) + f" and {counts[-1]}"
        prompt = f"Try counts {examples} around both versions of the limit."
    if len(earlier) > 1:
        prompt = f"Sentence {index + 1} · {prompt}"
    return RequirementChangeCheck(
        prompt=f"Boundary check · {prompt} Define the expected result for each version separately.",
        scenarios=tuple(f"Count {count}" for count in counts),
    )


def proposed_counts(text: str) -> str | None:
    examples = count_examples(text)
    return examples.description if examples else None


CHANGE_OBSERVATION_GUIDANCE = (
    "Recheck the scenario in the observation linked to the change request. "
    "Passing CI cannot resolve the request."
)


def external_verification_steps(level: EvidenceLevel) -> tuple[str, ...]:
    """Describe the human record needed above source-level evidence."""
    if level.rank < EvidenceLevel.E3.rank:
        return ()
    observation = (
        "For external verification, record the actual scenario, environment, "
        "observed result and artifact reference for this commit."
    )
    if level == EvidenceLevel.E4:
        return observation, "E4 requires explicit human acceptance for this requirement and commit."
    return (observation,)


class CheckLead(BaseModel):
    """Carry locators and static marker warnings without source text or URLs."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    locator_id: str
    kind: EvidenceType
    scope: EvidenceSourceScope
    path: str
    start: int = Field(ge=1)
    end: int = Field(ge=1)
    cautions: tuple[str, ...]

    @classmethod
    def from_source(cls, item: EvidenceItem | ReviewerSelectedReference) -> "CheckLead":
        if isinstance(item, ReviewerSelectedReference):
            return cls(
                locator_id=item.reference_id, kind=item.evidence_type, scope=item.source_scope,
                path=item.file_path, start=item.line_number, end=item.line_number,
                cautions=saved_test_cautions(item),
            )
        return cls(
            locator_id=item.evidence_id, kind=item.evidence_type, scope=item.source_scope,
            path=item.file_path, start=item.line_start, end=item.line_end,
            cautions=saved_test_cautions(item),
        )

    def label(self) -> str:
        lines = f"L{self.start}" if self.start == self.end else f"L{self.start}-L{self.end}"
        scope = "Changed" if self.scope == EvidenceSourceScope.CHANGED_FILE else "Unchanged"
        return f"{scope} {self.kind.value} · {self.locator_id} · {self.path} {lines}"


def current_decision_cautions(bundle: ReviewBundle) -> dict[str, tuple[str, ...]]:
    """Project current source markers beside positive decisions without inferring past reliance."""
    if not bundle.resolutions:
        return {}
    bundle = validated_review_bundle(bundle)
    head = bundle.review.head_sha
    if not bundle.review.can_analyze or not re.fullmatch(EXACT_HEAD_PATTERN, head):
        return {}
    decided = {
        row.criterion_id for row in bundle.resolutions if row.decision in {
            HumanDecision.ACCEPTED, HumanDecision.ACCEPTED_EXCEPTION,
            HumanDecision.MANUALLY_VERIFIED,
        }
    }
    cited = {
        (finding.criterion_id, eid) for finding in bundle.findings
        if finding.criterion_id in decided for eid in finding.evidence_ids
    }
    checks: dict[str, list[str]] = defaultdict(list)

    def add(item: EvidenceItem | ReviewerSelectedReference, origin: str) -> None:
        if item.evidence_type == EvidenceType.TEST:
            lead = CheckLead.from_source(item)
            if lead.cautions:
                checks[item.criterion_id].append(
                    f"{origin} · {lead.label()} · " + " ".join(lead.cautions)
                )

    for item in bundle.evidence:
        if item.commit_sha == head and (item.criterion_id, item.evidence_id) in cited:
            add(item, "Automatic candidate")
    for ref in active_references(bundle):
        if ref.head_sha == head and ref.criterion_id in decided:
            add(ref, "Reviewer-selected context")
    return {cid: tuple(lines) for cid, lines in checks.items()}


def saved_junit_checks(
    bundle: ReviewBundle, *, include_passes: bool = False,
) -> dict[str, list[str]]:
    """Cite only effective case links. Keep a bounded lead for each report and requirement."""
    checks: dict[str, list[str]] = defaultdict(list)
    for row in active_junit_results(bundle):
        if row.criterion_id is None:
            continue
        if report_check := row.report_check:
            checks[row.criterion_id].append(report_check)
        if row.first_issue or include_passes:
            example = f" · {row.first_issue}" if row.first_issue else ""
            checks[row.criterion_id].append(
                f"Saved JUnit · {row.import_id}{example} · "
                f"Failures {row.failures} · Errors {row.errors} · "
                f"Skipped {row.skipped} · Passed {row.passed}"
            )
    for cid, cases in repeated_label_passes(bundle).items():
        by_report: dict[str, list[str]] = defaultdict(list)
        for case in cases:
            by_report[case.import_id].append(case.case_id)
        for report, ids in by_report.items():
            checks[cid].append(
                f"Check reported pass · {report} · {ids[0]} · "
                f"Mapped passes with a repeated label and different outcomes · {len(ids)}. "
                "Check each assignment separately."
            )
    return checks


class VerificationPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    review_id: str
    revision: int = Field(gt=0)
    head_sha: str = Field(pattern=EXACT_HEAD_PATTERN)
    criterion_id: str
    requirement: str
    level: EvidenceLevel
    question: str
    follow_up: str
    rejected: bool
    missing: tuple[str, ...]
    contradictions: tuple[str, ...] = ()
    leads: tuple[CheckLead, ...]
    selected: tuple[CheckLead, ...]
    saved_junit: tuple[str, ...] = ()

    @property
    def title(self) -> str:
        return f"Proposed check · {self.criterion_id} · Required {self.level.value}"

    def instructions(self) -> list[str]:
        """Keep the check separate from requirement text and gaps already in a report."""
        counts = proposed_counts(self.requirement)
        lines = [
            *([self.follow_up] if self.follow_up else []),
            self.question,
            *([counts] if counts else []),
        ]
        if self.saved_junit:
            lines.append("Inspect saved case links. External results leave the gate unchanged.")
            lines.extend(self.saved_junit)
        lines.append("Static leads only · No check has been run by ScopeProof.")
        for lead in self.leads:
            lines.extend((lead.label(), *lead.cautions))
        if self.selected:
            lines.append("Reviewer-selected context · These lines leave the finding unchanged.")
            for item in self.selected:
                lines.extend((item.label(), *item.cautions))
        if self.rejected:
            lines.append("Find independent evidence before revisiting this decision.")
        elif not any(lead.kind == EvidenceType.TEST for lead in self.leads):
            action = (
                "Inspect the selected test and check its assertions against this requirement."
                if any(item.kind == EvidenceType.TEST for item in self.selected)
                else "Check for a relevant test at this commit."
            )
            lines.append(f"No cited test source in this finding. {action}")
        else:
            lines.append("Inspect the test assertions and confirm they cover this requirement.")
        lines.extend(external_verification_steps(self.level))
        return lines

    def text(self) -> str:
        return "\n".join([
            self.title,
            f"Review {self.review_id} · Criteria revision {self.revision}",
            f"Reviewed commit · {self.head_sha}",
            "Confirmed requirement", indent(self.requirement, "  "),
            *(f"Finding gap · {gap}" for gap in self.missing),
            *(f"Recorded contradiction · {item}" for item in self.contradictions),
            "", *self.instructions(),
        ])


def verification_plan(bundle: ReviewBundle, criterion_id: str) -> VerificationPlan | None:
    """Propose one check without supplying an observation, mapping or decision."""
    return verification_plans(bundle, only=criterion_id).get(criterion_id)


def verification_plans(
    bundle: ReviewBundle, *, only: str | None = None,
) -> dict[str, VerificationPlan]:
    """Validate and index the bundle once for all requested open checks."""
    bundle = validated_review_bundle(bundle)
    review = bundle.review
    if (
        not review.criteria_confirmed or review.final_acceptance
        or bundle.criteria_revision_number == "unknown"
        or not re.fullmatch(EXACT_HEAD_PATTERN, review.head_sha)
        or review.ingestion_state != IngestionState.COMPLETE
        or review.skipped_files or review.ingestion_warnings
        or review.criteria_source_provenance is None
    ):
        return {}
    findings = {f.criterion_id: f for f in bundle.findings}
    resolutions = {r.criterion_id: r for r in bundle.resolutions}
    items = {item.evidence_id: item for item in bundle.evidence}
    selected: dict[str, list[CheckLead]] = {}
    for reference in active_references(bundle):
        selected.setdefault(reference.criterion_id, []).append(CheckLead.from_source(reference))
    saved_junit = saved_junit_checks(bundle)
    plans = {}
    for criterion in bundle.criteria:
        cid = criterion.criterion_id
        if (only is not None and only != cid) or cid not in findings:
            continue
        plan = _propose(
            bundle, criterion, findings[cid], resolutions.get(cid), items,
            tuple(selected.get(cid, ())), tuple(saved_junit.get(cid, ())),
        )
        if plan:
            plans[cid] = plan
    return plans


def _propose(
    bundle: ReviewBundle, criterion: Criterion, finding: Finding,
    resolution: HumanResolution | None, items: dict[str, EvidenceItem],
    selected: tuple[CheckLead, ...], saved_junit: tuple[str, ...],
) -> VerificationPlan | None:
    decision = resolution.decision if resolution else None
    rejected = decision == HumanDecision.REJECTED_FINDING
    follow_up = ""
    if decision == HumanDecision.MANUALLY_VERIFIED:
        linked = linked_verification_level(resolution)
        if linked is None:
            follow_up = "No linked observation. Reconfirm the recorded verification."
        elif linked.rank < criterion.required_evidence_level.rank:
            follow_up = f"Recorded {linked.value} is below the required level."
        else:
            return None
    elif rejected:
        follow_up = "The reviewer rejected this finding. Its citations are excluded."
    elif decision == HumanDecision.CHANGE_REQUIRED:
        follow_up = (
            CHANGE_OBSERVATION_GUIDANCE if resolution and resolution.change_observation_id
            else "Check the requested change against the confirmed wording."
        )
    elif decision is not None:
        return None

    cited = [] if rejected else [items[key] for key in dict.fromkeys(finding.evidence_ids)]

    # Put test cautions first without letting an earlier comment or document hide code.
    ordered = sorted(cited, key=lambda item: item.evidence_type != EvidenceType.TEST)
    leads = [CheckLead.from_source(item) for item in ordered]
    return VerificationPlan(
        review_id=bundle.review.review_id, revision=bundle.criteria_revision_number,
        head_sha=bundle.review.head_sha, criterion_id=criterion.criterion_id,
        requirement=criterion.text,
        level=criterion.required_evidence_level, question=_QUESTIONS[criterion.criterion_type],
        missing=() if rejected else tuple(finding.missing_evidence),
        contradictions=() if rejected else tuple(finding.contradictions),
        follow_up=follow_up, rejected=rejected, selected=selected,
        leads=tuple(leads), saved_junit=saved_junit,
    )
