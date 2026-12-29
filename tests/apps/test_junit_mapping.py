"""Explicit staged choices, never inferred criterion coverage or target execution."""

import pytest
from streamlit.testing.v1 import AppTest


def _render():
    import streamlit as st

    from apps.web.junit_mapping import render_junit_mapping_draft
    from scopeproof_core.importers.junit import parse_junit_artifact
    from tests.importers.test_junit import exact_head_state

    if "review" not in st.session_state:
        st.session_state.review = exact_head_state()
        st.session_state.artifact = (
            b'<testsuites><testsuite name="one"><testcase name="first"/></testsuite>'
            b'<testsuite name="two"><testcase name="second"/></testsuite></testsuites>'
        )
    artifact = st.session_state.artifact
    parsed = parse_junit_artifact(artifact) if artifact is not None else None
    st.text_input("Importer", key="junit_importer", value="CONSTRUCTED actor")
    scopes = [] if parsed is None else [
        scope for suite in parsed.suites
        for scope in [suite.suite_id, *(case.test_case_id for case in suite.test_cases)]
    ]
    candidate = render_junit_mapping_draft(
        st.session_state.review, artifact, parsed, scope_ids=scopes,
        scope_labels={scope: scope for scope in scopes},
        importer=st.session_state.junit_importer, limitations=[],
    )
    st.session_state.candidate = candidate
    st.button("Save candidate", disabled=candidate is None)


def _inspect_names(app):
    toggle = next(c for c in app.checkbox if c.label == "Compare JUnit names with requirements")
    toggle.check().run()
    assert not app.exception
    return [t.value for t in app.dataframe if "Suggested criterion" in t.value]


def test_open_uncited_case_in_matching_source_without_staging():
    from scopeproof_core.demo import build_review
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.apps.test_loaded_test_sources import _sources

    _, snapshot = _sources()
    snapshot.head_sha = "b" * 40
    state = new_review_state(build_review(snapshot, {
        "source_text": "Display a friendly receipt",
        "criteria": [{"criterion_id": "AC-01", "text": "Display a friendly receipt"}],
    }))
    app = AppTest.from_function(_render).run()
    app.session_state.review = app.session_state.review_state = state
    app.session_state.snapshot = snapshot
    app.session_state.artifact = (
        b'<testsuite name="sample"><testcase name="test_hidden[x]"/></testsuite>'
    )
    app.run()
    _inspect_names(app)
    picker = next(s for s in app.selectbox if s.label == "Inspect uncited case ID")
    picker.select("suite-0001-case-0001").run()
    next(t for t in app.toggle if t.label == "Inspect loaded source for this case").set_value(
        True,
    ).run()
    assert not app.exception and any("test.skip" in c.value for c in app.code)
    assert not app.session_state.junit_mapping_draft.selections
    assert app.session_state.candidate is None and not app.session_state.junit_mapping_scopes


def test_search_alternate_titles_before_choosing_a_single_case():
    from tests.reviews.test_junit_lookup import lookup_review, report, suggestion

    app = AppTest.from_function(_render).run()
    app.session_state.review = lookup_review()
    app.session_state.artifact = report()
    app.session_state.decision_reviewer = "Private reviewer"
    app.run()
    before = app.session_state.review.model_dump_json()
    app.selectbox(key="junit_mapping_target").select("AC-02").run()
    _inspect_names(app)
    next(t for t in app.toggle if t.label == "Explore alternate test names").set_value(True).run()
    next(t for t in app.toggle if t.label == "Ask a local assistant for test names").set_value(
        True
    ).run()
    prompt = next(c.value for c in app.code if "Suggest up to three" in c.value)
    raw = suggestion(prompt)
    next(t for t in app.text_area if t.label == "Test name suggestions").set_value(raw).run()
    assert not app.exception and app.session_state.candidate is None
    assert not app.multiselect(key="junit_mapping_scopes").value
    first, second, last = [f"suite-0001-case-000{i}" for i in (1, 2, 6)]
    table = next(t.value for t in app.dataframe if "Alternate name" in t.value)
    assert list(table["Case ID"]) == [first, second, last]
    next(s for s in app.selectbox if s.label == "Case to inspect").select(second).run()
    next(b for b in app.button if b.label == "Select this case for review").click().run()
    assert not app.exception
    assert app.multiselect(key="junit_mapping_scopes").value == [second]
    assert app.session_state.candidate is None
    app.button(key="stage_junit_mapping").click().run()
    link, = app.session_state.candidate.criterion_mappings
    assert link.criterion_id == "AC-02" and link.test_case_ids == [second]
    assert app.session_state.review.model_dump_json() == before
    app.selectbox(key="junit_mapping_target").select("AC-02").run()
    next(t for t in app.toggle if t.label == "Explore alternate test names").set_value(True).run()
    next(t for t in app.toggle if t.label == "Ask a local assistant for test names").set_value(
        True
    ).run()
    next(t for t in app.text_area if t.label == "Test name suggestions").set_value(raw).run()
    assert any("current request" in w.value for w in app.warning)
    assert not any("Alternate name" in t.value for t in app.dataframe)


def test_import_name_hints_keep_case_positions_and_ignore_outcomes():
    app = AppTest.from_function(_render).run()
    before = app.session_state.review.model_dump_json()
    previous = None
    prior_conflict = None
    for positive, negative in [("", "<failure/>"), ("<failure/>", "")]:
        app.session_state.artifact = (
            f'<testsuites><testsuite name="csv"><testcase name="test_csv_list">{positive}'
            f'</testcase></testsuite><testsuite name="list">'
            f'<testcase name="test_not_csv_list">{negative}</testcase>'
            '</testsuite></testsuites>'
        ).encode()
        app.run()
        assert not any("Suggested criterion" in t.value for t in app.dataframe)
        table, = _inspect_names(app)
        assert list(table["Case ID"]) == ["suite-0001-case-0001", "suite-0002-case-0001"]
        assert list(table["Suggested criterion"]) == ["AC-01", "—"]
        assert "csv" in table.iloc[0]["Shared words"] and "list" in table.iloc[0]["Shared words"]
        expected = app.session_state.review.bundle.criteria[0].text
        assert table.iloc[0]["Confirmed wording"] == expected
        assert "negation" in table.iloc[1]["Reason"]
        conflicts, = [d.value for d in app.dataframe if "Conflicting requirement" in d.value]
        assert conflicts["Case ID"].tolist() == ["suite-0002-case-0001"]
        assert conflicts["Conflicting requirement"].item() == "AC-01"
        assert conflicts["Confirmed wording"].item() == expected
        assert conflicts["Shared terms"].item() == "csv, list"
        assert "negation" in conflicts["Why withheld"].item()
        assert "junit." not in conflicts.to_string()
        assert prior_conflict is None or conflicts.equals(prior_conflict)
        prior_conflict = conflicts
        assert previous is None or table.equals(previous)
        previous = table
        assert app.selectbox(key="junit_mapping_target").value is None
        assert app.multiselect(key="junit_mapping_scopes").value == []
        assert app.session_state.candidate is None
        assert app.session_state.review.model_dump_json() == before


