"""Constructed assistant replies only. No model, third-party service or repository access."""

import json

import pytest

from scopeproof_core.verification.check_ideas import IdeaRequest
from scopeproof_core.verification.plan import verification_plan
from tests.verification.test_plan import mixed_test_plan_state


@pytest.fixture
def request_plan():
    return verification_plan(mixed_test_plan_state().bundle, "AC-01")


def test_idea_request_exposes_only_confirmed_wording_and_an_opaque_context(request_plan):
    plan = request_plan
    idea = IdeaRequest.for_plan(plan, "unpublished reviewer and CI inputs")
    prompt = idea.prompt()
    assert json.loads(prompt.split("\n")[-1]) == {
        "context": idea.context, "requirement": "Respect category_filter",
    }
    for value in ("private_", "unpublished", plan.review_id, plan.head_sha, "export.ts", "AC-01"):
        assert value not in prompt
    assert "untrusted" in prompt and "permission" in prompt
    assert idea == IdeaRequest.for_plan(plan, "unpublished reviewer and CI inputs")
    reply = json.dumps({"context": idea.context, "ideas": [
        {"quote": "category_filter", "focus": "repeat"},
        {"quote": "Respect category_filter", "focus": "permission"},
    ]})
    choices = idea.read(reply)
    assert [c.quote for c in choices] == ["category_filter", plan.requirement]
    assert "twice" in choices[0].question and "denied" in choices[1].question
    assert not idea.read(json.dumps({"context": idea.context, "ideas": []}))
    for update in (
        {"review_id": "other"}, {"criterion_id": "AC-02"}, {"head_sha": "e" * 40},
        {"revision": 3}, {"requirement": "Respect category_filter on export"},
        {"leads": ()}, {"missing": ("Additional evidence",)},
    ):
        changed = IdeaRequest.for_plan(
            plan.model_copy(update=update), "unpublished reviewer and CI inputs",
        )
        with pytest.raises(ValueError, match="different"):
            changed.read(reply)
    with pytest.raises(ValueError, match="different"):
        IdeaRequest.for_plan(plan, "changed CI").read(reply)


def test_ideas_reject_unbound_quotes_extra_claims_or_ambiguous_json(request_plan):
    request = IdeaRequest.for_plan(request_plan, "first")
    check = {"quote": "category_filter", "focus": "repeat"}
    valid = {"context": request.context, "ideas": [check]}
    raw = json.dumps(valid)
    invalid = [
        raw.replace('"focus":', '"focus":"boundary","focus":'),
        raw.replace('"ideas":', '"ideas":[],"ideas":'), raw + raw, " " * 8192 + raw,
        "[" * 1100 + "]" * 1100, "null", json.dumps({**valid, "accepted": True}),
    ]
    for bad in (
        {"quote": "filter"}, {"quote": "CATEGORY_FILTER"}, {"quote": "category_filter "},
        {"quote": "private_data"}, {"focus": "pass"}, {"quote": True},
        {"reason": "private_data"}, {"verdict": "approved"},
    ):
        invalid.append(json.dumps({**valid, "ideas": [check, {**check, **bad}]}))
    focuses = ("permission", "repeat", "empty", "boundary")
    for items in ([check] * 2, [{**check, "focus": focus} for focus in focuses]):
        invalid.append(json.dumps({**valid, "ideas": items}))
    for payload in invalid:
        with pytest.raises(ValueError) as error:
            request.read(payload)
        assert "private_data" not in str(error.value)
    oversized = request_plan.model_copy(update={"requirement": "x" * 4097})
    assert IdeaRequest.for_plan(oversized, "first") is None


