"""Read-only inspection of cited test lines alongside reported CI outcomes."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from hashlib import sha256

import streamlit as st

from apps.web.source_attachment import source_authority_guard
from scopeproof_core.importers.ci_attempt import (
    JUnitOperators,
    JUnitVariant,
    ParsedCIAttempt,
    is_opaque_junit_id,
)
from scopeproof_core.reviews.ci_report_check import ReportCheck
from scopeproof_core.reviews.junit_suggestions import (
    AssignedNameCaution,
    SuggestionReview,
    assigned_name_cautions,
    saved_test_declarations,
)
from scopeproof_core.reviews.related_source import (
    find_loaded_tests,
    nearby_declarations,
    saved_test_cautions,
    source_location_context,
)
from scopeproof_core.schemas.models import EvidenceItem, ReviewBundle


@dataclass(frozen=True)
class UploadedCase:
    """Session-only lookup result, including cases with no matching declaration."""

    test_id: str
    evidence_ids: tuple[str, ...]
    function_only: bool
    cautions: tuple[tuple[str, str], ...] = ()
    # Keep the citing requirement alongside each marked source location.
    markers: tuple[tuple[str, str], ...] = ()
    title_sha256: str | None = field(default=None, repr=False)
    python_function: str | None = field(default=None, repr=False)


def match_uploaded_cases(
    bundle: ReviewBundle, names: dict[str, str], variants: dict[str, JUnitVariant],
) -> tuple[UploadedCase, ...]:
    hits = saved_test_declarations(bundle, list(names), name_sha256=names, variants=variants)
    cited = {item.evidence_id: item for items in hits.values() for item in items}
    marked = {eid for eid, item in cited.items() if saved_test_cautions(item)}
    return tuple(
        UploadedCase(
            test, tuple(item.evidence_id for item in hits.get(test, ())),
            test in variants and test in hits and all(
                item.file_path.endswith(".py") for item in hits[test]
            ),
            title_sha256=names[test] if not is_opaque_junit_id(test) else None,
            python_function=(
                variants[test].function_sha256
                if test in variants and variants[test].pytest_style else None
            ),
            markers=tuple(
                (item.criterion_id, item.evidence_id) for item in hits.get(test, ())
                if item.evidence_id in marked
            ),
        )
        for test in sorted(names)
    )


def title_signs(operators: JUnitOperators) -> str:
    """Only the recognized numeric signs, in original title order, for this session."""
    return " ".join(sign for _, sign in operators)


def wording_groups(reviews: dict[str, SuggestionReview], total: int) -> dict[str, list[str]]:
    """Focus only on cases with a complete comparison to display. Keep IDs in report order."""
    groups = {
        "Conflicting wording": [test for test, r in reviews.items() if r.wording_conflict],
        "Competing requirements": [test for test, r in reviews.items() if r.overlaps],
    }
    return {name: tests for name, tests in groups.items() if 0 < len(tests) < total}


def render_wording_conflicts(
    reviews: dict[str, SuggestionReview], wording: dict[str, str],
    operators: dict[str, JUnitOperators], *, visible: Sequence[str],
    case_ids: dict[str, str] | None = None,
) -> None:
    """Keep abstentions separate from choices and use the owning report's case IDs."""
    rows = [
        {
            **({"Case ID": case_ids[test]} if case_ids is not None
               else {"Test without suggestion": test}),
            "Conflicting requirement": item.criterion_id,
            "Confirmed wording": wording[item.criterion_id],
            "Shared terms": ", ".join(item.words),
            "Why withheld": reviews[test].reason,
            "Title signs": title_signs(operators.get(test, ())) or "None detected",
        }
        for test in visible if test in reviews and (item := reviews[test].wording_conflict)
    ]
    if rows:
        st.caption(
            "These cases share words with one requirement but may conflict with its wording. "
            "No link is suggested. Check the original title and assertions."
        )
        st.dataframe(rows, hide_index=True)


def mapping_cautions(
    bundle: ReviewBundle, mapping: dict[str, list[str]],
    attempts: Sequence[ParsedCIAttempt | ReportCheck],
) -> tuple[AssignedNameCaution, ...]:
    operators = {t: ops for a in attempts for t, ops in a.junit_title_operators.items()}
    rows = assigned_name_cautions(
        bundle, mapping,
        named_ids=frozenset(test for attempt in attempts for test in attempt.junit_name_sha256),
        variants={test: variant for a in attempts for test, variant in a.junit_variants.items()},
        title_lengths={test: n for a in attempts for test, n in a.junit_title_lengths.items()},
        title_operators=operators,
        uncertain_parameters=frozenset(t for a in attempts for t in a.junit_uncertain_parameters),
    )
    return tuple(
        replace(row, reason=f"{row.reason} · Title signs · {title_signs(operators[row.test_id])}")
        if operators.get(row.test_id) else row
        for row in rows
    )