@pytest.mark.parametrize("script", [None, "test.skip('category filter', handler)"])
def test_import_hints_open_only_cited_declarations_without_changing_the_draft(script):
    from tests.reviews.test_junit_suggestions import declaration_review

    app = AppTest.from_function(_render).run()
    state = declaration_review(script=script)
    app.session_state.review = state
    before = state.model_dump_json()
    title = "category filter" if script else "test_category_filter[retail]"
    app.session_state.artifact = (
        f'<testsuite name="tests"><testcase name="{title}"/>'
        '<testcase name="category_filter"/></testsuite>'
    ).encode()
    app.run()
    app = _stage(app, "AC-01", "suite-0001-case-0001")
    staged = app.session_state.junit_mapping_draft.model_dump_json()
    table, = _inspect_names(app)
    assert table.iloc[0]["Static source match"] == (
        "Exact title · 1 location" if script else "Function only · 2 locations"
    )
    assert table.iloc[0]["Cited for"] == "AC-01"
    assert ("Check test markers" if script else "Check parameter") in table.iloc[0]["Source checks"]
    assert table.iloc[1]["Static source match"] == "No cited declaration"
    assert "hidden_admin_marker" not in table.to_string()
    label = "Inspect cited source by case ID"
    picker = next(c for c in app.selectbox if c.label == label)
    assert picker.value is None and len(picker.options) == 1
    picker.select("suite-0001-case-0001").run()
    assert not app.exception
    if script:
        assert any("test.skip" in item.value for item in app.warning)
        assert any("ui/export.spec.ts" in item.value for item in app.text)
    else:
        assert any("Python function name only" in item.value for item in app.caption)
        assert any("tests/test_orders.py" in item.value for item in app.text)
        assert any("tests/test_admin.py" in item.value for item in app.text)
    assert any("cannot identify which test ran" in item.value for item in app.caption)
    assert app.session_state.review.model_dump_json() == before
    assert app.session_state.junit_mapping_draft.model_dump_json() == staged
    assert not app.multiselect(key="junit_mapping_scopes").value
    app.session_state.artifact = b'<testsuite><testcase name="other"/></testsuite>'
    app.run()
    assert not any(c.label == label for c in app.selectbox)
    assert not any("Static test source" in c.value for c in app.caption)


@pytest.mark.parametrize("inline", [True, False])
@pytest.mark.parametrize("receiver", ["t", "check"])
def test_go_test_inspection_keeps_skip_cautions_outcomes_and_links_separate(inline, receiver):
    from tests.reviews.test_junit_suggestions import declaration_review
    from tests.reviews.test_related_source import changed

    header = f"func TestCategoryFilter({receiver} *testing.T) {{"
    line = header + f' {receiver}.Skip("category filter") }}'
    source = [line] if inline else [
        header + " // category filter", f"    {receiver}.SkipNow()", "}",
    ]
    state = declaration_review(extra_file=changed("pkg/export_test.go", *source))
    before = state.model_dump_json()
    app = AppTest.from_function(_render).run()
    app.session_state.review = state
    app.session_state.artifact = (
        b'<testsuite name="ci"><testcase name="TestCategoryFilter"/>'
        b'<testcase name="TestCategoryFilter_subcase"/></testsuite>'
    )
    app.run()
    table, = _inspect_names(app)
    assert table.iloc[0]["Static source match"] == "Exact title · 1 location"
    assert "Check test markers" in table.iloc[0]["Source checks"]
    assert table.iloc[1]["Static source match"] == "No cited declaration"
    picker = next(c for c in app.selectbox if c.label == "Inspect cited source by case ID")
    picker.select("suite-0001-case-0001").run()
    assert not app.exception
    label = "t" if receiver == "t" else "testing.T"
    marker = f"{label}.Skip" if inline else f"{label}.SkipNow"
    assert any(f"{marker} can indicate" in item.value for item in app.warning)
    assert any(c.value == source[0] and c.proto.language == "go" for c in app.code)
    assert not app.multiselect(key="junit_mapping_scopes").value
    assert app.session_state.candidate is None
    assert app.session_state.review.model_dump_json() == before


@pytest.mark.parametrize("other", ["test_csv_list", "/private/local/path.py"])
def test_import_hint_limits_leave_manual_mapping_available(other):
    app = AppTest.from_function(_render).run()
    app.session_state.artifact = (
        f'<testsuite name="ci"><testcase name="test_csv_list"/><testcase name="{other}"/>'
        '</testsuite>'
    ).encode()
    app.run()
    assert not _inspect_names(app)
    assert any("Compare the original cases manually" in item.value for item in app.info)
    assert not any("/private/" in item.value for item in [*app.info, *app.caption, *app.text])
    app = _stage(app, "AC-01", "suite-0001")
    assert app.session_state.candidate is not None


@pytest.mark.parametrize("suggestions", [False, True])
def test_suite_and_case_choices_expose_just_the_conflicting_import_links(suggestions):
    app = AppTest.from_function(_render).run()
    before = app.session_state.review.model_dump_json()
    app.session_state.artifact = (
        b'<testsuite name="ci"><testcase name="test_csv_list"/>'
        b'<testcase name="test_not_csv_list"/></testsuite>'
    )
    app.run()
    if suggestions:
        _inspect_names(app)

    def cautions():
        assert not app.exception
        return [t.value for t in app.dataframe if "Mapping to check" in t.value]

    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    picker = "junit_mapping_scopes"
    app.multiselect(key=picker).set_value(["suite-0001-case-0001"]).run()
    assert not cautions()
    chosen = ["suite-0001", "suite-0001-case-0002"]
    app.multiselect(key=picker).set_value(chosen).run()
    grid, = cautions()
    assert grid["Case ID"].tolist() == ["suite-0001-case-0002"]
    assert grid["Mapping to check"].tolist() == ["AC-01"]
    assert "negation" in grid["Reason"].iloc[0]
    assert grid["Choice"].tolist() == ["Selected"]
    assert app.session_state.candidate is None
    app.selectbox(key="junit_mapping_target").select("AC-02").run()
    assert not cautions()
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    app.button(key="stage_junit_mapping").click().run()
    staged, = cautions()
    assert staged["Choice"].tolist() == ["Staged"]
    assert staged["Case ID"].tolist() == ["suite-0001-case-0002"]
    assert app.session_state.candidate.criterion_mappings[0].test_case_ids == [
        "suite-0001-case-0001", "suite-0001-case-0002",
    ]
    app.button(key="clear_junit_mappings").click().run()
    assert not cautions()
    assert app.session_state.review.model_dump_json() == before


@pytest.mark.parametrize("compare", [False, True])
def test_import_source_checks_follow_chosen_destination_instead_of_suggestion(compare):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_related_source import changed

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "b" * 40
    snapshot.files = [changed("ui/export.spec.ts", "test('category filter', handler)")]
    criteria = [
        {"criterion_id": "AC-01", "text": "Check category filter in the export"},
        {"criterion_id": "AC-02", "text": "List pending invoices"},
    ]
    app = AppTest.from_function(_render).run()
    state = new_review_state(build_review(snapshot, {
        "source_text": "\n".join(c["text"] for c in criteria), "criteria": criteria,
    }))
    app.session_state.review = state
    app.session_state.artifact = (
        b'<testsuite><testcase name="category filter"/><testcase name="other"/></testsuite>'
    )
    app.run()
    if compare:
        table, = _inspect_names(app)
        assert table.iloc[0]["Suggested criterion"] == "AC-01"
        assert table.iloc[0]["Cited for"] == "AC-01" and not table.iloc[0]["Source checks"]
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    app.multiselect(key="junit_mapping_scopes").set_value(["suite-0001"]).run()
    assert not any("Mapping to check" in t.value for t in app.dataframe)
    app.selectbox(key="junit_mapping_target").select("AC-02").run()
    for stage in ["Selected", "Staged"]:
        if stage == "Staged":
            app.button(key="stage_junit_mapping").click().run()
        assert not app.exception
        row, = [t.value for t in app.dataframe if "Mapping to check" in t.value]
        assert row["Choice"].tolist() == [stage]
        assert row["Case ID"].tolist() == ["suite-0001-case-0001"]
        assert row["Cited for"].tolist() == ["AC-01"]
        assert row["Mapping to check"].tolist() == ["AC-02"]
        assert "Only cited elsewhere" in row.iloc[0]["Reason"]
    assert app.session_state.candidate.criterion_mappings[0].criterion_id == "AC-02"
    assert app.session_state.review == state