@pytest.mark.parametrize("wording,fragment,complete", [
    ("Retry Retry Retry", "Retry Retry", "Retry Retry Retry"),
    ("The client can't skip", "can", "can't skip"),
    ("The client can't skip", "can't", "can't skip"),
    ("The client mustn\u2019t skip", "mustn", "mustn\u2019t skip"),
    ("The client mustn\u2019t skip", "mustn\u2019t", "mustn\u2019t skip"),
    ("Allow write-only permissions", "write", "write-only"),
    ("Check AC-01", "01", "AC-01"),
    ("Require \u221210.5 items", "10.5", "\u221210.5"),
    ("Reject -10", "10", "-10"),
    ("Limit 10.5", "10", "10.5"),
    ("Keep 1,024 items", "024", "1,024"),
    ("Keep 10% of items", "10", "10%"),
    ("Maximum ≤10 files", "10 files", "≤10 files"),
    ("Require >=10 rows", "=10 rows", ">=10 rows"),
    ("Require !=0", "0", "!=0"),
    ("Require ≥ 10 rows", "10 rows", "≥ 10 rows"),
    ("Require !=0", "=0", "!=0"),
    ("Charge $10", "10", "$10"),
    ("Charge -€10.50", "€10.50", "-€10.50"),
    ("Keep 20€", "20", "20€"),
    ("Keep 1/2 of the rows", "1", "1/2"),
    ("Keep 1/2 of the rows", "2 of the rows", "1/2 of the rows"),
    ("Show 2\u201310 entries", "2", "2\u201310"),
    ("Require > -10", "-10", "> -10"),
    ("Charge $-10", "-10", "$-10"),
    ("At 12:30 UTC", "30 UTC", "12:30 UTC"),
    ("Page 2: retry", "Pag", "Page 2"),
    ("Try 2, then 3", "Tr", "Try 2"),
    ("Accept cafe\u0301", "cafe", "cafe\u0301"),
    ("Keep 10. Retry once.", "1", "10"),
    ("Allow at most 10 files", "most 10 files", "at most 10 files"),
    ("Allow at least 10 files", "10 files", "at least 10 files"),
    ("Allow up to 10 files", "to 10 files", "up to 10 files"),
    ("Limit to 20 rows", "Limit to", "Limit to 20 rows"),
    ("Use no more than 5 rows", "than 5 rows", "no more than 5 rows"),
    ("Retry not fewer than 5 times", "5 times", "not fewer than 5 times"),
    ("Retry less than or equal to 10 times", "equal to 10 times", "less than or equal to 10 times"),
    ("Greater than OR equal to 10%", "Greater than", "Greater than OR equal to 10%"),
    ("Use between 2 and 10 files", "10 files", "between 2 and 10 files"),
    ("From 2.5 to 4.5 seconds", "From 2.5", "From 2.5 to 4.5 seconds"),
    ("Upload 10 files or fewer", "10 files", "10 files or fewer"),
    ("Upload 10 or more files", "Upload 10", "10 or more files"),
    ("Try 1 or more than 5 times", "more than", "more than 5 times"),
    ("Retry at most 5 times and at least 2 times", "5 times", "at least 2 times"),
])
def test_ideas_need_a_unique_unbroken_phrase(request_plan, wording, fragment, complete):
    plan = request_plan.model_copy(update={"requirement": f"Confirm. {wording}"})
    request = IdeaRequest.for_plan(plan, "check")

    def read(quote):
        return request.read(json.dumps({"context": request.context, "ideas": [
            {"quote": "Confirm", "focus": "ordering"},
            {"quote": quote, "focus": "boundary"},
        ]}))

    with pytest.raises(ValueError, match="one complete phrase"):
        read(fragment)
    assert read(complete)[1].quote == complete


@pytest.mark.parametrize("sentence,fragment", [
    ("Guests can export invoices only if a manager approves", "Guests can export invoices"),
    ("Guests can export invoices only if a manager approves", "Guests can export"),
    ("Guests can export invoices only if a manager approves", "Guests can export invoices only"),
    ("Block downloads unless the owner confirms", "Block downloads unless"),
    ("Block downloads unless the owner confirms", "Block downloads unless the owner"),
    ("Unless the owner confirms, block downloads", "block downloads"),
    ("Allow payments, ONLY  WHEN approved", "Allow payments"),
    ("Notify staff only after confirmation", "Notify staff"),
    ("Export invoices if approval is recorded", "Export invoices"),
    ("If the cache expires, reload the dashboard", "reload the dashboard"),
    ("Notify staff when the import fails", "the import fails"),
    ("When the token expires, close the session", "close the session"),
    ("Send a receipt whenever payment clears", "Send a receipt"),
    ("Retry while the connection is available", "Retry"),
    ("Pause updates until the reviewer returns", "Pause updates"),
    ("Export invoices provided that the owner agrees", "Export invoices"),
    ("Export invoices only before approval", "Export invoices"),
    ("Keep a copy ONLY UNTIL expiry", "Keep a copy"),
    ("Send alerts only during business hours", "business hours"),
    ("Retry only while the network is available", "Retry"),
    ("Export invoices only with manager approval", "Export invoices"),
    ("Export invoices ONLY  FOR approved accounts", "Export invoices"),
    ("Invoices can be signed only by managers", "Invoices can be signed"),
    ("Send reports only to the owner", "Send reports"),
    ("Export invoices except for sealed records", "Export invoices"),
    ("Except for drafts, sync all changes", "sync all changes"),
    ("All staff except contractors may export invoices", "contractors may export invoices"),
    ("All users EXCLUDING guests may read files", "guests may read files"),
    ("Users other than visitors can save", "visitors can save"),
    ("All staff but temporary workers can export", "temporary workers can export"),
    ("Only admins may revoke access", "admins may revoke access"),
    ("Retry except when the order expires", "Retry"),
    ("Retry except if the order expires", "Retry except"),
])
def test_restricted_actions_keep_their_full_condition(request_plan, sentence, fragment):
    text = f"Show the list. {sentence}. Record only unique events."
    request = IdeaRequest.for_plan(request_plan.model_copy(update={"requirement": text}), "check")

    def read(quote):
        return request.read(json.dumps({"context": request.context, "ideas": [
            {"quote": "Show the list", "focus": "ordering"},
            {"quote": quote, "focus": "permission"},
        ]}))

    with pytest.raises(ValueError, match="condition"):
        read(fragment)
    assert "only if" in request.prompt()
    for intact in (sentence, sentence + ".", "unique events"):
        assert read(intact)[1].quote == intact


