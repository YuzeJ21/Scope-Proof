"""Local name comparisons for explicit mappings in the saved JUnit importer."""

from __future__ import annotations

import json
from hashlib import sha256

import streamlit as st

from apps.web.ci_source import (
    SourceMatch,
    can_inspect_loaded_source,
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
from scopeproof_core.reviews.junit_lookup import TitleLookup, find_titles, junit_name_request
from scopeproof_core.reviews.junit_suggestions import review_suggestions
from scopeproof_core.reviews.reference_terms import compare_spellings
from scopeproof_core.reviews.related_source import source_location_context
from scopeproof_core.reviews.selected_references import (
    MAX_REFERENCE_PAGE_LINES,
    search_loaded_references,
    search_reference_page,
)
from scopeproof_core.schemas.models import JUnitCaseResult, ReviewBundle, ReviewState
from scopeproof_core.verification.check_ideas import MAX_REPLY_BYTES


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


def _inspect_name_in_source(state: ReviewState, result: TitleLookup, token: str) -> None:
    """Keep local code inspection independent of JUnit case selection and assistant prompts."""
    if not result.searches or not state.bundle or not can_inspect_loaded_source(state.bundle):
        return
    term = st.selectbox(
        "Search loaded source for a test name", [s.term for s in result.searches],
        key=f"title_source_{token}", index=None, placeholder="Choose an alternate name",
        help="Inspect spelling variants even when none of the unstaged case titles match.",
    )
    if term is None:
        return
    snapshot = st.session_state["snapshot"]
    files = st.session_state.get("candidate_files")
    try:
        counts = compare_spellings(state, snapshot, term, files)
        st.caption(
            "Static matches only. A matching line cannot establish that a test ran or "
            "that a JUnit case covers this requirement. Choose any mapping separately."
        )
        st.dataframe([{
            "Spelling": r.spelling, "Implementation lines": r.implementation,
            "Static test lines": r.tests, "Other lines": r.other,
        } for r in counts], hide_index=True)
        options = [r.spelling for r in counts if r.implementation or r.tests or r.other]
        if not options:
            st.info("No eligible lines matched in the loaded files. Other source may be missing.")
            return
        spelling = st.selectbox(
            "Source spelling", options, index=None, key=f"title_spelling_{token}_{term}",
        )
        if spelling is None:
            return
        matches = [
            m for m in search_loaded_references(
                state, snapshot, result.criterion_id, spelling, unchanged_files=files,
            ) if m.match_count
        ]
        key = sha256(repr((token, term, spelling, matches)).encode()).hexdigest()
        labels = [
            f"{m.kind.value} · {m.source.file_path} · {m.match_count} matches · "
            f"{m.uncited_count} outside automatic citations" for m in matches
        ]
        index = st.selectbox(
            "Matching source file", range(len(matches)), index=None,
            format_func=labels.__getitem__, key=f"title_path_{key}",
        )
        if index is None:
            return
        match = matches[index]
        pages = (match.match_count - 1) // MAX_REFERENCE_PAGE_LINES + 1
        page = st.selectbox(
            "Matching lines page", range(1, pages + 1), key=f"title_page_{key}_{index}",
        ) if pages > 1 else 1
        results = search_reference_page(
            state, snapshot, source_scope=match.source.source_scope,
            file_path=match.source.file_path, query=spelling, page_index=page - 1,
            unchanged_files=files,
        )
        pin = sha256(results.model_dump_json().encode()).hexdigest()
        locations = {row.line_number: row for row in results.lines}
        number = st.selectbox(
            "Source line to inspect", list(locations), index=None,
            format_func=lambda n: f"Line {n} · {locations[n].excerpt[:100]}",
            key=f"title_line_{key}_{pin}",
        )
        if number is None:
            return
        nearby = source_location_context(
            state, snapshot, locations[number], unchanged_files=files,
        )
    except ValueError:
        st.warning("Reload the matching reviewed source to inspect these spellings.")
        return
    st.text(f"Reviewed commit · {state.review.head_sha}\n{match.source.file_path} · Line {number}")
    st.caption("Nearby eligible lines can include gaps and other cases. No citation was saved.")
    st.code(
        "\n".join(f"{r.line_number}: {r.excerpt}" for r in nearby), language=None, wrap_lines=True,
    )


def _alternate_titles(
    state: ReviewState, draft: JUnitMappingDraft, criterion: str, actor: str,
    parsed: ParsedJUnitArtifact, attempt: ParsedCIAttempt, *, sources: dict[str, SourceMatch],
) -> list[str] | None:
    context = sha256(json.dumps((draft.model_dump_json(), criterion, actor)).encode()).hexdigest()
    if not st.toggle("Explore alternate test names", key=f"title_search_{context}"):
        return None
    st.caption(
        "Search all unstaged case titles by words, including camelCase and snake_case. "
        "Suite and class labels, bracketed parameters and opaque IDs cannot supply a match. "
        "This search is independent of the wording filter."
    )
    term = reply = None
    if st.toggle("Ask a local assistant for test names", key=f"ask_titles_{context}"):
        try:
            request = junit_name_request(state, draft, criterion, actor)
        except ValueError:
            st.info("Use a manual name for this requirement.")
            return None
        st.caption(
            "Inspect this requirement before copying to a trusted local assistant with tools "
            "disabled. Skip sensitive text. ScopeProof sends nothing. Reports stay out of the "
            "request. Only the quoted words and proposed names are used for local inspection."
        )
        st.code(request.prompt(), language=None, wrap_lines=True)
        reply = st.text_area(
            "Test name suggestions", key=f"title_reply_{context}", max_chars=MAX_REPLY_BYTES,
        )
    else:
        term = st.text_input(
            "Alternate test name", placeholder="idempotency_key", max_chars=80,
            key=f"title_manual_{context}",
        )
    if not term and not reply:
        return None
    try:
        result = find_titles(
            state, draft, criterion, actor, parsed, attempt, term=term, reply=reply,
        )
    except ValueError as error:
        st.warning(str(error))
        return None
    st.caption(result.guidance)
    tests = dict(zip(
        (c.test_case_id for suite in parsed.suites for c in suite.test_cases),
        attempt.outcomes, strict=True,
    ))
    choices = {}
    rows = []
    for search in result.searches:
        if search.quote:
            st.text(f"{search.term} · Confirmed wording · {search.quote}")
        for match in search.matches:
            choices[match.case_id] = match.test_name
            source = sources.get(tests[match.case_id])
            rows.append({
                "Alternate name": search.term, "Case ID": match.case_id, "Test": match.test_name,
                "Wording hint": match.wording_hint or "—", "Original comparison": match.reason,
                "Check before linking": match.caution or "—",
                **(source.for_requirement(criterion).columns() if source else {}),
            })
    if rows:
        st.dataframe(rows, hide_index=True)
    else:
        st.info("No matching unstaged titles. Check the original report or try another name.")
    token = sha256((context + result.model_dump_json()).encode()).hexdigest()
    _inspect_name_in_source(state, result, token)
    if not rows:
        return None
    case_id = st.selectbox(
        "Case to inspect", list(choices), index=None,
        format_func=lambda k: f"{k} · {choices[k]}", key=f"inspect_title_{token}",
    )
    if case_id is not None:
        for row in rows:
            if row["Case ID"] == case_id:
                st.text(row["Original comparison"])
                if row["Check before linking"] != "—":
                    st.warning(row["Check before linking"])
                break
        if st.button("Select this case for review", key=f"select_title_{token}_{case_id}"):
            return [case_id]
    return None


def render_import_guidance(
    state: ReviewState, draft: JUnitMappingDraft,
    payload: bytes, parsed: ParsedJUnitArtifact, target: str | None, scopes: list[str],
    *, actor: str, can_search: bool,
) -> list[str] | None:
    """Return case IDs only for a click on the exact unstaged group being shown."""
    bundle = state.bundle
    if not bundle or not bundle.review.can_analyze:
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
    trace = f"import_{draft.state_fingerprint}_{draft.artifact_sha256}_{focus}_{actor}"
    if inspectable:
        case_id = st.selectbox(
            "Inspect cited source by case ID", list(inspectable), index=None,
            key=f"import_source_{draft.state_fingerprint}_{draft.artifact_sha256}_{focus}",
            placeholder="Choose a case with a matching declaration",
        )
        if case_id is not None:
            inspect_test_source(
                bundle, [inspectable[case_id]], uploaded=uploaded, trace_key=trace,
            )
    if can_inspect_loaded_source(bundle):
        names = {c.test_id for c in uploaded if c.title_sha256}
        uncited = {
            case.test_case_id: test for case, test in pairs
            if case.test_case_id not in inspectable and test in names
        }
        if uncited and (case_id := st.selectbox(
            "Inspect uncited case ID", list(uncited), index=None, key=f"uncited_{trace}",
            help="Check the original report name against the loaded source for this review.",
        )):
            inspect_test_source(bundle, [uncited[case_id]], uploaded=uploaded, trace_key=trace)
    if target and not scopes and can_search:
        requested = _alternate_titles(
            state, draft, target, actor, parsed, attempt, sources=sources,
        )
        if requested:
            return requested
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