def test_focus_name_checks_keeps_original_case_ids_and_all_staged_cautions():
    from tests.ci_comparison_fixture import ci_comparison_inputs

    app = AppTest.from_function(_render).run()
    state = ci_comparison_inputs()[0]
    before = state.model_dump_json()
    app.session_state.review = state
    app.session_state.artifact = (
        b'<testsuite><testcase name="csv_header"/><testcase name="unknown"/>'
        b'<testcase name="import_matching_records"/><testcase name="category_filter_csv_header"/>'
        b'</testsuite>'
    )
    app.run()
    _inspect_names(app)

    def focus(label):
        box, = [b for b in app.selectbox if b.label == "Focus name checks"]
        box.select(label).run()
        assert not app.exception
        table, = [d.value for d in app.dataframe if "Suggested criterion" in d.value]
        assert table["Suggested criterion"].tolist() == ["—"]
        assert not any(b.label.startswith("Select suggested cases") for b in app.button)
        return table["Case ID"].item()

    cid = "suite-0001-case-0003"
    assert focus("Conflicting wording") == cid
    assert not app.multiselect(key="junit_mapping_scopes").value
    app = _stage(app, "AC-01", cid)
    assert focus("Competing requirements") == "suite-0001-case-0004"
    assert not any("Conflicting requirement" in d.value for d in app.dataframe)
    checks, = [d.value for d in app.dataframe if "Mapping to check" in d.value]
    assert checks["Case ID"].tolist() == [cid]
    assert app.session_state.candidate.criterion_mappings[0].test_case_ids == [cid]
    assert app.session_state.review.model_dump_json() == before


def test_ambiguous_import_displays_the_tied_requirements_but_never_selects_a_case():
    from tests.ci_comparison_fixture import ci_comparison_inputs

    app = AppTest.from_function(_render).run()
    state = ci_comparison_inputs()[0]
    app.session_state.review = state
    original = state.model_dump_json()
    name = "test_category_filter_csv_header"
    case = "suite-0001-case-0002"
    previous = None
    for outcome in ("<failure/>", ""):
        app.session_state.artifact = (
            f'<testsuite><testcase name="unrelated"/><testcase name="{name}">'
            f'{outcome}</testcase></testsuite>'
        ).encode()
        app.run()
        assert not any("Competing criterion" in d.value for d in app.dataframe)
        table, = _inspect_names(app)
        row = table.set_index("Case ID").loc[case]
        assert row["Suggested criterion"] == "—" and row["Picker"] == "Choose manually"
        assert row["Reason"] == "Multiple requirements match the name"
        assert not any("Conflicting requirement" in d.value for d in app.dataframe)
        details, = [d.value for d in app.dataframe if "Competing criterion" in d.value]
        assert details["Case ID"].tolist() == [case, case]
        assert details["Competing criterion"].tolist() == ["AC-01", "AC-03"]
        assert details["Shared terms"].tolist() == ["category, filter", "category, csv, header"]
        assert details["Distinct terms to check"].tolist() == [
            "export, matching, records, selected", "amount, order",
        ]
        assert details["Confirmed wording"].tolist() == [
            state.bundle.criteria[i].text for i in (0, 2)
        ]
        assert previous is None or previous.equals(details)
        previous = details
        assert app.selectbox(key="junit_mapping_target").value is None
        app.selectbox(key="junit_mapping_target").select("AC-03").run()
        assert not any(b.label.startswith("Select suggested cases") for b in app.button)
        assert not app.multiselect(key="junit_mapping_scopes").value
        assert app.session_state.candidate is None

    app.multiselect(key="junit_mapping_scopes").set_value([case]).run()
    app.button(key="stage_junit_mapping").click().run()
    assert not app.exception
    staged, = app.session_state.candidate.criterion_mappings
    assert staged.criterion_id == "AC-03" and staged.test_case_ids == [case]
    assert app.session_state.review.model_dump_json() == original


@pytest.mark.parametrize("change", ["reviewer", "importer", "criterion"])
def test_junit_shortcut_never_carries_its_selection_to_another_actor_or_target(change):
    app = AppTest.from_function(_render).run()
    original = app.session_state.review.model_dump_json()
    app.session_state.decision_reviewer = "Original reviewer"
    app.session_state.artifact = (
        b'<testsuite><testcase name="test_csv_list"/><testcase name="test_list_csv"/>'
        b'<testcase name="unrelated"/></testsuite>'
    )
    app.run()
    app = _stage(app, "AC-02", "suite-0001-case-0003")
    previous = app.session_state.junit_mapping_draft.model_dump_json()
    target, scopes = "junit_mapping_target", "junit_mapping_scopes"
    app.selectbox(key=target).select("AC-01").run()
    _inspect_names(app)
    next(b for b in app.button if b.label.startswith("Select suggested cases")).click().run()
    assert app.multiselect(key=scopes).value == ["suite-0001-case-0001", "suite-0001-case-0002"]
    if change == "reviewer":
        app.session_state.decision_reviewer = "Another reviewer"
    elif change == "importer":
        app.text_input(key="junit_importer").set_value("Another importer")
    else:
        app.selectbox(key=target).select("AC-02")
    app.button(key="stage_junit_mapping").click().run()
    assert not app.exception
    assert not app.multiselect(key=scopes).value
    assert any("suggested selection was cleared" in info.value for info in app.info)
    assert app.button(key="stage_junit_mapping").disabled
    assert app.session_state.junit_mapping_draft.model_dump_json() == previous
    assert app.session_state.review.model_dump_json() == original


def test_manual_subset_survives_a_reviewer_change_but_needs_a_fresh_stage_click():
    app = AppTest.from_function(_render).run()
    app.session_state.artifact = (
        b'<testsuite><testcase name="test_csv_list"/><testcase name="test_list_csv"/></testsuite>'
    )
    app.run()
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    _inspect_names(app)
    next(b for b in app.button if b.label.startswith("Select suggested cases")).click().run()
    picker = app.multiselect(key="junit_mapping_scopes")
    assert len(picker.value) == 2
    chosen = picker.value[:1]
    picker.set_value(chosen).run()
    app.session_state.decision_reviewer = "Another reviewer"
    app.button(key="stage_junit_mapping").click().run()
    assert not app.exception
    assert app.multiselect(key="junit_mapping_scopes").value == chosen
    assert not app.session_state.junit_mapping_draft.selections
    assert app.session_state.candidate is None
    assert any("choices changed" in w.value for w in app.warning)
    app.button(key="stage_junit_mapping").click().run()
    assert not app.exception
    staged, = app.session_state.candidate.criterion_mappings
    assert staged.criterion_id == "AC-01" and staged.test_case_ids == chosen


def test_pending_suggestion_click_belongs_to_the_displayed_reviewer():
    from tests.apps.test_streamlit_app import analyzed_exact_head_standard_demo, new_app

    app = analyzed_exact_head_standard_demo(new_app())
    before = app.session_state["review_state"].model_dump_json()
    xml = b'<testsuite><testcase name="test_csv_list"/></testsuite>'
    app.file_uploader(key="junit_artifact_upload").upload("one.xml", xml, "application/xml").run()
    app.text_input(key="junit_importer").set_value("Importer").run()
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    _inspect_names(app)
    button, = [b for b in app.button if b.label.startswith("Select suggested cases")]
    app.text_input(key="decision_reviewer").set_value("Another reviewer")
    button.click().run()
    assert not app.exception
    assert not app.multiselect(key="junit_mapping_scopes").value
    assert app.button(key="save_junit_import").disabled
    assert app.session_state["review_state"].model_dump_json() == before


@pytest.mark.parametrize("title", [
    "batch[csv_list]", "batch[role][csv_list]", "module.batch[csv_list]",
    "batch [csv_list]", "batch[[csv_list]]", "batch[csv_list] extra",
])
def test_bracketed_input_words_cannot_offer_a_bulk_link(title):
    app = AppTest.from_function(_render).run()
    before = app.session_state.review.model_dump_json()
    app.session_state.artifact = f'<testsuite><testcase name="{title}"/></testsuite>'.encode()
    app.run()
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    _inspect_names(app)
    assert not app.exception
    assert not any(b.label.startswith("Select suggested cases") for b in app.button)
    assert not app.multiselect(key="junit_mapping_scopes").value
    assert app.session_state.review.model_dump_json() == before