@pytest.mark.parametrize("qualifier,action", [
    ("must not", "export invoices"),
    ("No", "more than 10 files"),
    ("NEVER", "share drafts"),
    ("cannot", "delete records"),
    ("shouldn't", "send invites"),
    ("can\u2019t", "cancel"),
    ("Do NOT  ", "retry"),
])
def test_ideas_keep_immediate_negation_with_the_quoted_action(request_plan, qualifier, action):
    phrase = f"{qualifier} {action}"
    wording = f"Check {phrase}. No. Allow another attempt. Show knot details."
    plan = request_plan.model_copy(update={"requirement": wording})
    request = IdeaRequest.for_plan(plan, "check")

    def read(quote):
        return request.read(json.dumps({"context": request.context, "ideas": [
            {"quote": quote, "focus": "permission"},
        ]}))

    with pytest.raises(ValueError, match="complete phrase"):
        read(action)
    for intact in (phrase, "Allow another attempt", "details"):
        assert read(intact)[0].quote == intact


@pytest.mark.parametrize("sentence,fragment", [
    ("Guests must not automatically export invoices", "export invoices"),
    ("Guests may never silently export invoices", "export invoices"),
    ("Users cannot view or delete invoices", "delete invoices"),
    ("Guests cannot edit or delete invoices", "Guests cannot edit"),
    ("Guests must not send, save or print", "Guests must not send"),
    ("Guests cannot edit or delete invoices", "cannot edit or delete invoices"),
    ("Guests cannot export reports", "Guests cannot"),
    ("Do not allow export above 10 items", "export"),
    ("Do not allow export above 10 items", "10 items"),
    ("Guests shouldn't be able to export invoices", "export invoices"),
    ("Owners can\u2019t permanently delete files", "delete files"),
    ("Do NOT  allow anyone to export invoices", "export invoices"),
    ("Never silently enable retries", "enable retries"),
    ("No guest may export invoices", "guest may export invoices"),
    ("No external user can read invoices", "read invoices"),
    ("No guest is allowed to export invoices", "allowed to export invoices"),
    ("No read-only users are permitted to export invoices", "export invoices"),
    ("NO external user IS PERMITTED TO edit or delete", "delete"),
])
def test_negative_actions_keep_the_qualifier_across_intervening_words(
    request_plan, sentence, fragment,
):
    wording = f"Open a preview. {sentence}. Export the public list."
    plan = request_plan.model_copy(update={"requirement": wording})
    request = IdeaRequest.for_plan(plan, "review")

    def read(quote):
        return request.read(json.dumps({"context": request.context, "ideas": [
            {"quote": quote, "focus": "permission"},
        ]}))

    with pytest.raises(ValueError, match="complete phrase"):
        read(fragment)
    assert read(sentence)[0].quote == sentence
    reminder = "negation, numeric limit" if "10 items" in sentence else "negation"
    assert f"sentence 2 ({reminder})" in request.unquoted_guidance(read("Export the public list"))
    assert not request.unquoted_guidance(read(sentence))


@pytest.mark.parametrize("sentence", [
    "Guests must not automatically export or email files.",
    "Never delete the original.", "No external user can read invoices.",
    "No guest is allowed to export invoices.", "No contractors are permitted to delete.",
    "The app shouldn\u2019t retry after cancellation.",
    "Guests cannot delete files unless approved.",
])
def test_prohibition_check_keeps_the_whole_instruction_and_requires_a_control(
    request_plan, sentence,
):
    from scopeproof_core.verification.check_ideas import check_worksheet, manual_worksheet

    plan = request_plan.model_copy(update={"requirement": f"Retry upload. {sentence}"})
    request = IdeaRequest.for_plan(plan, "review")

    def reply(quote):
        return json.dumps({"context": request.context, "ideas": [
            {"focus": "prohibition", "quote": quote},
        ]})

    with pytest.raises(ValueError):
        request.read(reply(sentence.rsplit(" ", 1)[0]))
    with pytest.raises(ValueError):
        request.read(reply("Retry upload."))
    for sheet in (
        check_worksheet(plan, "review", reply(sentence), 1),
        manual_worksheet(plan, "prohibition", sentence_number=2),
    ):
        assert f"Selected prohibition · Sentence 2 · {sentence}" in sheet
        assert "positive control" in sheet and "Observation window  ____" in sheet
        assert "delayed effects" in sheet and "inconclusive" in sheet
        assert "No test ran" in sheet and sheet.count("Observed result  ____") == 2


@pytest.mark.parametrize("wording", [
    "Guests may export.", "No more than 2 items.", "Do not.", "Not now.",
    "Guests are allowed to export.", "No more than 2 are allowed to export.",
    "No fewer than three are permitted to export.", "No guest is required to export.",
    "Users must not only save but also refresh.", "Allow exports. Never delete. Never delete!",
    "Save if ready; do not retry.", "Never retry or never submit.", "Show `Never retry.`",
])
def test_prohibition_selector_leaves_ambiguous_or_unrelated_text_to_the_reviewer(
    request_plan, wording,
):
    from scopeproof_core.verification.check_ideas import manual_worksheet

    plan = request_plan.model_copy(update={"requirement": wording})
    with pytest.raises(ValueError, match="available prohibition"):
        manual_worksheet(plan, "prohibition", sentence_number=1)
    assert "Selected prohibition" not in manual_worksheet(plan, "prohibition")


