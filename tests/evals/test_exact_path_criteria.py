"""A criteria decision must bind the complete, statement-only exact-path draft."""

from hashlib import sha256
from html import escape

import pytest

from scopeproof_core.evals.r002_models import canonical_json_bytes, canonical_sha256
from scripts import review_exact_path_criteria as review
from scripts.prepare_exact_path_followup import select_statements
from tests.evals.test_exact_path_followup import statement_inputs as statement_inputs
from tests.evals.test_r003_cohort import holdout_inputs as holdout_inputs


@pytest.fixture
def draft(statement_inputs, tmp_path, monkeypatch):
    parquet, manifest, _ = statement_inputs
    selection, _ = select_statements(parquet, manifest=manifest)
    pin = canonical_sha256(selection)
    monkeypatch.setattr(review, "_SELECTION_SHA256", pin)
    cases = tuple(
        review.ExactPathCriterion(
            source=source, text=f"Return the value for fixture {index} with <tags> & quotes.",
            source_span="problem_statement:L1-L1", path_role=role,
        )
        for index, (source, role) in enumerate(zip(selection.selected, (
            "example", "suggested_test", "reproduction_dependency", "implementation_hint",
        ), strict=True))
    )
    monkeypatch.setattr(review, "_ROC_TEXT_SHA256", {
        "include": sha256(cases[1].text.encode()).hexdigest(),
        "exclude": sha256(b"Exclude the initial threshold.").hexdigest(),
    })
    proposal = review.ExactPathProposal(
        preselection_sha256=pin, cases=cases, roc_initial_threshold="include",
    )
    path = tmp_path / "draft.json"
    path.write_bytes(canonical_json_bytes(proposal))
    args = ["--parquet", str(parquet), "--manifest", str(manifest), "--proposal", str(path)]
    return args, path, proposal


def _record(proposal, destination):
    return [
        "record", "--receipt", str(destination), "--confirmed-by", "Constructed owner",
        "--confirmed-proposal-sha256", canonical_sha256(proposal),
        "--roc-initial-threshold", proposal.roc_initial_threshold,
    ]


def test_repeatable_review_quotes_both_spans_and_never_records_authority(draft, tmp_path, capsys):
    args, path, proposal = draft
    before = set(tmp_path.iterdir())
    assert review.main([*args, "audit"]) == 0
    assert canonical_sha256(proposal) in capsys.readouterr().out
    assert set(tmp_path.iterdir()) == before
    first, second = tmp_path / "first.html", tmp_path / "second.html"
    for output in (first, second):
        assert review.main([*args, "export", "--output", str(output)]) == 0
    assert set(tmp_path.iterdir()) == before | {first, second}
    assert path.read_bytes() == canonical_json_bytes(proposal)
    assert first.read_bytes() == second.read_bytes()
    assert first.stat().st_mode & 0o077 == 0
    doc = first.read_text()
    assert "Pending owner review" in doc and "1.2" in doc
    assert canonical_sha256(proposal) in doc and proposal.preselection_sha256 in doc
    assert doc.count("<article") == 4
    for item in proposal.cases:
        assert escape(item.text) in doc
        assert f"Constructed statement for {item.source.instance_id}." in doc
        assert item.source_span in doc and item.source.declared_path_span in doc
    assert doc.count('class="line path"') == 4
    assert "default-src 'none'" in doc
    for marker in ("<script", "<tags>", " href=", " src=", "CANARY", str(tmp_path)):
        assert marker not in doc


def test_confirmation_requires_the_exact_draft_and_a_separate_threshold_choice(draft, tmp_path):
    args, path, proposal = draft
    dest = tmp_path / "approval.json"
    record = _record(proposal, dest)
    with pytest.raises(SystemExit):
        review.main(args + record[:-2])
    for index, replacement in ((-1, "exclude"), (-3, "0" * 64), (-5, " ")):
        invalid = record.copy()
        invalid[index] = replacement
        assert review.main(args + invalid) == 2
        assert not dest.exists()
    assert review.main(args + record) == 0
    raw = dest.read_bytes()
    receipt = review.ExactPathConfirmation.model_validate_json(raw)
    assert receipt.scope == "exact_path_criteria_only"
    assert not receipt.benchmark_owner_confirmed_labels and not receipt.source_owner_confirmed
    assert receipt.criteria_proposal_sha256 == canonical_sha256(proposal)
    assert receipt.preselection_sha256 == proposal.preselection_sha256
    assert receipt.roc_initial_threshold == "include"
    assert review.main(args + record) == 2 and dest.read_bytes() == raw
    check = [*args, "check-receipt", "--receipt", str(dest)]
    assert review.main(check) == 0
    first = proposal.cases[0].model_copy(update={"text": "A revised requirement."})
    revised = proposal.model_copy(update={"cases": (first, *proposal.cases[1:])})
    path.write_bytes(canonical_json_bytes(revised))
    assert review.main(check) == 2
    path.write_bytes(canonical_json_bytes(proposal))
    for field, value in (
        ("scope", "criteria_only"), ("roc_initial_threshold", "exclude"),
        ("preselection_sha256", "0" * 64), ("benchmark_owner_confirmed_labels", True),
    ):
        dest.write_bytes(canonical_json_bytes(receipt.model_copy(update={field: value})))
        assert review.main(check) == 2