def test_review_suggested_cases_can_fill_only_an_empty_picker():
    app = AppTest.from_function(_render).run()
    before = app.session_state.review.model_dump_json()
    app.session_state.artifact = (
        b'<testsuite name="ci"><testcase name="test_csv_list"/>'
        b'<testcase name="test_list_csv"><failure/></testcase>'
        b'<testcase name="test_csv_list_export"/>'
        b'<testcase name="test_not_csv_list"/><testcase name="test_active_filters"/></testsuite>'
    )
    app.run()
    _inspect_names(app)
    target = "junit_mapping_target"
    picker = "junit_mapping_scopes"
    ids = [f"suite-0001-case-{i:04d}" for i in range(1, 6)]

    def shortcuts():
        assert not app.exception
        return [b for b in app.button if b.label.startswith("Select suggested cases")]

    assert not shortcuts()
    app = _stage(app, "AC-02", ids[2])
    app.selectbox(key=target).select("AC-01").run()
    stale, = shortcuts()
    assert "AC-01" in stale.label and "2 cases" in stale.label
    app.selectbox(key=target).select("AC-02")
    stale.click().run()
    assert not app.multiselect(key=picker).value
    app.selectbox(key=target).select("AC-01").run()
    stale, = shortcuts()
    app.multiselect(key=picker).set_value([ids[4]])
    stale.click().run()
    assert app.multiselect(key=picker).value == [ids[4]] and not shortcuts()
    app.multiselect(key=picker).set_value([]).run()
    shortcuts()[0].click().run()
    assert not app.exception
    assert app.multiselect(key=picker).value == ids[:2]
    assert app.session_state.candidate is None
    assert len(app.session_state.junit_mapping_draft.selections) == 1
    assert not shortcuts()
    app.button(key="stage_junit_mapping").click().run()
    assert not app.exception
    assert {m.criterion_id: m.test_case_ids for m in
            app.session_state.candidate.criterion_mappings} == {
        "AC-01": ids[:2], "AC-02": [ids[2]],
    }
    app.selectbox(key=target).select("AC-01").run()
    assert not shortcuts()
    assert app.session_state.review.model_dump_json() == before


def test_review_suggestions_exclude_test_markers_even_on_an_exact_title():
    from tests.reviews.test_junit_suggestions import declaration_review

    app = AppTest.from_function(_render).run()
    app.session_state.review = declaration_review(script="test.skip('category filter', handler)")
    app.session_state.artifact = b'<testsuite><testcase name="category filter"/></testsuite>'
    app.run()
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    table, = _inspect_names(app)
    assert table.iloc[0]["Suggested criterion"] == "AC-01"
    assert table.iloc[0]["Picker"] == "Check source individually"
    assert not any(b.label.startswith("Select suggested cases") for b in app.button)
    assert not app.multiselect(key="junit_mapping_scopes").value


def _stage(app, criterion, scope):
    app.selectbox(key="junit_mapping_target").select(criterion).run()
    app.multiselect(key="junit_mapping_scopes").set_value([scope]).run()
    return app.button(key="stage_junit_mapping").click().run()


def test_two_explicit_targets_stage_before_one_candidate_and_clear_unsubmitted_controls():
    app = AppTest.from_function(_render).run()
    assert not app.exception
    before = app.session_state.review.model_dump_json()
    assert app.selectbox(key="junit_mapping_target").value is None
    assert app.session_state.candidate is None
    app = _stage(app, "AC-01", "suite-0001")
    assert not app.exception
    assert app.selectbox(key="junit_mapping_target").value is None
    assert app.multiselect(key="junit_mapping_scopes").value == []
    assert app.session_state.candidate is not None
    app = _stage(app, "AC-02", "suite-0002")
    assert not app.exception
    mappings = app.session_state.candidate.criterion_mappings
    assert [(m.criterion_id, m.test_case_ids) for m in mappings] == [
        ("AC-01", ["suite-0001-case-0001"]), ("AC-02", ["suite-0002-case-0001"]),
    ]
    assert app.session_state.review.model_dump_json() == before
    assert "Staged JUnit mappings (not imported)" in [item.value for item in app.caption]


def test_unstaged_choices_block_save_and_overlapping_stage_leaves_prior_draft_intact():
    app = _stage(AppTest.from_function(_render).run(), "AC-01", "suite-0001")
    before = app.session_state.junit_mapping_draft.model_dump_json()
    app.selectbox(key="junit_mapping_target").select("AC-02").run()
    app.multiselect(key="junit_mapping_scopes").set_value(["suite-0001"]).run()
    assert app.session_state.candidate is None
    app.button(key="stage_junit_mapping").click().run()
    assert not app.exception
    assert app.error
    assert app.session_state.junit_mapping_draft.model_dump_json() == before


def test_remove_group_and_clear_all_are_draft_only():
    app = _stage(AppTest.from_function(_render).run(), "AC-01", "suite-0001")
    app = _stage(app, "AC-02", "suite-0002")
    before = app.session_state.review.model_dump_json()
    app.selectbox(key="junit_mapping_remove_criterion").select("AC-01").run()
    app.button(key="remove_junit_mapping").click().run()
    assert not app.exception
    assert [m.criterion_id for m in app.session_state.candidate.criterion_mappings] == ["AC-02"]
    app.button(key="clear_junit_mappings").click().run()
    assert not app.exception and app.session_state.candidate is None
    assert app.session_state.junit_mapping_draft.selections == ()
    assert app.session_state.review.model_dump_json() == before


def test_replacing_or_removing_artifact_expires_all_mapping_choices():
    replacements = (None, b'<testsuite name="replacement"><testcase name="third"/></testsuite>')
    for replacement in replacements:
        app = _stage(AppTest.from_function(_render).run(), "AC-01", "suite-0001")
        app.session_state.artifact = replacement
        app.run()
        assert not app.exception and app.session_state.candidate is None
        draft = app.session_state.junit_mapping_draft
        assert draft is None or draft.selections == ()
        assert app.selectbox(key="junit_mapping_target").value is None
        assert app.multiselect(key="junit_mapping_scopes").value == []


def test_full_review_note_change_expires_staged_mapping():
    app = _stage(AppTest.from_function(_render).run(), "AC-01", "suite-0001")
    app.session_state.review.bundle.evidence[0].limitations.append("CONSTRUCTED new limitation")
    app.run()
    assert not app.exception and app.session_state.candidate is None
    assert app.session_state.junit_mapping_draft.selections == ()


def test_workbench_stages_only_the_reviewed_subset_of_suggested_cases():
    from scopeproof_core.schemas.models import ReviewState
    from tests.apps.test_streamlit_app import analyzed_exact_head_standard_demo, new_app

    app = analyzed_exact_head_standard_demo(new_app())
    before = app.session_state["review_state"].model_copy(deep=True)
    xml = (
        b'<testsuite name="export"><testcase name="test_csv_list"/>'
        b'<testcase name="test_list_csv"><failure/></testcase></testsuite>'
    )
    uploader = app.file_uploader(key="junit_artifact_upload")
    uploader.upload("report.xml", xml, "application/xml").run()
    app.text_input(key="junit_importer").set_value("Constructed reviewer").run()
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    _inspect_names(app)
    next(b for b in app.button if b.label.startswith("Select suggested cases")).click().run()
    chosen = app.multiselect(key="junit_mapping_scopes")
    assert chosen.value == ["suite-0001-case-0001", "suite-0001-case-0002"]
    assert app.button(key="save_junit_import").disabled
    assert app.session_state["review_state"] == before
    chosen.set_value(["suite-0001-case-0001"]).run()
    app.button(key="stage_junit_mapping").click().run()
    assert app.session_state["review_state"] == before
    app.button(key="save_junit_import").click().run()
    assert not app.exception
    after = ReviewState.model_validate_json(app.session_state["review_state"].model_dump_json())
    imported, = after.bundle.junit_evidence_imports
    mapping, = imported.criterion_mappings
    assert mapping.criterion_id == "AC-01" and mapping.test_case_ids == ["suite-0001-case-0001"]
    assert len(imported.test_cases) == 2 and imported.totals.failures == 1
    assert after.bundle.gate == before.bundle.gate
    assert after.bundle.runtime_evidence == before.bundle.runtime_evidence
    assert after.resolution_events == before.resolution_events
    assert after.review.final_acceptance is before.review.final_acceptance