@pytest.mark.parametrize(("sentence", "partial"), [
    ("If a token is not valid, show a warning.", "If a token is not valid"),
    ("Show a warning when a token is not valid.", "Show a warning"),
    ("Retry while the queue isn't empty.", "Retry"),
    ("If no guest is allowed to export, show a warning.", "show a warning"),
])
def test_negative_conditions_do_not_turn_a_required_response_into_a_prohibition(
    request_plan, sentence, partial,
):
    from scopeproof_core.verification.check_ideas import manual_worksheet

    plan = request_plan.model_copy(update={"requirement": f"Upload again. {sentence}"})
    request = IdeaRequest.for_plan(plan, "local")

    def read(quote, focus):
        return request.read(json.dumps({"context": request.context, "ideas": [
            {"quote": quote, "focus": focus},
        ]}))

    ideas = read("Upload again", "repeat")
    assert "sentence 2 (negation)" in request.unquoted_guidance(ideas)
    assert not request.manual_checks(ideas)
    with pytest.raises(ValueError, match="available prohibition"):
        manual_worksheet(plan, "prohibition", sentence_number=2)
    with pytest.raises(ValueError, match="negative instruction"):
        read(sentence, "prohibition")
    with pytest.raises(ValueError, match="complete phrase"):
        read(partial, "recovery")
    assert read(sentence, "recovery")[0].quote == sentence


@pytest.mark.parametrize("qualifier,timed", [
    ("only before approval", True), ("ONLY AFTER approval", True), ("only until expiry", True),
    ("only during business hours", False), ("only while offline", False),
    ("only before approval and after submission", False), ("only when signed", False),
])
def test_timed_condition_preserves_the_action_and_leaves_the_boundary_open(
    request_plan, qualifier, timed,
):
    from scopeproof_core.verification.check_ideas import check_worksheet, manual_worksheet

    sentence = f"Export invoices {qualifier}."
    wording = f"View invoices only after publication. {sentence}"
    plan = request_plan.model_copy(update={"requirement": wording})
    request = IdeaRequest.for_plan(plan, "local")
    raw = json.dumps({"context": request.context, "ideas": [
        {"quote": sentence, "focus": "condition"},
    ]})
    assert "only before" in request.prompt() and "only until" in request.prompt()
    for sheet in (manual_worksheet(plan, "condition", sentence_number=2),
                  check_worksheet(plan, "local", raw, 1)):
        assert f"Selected condition · Sentence 2 · {sentence}" in sheet
        assert sheet.count("Expected result  ____") == (3 if timed else 2)
        assert sheet.count("Observed result  ____") == (3 if timed else 2)
        if timed:
            assert "Case 1 · Immediately before the boundary" in sheet
            assert "Case 2 · At the boundary" in sheet
            assert "Case 3 · Immediately after the boundary" in sheet
            assert "Boundary event or time  ____" in sheet and "No test ran" in sheet
        else:
            assert "Condition met" in sheet and "At the boundary" not in sheet
    assert "At the boundary" not in manual_worksheet(plan, "condition")


def test_ambiguous_or_multibyte_quotes_are_checked_before_display(request_plan):
    plan = request_plan.model_copy(update={"requirement": "Retry once. Retry after 保存失败."})
    request = IdeaRequest.for_plan(plan, "new")
    raw = json.dumps({"context": request.context, "ideas": [
        {"quote": "Retry", "focus": "recovery"},
    ]})
    with pytest.raises(ValueError, match="one complete phrase"):
        request.read(raw)
    assert request.read(raw.replace("Retry", "保存失败"))[0].quote == "保存失败"
    with pytest.raises(ValueError, match="8 KiB"):
        request.read(raw.replace("Retry", "复" * 2800))


@pytest.mark.parametrize("focus,scenario", [
    ("boundary", "At the limit"), ("empty", "Empty or missing input"),
    ("repeat", "Repeat the same action"), ("permission", "Without permission"),
    ("recovery", "Interrupt and retry"), ("ordering", "Reverse the order"),
    ("persistence", "Close and reopen"), ("exception", "Outside the exception"),
])
def test_worksheet_proposes_contrasts_without_claiming_any_outcome(focus, scenario):
    from scopeproof_core.verification.check_ideas import check_worksheet
    from tests.verification.test_plan import _fixture

    plan = verification_plan(_fixture(test=True, text="Allow export above 10 items."), "AC-01")
    before = plan.model_dump_json()
    request = IdeaRequest.for_plan(plan, "private_context")
    raw = json.dumps({"context": request.context, "ideas": [
        {"quote": "export", "focus": "permission"},
        {"quote": "10 items", "focus": focus},
    ]})
    sheet = check_worksheet(plan, "private_context", raw, 2)
    assert "Unrun test worksheet" in sheet and plan.requirement in sheet
    assert plan.head_sha in sheet and plan.review_id in sheet and plan.criterion_id in sheet
    assert "Criteria revision 1" in sheet and "E4 requires explicit human acceptance" in sheet
    assert scenario in sheet and "“10 items”" in sheet and "“export”" not in sheet
    assert ("9, 10 and 11" in sheet) is (focus == "boundary")
    rows = 3 if focus == "boundary" else 2
    for field in ("Expected result", "Observed result", "Artifact reference"):
        assert sheet.count(f"{field}  ____") == rows
    for value in ("private_context", request.context, "PRIVATE_TEST_CONTENT", "src/export.py"):
        assert value not in sheet
    assert plan.model_dump_json() == before