def mapped_source_cases(
    bundle: ReviewBundle, mapping: dict[str, list[str]],
    attempts: Sequence[ParsedCIAttempt | ReportCheck],
) -> tuple[UploadedCase, ...]:
    """Bind only the affected criterion and advisory wording to each checked case."""
    cases = match_uploaded_cases(
        bundle,
        {test: digest for a in attempts for test, digest in a.junit_name_sha256.items()},
        {test: variant for a in attempts for test, variant in a.junit_variants.items()},
    )
    if not cases:
        return ()
    checks = defaultdict(list)
    for row in mapping_cautions(bundle, mapping, attempts):
        checks[row.test_id].append((row.criterion_id, row.reason))
    return tuple(
        replace(case, cautions=tuple(checks[case.test_id])) if case.test_id in checks else case
        for case in cases
    )


@dataclass(frozen=True)
class SourceMatch:
    basis: str
    locations: int
    criteria: tuple[str, ...]
    checks: tuple[str, ...]
    cautions: tuple[tuple[str, str], ...] = ()

    def for_requirement(self, criterion_id: str) -> "SourceMatch":
        """Flag a mismatch only when a cited declaration exists for another criterion."""
        if self.criteria and criterion_id not in self.criteria:
            return replace(self, checks=("Only cited elsewhere", *self.checks))
        return self

    def columns(self) -> dict[str, str]:
        match = self.basis
        if self.locations:
            unit = "location" if self.locations == 1 else "locations"
            match += f" · {self.locations} {unit}"
        return {
            "Static source match": match, "Cited for": ", ".join(self.criteria),
            "Source checks": " · ".join(self.checks),
        }


def source_matches(
    bundle: ReviewBundle, cases: tuple[UploadedCase, ...],
) -> dict[str, SourceMatch]:
    """Summarize only saved test citations, independent of the CI outcome and name score."""
    by_id = {item.evidence_id: item for item in bundle.evidence}
    rows = {}
    for case in cases:
        hits = [by_id[eid] for eid in case.evidence_ids]
        locations = len({(item.file_path, item.line_start) for item in hits})
        citations = tuple(sorted({item.criterion_id for item in hits}))
        basis = "No cited declaration"
        checks = []
        if locations:
            basis = "Function only" if case.function_only else "Exact title"
            if locations > 1:
                checks.append("Multiple locations")
            if case.function_only:
                checks.append("Check parameter")
            if case.markers:
                checks.append("Check test markers")
        rows[case.test_id] = SourceMatch(basis, locations, citations, tuple(checks), case.cautions)
    return rows


def render_attempt_source_context(
    bundle: ReviewBundle, cases: tuple[UploadedCase, ...],
) -> dict[str, SourceMatch]:
    if cases:
        st.caption(
            f"Static source matches use cited declarations at the reviewed commit "
            f"{bundle.review.head_sha[:12]}, including on historical rows. "
            "Check the assertions separately. A name match cannot establish execution."
        )
    return source_matches(bundle, cases)


def attempt_source_columns(
    sources: dict[str, SourceMatch], test: str | None, criterion_id: str,
) -> dict[str, str]:
    """Keep a mapped test separate from the requirements that cite its declaration."""
    if not sources:
        return {}
    if test is None or test not in sources:
        return {
            "Static source match": "Name not checked" if test else "",
            "Cited for": "", "Source checks": "", "Mapping caution": "",
        }
    source = sources[test].for_requirement(criterion_id)
    return {"Mapping caution": dict(source.cautions).get(criterion_id, ""), **source.columns()}


def can_inspect_loaded_source(bundle: ReviewBundle) -> bool:
    state = st.session_state.get("review_state")
    return bool(
        state and st.session_state.get("snapshot") is not None and state.bundle == bundle
        and not st.session_state.get("review_save_conflict")
        and st.session_state.get("deleted_review_save_fingerprint") is None
        and source_authority_guard().allows(state)
    )


