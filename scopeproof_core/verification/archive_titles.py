"""Find possible JUnit reports before selecting a ZIP member or assigning a test."""

from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.reviews.historical_analysis import Fingerprint
from scopeproof_core.reviews.junit_suggestions import matching_titles
from scopeproof_core.reviews.reference_terms import NameRequest, identifier_words
from scopeproof_core.schemas.models import LocalReviewId, ReviewState
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.report_candidates import ReportArchive

_Member = Annotated[int, Field(ge=1, le=32)]
_Case = Annotated[int, Field(ge=1, le=512)]


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class MemberHits(_Row):
    member: _Member
    report_sha256: Fingerprint
    same_bytes_as: _Member | None
    positions: tuple[_Case, ...] = Field(min_length=1, max_length=512)
    warnings: bool


class TitleSearch(_Row):
    term: str = Field(min_length=3, max_length=80)
    quote: str | None = Field(max_length=512)
    matches: tuple[MemberHits, ...] = Field(max_length=32)


class ArchiveTitles(_Row):
    format: Literal["scopeproof-archive-title-search-v1"] = "scopeproof-archive-title-search-v1"
    review_id: LocalReviewId
    state_fingerprint: Fingerprint
    criterion_id: str
    archive_sha256: Fingerprint
    junit_members: tuple[_Member, ...]
    unreadable_members: tuple[_Member, ...]
    searches: tuple[TitleSearch, ...] = Field(max_length=3)
    guidance: str = (
        "Title leads only. Positions count all ZIP members and cases in XML order, starting at 1. "
        "Only supported JUnit titles are searchable. A name cannot establish a rename, mapping, "
        "tested commit or result. Inspect the job and assertions separately."
    )


def archive_name_request(
    archive: ReportArchive, state: ReviewState, cid: str, reviewer: str,
    baseline_sha256: str | None = None,
) -> NameRequest:
    if not any(report and report.format == "junit" for _, report in archive.parsed):
        raise ValueError("No supported JUnit reports in this ZIP. Check the original files.")
    binding = f"archive-title-search-v1:{archive.digest}:{baseline_sha256 or ''}"
    return NameRequest.for_review(state, cid, reviewer, sha256(binding.encode()).hexdigest())


def search_archive_titles(
    archive: ReportArchive, state: ReviewState, cid: str, reviewer: str, *,
    term: str | None = None, reply: str | None = None, baseline_sha256: str | None = None,
) -> ArchiveTitles:
    if (
        (term is None) == (reply is None) or not reviewer.strip()
        or not state.bundle or not state.bundle.review.can_analyze
        or not state.criteria_revision.confirmed
        or not any(c.criterion_id == cid for c in state.bundle.criteria)
    ):
        raise ValueError("Choose a confirmed requirement, reviewer and one search mode.")
    if reply is not None:
        request = archive_name_request(archive, state, cid, reviewer, baseline_sha256)
        terms = [(item.term, item.quote) for item in request.read(reply)]
    else:
        terms = [(term, None)]
    reports = {
        n: report for n, (_, report) in enumerate(archive.parsed, 1)
        if report and report.format == "junit"
    }
    searches = []
    for name, quote in terms:
        try:
            words = identifier_words(name)
        except ValueError:
            raise ValueError("Enter up to five lowercase words such as idempotency_key.") from None
        matches = []
        seen = {}
        for number, report in reports.items():
            found = matching_titles(report, words)
            if not found:
                continue
            digest = report.artifact_sha256
            matches.append(MemberHits(
                member=number, report_sha256=digest, same_bytes_as=seen.get(digest),
                positions=tuple(n for n, t in enumerate(report.outcomes, 1) if t in found),
                warnings=bool(report.warnings or report.zero_assertion_digests),
            ))
            seen.setdefault(digest, number)
        searches.append(TitleSearch(term=name, quote=quote, matches=tuple(matches)))
    return ArchiveTitles(
        review_id=state.review.review_id,
        state_fingerprint=JsonReviewStore.state_fingerprint(state),
        archive_sha256=archive.digest, criterion_id=cid, junit_members=tuple(reports),
        unreadable_members=tuple(
            n for n, (_, report) in enumerate(archive.parsed, 1) if report is None
        ), searches=tuple(searches),
    )