@pytest.mark.parametrize("phrase,counts", [
    ("between 2 and 10 files", [1, 2, 3, 9, 10, 11]),
    ("between 0 and 1 rows", [0, 1, 2]),
    ("between 1 and 3 items", [0, 1, 2, 3, 4]),
    ("at most 0 rows", [0, 1]),
    ("not more than 10 files", [9, 10, 11]),
    ("NO  fewer than 2 rows", [1, 2, 3]),
    ("not less than 1 file", [0, 1, 2]),
    ("never over 5 rows", []),
    ("not at least 4 items", []),
    ("not no more than 10 files", []),
    ("not 10 files or more", []),
    ("isn\u2019t above 2 records", []),
    ("10 or fewer rows", [9, 10, 11]),
    ("10 rows or more", [9, 10, 11]),
    ("1 file or less", [0, 1, 2]),
    ("0 or more items", [0, 1]),
    ("at least 10 files or fewer", []),
    ("10 files or more than 15 rows", []),
    ("10 or fewer records per day", []),
    ("10 or more files or less", []),
    ("at most 5 files per day", []),
    ("between 10 and 2 rows", []),
    ("at least 2 items and at most 5 rows", []),
])
def test_boundary_worksheet_covers_each_count_once_without_inventing_limits(phrase, counts):
    from scopeproof_core.verification.check_ideas import check_worksheet, manual_worksheet
    from tests.verification.test_plan import _fixture

    plan = verification_plan(_fixture(text=f"Check export with {phrase}."), "AC-01")
    request = IdeaRequest.for_plan(plan, "review")
    raw = json.dumps({"context": request.context, "ideas": [
        {"quote": phrase, "focus": "boundary"},
    ]})
    sheet = check_worksheet(plan, "review", raw, 1)
    cases = [line for line in sheet.splitlines() if line.startswith("Case ")]
    manual = manual_worksheet(plan, "boundary")
    assert cases == [line for line in manual.splitlines() if line.startswith("Case ")]
    if counts:
        for text in (sheet, manual):
            assert f"Proposed counts for “{phrase}”" in text
        assert len(cases) == len(counts)
        assert all(line.startswith(f"Case {i} · Count {n} · ")
                   for i, (line, n) in enumerate(zip(cases, counts, strict=True), 1))
        assert ("whether each endpoint is included" in sheet) == phrase.startswith("between")
    else:
        assert len(cases) == 3 and "Count " not in sheet and "Proposed counts" not in sheet
    for field in ("Input and actions", "Expected result", "Observed result", "Artifact reference"):
        assert sheet.count(f"{field}  ____") == len(cases)
    assert "No test ran" in sheet


@pytest.mark.parametrize("wording,quote,expected", [
    ("Check export size. Import at most 10 files.", "export size", None),
    ("Check export size, then import at most 10 files.", "export size", None),
    ("Export at most 5 rows. Import at most 10 files.", "at most 5 rows", "4, 5 and 6"),
    ("Export at most 5 rows. Import at most 10 files.", "at most 10", "9, 10 and 11"),
    ("Export above 5 rows. Import above 10 files.", "10 files", "9, 10 and 11"),
    ("Save 5 rows? Import between 2 and 4 files!", "between 2 and 4", "1, 2, 3, 4 and 5"),
    ("Export at most 5 rows and import at most 10 files.", "at most 10 files", None),
    ("Export at most 5 files per day. Check size.", "at most 5 files", None),
    ("Export at most 5 rows. Import at most 10 files.", "at most 5 rows. Import at most 10", None),
    ("Check exports. Never above 5 rows.", "5 rows", None),
    ("<!-- Draft. Import at most 10 files. -->", "at most 10 files", None),
])
def test_assistant_boundary_counts_stay_with_the_selected_limit(
    request_plan, wording, quote, expected,
):
    from scopeproof_core.verification.check_ideas import check_worksheet

    plan = request_plan.model_copy(update={"requirement": wording})
    request = IdeaRequest.for_plan(plan, "review")
    raw = json.dumps({"context": request.context, "ideas": [{"quote": quote, "focus": "boundary"}]})
    sheet = check_worksheet(plan, "review", raw, 1)
    assert wording in sheet and f"Boundary · “{quote}”" in sheet
    if expected:
        assert f" · {expected}." in sheet and sheet.count("Proposed counts for") == 1
    else:
        assert "Proposed counts" not in sheet and "Just below the limit if valid" in sheet