def _inspect_loaded_tests(
    bundle: ReviewBundle, key: str, tests: list[str], cases: dict[str, UploadedCase],
    *, single: bool,
) -> None:
    if not can_inspect_loaded_source(bundle):
        return
    state = st.session_state["review_state"]
    snapshot = st.session_state["snapshot"]
    choices = [
        test for test in dict.fromkeys(tests)
        if test in cases and cases[test].title_sha256 and not is_opaque_junit_id(test)
    ]
    if not choices:
        return
    owner = (
        key, bundle.review.review_id, bundle.review.head_sha, bundle.criteria_revision_number,
        st.session_state.get("decision_reviewer", "").strip(),
        [(test, cases[test].title_sha256, cases[test].python_function) for test in choices],
    )
    pin = sha256(repr(owner).encode()).hexdigest()
    if single:
        if len(choices) != 1 or not st.toggle(
            "Inspect loaded source for this case", key=f"loaded_case_{pin}",
        ):
            return
        selected = choices[0]
    else:
        selected = st.selectbox(
            "Look for a reported test in loaded source", choices, key=f"loaded_test_{pin}",
            index=None, help="Search eligible test files, including lines outside saved citations.",
        )
        if not selected:
            return
    case = cases[selected]
    files = st.session_state.get("candidate_files")
    try:
        result = find_loaded_tests(
            state, snapshot, case.title_sha256, python_function=case.python_function,
            unchanged_files=files,
        )
        if not result.count:
            st.caption(
                "No matching declaration in eligible loaded test lines. Other files, "
                "generated cases or unsupported declarations may still exist."
            )
            return
        basis = (
            "Python function only. Check the specific parameter and inputs separately."
            if result.function_only else "Original title matches the static declaration."
        )
        st.caption(
            f"{basis} This is a reading lead. It cannot establish which case ran, its result "
            "or coverage. Verify the job and tested commit separately."
        )
        index = 0
        if result.count > 1:
            st.warning(
                f"{result.count} locations share this name. Inspect them separately. "
                "The picker shows up to 20 possible declarations."
            )
            options = [f"{r.file_path} · line {r.line_number}" for r in result.locations]
            identity = sha256(repr((selected, result.locations)).encode()).hexdigest()
            index = st.selectbox(
                "Possible declaration", list(range(len(options))), index=None,
                format_func=options.__getitem__, key=f"test_location_{pin}_{identity}",
            )
            if index is None:
                return
        location = result.locations[index]
        nearby = source_location_context(state, snapshot, location, unchanged_files=files)
    except ValueError:
        st.warning("Reload the matching reviewed source to inspect test declarations.")
        return
    st.text(f"Reviewed commit · {bundle.review.head_sha}")
    st.text(f"{location.file_path} · line {location.line_number}")
    st.caption(
        "Check skip markers and assertions. Nearby lines can include other cases and gaps. "
        "Viewing this text leaves citations and mappings unchanged."
    )
    st.code(
        "\n".join(f"{r.line_number}: {r.excerpt}" for r in nearby),
        language=None, wrap_lines=True,
    )
    context = sha256(repr((pin, selected, location, nearby)).encode()).hexdigest()
    if not st.toggle("Find possible implementations", key=f"loaded_calls_{context}"):
        return
    try:
        targets = nearby_declarations(state, snapshot, location, unchanged_files=files)
        if not targets.count:
            st.caption(
                "No matching definition in eligible loaded lines. Gaps, aliases and unsupported "
                "declarations can hide a match. Inspect the full source separately."
            )
            return
        st.caption(
            "These names appear as possible calls near the test. They may belong to another "
            "case or module. Matching names cannot establish which code ran or what it verified."
        )
        if targets.count > 1:
            st.caption(f"{targets.count} possible locations. Choose one of the first 20 to read.")
        labels = [
            f"{lead.name} · test line {', '.join(map(str, lead.lines))} → "
            f"{lead.declaration.file_path} · line {lead.declaration.line_number}"
            for lead in targets.matches
        ]
        identity = sha256(repr((context, targets)).encode()).hexdigest()
        index = st.selectbox(
            "Possible implementation", range(len(labels)), index=None,
            format_func=labels.__getitem__, key=f"loaded_implementation_{identity}",
        )
        if index is None:
            return
        definition = targets.matches[index].declaration
        snippet = source_location_context(state, snapshot, definition, unchanged_files=files)
    except ValueError:
        st.warning("Reload the matching reviewed source to inspect possible implementations.")
        return
    st.text(f"Static source · {definition.source_scope.value} · {labels[index]}")
    st.code(
        "\n".join(f"{r.line_number}: {r.excerpt}" for r in snippet),
        language=None, wrap_lines=True,
    )