def test_actual_workbench_saves_both_mappings_once_and_exports_without_gate_changes():
    from scopeproof_core.reporting.exporters import export_json, export_markdown
    from scopeproof_core.schemas.models import ReviewState
    from tests.apps.test_streamlit_app import analyzed_exact_head_standard_demo, new_app

    app = analyzed_exact_head_standard_demo(new_app())
    before = app.session_state["review_state"].model_copy(deep=True)
    xml = (
        b'<testsuites><testsuite name="one"><testcase name="first"/></testsuite>'
        b'<testsuite name="two"><testcase name="second"/></testsuite></testsuites>'
    )
    app.file_uploader(key="junit_artifact_upload").upload("two.xml", xml, "application/xml").run()
    table, = _inspect_names(app)
    assert list(table["Suggested criterion"]) == ["—", "—"]
    assert app.session_state["review_state"] == before
    assert app.button(key="save_junit_import").disabled
    app.text_input(key="junit_importer").set_value("CONSTRUCTED workbench actor").run()
    app = _stage(app, "AC-01", "suite-0001")
    app = _stage(app, "AC-02", "suite-0002")
    app.button(key="save_junit_import").click().run()
    assert not app.exception
    saved = ReviewState.model_validate(app.session_state["review_state"].model_dump(mode="python"))
    assert len(saved.bundle.junit_evidence_imports) == 1
    mappings = saved.bundle.junit_evidence_imports[0].criterion_mappings
    assert [mapping.criterion_id for mapping in mappings] == ["AC-01", "AC-02"]
    assert saved.bundle.gate == before.bundle.gate
    assert saved.bundle.runtime_evidence == before.bundle.runtime_evidence
    assert saved.resolution_events == before.resolution_events
    assert saved.review.final_acceptance is before.review.final_acceptance
    assert app.session_state["junit_mapping_draft"] is None
    for rendered in (export_json(saved), export_markdown(saved)):
        assert "suite-0001-case-0001" in rendered and "suite-0002-case-0001" in rendered
        assert "AC-01" in rendered and "AC-02" in rendered


@pytest.mark.parametrize("external_change", ["note", "provenance", "deleted"])
def test_detected_saved_review_change_expires_mapping_even_with_queued_save(
    tmp_path, external_change,
):
    from unittest.mock import patch

    from scopeproof_core.schemas.models import ReviewState
    from scopeproof_core.storage.json_store import JsonReviewStore
    from tests.apps.test_streamlit_app import analyzed_exact_head_standard_demo, new_app

    directory = tmp_path.resolve()
    with patch("scopeproof_core.storage.json_store.default_local_review_directory",
               return_value=directory):
        app = analyzed_exact_head_standard_demo(new_app())
        xml = b'<testsuite name="one"><testcase name="first"/></testsuite>'
        app.file_uploader(key="junit_artifact_upload").upload(
            "one.xml", xml, "application/xml",
        ).run()
        app.text_input(key="junit_importer").set_value("CONSTRUCTED stale draft actor").run()
        app = _stage(app, "AC-01", "suite-0001")
        assert not app.button(key="save_junit_import").disabled
        app.button(key="save_junit_import").click()  # An event from the still-valid old screen.
        store = JsonReviewStore(directory)
        changed = store.load(app.session_state["review_state"].review.review_id)
        if external_change == "deleted":
            path = directory / f"{changed.review.review_id}.json"
            assert path.exists()
            path.unlink()  # Simulated external writer, limited to this disposable record.
            external_bytes = None
        elif external_change == "note":
            changed.bundle.evidence[0].limitations.append("CONSTRUCTED external note change")
        else:
            provenance = changed.review.criteria_source_provenance.model_copy(
                update={"source_revision": "CONSTRUCTED externally changed source revision"},
            )
            changed.review.criteria_source_provenance = provenance
            changed.bundle.review.criteria_source_provenance = provenance
            changed.criteria_revision.source_provenance = provenance
        if external_change != "deleted":
            changed = ReviewState.model_validate(changed.model_dump(mode="python"))
            path = store.save(changed)
            external_bytes = path.read_bytes()
        app.run()
        assert not app.exception
        assert app.session_state["review_save_conflict"] or (
            app.session_state["deleted_review_save_fingerprint"] is not None
        )
        assert app.session_state["junit_mapping_draft"] is None
        assert app.button(key="save_junit_import").disabled
        assert app.button(key="stage_junit_mapping").disabled
        assert app.selectbox(key="junit_mapping_target").value is None
        assert app.session_state["review_state"].bundle.junit_evidence_imports == []
        if external_change == "deleted":
            assert not path.exists()
        else:
            assert store.load(changed.review.review_id).bundle.junit_evidence_imports == []
            assert path.read_bytes() == external_bytes


def test_unstage_one_case_before_import_and_reassign_the_failed_result(tmp_path, monkeypatch):
    from scopeproof_core.storage.json_store import JsonReviewStore
    from tests.apps.test_streamlit_app import analyzed_exact_head_standard_demo, new_app

    monkeypatch.setattr(
        "scopeproof_core.storage.json_store.default_local_review_directory", lambda: tmp_path,
    )
    app = analyzed_exact_head_standard_demo(new_app())
    state = app.session_state["review_state"].model_copy(deep=True)
    record = tmp_path / f"{state.review.review_id}.json"
    saved = record.read_bytes()
    xml = (
        b'<testsuite><testcase name="duplicate"/><testcase name="duplicate"><failure/>'
        b'</testcase></testsuite>'
    )
    app.file_uploader(key="junit_artifact_upload").upload("a.xml", xml, "application/xml").run()
    app.text_input(key="junit_importer").set_value("Constructed reviewer").run()
    app = _stage(app, "AC-01", "suite-0001")
    app.selectbox(key="junit_mapping_remove_criterion").select("AC-01").run()
    cases = app.multiselect(key="junit_mapping_remove_cases")
    failed = "suite-0001-case-0002"
    assert failed in cases.options[1] and "fail" in cases.options[1].lower()
    cases.set_value([failed]).run()
    assert app.button(key="save_junit_import").disabled
    app.button(key="remove_junit_mapping").click().run()
    assert not app.exception
    assert app.selectbox(key="junit_mapping_remove_criterion").value is None
    assert not app.button(key="save_junit_import").disabled
    app = _stage(app, "AC-02", failed)
    assert app.session_state["review_state"] == state and record.read_bytes() == saved
    app.button(key="save_junit_import").click().run()
    assert not app.exception
    after = JsonReviewStore(tmp_path).load(state.review.review_id)
    imported, = after.bundle.junit_evidence_imports
    assert [(m.criterion_id, m.test_case_ids) for m in imported.criterion_mappings] == [
        ("AC-01", ["suite-0001-case-0001"]), ("AC-02", [failed]),
    ]
    assert imported.totals.failures == imported.totals.passed == 1
    assert after.bundle.gate == state.bundle.gate
    assert after.resolution_events == state.resolution_events