def test_roc_choice_cannot_contradict_the_criterion_even_after_rehashing(draft, tmp_path):
    args, path, proposal = draft
    receipt = tmp_path / "receipt.json"
    flipped = proposal.model_copy(update={"roc_initial_threshold": "exclude"})
    path.write_bytes(canonical_json_bytes(flipped))
    assert review.main(args + _record(flipped, receipt)) == 2
    assert not receipt.exists()
    cases = list(flipped.cases)
    cases[1] = cases[1].model_copy(update={"text": "Exclude the initial threshold."})
    revised = flipped.model_copy(update={"cases": tuple(cases)})
    path.write_bytes(canonical_json_bytes(revised))
    assert review.main(args + _record(proposal, receipt)) == 2
    assert not receipt.exists()
    assert review.main(args + _record(revised, receipt)) == 0
    assert review.main([*args, "check-receipt", "--receipt", str(receipt)]) == 0


@pytest.mark.parametrize("extra", [
    ["--roc-initial-threshold", "exclude"], ["--confirmed-by", "Another owner"],
    ["--confirmed-proposal-sha256", "a" * 64], ["--receipt", "unused.json"],
])
def test_ambiguous_record_arguments_fail_before_writing(draft, tmp_path, extra):
    args, _, proposal = draft
    target = tmp_path / "receipt.json"
    record = _record(proposal, target)
    with pytest.raises(SystemExit):
        review.main([*args, "record", *extra, *record[1:]])
    assert not target.exists()


@pytest.mark.parametrize("change", [
    "order", "omission", "duplicate", "span", "role", "path", "path_span", "statement",
    "selection", "different_pin", "noncanonical",
])
def test_changed_or_missing_bindings_prevent_export_or_confirmation(
    draft, tmp_path, monkeypatch, change,
):
    args, path, proposal = draft
    first, *others = proposal.cases
    if change in ("path", "path_span", "statement"):
        field, value = {
            "path": ("declared_path", "some/other.py"),
            "path_span": ("declared_path_span", "problem_statement:L1-L1"),
            "statement": ("problem_statement_sha256", "0" * 64),
        }[change]
        source = first.source.model_copy(update={field: value})
        first = first.model_copy(update={"source": source})
    elif change == "span":
        first = first.model_copy(update={"source_span": "problem_statement:L1-L8"})
    elif change == "role":
        first = first.model_copy(update={"path_role": "implementation_hint"})
    elif change == "selection":
        proposal = proposal.model_copy(update={"preselection_sha256": "a" * 64})
    elif change == "different_pin":
        monkeypatch.setattr(review, "_SELECTION_SHA256", "a" * 64)
    elif change == "order":
        first, others[0] = others[0], first
    elif change == "omission":
        others.pop()
    elif change == "duplicate":
        others[0] = others[0].model_copy(update={"source": first.source})
    proposal = proposal.model_copy(update={"cases": (first, *others)})
    path.write_bytes(canonical_json_bytes(proposal) + (b" " if change == "noncanonical" else b""))
    out = tmp_path / "invalid.html"
    receipt = tmp_path / "invalid.json"
    assert review.main([*args, "export", "--output", str(out)]) == 2
    assert review.main(args + _record(proposal, receipt)) == 2
    assert not out.exists() and not receipt.exists()


def test_review_revalidates_raw_text_and_omits_uncited_lines(draft, statement_inputs, monkeypatch):
    from scripts.exact_path_review_html import render_review

    _, path, _ = draft
    parquet, manifest, _ = statement_inputs
    loaded = review.load_review(parquet=parquet, manifest=manifest, proposal=path)
    with pytest.raises(ValueError):
        render_review(loaded.model_copy(update={"statements": tuple(reversed(loaded.statements))}))
    first = loaded.proposal.cases[0]
    payload = '</code><img src=x onerror="alert(1)">'
    statement = "First line\r\nHidden text\r\nSee `src/example.py`" + payload
    source = first.source.model_copy(update={
        "problem_statement_sha256": sha256(statement.encode()).hexdigest(),
        "declared_path_span": "problem_statement:L3-L3",
    })
    selection = loaded.selection.model_copy(update={
        "selected": (source, *loaded.selection.selected[1:]),
    })
    pin = canonical_sha256(selection)
    monkeypatch.setattr(review, "_SELECTION_SHA256", pin)
    amended = loaded.proposal.model_copy(update={
        "preselection_sha256": pin,
        "cases": (first.model_copy(update={"source": source}), *loaded.proposal.cases[1:]),
    })
    combined = loaded.model_copy(update={
        "selection": selection, "proposal": amended,
        "statements": (statement, *loaded.statements[1:]),
    })
    doc = render_review(combined)
    assert "Hidden text" not in doc and "First line" in doc and 'class="omitted"' in doc
    assert "<img" not in doc and escape(payload) in doc


def test_private_exports_do_not_replace_files_or_leak_input_values(draft, tmp_path, capsys):
    args, path, _ = draft
    folder = tmp_path / "shared"
    folder.mkdir()
    folder.chmod(0o755)
    existing = tmp_path / "existing.html"
    existing.write_text("preserve")
    linked = tmp_path / "link.html"
    linked.symlink_to(tmp_path / "absent")
    for target in (existing, linked, folder / "shared.html", tmp_path / "other.txt"):
        assert review.main([*args, "export", "--output", str(target)]) == 2
    assert existing.read_text() == "preserve" and linked.is_symlink() and not linked.exists()
    path.write_text('{"unexpected": "private-canary"}')
    assert review.main([*args, "audit"]) == 2
    with pytest.raises(SystemExit):
        review.main([*args, "audit", "--unknown", "private-canary"])
    message = capsys.readouterr().err
    assert message and "private-canary" not in message and str(tmp_path) not in message