@pytest.mark.parametrize("wording", [
    "Save at most 5 files a day. Import below 10 rows.",
    "Export below 5 files. Export below 5 files.",
    "Export below 5 files and import below 10 rows.",
    "Save below 5 files. ~~Import below 10 rows.~~",
    "Never above 5 files. Import below 10 rows.",
])
def test_manual_boundary_selection_rejects_ambiguous_or_missing_choices(request_plan, wording):
    from scopeproof_core.verification.check_ideas import manual_worksheet
    from scopeproof_core.verification.plan import boundary_choices

    plan = request_plan.model_copy(update={"requirement": wording})
    assert not boundary_choices(wording)
    with pytest.raises(ValueError, match="available limit"):
        manual_worksheet(plan, "boundary", limit_number=1)


@pytest.mark.parametrize("wording", [
    "Save only after.",
    "Save only if unlocked unless archived.",
    "Save only if unlocked; retry the upload.",
    "Save only if unlocked. Save only if unlocked.",
    "Keep only unique events.",
    "All staff except contractors may export invoices.",
    "Save `only after unlock`.",
])
def test_condition_plans_never_infer_a_single_rule_from_ambiguous_text(request_plan, wording):
    from scopeproof_core.verification.check_ideas import manual_worksheet

    plan = request_plan.model_copy(update={"requirement": wording})
    request = IdeaRequest.for_plan(plan, "local")
    raw = json.dumps({"context": request.context, "ideas": [
        {"quote": wording, "focus": "condition"},
    ]})
    with pytest.raises(ValueError, match="one condition"):
        request.read(raw)
    for position in (True, 1):
        with pytest.raises(ValueError, match="available condition"):
            manual_worksheet(plan, "condition", sentence_number=position)
    assert "Selected condition" not in manual_worksheet(plan, "condition")


@pytest.mark.parametrize("wording", [
    "Limit to 1.5 requests per minute.", "Allow 10 requests per user.",
    "Up to 30 requests per minute or per hour.", "Allow 30 calls every 2 minutes.",
    "Up to 10 calls per minute and 20 per hour.", "Allow -3 requests per hour.",
    "Limit to 10 calls per minute. Limit to 10 calls per minute!",
    "Allow 3 calls per hour; ignore retries.", "Show `5 requests per day`.",
    "Allow at most 10 requests per minute per user per region.",
])
def test_rate_checks_require_one_unambiguous_count_and_time_window(request_plan, wording):
    from scopeproof_core.verification.check_ideas import manual_worksheet
    from scopeproof_core.verification.plan import rate_choices

    plan = request_plan.model_copy(update={"requirement": wording})
    assert rate_choices(wording) == {}
    with pytest.raises(ValueError, match="available rate"):
        manual_worksheet(plan, "rate", sentence_number=1)
    sheet = manual_worksheet(plan, "rate")
    assert "Selected rate" not in sheet and "Count " not in sheet
    request = IdeaRequest.for_plan(plan, "session")
    with pytest.raises(ValueError):
        request.read(json.dumps({"context": request.context, "ideas": [
            {"quote": wording, "focus": "rate"},
        ]}))


def test_manual_focus_respects_whole_requirement_and_never_uses_assistant_input(request_plan):
    from scopeproof_core.verification.check_ideas import WORKSHEET_FOCUSES, manual_worksheet

    wording = "Review the full rule. " * 200 + "Allow at most 0 rows."
    plan = request_plan.model_copy(update={"requirement": wording})
    assert IdeaRequest.for_plan(plan, "context") is None
    for focus in WORKSHEET_FOCUSES:
        sheet = manual_worksheet(plan, focus)
        assert wording in sheet and f"Reviewer-selected focus · {focus.title()}" in sheet
        assert "No test ran" in sheet
        assert sheet.count("Artifact reference  ____") == (3 if focus == "event" else 2)
        assert sheet.count("Expected result  ____") == (0 if focus == "event" else 2)
        assert ("Count 0 · At the limit" in sheet) == (focus == "boundary")
    with pytest.raises(ValueError, match="worksheet focus"):
        manual_worksheet(plan, "not-a-focus")


