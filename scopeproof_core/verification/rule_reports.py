"""Inspect a selected rule against local JUnit titles before issuing a blank check."""

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from scopeproof_core.reviews.historical_analysis import Fingerprint
from scopeproof_core.reviews.junit_suggestions import matching_titles, searchable_titles
from scopeproof_core.reviews.reference_terms import NameRequest, identifier_words
from scopeproof_core.schemas.models import LocalReviewId
from scopeproof_core.verification.archive_titles import MemberHits
from scopeproof_core.verification.report_candidates import ReportArchive
from scopeproof_core.verification.rule_pairs import _sentences, rule_words
from scopeproof_core.verification.sheet_pack import SheetPlan

_Position = Annotated[int, Field(ge=1, le=512)]
_Member = Annotated[int, Field(ge=1, le=32)]


class RuleCases(MemberHits):
    failures: tuple[_Position, ...]
    skipped: tuple[_Position, ...]
    opposing: tuple[_Position, ...]
    zero_assertions: tuple[_Position, ...]


class RuleReports(BaseModel, strict=True, frozen=True, extra="forbid"):
    format: Literal["scopeproof-rule-reports-v1"] = "scopeproof-rule-reports-v1"
    plan_sha256: Fingerprint
    archive_sha256: Fingerprint
    plan_position: int | None = Field(default=None, ge=1, le=256, exclude_if=lambda v: v is None)
    mode: Literal["Shared words", "Manual name", "Suggested names"]
    matches: tuple[RuleCases, ...] = Field(max_length=32)
    junit_members: tuple[_Member, ...]
    unreadable_members: tuple[_Member, ...]
    guidance: str = (
        "Title leads only. Count members and cases from 1 in original order. Opposing means "
        "the same case ID reports both pass and failure across files. Check the job, attempt, "
        "tested commit and assertions separately. Names cannot establish coverage or provenance. "
        "Nothing is imported or added to the worksheet."
    )


@dataclass(frozen=True, repr=False)
class RuleLookup:
    plan_sha256: str
    sentence: str
    archive: ReportArchive
    plan_position: int | None = None

    @classmethod
    def for_plan(cls, plan: SheetPlan, payload: bytes) -> "RuleLookup":
        rule = plan.rule
        if not rule or len(plan.sheets) != 1:
            raise ValueError("Choose one rule and build first.")
        sheet, = plan.sheets
        check, = sheet.sheet.checks
        position = rule.sentences.anchor if rule.side == "anchor" else rule.sentences.other
        sentence = _sentences(check.requirement)[position - 1]
        archive = ReportArchive.read(payload)
        if not any(r and r.format == "junit" for _, r in archive.parsed):
            raise ValueError("No supported JUnit reports in this ZIP. Check the original files.")
        return cls(plan.preview_sha256, sentence, archive)

    def request(self) -> NameRequest:
        if len(self.sentence) > 512:
            raise ValueError("Use a manual name for this long sentence.")
        # The plan includes both saved fingerprints, the reviewer, both positions and side.
        pin = f"rule-title-search-v1:{self.plan_sha256}:{self.archive.digest}"
        if self.plan_position is not None:
            pin += f":planned-sentence:{self.plan_position}"
        return NameRequest(context=sha256(pin.encode()).hexdigest(), requirement=self.sentence)

    def search(self, *, term: str | None = None, reply: str | None = None) -> RuleReports:
        if term is not None and reply is not None:
            raise ValueError("Choose one name search mode.")
        names = None
        if reply is not None:
            names = [identifier_words(n.term) for n in self.request().read(reply)]
        elif term is not None:
            try:
                names = [identifier_words(term)]
            except ValueError:
                raise ValueError("Enter a lowercase identifier such as export_rows.") from None
        words = rule_words(self.sentence)
        reports = {
            i: report for i, (_, report) in enumerate(self.archive.parsed, 1)
            if report and report.format == "junit"
        }
        outcomes = defaultdict(set)
        for report in reports.values():
            for test, result in report.outcomes.items():
                outcomes[test].add(result)
        matches = []
        seen = {}
        for i, report in reports.items():
            if names is None:
                hits = {
                    test for test, tokens in searchable_titles(report)
                    if len(words.intersection(tokens)) >= 2
                }
            else:
                hits = {t for name in names for t in matching_titles(report, name)}
            if not hits:
                continue
            cases = {
                pos: t for pos, t in enumerate(report.outcomes, 1) if t in hits
            }
            digest = report.artifact_sha256
            zero = set(report.zero_assertion_digests)
            matches.append(RuleCases(
                member=i, report_sha256=digest, same_bytes_as=seen.get(digest),
                positions=tuple(cases), warnings=bool(report.warnings or zero),
                failures=tuple(p for p, t in cases.items() if report.outcomes[t] == "failed"),
                skipped=tuple(p for p, t in cases.items() if report.outcomes[t] == "skipped"),
                opposing=tuple(p for p, t in cases.items() if {"passed", "failed"} <= outcomes[t]),
                zero_assertions=tuple(
                    p for p, t in cases.items() if sha256(t.encode()).hexdigest() in zero
                ),
            ))
            seen.setdefault(digest, i)
        return RuleReports(
            plan_sha256=self.plan_sha256, archive_sha256=self.archive.digest,
            plan_position=self.plan_position,
            mode="Shared words" if names is None else (
                "Suggested names" if reply is not None else "Manual name"
            ),
            matches=tuple(matches), junit_members=tuple(reports),
            unreadable_members=tuple(
                i for i, (_, report) in enumerate(self.archive.parsed, 1) if not report
            ),
        )


