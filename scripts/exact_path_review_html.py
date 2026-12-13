"""Render the private, statement-only exact-path criteria review without active content."""

from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from html import escape

from scopeproof_core.evals.r002_models import canonical_sha256
from scripts.review_exact_path_criteria import ExactPathReview

_ROLES = {
    "example": "Example",
    "suggested_test": "Suggested test location",
    "reproduction_dependency": "Dependency for reproduction",
    "implementation_hint": "Implementation hint",
}

_STYLE = """
* { box-sizing:border-box }
body { margin:0; background:#f3f6f8; color:#142d3d; font:15px/1.5 system-ui,sans-serif }
main,header { max-width:1050px; margin:auto; padding:20px; overflow-wrap:anywhere }
.band { background:#122d3f; color:#fff }
header { display:flex; flex-wrap:wrap; align-items:center; gap:12px; font-weight:650 }
header span { color:#b2ddd9 }
header b { margin-left:auto; padding:4px 12px; border-radius:20px; font-size:13px }
h1,h2,p { margin:0 }
h1 { font-size:clamp(26px,4vw,38px); letter-spacing:-.04em }
h2 { font-size:18px; margin:6px 0 }
aside,article,footer { border:1px solid #cbd9e1; border-radius:10px; margin:18px 0;
  background:white }
aside,footer,.brief { padding:16px 20px }
aside,header b { color:#66420b; background:#fff2d3; border-color:#e4c68a }
aside p,footer p { margin-top:6px }
.label { color:#086760; font-weight:700 }
.label,.ref,.omitted,footer { font-size:13px }
.ref,.omitted { color:#465d6c }
code { font:13px/1.5 ui-monospace,Menlo,monospace; overflow-wrap:anywhere }
.role { margin:10px 0 4px; padding-top:10px; border-top:1px solid #dbe5ea }
.role code { display:block; margin:4px 0; font-weight:600 }
.lines { background:#f7fafb; padding:10px 0; border-radius:0 0 10px 10px }
.line { display:grid; grid-template-columns:60px 1fr; gap:12px; padding:1px 14px 1px 0 }
.line span { text-align:right; color:#496477; font:12px/1.7 ui-monospace,monospace }
.source { white-space:pre-wrap; tab-size:4; unicode-bidi:isolate; min-width:0 }
.path { background:#daf2eb; border-left:4px solid #087467; grid-template-columns:56px 1fr }
.path span { color:#00554b; font-weight:bold }
.omitted { margin:4px 0 4px 72px; font-style:italic }
footer code { display:block; user-select:all }
@media (max-width:600px) {
  main,header,aside,footer,.brief { padding:12px }
  header b { margin-left:0 }
}
@media print {
  body { background:white; font-size:10pt }
  header { color:#142d3d }
  header span { color:#086760 }
  main,header { padding:0 }
  article,aside,footer,.line { break-inside:avoid }
  .brief { break-after:avoid }
  code { font-size:9pt }
}
"""


def _excerpt(statement: str, requirement: str, path: str) -> str:
    lines = statement.splitlines()

    def bounds(span: str) -> range:
        first, last = map(int, span.removeprefix("problem_statement:L").split("-L"))
        if last > len(lines):
            raise ValueError("A cited line exceeds its statement")
        return range(first, last + 1)

    def omitted(first: int, last: int) -> str:
        span = f"L{first}" if first == last else f"L{first}-L{last}"
        return f'<p class="omitted">{span} omitted</p>'

    criterion_lines, path_lines = bounds(requirement), bounds(path)
    parts = []
    previous = 0
    for number, text in enumerate(lines, 1):
        if number not in criterion_lines and number not in path_lines:
            continue
        if number > previous + 1:
            parts.append(omitted(previous + 1, number - 1))
        kind = "line path" if number in path_lines else "line"
        parts.append(
            f'<div class="{kind}" data-line="{number}"><span>L{number}</span>'
            f'<code class="source">{escape(text)}</code></div>'
        )
        previous = number
    if previous < len(lines):
        parts.append(omitted(previous + 1, len(lines)))
    return "".join(parts)


def render_review(review: ExactPathReview) -> str:
    review = ExactPathReview.model_validate(review.model_dump())
    proposal = review.proposal
    digest = canonical_sha256(proposal)
    css_hash = b64encode(sha256(_STYLE.encode()).digest()).decode()
    choice = escape(proposal.roc_initial_threshold)
    cards = []
    pairs = zip(proposal.cases, review.statements, strict=True)
    for number, (item, statement) in enumerate(pairs, 1):
        source = item.source
        cards.append(f"""
<article>
<div class="brief">
<div class="label">Case {number:02d} · {escape(source.instance_id)} ·
{escape(item.criterion_id)}</div>
<h2>{escape(item.text)}</h2>
<p class="ref">Criterion · {escape(item.source_span)}</p>
<div class="role">{_ROLES[item.path_role]}<code>{escape(source.declared_path)}</code></div>
<p class="ref">Highlighted path · {escape(source.declared_path_span)}</p>
</div>
<div class="lines">{_excerpt(statement, item.source_span, source.declared_path_span)}</div>
</article>""")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none';
form-action 'none'; style-src 'sha256-{css_hash}'">
<title>Exact-path criteria · ScopeProof</title>
<style>{_STYLE}</style>
</head>
<body>
<div class="band"><header>ScopeProof <span>Private review</span>
<b>Pending owner review</b></header></div>
<main>
<h1>Review the four proposed criteria</h1>
<p>Four issues across three repositories met the selection rule, short of the target of 12.
Compare each requirement with the cited issue lines. The highlighted paths still need to be
checked against the changed files. No repository code or tests were run.</p>
<aside><strong>Case 02 · Should the initial ROC threshold be at most 1?</strong>
<p>Proposed choice · <b>{choice}</b> the initial (0, 0) threshold.
The example uses OR. A threshold of 1.2 passes because 1.2 ≥ 0, even though it exceeds 1.</p>
</aside>
{"".join(cards)}
<footer>
<strong>Owner decision</strong>
<p>To confirm all four criteria, give the proposal digest below and state that you
want to {choice} the initial ROC threshold. For a different choice or any other change,
specify the case number and revised wording. Each revision requires fresh review.</p>
<p>Keep this file private. It records no decisions. Labels and scoring remain pending.</p>
<p>Proposal SHA-256<code>{digest}</code></p>
<p>Preselection SHA-256<code>{escape(proposal.preselection_sha256)}</code></p>
</footer>
</main>
</body>
</html>
"""