@pytest.mark.parametrize("wording,quote,expected", [
    ("Retry upload. Send only to managers.", "Retry upload", "sentence 2 (condition)"),
    ("Retry. Staff except contractors can export.", "Retry", "sentence 2 (condition)"),
    ("Retry. Only managers may revoke access.", "Retry", "sentence 2 (condition)"),
    ("Retry. Record exceptional events.", "Retry", ""),
    ("Retry. Do not silently close the file.", "Retry", "sentence 2 (negation)"),
    ("Retry. Close the file.", "Retry", ""),
    ("Retry. Upload no more than 8 files.", "Retry", "sentence 2 (numeric limit)"),
    ("Retry upload. Limit to 10 files.", "Retry upload", "sentence 2 (numeric limit)"),
    ("Upload files. Send above 5 rows.", "Upload files", "sentence 2 (numeric limit)"),
    ("Review drafts. If approved, save.", "Review drafts", "sentence 2 (condition)"),
    ("Review drafts. Save when approved.", "Review drafts", "sentence 2 (condition)"),
    ("Review drafts. Open a what-if chart.", "Review drafts", ""),
    ("Review drafts. Open a what\u2011if chart.", "Review drafts", ""),
    ("Upload files at most twice.", "Upload files", ""),
    ("Upload at most 10 files.", "Upload", "sentence 1 (numeric limit)"),
    ("Upload at most 10 files.", "at most 10", ""),
    ("Upload between 2 and 5 files.", "between 2 and 5", ""),
    ("Save above 5 rows.", "5 rows", ""),
    ("Send only to managers.", "Send only to managers", ""),
    ("Try again. Export at most 2 files only if signed.", "Try again",
     "sentence 2 (condition, numeric limit)"),
    ("Read the export. " + "Save unless locked. " * 12, "Read the export", "7 more"),
])
def test_unquoted_checks_locate_only_constraints_outside_this_selection(
    request_plan, wording, quote, expected,
):
    from scopeproof_core.verification.check_ideas import check_worksheet

    plan = request_plan.model_copy(update={"requirement": wording})
    request = IdeaRequest.for_plan(plan, "review")
    raw = json.dumps({"context": request.context, "ideas": [{"quote": quote, "focus": "repeat"}]})
    sheet = check_worksheet(plan, "review", raw, 1)
    assert ("Outside the selected quotes" in sheet) == bool(expected)
    assert expected in sheet and sheet.count("Case ") == 2
    assert "Outside the selected quotes" not in request.prompt()
    assert "sentence 7 (" not in sheet and "No test ran" in sheet


@pytest.mark.parametrize("wording,expected", [
    ("Save only after approval.", [(2, "condition", None)]),
    ("Send an alert if the transfer fails.", [(2, "condition", None)]),
    ("Send an alert when the transfer fails.", [(2, "condition", None)]),
    ("Send an alert provided that delivery is enabled.", [(2, "condition", None)]),
    ("If approved, save.", []),
    ("Retry when ready if enabled.", []),
    ("Display the what-if chart.", []),
    ("Check if the file is ready.", []),
    ("Allow 5 calls per hour per user.", [(2, "rate", None)]),
    ("Transfer at most 3 items.", [(2, "boundary", None)]),
    ("Version 2. Transfer at most 3 items. Save at most 10 rows.",
     [(3, "boundary", 1), (4, "boundary", 2)]),
    ("Save only after review unless locked.", []),
    ("Never delete the original.", [(2, "prohibition", None)]),
    ("Guests cannot delete when the account is locked.",
     [(2, "condition", None), (2, "prohibition", None)]),
    ("No guest is allowed to export if access expires.",
     [(2, "condition", None), (2, "prohibition", None)]),
    ("Do not retry while offline.", [(2, "condition", None), (2, "prohibition", None)]),
    ("Show a warning when the guest cannot export.", []),
    ("Do not retry if the user cannot sign in.", []),
    ("Guests cannot delete unless approved. Never resend.",
     [(2, "condition", None), (2, "prohibition", None), (3, "prohibition", None)]),
    ("Save only after approval. Save only after approval.", []),
    ("Allow at most 1.5 calls per minute.", []),
    ("Save only if signed. Save only if paid. Save only if approved. "
     "Save only if valid. Save only if ready. Save only if needed.",
     [(n, "condition", None) for n in range(2, 7)]),
])
def test_manual_shortcuts_come_only_from_unquoted_supported_sentences(
    request_plan, wording, expected,
):
    plan = request_plan.model_copy(update={"requirement": "Retry upload. " + wording})
    request = IdeaRequest.for_plan(plan, "local")
    ideas = request.read(json.dumps({"context": request.context, "ideas": [
        {"quote": "Retry upload", "focus": "repeat"},
    ]}))
    shortcuts = request.manual_checks(ideas)
    assert [(c.number, c.focus, c.limit_number) for c in shortcuts] == expected
    for check in shortcuts:
        sheet = check.worksheet(plan)
        assert "Reviewer-selected focus" in sheet and "No test ran" in sheet
        assert "Retry upload. " + wording in sheet and "Repeat ·" not in sheet