class SentenceLeads(BaseModel, strict=True, frozen=True, extra="forbid"):
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    sentence: int = Field(gt=0)
    members: tuple[_Member, ...]
    shared_members: tuple[_Member, ...]
    opposing_members: tuple[_Member, ...]
    text: str = Field(default="", exclude=True, repr=False)


class PlanTitles(BaseModel, strict=True, frozen=True, extra="forbid"):
    format: Literal["scopeproof-planned-title-search-v1"] = "scopeproof-planned-title-search-v1"
    plan_sha256: Fingerprint
    archive_sha256: Fingerprint
    sentences: tuple[SentenceLeads, ...] = Field(min_length=1, max_length=256)
    unreadable_members: tuple[_Member, ...]
    guidance: str = (
        "Each lead shares two distinct words with one sentence. Shared members contain a case "
        "matching multiple checks. Opposing members contain a case reporting both pass and "
        "failure across files. Inspect the original job, checkout and assertions separately. "
        "Missing names do not establish missing tests. No mapping, observation or decision changed."
    )

    def lookup(self, archive: ReportArchive, rid: str, cid: str, number: int) -> RuleLookup:
        if archive.digest == self.archive_sha256:
            for pos, item in enumerate(self.sentences, 1):
                if item.text and (item.review_id, item.criterion_id, item.sentence) == (
                    rid, cid, number,
                ):
                    return RuleLookup(self.plan_sha256, item.text, archive, pos)
        raise ValueError("Choose a sentence in the current plan and its original ZIP.")


def search_plan_titles(plan: SheetPlan, archive: ReportArchive) -> PlanTitles:
    """Index the selected wording once. Keep name collisions visible across different PRs."""
    sentences = []
    by_word = defaultdict(set)
    for entry in plan.sheets:
        for check in entry.sheet.checks:
            for number, text in enumerate(_sentences(check.requirement), 1):
                if len(sentences) >= 256:
                    raise ValueError("Choose fewer checks to search up to 256 sentences at once.")
                for word in rule_words(text):
                    by_word[word].add(len(sentences))
                sentences.append((entry.review_id, check.criterion_id, number, text))
    if not sentences:
        raise ValueError("Select at least one confirmed check to search.")
    reports = {
        i: r for i, (_, r) in enumerate(archive.parsed, 1) if r and r.format == "junit"
    }
    if not reports:
        raise ValueError("No supported JUnit reports in this ZIP. Check the original files.")
    results = defaultdict(set)
    for report in reports.values():
        for test, status in report.outcomes.items():
            results[test].add(status)
    members, shared, opposing = defaultdict(set), defaultdict(set), defaultdict(set)
    for i, report in reports.items():
        for test, tokens in searchable_titles(report):
            once, twice = set(), set()
            for word in set(tokens):
                if candidates := by_word.get(word):
                    twice.update(once & candidates)
                    once.update(candidates)
            if not twice:
                continue
            ambiguous = len({sentences[n][:2] for n in twice}) > 1
            conflict = {"passed", "failed"} <= results[test]
            for n in twice:
                members[n].add(i)
                if ambiguous:
                    shared[n].add(i)
                if conflict:
                    opposing[n].add(i)
    return PlanTitles(
        plan_sha256=plan.preview_sha256, archive_sha256=archive.digest,
        unreadable_members=tuple(i for i, (_, r) in enumerate(archive.parsed, 1) if r is None),
        sentences=tuple(
            SentenceLeads(
                review_id=rid, criterion_id=cid, sentence=num, text=text,
                members=tuple(sorted(members[n])), shared_members=tuple(sorted(shared[n])),
                opposing_members=tuple(sorted(opposing[n])),
            ) for n, (rid, cid, num, text) in enumerate(sentences)
        ),
    )