@pytest.mark.parametrize("change", ["case", "reviewer", "artifact"])
def test_queued_case_removal_cannot_change_a_different_selection(change):
    app = AppTest.from_function(_render).run()
    app.session_state.artifact = (
        b'<testsuite><testcase name="one"/><testcase name="two"/></testsuite>'
    )
    app = _stage(app.run(), "AC-01", "suite-0001")
    before = app.session_state.junit_mapping_draft.model_dump_json()
    app.selectbox(key="junit_mapping_remove_criterion").select("AC-01").run()
    app.multiselect(key="junit_mapping_remove_cases").set_value(["suite-0001-case-0001"]).run()
    if change == "case":
        app.multiselect(key="junit_mapping_remove_cases").set_value(["suite-0001-case-0002"])
    elif change == "reviewer":
        app.session_state.decision_reviewer = "Another reviewer"
    else:
        app.session_state.artifact += b" "
    app.button(key="remove_junit_mapping").click().run()
    assert not app.exception and app.session_state.candidate is None
    if change == "artifact":
        assert not app.session_state.junit_mapping_draft.selections
    else:
        assert app.session_state.junit_mapping_draft.model_dump_json() == before
        assert any("choices changed" in w.value for w in app.warning)


@pytest.mark.parametrize("change", ["destination", "reviewer", "replacement"])
def test_move_staged_cases_rechecks_the_destination_and_requires_a_fresh_click(change):
    app = AppTest.from_function(_render).run()
    before = app.session_state.review.model_dump_json()
    app.session_state.artifact = (
        b'<testsuite><testcase name="test_csv_list"/>'
        b'<testcase name="test_not_csv_list"><failure/></testcase></testsuite>'
    )
    app = _stage(app.run(), "AC-02", "suite-0001")
    draft = app.session_state.junit_mapping_draft.model_dump_json()
    failed = "suite-0001-case-0002"
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    app.multiselect(key="junit_mapping_scopes").set_value([failed]).run()
    assert not app.exception
    preview, = [f.value for f in app.dataframe if "Case to move" in f.value]
    assert preview.to_dict("records") == [
        {"Case to move": failed, "Reported result": "failure", "From": "AC-02", "To": "AC-01"},
    ]
    caution, = [f.value for f in app.dataframe if "Mapping to check" in f.value]
    assert caution["Mapping to check"].item() == "AC-01"
    assert "negation" in caution["Reason"].item()
    assert app.session_state.candidate is None
    if change == "destination":
        app.selectbox(key="junit_mapping_target").select("AC-03")
    elif change == "reviewer":
        app.session_state.decision_reviewer = "Another reviewer"
    else:
        app.session_state.artifact += b" "
    app.button(key="move_junit_mapping").click().run()
    assert not app.exception and app.session_state.candidate is None
    assert app.session_state.review.model_dump_json() == before
    if change == "replacement":
        assert not app.session_state.junit_mapping_draft.selections
        return
    assert app.session_state.junit_mapping_draft.model_dump_json() == draft
    assert any("choices changed" in w.value for w in app.warning)
    app.button(key="move_junit_mapping").click().run()
    assert not app.exception
    candidate = app.session_state.candidate
    assert {m.criterion_id: m.test_case_ids for m in candidate.criterion_mappings} == {
        "AC-02": ["suite-0001-case-0001"],
        ("AC-03" if change == "destination" else "AC-01"): [failed],
    }
    assert candidate.totals.failures == 1
    assert app.session_state.review.model_dump_json() == before


def _partially_staged_suites():
    app = AppTest.from_function(_render).run()
    app.session_state.artifact = (
        b'<testsuites><testsuite><testcase name="a"/><testcase name="b"><failure/></testcase>'
        b'<testcase name="c"><skipped/></testcase></testsuite>'
        b'<testsuite><testcase name="d"/></testsuite>'
        b'<testsuite><testcase name="unselected"/></testsuite></testsuites>'
    )
    app = _stage(app.run(), "AC-01", "suite-0001-case-0001")
    app = _stage(app, "AC-03", "suite-0002")
    app.selectbox(key="junit_mapping_target").select("AC-02").run()
    app.multiselect(key="junit_mapping_scopes").set_value([
        "suite-0001", "suite-0001-case-0002", "suite-0002",
    ]).run()
    assert not app.exception
    button, = [b for b in app.button if b.label == "Select only 2 unassigned cases"]
    return app, button


def test_select_unassigned_cases_from_overlapping_suites_preserves_every_staged_link():
    app, button = _partially_staged_suites()
    state = app.session_state.review.model_dump_json()
    draft = app.session_state.junit_mapping_draft.model_dump_json()
    button.click().run()
    assert not app.exception
    subset = ["suite-0001-case-0002", "suite-0001-case-0003"]
    assert app.multiselect(key="junit_mapping_scopes").value == subset
    assert app.session_state.junit_mapping_draft.model_dump_json() == draft
    assert app.session_state.candidate is None
    assert not any(b.label.startswith("Select only") for b in app.button)
    app.button(key="stage_junit_mapping").click().run()
    assert not app.exception
    report = app.session_state.candidate
    assert {m.criterion_id: m.test_case_ids for m in report.criterion_mappings} == {
        "AC-01": ["suite-0001-case-0001"], "AC-02": subset, "AC-03": ["suite-0002-case-0001"],
    }
    assert report.totals.total == 5 and report.totals.failures == report.totals.skipped == 1
    assert app.session_state.review.model_dump_json() == state


@pytest.mark.parametrize("change", ["reviewer", "selection", "target", "after_selection"])
def test_queued_unassigned_shortcut_is_bound_to_picker_and_actor(change):
    app, button = _partially_staged_suites()
    draft = app.session_state.junit_mapping_draft.model_dump_json()
    scopes = app.multiselect(key="junit_mapping_scopes")
    expected = scopes.value
    if change == "after_selection":
        button.click().run()
        app.session_state.decision_reviewer = "Other reviewer"
        app.button(key="stage_junit_mapping").click().run()
        expected = []
    else:
        if change == "selection":
            expected = ["suite-0003"]
            scopes.set_value(expected)
        elif change == "target":
            app.selectbox(key="junit_mapping_target").select("AC-03")
        else:
            app.session_state.decision_reviewer = "Other reviewer"
        button.click().run()
    assert not app.exception
    assert app.multiselect(key="junit_mapping_scopes").value == expected
    assert app.session_state.junit_mapping_draft.model_dump_json() == draft
    assert app.session_state.candidate is None


def test_pending_removal_prevents_saving_staged_mapping():
    app = _stage(AppTest.from_function(_render).run(), "AC-01", "suite-0001")
    draft = app.session_state.junit_mapping_draft.model_dump_json()
    app.selectbox(key="junit_mapping_remove_criterion").select("AC-01").run()
    assert not app.exception and app.session_state.candidate is None
    assert app.session_state.junit_mapping_draft.model_dump_json() == draft
    app.selectbox(key="junit_mapping_remove_criterion").set_value(None).run()
    assert app.session_state.candidate is not None


@pytest.mark.parametrize("change", ["reviewer", "importer", "limitations", "removal", "artifact"])
def test_an_old_save_click_cannot_record_an_edited_junit_import(change):
    from tests.apps.test_streamlit_app import analyzed_exact_head_standard_demo, new_app

    app = analyzed_exact_head_standard_demo(new_app())
    original = app.session_state["review_state"].model_dump_json()
    xml = b'<testsuite name="one"><testcase name="first"/></testsuite>'
    app.file_uploader(key="junit_artifact_upload").upload("one.xml", xml, "application/xml").run()
    app.text_input(key="junit_importer").set_value("Original actor").run()
    app = _stage(app, "AC-01", "suite-0001")
    save = app.button(key="save_junit_import")
    assert not save.disabled
    if change == "reviewer":
        app.text_input(key="decision_reviewer").set_value("Different reviewer")
    elif change == "importer":
        app.text_input(key="junit_importer").set_value("Different actor")
    elif change == "limitations":
        app.text_area(key="junit_limitations").set_value("One runner only")
    elif change == "removal":
        app.selectbox(key="junit_mapping_remove_criterion").select("AC-01")
    else:
        app.file_uploader(key="junit_artifact_upload").upload(
            "one.xml", xml.replace(b"first", b"different"), "application/xml",
        )
    save.click().run()
    assert not app.exception
    assert app.session_state["review_state"].model_dump_json() == original
    if change in {"removal", "artifact"}:
        assert app.button(key="save_junit_import").disabled
        return
    assert any("Check the JUnit import" in w.value for w in app.warning)
    app.button(key="save_junit_import").click().run()
    assert not app.exception
    item, = app.session_state["review_state"].bundle.junit_evidence_imports
    assert item.imported_by == ("Different actor" if change == "importer" else "Original actor")
    assert ("One runner only" in item.limitations) == (change == "limitations")


