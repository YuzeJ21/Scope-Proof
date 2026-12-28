"""Local name comparisons for explicit mappings in the saved JUnit importer."""

from __future__ import annotations

import json
from hashlib import sha256

import streamlit as st

from apps.web.ci_source import (
    SourceMatch,
    inspect_test_source,
    mapping_cautions,
    match_uploaded_cases,
    render_attempt_source_context,
    render_wording_conflicts,
    source_matches,
    wording_groups,
)
from scopeproof_core.importers.ci_attempt import ParsedCIAttempt, parse_ci_attempt
from scopeproof_core.importers.junit import ParsedJUnitArtifact
from scopeproof_core.importers.junit_draft import JUnitMappingDraft
from scopeproof_core.reviews.junit_suggestions import review_suggestions
from scopeproof_core.schemas.models import JUnitCaseResult, ReviewBundle


def _show_conflicts(
    bundle: ReviewBundle, attempt: ParsedCIAttempt, pairs: list[tuple[JUnitCaseResult, str]],
    draft: JUnitMappingDraft, target: str | None, scopes: list[str],
    sources: dict[str, SourceMatch],
) -> None:
    # A case may appear both individually and through its suite. One warning per link.
    by_scope = {s.scope_id: s.criterion_id for s in draft.selections}
    selected = set(scopes)
    choices = {}
    cases = {test: case for case, test in pairs}
    for test, case in cases.items():
        for scope in (case.suite_id, case.test_case_id):
            if scope in by_scope:
                choices[test, by_scope[scope]] = "Staged"
            if target and scope in selected:
                choices.setdefault((test, target), "Selected")
    mapping: dict[str, list[str]] = {}
    for test, criterion in choices:
        mapping.setdefault(criterion, []).append(test)
    wording = {
        (item.test_id, item.criterion_id): item.reason
        for item in mapping_cautions(bundle, mapping, [attempt])
    }
    rows = []
    for (test, criterion), choice in choices.items():
        source = sources[test].for_requirement(criterion) if test in sources else None
        checks = source.checks if source else ()
        reason = wording.get((test, criterion))
        if reason or checks:
            rows.append({
                "Choice": choice, "Mapping to check": criterion,
                "Case ID": cases[test].test_case_id, "Test name": cases[test].test_name,
                "Cited for": ", ".join(source.criteria) if source else "",
                "Reason": " · ".join(filter(None, (reason, *checks))),
            })
    if rows:
        st.warning(
            "Check these cases against the chosen requirement before saving. Static citations "
            "and test names cannot establish coverage or execution. Your choices are unchanged."
        )
        st.dataframe(rows, hide_index=True)


