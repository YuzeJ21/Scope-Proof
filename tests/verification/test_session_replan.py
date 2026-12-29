"""A stale worksheet can suggest fresh work but can never supply a result to a new build."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.ci_status import CIStatusManifest, CIStatusRun
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import (
    HumanDecision,
    ResolutionEvent,
    normalized_criteria_sha256,
)
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import export_session, review_session
from tests.saved_comparison_fixture import saved_requirements_states
from tests.verification.test_reassessment import saved_builds
from tests.verification.test_session import filled_sheet


def old_worksheet(state, cid="AC-02", reviewer="Local reviewer"):
    return filled_sheet(export_session(state.bundle, reviewer, [cid], planned_ci=("f" * 64,)))


def scenario_build(head, second="Never include inactive rows.", *, first=None):
    from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_comparison import bundle_with, evidence
    from tests.verification.test_plan import _refresh
    from tests.verification.test_session_scenarios import RULES

    bundle = bundle_with(
        evidence("EV-one", sha=head),
        evidence("EV-two", sha=head, criterion_id="AC-02"), head_sha=head,
    )
    first = first or RULES
    bundle.criteria[0].text, bundle.criteria[1].text = first, second
    bundle.source_text = f"{first}\n{second}"
    bundle.review.criteria_source_provenance = build_criteria_source_provenance(
        source_uri="https://example.test/ticket", source_text=bundle.source_text,
        criteria=bundle.criteria, confirmed_by="Fixture", confirmed_at=bundle.review.created_at,
    )
    _refresh(bundle)
    return new_review_state(bundle)


def guided_return():
    from scopeproof_core.verification.check_ideas import scenario_guides

    old = scenario_build("a" * 40)
    guides = scenario_guides(old.bundle.criteria[0].text)
    raw = export_session(
        old.bundle, "Local reviewer", ["AC-02", "AC-01"], planned_ci=("f" * 64,),
        guides={"AC-01": (guides[0], guides[2])},
    )
    prior = json.loads(filled_sheet(raw))
    prior["checks"][1]["observation"]["environment"] = "private lab"
    return json.dumps(prior).encode()


def moved_build():
    from tests.verification.test_session_scenarios import RULES

    return scenario_build("b" * 40, RULES, first="Save export history.")


def test_replan_renumbered_wording_requires_explicit_fresh_target_and_preview(tmp_path, capsys):
    from scopeproof_core.verification.session import replan_session

    current = moved_build()
    store = JsonReviewStore(tmp_path / "reviews")
    path = store.save(current)
    before = path.read_bytes()
    previous = tmp_path / "earlier.json"
    previous.write_bytes(guided_return())
    args = ["verification-session", current.review.review_id, "--reviewer", "Local reviewer",
            "--storage-dir", str(store.directory), "--replan", str(previous)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(s not in raw for s in ("private lab", "local-run-15", "Never resend", "Save export"))
    data = json.loads(raw)
    assert not data["matches"] and not data["unfinished_matches"] and not data["repeatable_cases"]
    assert data["checks"][1]["status"] == "Wording changed"
    lead, = data["checks"][1]["same_wording"]
    assert lead == {"criterion_id": "AC-02", "level_changed": False, "question_changed": False}
    repeat = [*args, "--repeat-matches", data["preview_sha256"]]
    choose = ["--repeat-as", "AC-01", "AC-02"]
    for extra in ([], ["--repeat-check", "AC-02"], ["--repeat-as", "AC-02", "AC-01"],
                  [*choose, *choose], [*choose, "--repeat-unfinished"],
                  [*choose, "--repeat-case", "AC-01.1"]):
        with pytest.raises(SystemExit):
            main([*repeat, *extra])
        assert not capsys.readouterr().out
    assert main([*repeat, *choose]) == 0
    fresh = json.loads(capsys.readouterr().out)
    check, = fresh["checks"]
    assert check["criterion_id"] == "AC-02" and not any(check["observation"].values())
    assert check["requirement"] == current.bundle.criteria[1].text
    assert not check.get("scenarios") and not fresh.get("planned_ci")
    assert check["question"] == json.loads(export_session(
        current.bundle, "Local reviewer", ["AC-02"],
    ))["checks"][0]["question"]
    modified = json.loads(previous.read_bytes())
    modified["checks"][1].update(criterion_id="AC-99", question="Old question", required_level="E4")
    previous.write_text(json.dumps(modified))
    with pytest.raises(SystemExit):
        main([*repeat, *choose])
    changed = replan_session(current.bundle, "Local reviewer", previous.read_bytes())
    assert changed.checks[1].status == "Absent from current requirements"
    lead, = changed.checks[1].same_wording
    assert lead.level_changed and lead.question_changed
    assert path.read_bytes() == before


def test_repeat_unfinished_with_exact_selected_cases_and_no_prior_observations(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    current = scenario_build("b" * 40)
    saved = store.save(current)
    before = saved.read_bytes()
    earlier = tmp_path / "old.json"
    earlier.write_bytes(guided_return())
    args = ["verification-session", current.review.review_id, "--reviewer", "Local reviewer",
            "--storage-dir", str(store.directory), "--replan", str(earlier)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert "private lab" not in raw and "local-run-15" not in raw
    preview = json.loads(raw)
    assert preview["unfinished_matches"] == ["AC-01"]
    assert [o["key"] for o in preview["repeatable_cases"]] == ["AC-01.1", "AC-01.3"]
    repeat = [*args, "--repeat-matches", preview["preview_sha256"]]
    assert main(repeat) == 0
    blank = json.loads(capsys.readouterr().out)
    assert blank["schema_version"].endswith("-v1") and len(blank["checks"]) == 2
    case = ["--repeat-case", "AC-01.3"]
    for invalid in (
        [*args, *case], [*repeat, "--repeat-check", "AC-02", *case],
        [*repeat, "--repeat-case", "AC-01.2"], [*repeat, *case, *case],
        [*repeat, "--repeat-check", "AC-99"],
    ):
        with pytest.raises(SystemExit):
            main(invalid)
    assert main([*repeat, "--repeat-unfinished", *case]) == 0
    raw = capsys.readouterr().out
    sheet = json.loads(raw)
    assert sheet["schema_version"].endswith("-v2") and not sheet.get("planned_ci")
    check, = sheet["checks"]
    assert check["criterion_id"] == "AC-01" and not any(check["observation"].values())
    assert [g["focus"] for g in check["scenarios"]] == ["condition"]
    assert "private lab" not in raw and "local-run-15" not in raw
    assert review_session(current.bundle, "Local reviewer", raw.encode()).checks[0].status == "Open"
    assert main([*repeat, "--repeat-check", "AC-01", *case]) == 0
    assert capsys.readouterr().out == raw
    assert saved.read_bytes() == before

    changed = scenario_build("c" * 40, second="Exclude disabled users.")
    store.save(changed)
    args[1] = changed.review.review_id
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["matches"] == ["AC-01"] and not preview["repeatable_cases"]
    with pytest.raises(SystemExit):
        main([*args, "--repeat-matches", preview["preview_sha256"], *case])


def test_preview_and_repeat_match_on_another_commit_without_old_results(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    prior, current = saved_builds(store)
    old = old_worksheet(prior)
    path = tmp_path / "old.json"
    path.write_bytes(old)
    args = ["verification-session", current.review.review_id, "--reviewer", "Local reviewer",
            "--storage-dir", str(store.directory), "--replan", str(path)]
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    with pytest.raises(ValueError):
        review_session(current.bundle, "Local reviewer", old)
    assert main(args) == 0
    preview = capsys.readouterr().out
    assert "Observed a missing header" not in preview and "local-run-15" not in preview
    report = json.loads(preview)
    assert report["matches"] == ["AC-02"]
    assert report["other_open"] == ["AC-01"]
    assert report["checks"][0]["has_notes"]
    repeat = [*args, "--repeat-matches", report["preview_sha256"]]
    assert main(repeat) == 0
    fresh = capsys.readouterr().out
    assert "local-run-15" not in fresh and "Observed a" not in fresh
    sheet = json.loads(fresh)
    assert sheet["context"]["head_sha"] == current.review.head_sha
    assert sheet["context"]["review_id"] == current.review.review_id
    assert not sheet.get("planned_ci")
    check, = sheet["checks"]
    assert check["criterion_id"] == "AC-02" and not any(check["observation"].values())
    assert check["plan_sha256"] != json.loads(old)["checks"][0]["plan_sha256"]
    returned = review_session(current.bundle, "Local reviewer", fresh.encode())
    assert returned.checks[0].status == "Open"
    assert path.read_bytes() == old
    assert {p.name: p.read_bytes() for p in store.directory.glob("*.json")} == before
    path.write_bytes(old + b" ")
    with pytest.raises(SystemExit):
        main(repeat)
    path.write_bytes(old)
    store.save(append_resolution(current, ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED, comment="Separate local decision",
    )))
    with pytest.raises(SystemExit):
        main(repeat)
    assert main(args) == 0
    closed = json.loads(capsys.readouterr().out)
    assert not closed["matches"] and closed["checks"][0]["status"] == "No longer open"


def test_new_plan_requires_a_report_on_this_build_and_rechecks_its_digest(tmp_path, capsys):
    prior, current = saved_builds(JsonReviewStore(tmp_path / "reviews"))
    original = tmp_path / "old.json"
    original.write_bytes(old_worksheet(prior))
    source = tmp_path / "input.json"
    args = [
        "verification-session", current.review.review_id, "--reviewer", "Local reviewer",
        "--storage-dir", str(tmp_path / "reviews"), "--replan", str(original),
        "--manifest", str(source),
    ]

    def report(sha):
        return CIStatusManifest(
            schema_version="criterion-ci-status-v1", repository=current.review.repository,
            pr_number=current.review.pr_number,
            criteria_sha256=normalized_criteria_sha256(current.bundle.criteria),
            expected_tests={"AC-02": ["unrelated"]},
            runs=[CIStatusRun(
                run_id="job-1", head_sha=sha, outcomes={"unrelated": "passed"},
                source_url="https://ci.example.org/build/1",
            )],
        ).model_dump_json().encode()

    source.write_bytes(report(prior.review.head_sha))
    with pytest.raises(SystemExit):
        main(args)
    assert "exact-head run" in capsys.readouterr().err
    raw = report(current.review.head_sha)
    source.write_bytes(raw)
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    create = [*args, "--repeat-matches", preview["preview_sha256"]]
    assert main(create) == 0
    sheet = json.loads(capsys.readouterr().out)
    assert sheet["planned_ci"] == [sha256(raw).hexdigest()]
    assert not any(sheet["checks"][0]["observation"].values())
    source.write_bytes(raw + b" ")
    with pytest.raises(SystemExit):
        main(create)


def test_changed_wording_missing_id_and_foreign_reviewer_cannot_supply_a_match():
    from scopeproof_core.verification.session import replan_session

    target, previous = saved_requirements_states()
    payload = old_worksheet(previous, "AC-01")
    preview = replan_session(target.bundle, "Local reviewer", payload)
    assert not preview.matches and preview.other_open == ("AC-01",)
    assert preview.checks[0].status == "Wording changed"
    document = json.loads(payload)
    document["checks"][0]["criterion_id"] = "AC-99"
    removed = replan_session(target.bundle, "Local reviewer", json.dumps(document).encode())
    assert not removed.matches and removed.checks[0].status == "Absent from current requirements"
    with pytest.raises(ValueError):
        replan_session(target.bundle, "Another reviewer", payload)
    with pytest.raises(ValueError):
        replan_session(previous.bundle, "Local reviewer", payload)
    for field, value in (("repository", "foreign/proj"), ("pr_number", 145)):
        document = json.loads(payload)
        document["context"][field] = value
        with pytest.raises(ValueError):
            replan_session(target.bundle, "Local reviewer", json.dumps(document).encode())


def paired_return(reviewer="Local reviewer"):
    from scopeproof_core.verification.check_ideas import CheckIdea, scenario_guides
    from scopeproof_core.verification.interaction_guide import InteractionGuide

    old = scenario_build("a" * 40)
    ids = ("AC-02", "AC-01")
    return filled_sheet(export_session(
        old.bundle, reviewer, ids, planned_ci=("f" * 64,),
        guides={"AC-01": (scenario_guides(old.bundle.criteria[0].text)[0],)},
        extras={"AC-02": CheckIdea(quote=old.bundle.criteria[1].text, focus="permission")},
        interaction=InteractionGuide.for_pair(ids, "order"),
    ))


def test_reselect_questions_and_order_without_old_results(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    current = scenario_build("b" * 40)
    path = store.save(current)
    before = path.read_bytes()
    earlier = tmp_path / "old.json"
    earlier.write_bytes(paired_return())
    args = ["verification-session", current.review.review_id, "--reviewer", "Local reviewer",
            "--storage-dir", str(store.directory), "--replan", str(earlier)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(term not in raw for term in ("Never include", "local-run-15", "Observed a"))
    preview = json.loads(raw)
    assert preview["repeatable_questions"] == [
        {"criterion_id": "AC-02", "sentence": 1, "focus": "permission"},
    ]
    pair, = preview["repeatable_interactions"]
    assert pair["checks"] == ["AC-02", "AC-01"] and pair["focus"] == "order"
    repeat = [*args, "--repeat-matches", preview["preview_sha256"]]
    assert main(repeat) == 0
    blank = json.loads(capsys.readouterr().out)
    assert blank["schema_version"].endswith("-v1")
    assert not any(c.get("extra") or c.get("interaction") for c in blank["checks"])
    question = ["--repeat-question", "AC-02"]
    interaction = ["--repeat-interaction", "1"]
    for invalid in (
        [*args, *question], [*repeat, *question, *question],
        [*repeat, "--repeat-unfinished", *question], [*repeat, "--repeat-question", "AC-01"],
        [*repeat, "--repeat-interaction", "0"], [*repeat, "--repeat-unfinished", *interaction],
        [*repeat, "--repeat-check", "AC-01", "--repeat-check", "AC-02", *interaction],
    ):
        with pytest.raises(SystemExit):
            main(invalid)
    assert main([*repeat, *question, *interaction, "--repeat-case", "AC-01.1"]) == 0
    result = capsys.readouterr().out
    sheet = json.loads(result)
    assert sheet["schema_version"].endswith("-v3") and not sheet.get("planned_ci")
    assert sheet["context"]["head_sha"] == "b" * 40
    a, b = sheet["checks"]
    assert a["interaction"] == b["interaction"] == pair and b["scenarios"]
    assert a["extra"] == {"quote": "Never include inactive rows.", "focus": "permission"}
    assert not any(any(c["observation"].values()) for c in (a, b))
    assert all(c.status == "Open" for c in review_session(
        current.bundle, "Local reviewer", result.encode(),
    ).checks)
    earlier.write_bytes(earlier.read_bytes() + b"\n")
    with pytest.raises(SystemExit):
        main([*repeat, *interaction])
    assert path.read_bytes() == before


def test_replan_requires_current_criteria_and_both_members():
    from scopeproof_core.verification.session import replan_session

    changed = scenario_build("b" * 40, first="Save exports.")
    plan = replan_session(changed.bundle, "Local reviewer", paired_return())
    assert plan.matches == ("AC-02",)
    assert not plan.repeatable_questions and not plan.repeatable_interactions
    partial = json.loads(paired_return())
    partial["checks"].pop()
    current = scenario_build("c" * 40)
    plan = replan_session(current.bundle, "Local reviewer", json.dumps(partial).encode())
    assert plan.repeatable_questions and not plan.repeatable_interactions