@pytest.mark.parametrize("action", ["stage", "remove", "clear"])
def test_queued_action_needs_the_last_displayed_mapping_choices(action):
    app = AppTest.from_function(_render).run()
    before = app.session_state.review.model_dump_json()
    if action == "stage":
        app.selectbox(key="junit_mapping_target").select("AC-01").run()
        app.multiselect(key="junit_mapping_scopes").set_value(["suite-0001"]).run()
        app.selectbox(key="junit_mapping_target").select("AC-02")
        button = "stage_junit_mapping"
    else:
        app = _stage(_stage(app, "AC-01", "suite-0001"), "AC-02", "suite-0002")
        app.selectbox(key="junit_mapping_remove_criterion").select("AC-01").run()
        app.selectbox(key="junit_mapping_remove_criterion").select("AC-02")
        button = "remove_junit_mapping" if action == "remove" else "clear_junit_mappings"
    draft = app.session_state.junit_mapping_draft.model_dump_json()
    app.button(key=button).click().run()
    assert not app.exception
    assert app.session_state.junit_mapping_draft.model_dump_json() == draft
    assert app.session_state.candidate is None
    assert any("choices changed" in item.value for item in app.warning)
    app.button(key=button).click().run()
    assert not app.exception
    expected = {"stage": ["AC-02"], "remove": ["AC-01"], "clear": []}
    assert [s.criterion_id for s in app.session_state.junit_mapping_draft.selections] == (
        expected[action]
    )
    assert app.session_state.review.model_dump_json() == before


@pytest.mark.parametrize("button", [
    "stage_junit_mapping", "remove_junit_mapping", "clear_junit_mappings",
])
def test_expiring_artifact_drops_a_queued_draft_action(button):
    app = _stage(AppTest.from_function(_render).run(), "AC-01", "suite-0001")
    if button == "stage_junit_mapping":
        app.selectbox(key="junit_mapping_target").select("AC-02").run()
        app.multiselect(key="junit_mapping_scopes").set_value(["suite-0002"]).run()
    elif button == "remove_junit_mapping":
        app.selectbox(key="junit_mapping_remove_criterion").select("AC-01").run()
    app.session_state.artifact = None
    app.button(key=button).click().run()
    assert not app.exception
    assert app.session_state.junit_mapping_draft is None
    assert app.session_state.candidate is None


def test_identical_case_titles_keep_sanitized_classes_through_mapping_and_correction():
    from tests.apps.test_streamlit_app import analyzed_exact_head_standard_demo, new_app

    app = analyzed_exact_head_standard_demo(new_app())
    before = app.session_state["review_state"].model_dump_json()
    xml = (
        b'<testsuite name="forms"><testcase classname="Basket" name="test_save"/>'
        b'<testcase classname="Profile" name="test_save"/>'
        b'<testcase classname="/private/forms.py" name="other"><error/></testcase>'
        b'</testsuite>'
    )
    app.file_uploader(key="junit_artifact_upload").upload("forms.xml", xml, "application/xml").run()
    app.text_input(key="junit_importer").set_value("CONSTRUCTED actor").run()
    first, second = "suite-0001-case-0001", "suite-0001-case-0002"
    labels = app.multiselect(key="junit_mapping_scopes").options
    assert f"{first} · passed · Basket · test_save" in labels
    assert f"{second} · passed · Profile · test_save" in labels
    assert not any("private" in label for label in labels)
    app = _stage(app, "AC-01", second)
    assert not app.exception
    assert any(f"{second} · passed · Profile · test_save" in code.value for code in app.code)
    assert app.session_state["review_state"].model_dump_json() == before
    app.button(key="save_junit_import").click().run()
    assert not app.exception
    state = app.session_state["review_state"]
    report, = state.bundle.junit_evidence_imports
    assert report.criterion_mappings[0].test_case_ids == [second]
    app.selectbox(key="selected_criterion").set_value("AC-01").run()
    assert f"{second} · passed · Profile · test_save" in [item.value for item in app.text]
    app.selectbox(key="junit_correction_target").set_value(report.import_id).run()
    assert not app.exception
    choices = app.multiselect(key="junit_correction_cases").options
    assert f"{second} · Profile · test_save" in choices
    assert f"{first} · Basket · test_save" in choices
    assert not any("private" in label for label in choices)
    app.selectbox(key="junit_correction_criterion").select("AC-01").run()
    app.multiselect(key="junit_correction_cases").set_value([first]).run()
    dropped, = [f.value for f in app.dataframe if "Case removed by replacement" in f.value]
    assert dropped["Test"].tolist() == ["Profile · test_save"]
    app.button(key="stage_junit_correction_group").click().run()
    changes, = [f.value for f in app.dataframe if "Changed JUnit case" in f.value]
    assert changes["Test"].tolist() == ["Basket · test_save", "Profile · test_save"]
    assert app.session_state["review_state"].model_dump_json() == state.model_dump_json()


def test_staged_zero_assertion_case_stays_on_its_own_group():
    app = AppTest.from_function(_render).run()
    before = app.session_state.review.model_dump_json()
    app.session_state.artifact = (
        b'<testsuite><testcase name="one" assertions="1"/>'
        b'<testcase name="two" assertions="0"/></testsuite>'
    )
    app.run()
    for target, case, expected in (
        ("AC-01", "suite-0001-case-0001", "Unassigned"),
        ("AC-02", "suite-0001-case-0002", "AC-02"),
    ):
        app = _stage(app, target, case)
        assert not app.exception
        table, = [f.value for f in app.dataframe if "Draft requirement" in f.value]
        flagged = table["Assertion check"].fillna("").str.contains("suite-0001-case-0002")
        assert table.loc[flagged, "Draft requirement"].tolist() == [expected]
        assert table["Passed"].sum() == 2 and app.session_state.review.model_dump_json() == before

    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    app.multiselect(key="junit_mapping_scopes").set_value(["suite-0001-case-0002"]).run()
    preview, = [f.value for f in app.dataframe if "Case to move" in f.value]
    assert preview["Assertion check"].item() == "Reported zero assertions"
    assert preview["From"].item() == "AC-02" and preview["To"].item() == "AC-01"
    assert app.session_state.review.model_dump_json() == before and not app.exception