def render_import_guidance(
    bundle: ReviewBundle, draft: JUnitMappingDraft,
    payload: bytes, parsed: ParsedJUnitArtifact, target: str | None, scopes: list[str],
    *, actor: str,
) -> list[str] | None:
    """Return case IDs only for a click on the exact unstaged group being shown."""
    if not bundle.review.can_analyze:
        return
    compare = st.checkbox(
        "Compare JUnit names with requirements",
        key=f"junit_names_{draft.state_fingerprint}_{draft.artifact_sha256}",
        help="Compare names locally with confirmed wording. No network calls or saved suggestions.",
    )
    check_choices = bool(draft.selections or (target and scopes))
    if not (compare or check_choices):
        return
    try:
        attempt = parse_ci_attempt(payload)
        if attempt.format != "junit" or attempt.artifact_sha256 != draft.artifact_sha256:
            raise ValueError("Report changed")
        # The bounded CI parser visits these same immutable bytes in XML order.
        # A saved case ID is positional and must never link across different files.
        cases = [case for suite in parsed.suites for case in suite.test_cases]
        pairs = list(zip(cases, attempt.outcomes, strict=True))
    except ValueError:
        st.info(
            "Name checks need up to 512 cases with distinct, readable test identities "
            "and consistent counts. Compare the original cases manually."
        )
        return
    uploaded = match_uploaded_cases(bundle, attempt.junit_name_sha256, attempt.junit_variants)
    source_lookup = render_attempt_source_context if compare else source_matches
    sources = source_lookup(bundle, uploaded)
    if check_choices:
        _show_conflicts(bundle, attempt, pairs, draft, target, scopes, sources)
    if not compare:
        return
    suggestions = review_suggestions(
        bundle, list(attempt.outcomes), variants=attempt.junit_variants,
        title_lengths=attempt.junit_title_lengths, title_operators=attempt.junit_title_operators,
        uncertain_parameters=attempt.junit_uncertain_parameters,
    )
    # Filter the guidance only, after checking every pending and staged mapping.
    comparisons = wording_groups(suggestions, len(pairs))
    focus = None
    if comparisons:
        focus = st.selectbox(
            "Focus name checks", list(comparisons), index=None, placeholder="All report cases",
            key=f"import_wording_{draft.state_fingerprint}_{draft.artifact_sha256}",
            format_func=lambda label: f"{label} · {len(comparisons[label])}",
        )
        if focus:
            visible = set(comparisons[focus])
            pairs = [(case, test) for case, test in pairs if test in visible]
            st.caption("Only name checks are filtered. The manual picker still lists all cases.")
    criteria = {item.criterion_id: item.text for item in bundle.criteria}
    inspectable: dict[str, str] = {}
    staged = {s.scope_id: s.criterion_id for s in draft.selections}
    available = []
    rows = []
    for case, test in pairs:
        result = suggestions.get(test)
        hint = result.hint if result else None
        source = sources.get(test)
        if source and source.locations:
            inspectable[case.test_case_id] = test
            if hint:
                source = source.for_requirement(hint.criterion_id)
        owner = staged.get(case.suite_id) or staged.get(case.test_case_id)
        if owner:
            picker = f"Staged for {owner}"
        elif not hint:
            picker = "Choose manually"
        elif not source or source.checks:
            picker = "Check source individually"
        else:
            picker = f"Available for {hint.criterion_id}"
            if hint.criterion_id == target:
                available.append(case.test_case_id)
        rows.append({
            "Case ID": case.test_case_id,
            "Test name": case.test_name,
            "Suggested criterion": hint.criterion_id if hint else "—",
            "Picker": picker,
            "Shared words": ", ".join(hint.words) if hint else "",
            "Confirmed wording": criteria[hint.criterion_id] if hint else "",
            "Reason": result.reason if result else "Check the original case manually",
            **(source.columns() if source else {
                "Static source match": "Name not checked", "Cited for": "", "Source checks": "",
            }),
        })
    st.caption(
        "Local wording suggestions ignore test outcomes. Check the assertion and choose "
        "each mapping yourself. Viewing suggestions leaves the draft and gate unchanged."
    )
    st.dataframe(rows, hide_index=True)
    render_wording_conflicts(
        suggestions, criteria, attempt.junit_title_operators,
        visible=[test for _, test in pairs],
        case_ids={test: case.test_case_id for case, test in pairs},
    )
    competing = [
        {
            "Case ID": case.test_case_id, "Competing criterion": overlap.criterion_id,
            "Shared terms": ", ".join(overlap.words),
            "Distinct terms to check": ", ".join(overlap.distinct) or "—",
            "Confirmed wording": criteria[overlap.criterion_id],
        }
        for case, test in pairs if test in suggestions for overlap in suggestions[test].overlaps
    ]
    if competing:
        st.caption(
            "Several requirements match these case names. They appear in ID order. "
            "Check the assertion against up to five additional terms unique to each "
            "requirement in the tie. Choose the mapping manually."
        )
        st.dataframe(competing, hide_index=True)
    if inspectable:
        case_id = st.selectbox(
            "Inspect cited source by case ID", list(inspectable), index=None,
            key=f"import_source_{draft.state_fingerprint}_{draft.artifact_sha256}_{focus}",
            placeholder="Choose a case with a matching declaration",
        )
        if case_id is not None:
            inspect_test_source(bundle, [inspectable[case_id]], uploaded=uploaded)
    if available and not scopes:
        identity = (draft.model_dump_json(), actor, target, available)
        token = sha256(json.dumps(identity).encode()).hexdigest()
        count = len(available)
        shortcut = st.empty()
        if shortcut.button(
            f"Select suggested cases for {target} · {count} {'case' if count == 1 else 'cases'}",
            key=f"choose_junit_cases_{token}",
            help="Fill the empty picker with the available cases for this requirement. "
            "Review or edit the selection below before staging. No links are saved.",
        ):
            shortcut.empty()
            return available
    return None