def inspect_test_source(
    bundle: ReviewBundle, tests: list[str], *, key: str | None = None,
    trace_key: str | None = None,
    name_sha256: dict[str, str] | None = None, variants: dict[str, JUnitVariant] | None = None,
    linked: dict[str, list[str]] | None = None,
    uploaded: tuple[UploadedCase, ...] = (),
) -> None:
    """Render an already selected dispute or let the reviewer choose among visible tests."""
    exact = {case.test_id: case for case in uploaded}
    lookup = key if key is not None else trace_key
    if lookup is not None and tests and (uploaded or name_sha256):
        known = dict(exact)
        if name_sha256:
            for test in tests:
                if test in known or test not in name_sha256:
                    continue
                variant = (variants or {}).get(test)
                known[test] = UploadedCase(
                    test, (), False, title_sha256=name_sha256[test],
                    python_function=(
                        variant.function_sha256 if variant and variant.pytest_style else None
                    ),
                )
        _inspect_loaded_tests(bundle, lookup, tests, known, single=key is None)
    # A known non-match must never fall back to a label that lost punctuation.
    declarations = saved_test_declarations(
        bundle, [test for test in tests if test not in exact],
        name_sha256=name_sha256, variants=variants,
    )
    if exact:
        items_by_id = {item.evidence_id: item for item in bundle.evidence}
        for test in tests:
            if (
                test in exact and (ids := exact[test].evidence_ids)
                and all(evidence_id in items_by_id for evidence_id in ids)
            ):
                declarations[test] = tuple(items_by_id[evidence_id] for evidence_id in ids)
    if not declarations:
        if key is None and len(tests) == 1 and tests[0] in exact:
            st.caption(
                "No cited declaration matched this uploaded case name. "
                "Inspect the assertion at the reviewed commit."
            )
        return
    if key is None:
        inspected, = tests
    else:
        inspected = st.selectbox(
            "Inspect linked test declarations" if linked else "Inspect saved test declarations",
            list(declarations), index=None,
            key=f"{key}_inspect_source",
            placeholder="Choose a JUnit label with saved test source",
            help="Only visible tests with a matching label at this commit appear here.",
        )
    if inspected not in declarations:
        return
    if linked:
        st.text("Linked to " + ", ".join(linked[inspected]))
        st.caption(
            "Links above are from the current mapping. Citations below are from the saved finding."
        )
    locations: dict[tuple[str, int], list[EvidenceItem]] = defaultdict(list)
    for item in declarations[inspected]:
        locations[item.file_path, item.line_start].append(item)
    match_basis = (
        "Matched the original JUnit name in the supplied report."
        if name_sha256 is not None or inspected in exact else
        "Saved JUnit labels are normalized and can lose spacing, punctuation or prefixes."
    )
    if (inspected in exact and exact[inspected].function_only) or (
        name_sha256 is not None and variants and inspected in variants
        and all(path.endswith(".py") for path, _ in locations)
    ):
        match_basis = (
            "Python function name only. The bracketed parameter identifies a separate case. "
            "Check the inputs and assertions for that case."
        )
    st.caption(
        f"Static test source · Matching locations on the reviewed commit · {len(locations)}. "
        f"{match_basis} A name alone cannot identify which test ran or prove coverage. "
        "Nearby lines can include other cases."
    )
    st.text(f"Reviewed commit · {bundle.review.head_sha}")
    for (path, line), items in locations.items():
        st.text(f"{path} · line {line}")
        for item in items:
            st.text(f"Cited for {item.criterion_id} · {item.evidence_id}")
        if len({item.excerpt for item in items}) > 1:
            st.warning("Saved declarations disagree at this location. Check the reviewed commit.")
            continue
        language = "python"
        if path.endswith(".go"):
            language = "go"
        elif not path.endswith(".py"):
            language = "typescript" if path.endswith(("ts", "tsx")) else "javascript"
        cautions = {saved_test_cautions(item) for item in items}
        if len(cautions) > 1:
            st.warning("Saved markers differ. Check the declaration at this commit.")
        else:
            for warning in cautions.pop():
                st.warning(warning)
        st.code(items[0].excerpt, language=language)
        for context in dict.fromkeys(item.context_excerpt for item in items):
            if context and context.strip() != items[0].excerpt.strip():
                st.caption("Saved context")
                st.code(context, language=language)
