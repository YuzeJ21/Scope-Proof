"""The offline review must stay local, complete, and separate from scoring."""

import re
import stat
from base64 import b64encode
from hashlib import sha256
from html import escape

import pytest

from scopeproof_core.evals.r002_models import canonical_sha256
from scripts import export_r003_label_review as export
from scripts.r003_review_inputs import load_review_inputs
from tests.evals.test_r003_criteria_review import review_inputs as review_inputs
from tests.evals.test_r003_review_inputs import pending as pending


def _args(paths, output):
    flags = [
        arg for name, path in paths.items() for arg in ("--" + name.replace("_", "-"), str(path))
    ]
    return [*flags, "--output", str(output)]


def test_bad_arguments_do_not_echo_private_values(pending, tmp_path, capsys):
    args = [*_args(pending, tmp_path / "review.html"), "--unknown", "private-value"]
    with pytest.raises(SystemExit) as raised:
        export.main(args)
    assert raised.value.code == 2
    assert "private-value" not in capsys.readouterr().err
    assert not (tmp_path / "review.html").exists()


def test_export_binds_all_criteria_lines_and_gaps_and_is_repeatable(pending, tmp_path):
    review = load_review_inputs(**pending)
    first = tmp_path / "first.html"
    second = tmp_path / "second.html"
    assert export.main(_args(pending, first)) == export.main(_args(pending, second)) == 0
    assert stat.S_IMODE(first.stat().st_mode) == 0o600
    assert first.read_bytes() == second.read_bytes()
    html = first.read_text()
    assert "Pending owner review" in html and "No tests were run" in html
    assert canonical_sha256(review.proposal) in html
    assert "Constructed fixture" not in html and str(tmp_path) not in html
    assert html.count('class="gap"') == len(review.proposal.expected_gaps)
    for case in review.criteria.cases:
        assert escape(case.text) in html and case.source_span in html
    assert re.findall(r'href="([^"]+)"', html) == [
        escape(item.line.permalink) for item in review.proposal.labels
    ]
    assert re.findall(r'<code class="source">(.*?)</code>', html) == [
        escape(text) for text in review.sources
    ]
    assert "<fixture>" not in html
    assert 'rel="noopener noreferrer"' in html
    assert "default-src 'none'" in html and "unsafe-inline" not in html
    for tag in ("style", "script"):
        (block,) = re.findall(f"<{tag}>(.*?)</{tag}>", html, re.DOTALL)
        digest = b64encode(sha256(block.encode()).digest()).decode()
        assert f"{tag}-src 'sha256-{digest}'" in html
    assert not list(tmp_path.glob("*confirmation*"))


def test_export_escapes_hostile_text_and_rejects_changed_source(pending):
    review = load_review_inputs(**pending)
    payload = '</script><img src=x onerror="alert(1)">'
    first, *rest = review.proposal.labels
    line = first.line.model_copy(
        update={"normalized_line_sha256": sha256(payload.encode()).hexdigest()}
    )
    changed = first.model_copy(update={"line": line, "reason": "insufficient_context"})
    proposal = review.proposal.model_copy(update={"labels": (changed, *rest)})
    hostile = review.model_copy(
        update={"proposal": proposal, "sources": (payload, *review.sources[1:])}
    )
    html = export.render_review(hostile)
    assert payload not in html and escape(payload) in html
    assert 'data-reason="insufficient_context"' in html
    assert html.count("</script>") == 1
    for sources in (review.sources, review.sources[:-1], (*review.sources, "")):
        with pytest.raises(ValueError):
            export.render_review(hostile.model_copy(update={"sources": sources}))


@pytest.mark.parametrize("reason", ["public", "suffix", "exists", "link", "drift"])
def test_export_refuses_unsafe_output_or_changed_evidence(pending, tmp_path, capsys, reason):
    folder = tmp_path / "output"
    folder.mkdir(mode=0o700)
    dest = folder / ("review.txt" if reason == "suffix" else "review.html")
    target = tmp_path / "absent"
    if reason == "public":
        folder.chmod(0o755)
    elif reason == "exists":
        dest.write_text("preserve")
    elif reason == "link":
        dest.symlink_to(target)
    elif reason == "drift":
        pending["labels"].write_text('{"unexpected": "sensitive source"}')
    assert export.main(_args(pending, dest)) == 2
    message = capsys.readouterr().err
    assert message and "sensitive source" not in message and str(tmp_path) not in message
    assert not target.exists()
    if reason == "exists":
        assert dest.read_text() == "preserve"
    elif reason == "link":
        assert dest.is_symlink()
    else:
        assert not dest.exists()