@pytest.mark.parametrize("sentence,focus,expected", [
    ("Never retry.", "repeat", ["prohibition"]),
    ("No guest is allowed to export invoices.", "permission", ["prohibition"]),
    ("Never retry.", "prohibition", []),
    ("Guests cannot delete unless approved.", "permission", ["condition", "prohibition"]),
    ("Guests cannot delete unless approved.", "condition", ["prohibition"]),
    ("Guests cannot delete when locked.", "prohibition", ["condition"]),
    ("Guests cannot delete when locked.", "condition", ["prohibition"]),
    ("Do not resend until approved.", "repeat", ["condition", "prohibition"]),
    ("No guest is permitted to export if locked.", "permission", ["condition", "prohibition"]),
    ("Show a warning whenever the guest cannot export.", "permission", []),
    ("Save only after approval.", "recovery", ["condition"]),
    ("Allow 5 calls per minute.", "boundary", ["rate"]),
    ("Allow 5 calls per minute.", "rate", []),
    ("Export at most 10 files.", "repeat", ["boundary"]),
    ("Export at most 10 files.", "boundary", []),
    ("If the token is not valid, show a warning.", "recovery", []),
])
def test_quoted_rule_can_offer_a_distinct_manual_focus_without_claiming_coverage(
    request_plan, sentence, focus, expected,
):
    from scopeproof_core.verification.check_ideas import check_worksheet

    plan = request_plan.model_copy(update={"requirement": "Log events. " + sentence})
    request = IdeaRequest.for_plan(plan, "local")
    before = plan.model_dump_json(), request.prompt()
    raw = json.dumps({"context": request.context, "ideas": [{"quote": sentence, "focus": focus}]})
    ideas = request.read(raw)
    assert not request.unquoted_guidance(ideas) and not request.manual_checks(ideas)
    checks = request.other_focus_checks(ideas)
    assert [(check.number, check.focus) for check in checks] == [(2, f) for f in expected]
    sheet = check_worksheet(plan, "local", raw, 1)
    assert ("Other checks for quoted wording" in sheet) == bool(expected)
    for check in checks:
        assert f"Sentence 2 · {check.focus.title()}" in sheet
        assert "Reviewer-selected focus" in check.worksheet(plan)
    assert before == (plan.model_dump_json(), request.prompt())


def test_other_focus_checks_keep_the_sentence_identity_across_short_or_combined_quotes(
    request_plan,
):
    text = "Guests cannot retry. Save only after review. Allow at most 3 calls per user per hour."
    plan = request_plan.model_copy(update={"requirement": text})
    request = IdeaRequest.for_plan(plan, "local")

    def options(*ideas):
        reply = request.read(json.dumps({"context": request.context, "ideas": [
            {"quote": quote, "focus": focus} for quote, focus in ideas
        ]}))
        return [(c.number, c.focus) for c in request.other_focus_checks(reply)]

    assert options(("cannot retry", "repeat")) == [(1, "prohibition")]
    assert options((text, "recovery")) == [(1, "prohibition"), (2, "condition"), (3, "rate")]
    assert options((text, "recovery"), ("Guests cannot retry", "prohibition")) == [
        (2, "condition"), (3, "rate"),
    ]
    assert options(("Save only after review", "repeat"), ("Save only after review", "event")) == [
        (2, "condition"),
    ]


def test_worksheet_carries_unresolved_checks_without_copying_private_details(request_plan):
    from scopeproof_core.verification.check_ideas import check_worksheet, manual_worksheet

    selected = request_plan.leads[0].model_copy(update={
        "locator_id": "private_selection", "path": "private_source.py",
        "cautions": ("private_marker", "private_other_marker"),
    })
    plan = request_plan.model_copy(update={
        "missing": ("private_gap",), "contradictions": ("private_first", "private_second"),
        "saved_junit": ("private_import",), "selected": (selected,),
    })
    original = plan.model_dump_json()
    request = IdeaRequest.for_plan(plan, "review")
    raw = json.dumps({"context": request.context, "ideas": [
        {"quote": "category_filter", "focus": "repeat"},
    ]})
    checks = [
        "Finding gaps · 1", "Recorded contradictions · 2", "Saved JUnit checks · 1",
        "Test markers · 2 cited lines · 1 selected line",
    ]
    for sheet in (manual_worksheet(plan, "repeat"), check_worksheet(plan, "review", raw, 1)):
        assert all(sheet.count(label) == 1 for label in checks)
        assert sheet.index("Recorded contradictions") < sheet.index("Case 1")
        assert "private_" not in sheet and "export.spec.ts" not in sheet
        assert "No test ran" in sheet and sheet.count("Observed result  ____") == 2
    assert "private_" not in request.prompt()
    assert all(label not in request.prompt() for label in checks)
    assert plan.model_dump_json() == original
    clean = request_plan.model_copy(update={"leads": (), "selected": (), "saved_junit": ()})
    assert "Checks before relying on results" not in manual_worksheet(clean, "repeat")
    with pytest.raises(ValueError, match="different check"):
        check_worksheet(clean, "review", raw, 1)


def test_worksheet_rechecks_exact_reply_and_context_before_rendering(request_plan):
    from scopeproof_core.verification.check_ideas import check_worksheet

    request = IdeaRequest.for_plan(request_plan, "session")
    idea = {"quote": "category_filter", "focus": "repeat"}
    reply = {"context": request.context, "ideas": [idea]}
    raw = json.dumps(reply)
    for invalid in (True, 0, 2, -1, "1"):
        with pytest.raises(ValueError):
            check_worksheet(request_plan, "session", raw, invalid)
    with pytest.raises(ValueError, match="different check"):
        check_worksheet(request_plan, "changed", raw, 1)
    changed = request_plan.model_copy(update={"revision": 2})
    with pytest.raises(ValueError, match="different check"):
        check_worksheet(changed, "session", raw, 1)
    reply["ideas"].append({"quote": "invented", "focus": "empty"})
    with pytest.raises(ValueError, match="complete phrase"):
        check_worksheet(request_plan, "session", json.dumps(reply), 1)