def test_staged_outcomes_expose_unassigned_issues_and_follow_explicit_moves():
    from scopeproof_core.reviews.junit_audit import active_junit_results
    from scopeproof_core.reviews.lifecycle import append_junit_evidence_import

    app = AppTest.from_function(_render).run()
    state = app.session_state.review
    before = state.model_dump_json()
    app.session_state.artifact = (
        b'<testsuites><testsuite name="first"><testcase name="ok"/>'
        b'<testcase name="postponed"><skipped/></testcase></testsuite>'
        b'<testsuite name="second"><testcase name="broken"><failure/></testcase>'
        b'<testcase name="interrupted"><error/></testcase></testsuite></testsuites>'
    )
    app.run()
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    assert state.criteria_revision.criteria[0].text in [item.value for item in app.text]
    assert app.session_state.candidate is None
    app = _stage(app, "AC-01", "suite-0001")

    def counts():
        assert not app.exception
        frame, = [f.value for f in app.dataframe if "Draft requirement" in f.value]
        return frame.to_dict("records")

    staged = counts()
    assert staged == [
        {"Draft requirement": "AC-01", "Passed": 1, "Failures": 0, "Errors": 0, "Skipped": 1,
         "First case to inspect": "suite-0001-case-0002 · skipped"},
        {"Draft requirement": "Unassigned", "Passed": 0, "Failures": 1, "Errors": 1, "Skipped": 0,
         "First case to inspect": "suite-0002-case-0001 · failure"},
    ]
    assert state.criteria_revision.criteria[0].text in [item.value for item in app.text]
    updated = append_junit_evidence_import(state, app.session_state.candidate)
    assert [r.first_issue for r in active_junit_results(updated.bundle)] == [
        row["First case to inspect"] for row in staged
    ]
    app = _stage(app, "AC-02", "suite-0002")
    assert counts() == [staged[0], {**staged[1], "Draft requirement": "AC-02"}]
    app.selectbox(key="junit_mapping_remove_criterion").select("AC-02").run()
    app.button(key="remove_junit_mapping").click().run()
    assert counts() == staged
    app.button(key="clear_junit_mappings").click().run()
    assert not app.dataframe
    assert app.session_state.review.model_dump_json() == before


def test_staged_import_shows_different_active_results_before_any_save():
    from tests.junit_audit_fixture import junit_audit_state
    from tests.reporting.test_junit_correction import CASE1, CASE2, correct, mappings
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = correct(junit_audit_state(), mappings(("AC-01", [CASE1, CASE2])))
    before = state.model_dump_json()
    app = AppTest.from_function(_render).run()
    app.session_state.review = state
    app.session_state.artifact = (
        b'<testsuite name="CONSTRUCTED audit suite"><testcase name="CONSTRUCTED failure"/>'
        b'<testcase name="other"/></testsuite>'
    )
    app.run()

    def comparisons():
        assert not app.exception
        return [f.value for f in app.dataframe if "Draft comparison" in f.value]

    app = _stage(app, "AC-02", CASE2)
    rows, = comparisons()
    assert rows["Draft comparison"].tolist() == ["Saved", "Proposed"]
    assert rows["Requirement"].tolist() == ["AC-01", "Unassigned"]
    assert rows["Import ID"].tolist() == ["constructed-junit-import", "—"]
    assert rows["Case ID"].tolist() == [CASE2, CASE1]
    assert rows["Reported result"].tolist() == ["failure", "passed"]
    assert "CONSTRUCTED failure" not in rows.to_string()
    app = _stage(app, "AC-02", CASE1)
    rows, = comparisons()
    assert rows["Requirement"].tolist() == ["AC-01", "AC-02"]
    assert app.session_state.review.model_dump_json() == before
    app.button(key="clear_junit_mappings").click().run()
    assert not comparisons()
    app.session_state.review = _withdraw(state)
    app.run()
    app = _stage(app, "AC-02", CASE1)
    assert not comparisons() and app.session_state.candidate is not None
    assert not app.session_state.review.bundle.active_junit_import_ids


def test_same_label_mixed_results_keep_explicit_case_links_before_save():
    app = AppTest.from_function(_render).run()
    before = app.session_state.review.model_dump_json()
    app.session_state.artifact = (
        b'<testsuites><testsuite name="forms"><testcase classname="Basket" name="save"/>'
        b'<testcase classname="Profile" name="save"><error/></testcase></testsuite>'
        b'<testsuite name="forms"><testcase classname="Basket" name="save"><failure/></testcase>'
        b'<testcase classname="Basket" name="save"><skipped/></testcase></testsuite>'
        b'<testsuite name="orders"><testcase classname="Basket" name="save"/>'
        b'<testcase classname="Basket" name="save"/></testsuite></testsuites>'
    )
    app.run()

    def conflicts():
        assert not app.exception
        grid, = [f.value for f in app.dataframe if "Repeated label group" in f.value]
        assert grid["Case ID"].tolist() == [
            "suite-0001-case-0001", "suite-0002-case-0001", "suite-0002-case-0002",
        ]
        assert grid["Reported result"].tolist() == ["passed", "failure", "skipped"]
        return grid["Draft requirement"].tolist()

    assert conflicts() == ["Unassigned"] * 3
    app = _stage(app, "AC-01", "suite-0001")
    assert conflicts() == ["AC-01", "Unassigned", "Unassigned"]
    app = _stage(app, "AC-02", "suite-0002")
    assert conflicts() == ["AC-01", "AC-02", "AC-02"]
    app.session_state.artifact = b'<testsuite><testcase name="save"/></testsuite>'
    app.run()
    assert not any("Repeated label group" in f.value for f in app.dataframe)
    assert app.session_state.review.model_dump_json() == before


@pytest.mark.parametrize("assisted", [True, False])
def test_trace_alternate_name_across_loaded_source_without_selecting_a_case(assisted):
    import json

    from scopeproof_core.demo import build_review
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_junit_lookup import report
    from tests.reviews.test_reference_search import alternate_name_sources

    initial, snapshot = alternate_name_sources()
    snapshot.head_sha = "b" * 40
    text = initial.bundle.criteria[0].text
    state = new_review_state(build_review(snapshot, {
        "source_text": text, "criteria": [{"criterion_id": "AC-01", "text": text}],
    }))
    app = AppTest.from_function(_render).run()
    app.session_state.review = app.session_state.review_state = state
    app.session_state.snapshot = snapshot
    app.session_state.decision_reviewer = "Private reviewer"
    app.session_state.artifact = report() if not assisted else (
        b'<testsuite name="suite"><testcase name="unrelated"/></testsuite>'
    )
    before = state.model_dump_json()
    app.run()
    app.selectbox(key="junit_mapping_target").select("AC-01").run()
    _inspect_names(app)
    next(t for t in app.toggle if t.label == "Explore alternate test names").set_value(True).run()
    if assisted:
        next(t for t in app.toggle if t.label == "Ask a local assistant for test names").set_value(
            True,
        ).run()
        prompt = next(c.value for c in app.code if "Suggest up to three" in c.value)
        assert not any(s in prompt for s in ("PRIVATE_SOURCE", "unrelated", "Private reviewer"))
        reply = json.dumps({
            "context": json.loads(prompt.splitlines()[-1])["context"],
            "names": [{"quote": "Prevent duplicate charges on retry.", "term": "idempotency_key"}],
        })
        next(t for t in app.text_area if t.label == "Test name suggestions").set_value(reply).run()
        assert not any(s.label == "Case to inspect" for s in app.selectbox)
    else:
        term = next(t for t in app.text_input if t.label == "Alternate test name")
        term.set_value("idempotency_key").run()
        assert any(s.label == "Case to inspect" for s in app.selectbox)

    def picker(label):
        assert not app.exception
        return next(s for s in app.selectbox if s.label == label)

    assert not any("PRIVATE_SOURCE" in c.value for c in app.code)
    picker("Search loaded source for a test name").set_value("idempotency_key").run()
    counts = next(f.value for f in app.dataframe if "Static test lines" in f.value)
    assert counts["Static test lines"].sum() == counts["Implementation lines"].sum() == 1
    for spelling, path, source in (
        ("idempotencyKey", "src/check.py", "lookup(idempotencyKey)"),
        ("idempotency_key", "tests/test_check.py", "assert stub()"),
    ):
        picker("Source spelling").select(spelling).run()
        entry = picker("Matching source file")
        entry.select(next(o for o in entry.options if path in o)).run()
        line = picker("Source line to inspect")
        assert line.value is None
        line.select_index(0).run()
        assert not app.exception and any(source in c.value for c in app.code)
        assert not app.session_state.junit_mapping_draft.selections
        assert not app.session_state.junit_mapping_scopes and app.session_state.candidate is None
    app.session_state.review_save_conflict = True
    app.run()
    assert not any("assert stub()" in c.value for c in app.code)
    assert not any(s.label == "Source spelling" for s in app.selectbox)
    assert before == app.session_state.review.model_dump_json()
