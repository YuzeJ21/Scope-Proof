"""Export an offline R-003 review into an owner-only temporary directory."""

from __future__ import annotations

import argparse
import sys
from base64 import b64encode
from collections import Counter
from collections.abc import Sequence
from hashlib import sha256
from html import escape
from itertools import groupby
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

from scopeproof_core.evals.r002_models import canonical_sha256
from scopeproof_core.storage.atomic_files import atomic_create_text
from scripts.prepare_r003_cohort import _private_output
from scripts.prepare_r003_labels import R003CandidateLabel
from scripts.r003_review_inputs import R003ReviewInputs, load_review_inputs
from scripts.review_r003_criteria import _R003

_REASONS = {
    "insufficient_context": "Needs context",
    "direct_static_candidate": "Direct support",
    "supporting_static_candidate": "Supporting line",
    "test_intent_candidate": "Test intent",
    "test_support_context": "Test support only",
    "unrelated_candidate": "Unrelated",
}


def _row(label: R003CandidateLabel, text: str) -> str:
    line = label.line
    return (
        f'<div class="row" data-reason="{label.reason}" data-line="{line.new_line_number}" '
        f'data-relevant="{int(label.relevant)}">'
        f'<a href="{escape(line.permalink)}" target="_blank" rel="noopener noreferrer" '
        f'title="Open this line on GitHub">L{line.new_line_number}</a>'
        f'<code class="source">{escape(text)}</code>'
        f'<span title="{label.reason}">{_REASONS[label.reason]}</span></div>'
    )


def _cases(review: R003ReviewInputs) -> str:
    parts = []
    pairs = zip(review.proposal.labels, review.sources, strict=True)
    groups = groupby(pairs, key=lambda pair: pair[0].case_id)
    for case, (case_id, rows) in zip(review.criteria.cases, groups, strict=True):
        if case_id != case.case_id:
            raise ValueError("The review cases are out of order")
        gaps = [
            f'<span class="gap">{escape(gap.evidence_type.value)}</span>'
            for gap in review.proposal.expected_gaps if gap.case_id == case_id
        ]
        parts.append(
            f'<article id="{case_id}"><header><div class="meta">{case_id} · '
            f'{case.criterion_id} · Confirmed criterion · {case.required_evidence_level}</div>'
            f'<h2>{escape(case.text)}</h2><div class="span">{escape(case.source_span)}</div>'
        )
        if gaps:
            parts.append('<p>No line proposed as relevant for ' + " ".join(gaps) + '</p>')
        parts.append('</header>')
        for path, file_rows in groupby(rows, key=lambda pair: pair[0].line.path):
            entries = tuple(file_rows)
            first = entries[0][0]
            line = first.line
            repository = urlsplit(line.permalink).path.split("/blob/")[0].lstrip("/")
            role = first.evidence_type.value if first.evidence_type else "test support only"
            parts.append(
                f'<section><h3><span>{escape(repository)} @ {line.head_sha[:10]}</span> '
                f'<code>{escape(path)}</code><b>{escape(role)}</b></h3>'
            )
            parts.extend(_row(label, text) for label, text in entries)
            parts.append('</section>')
        parts.append('</article>')
    return "".join(parts)


def _block_hash(template: str, tag: str) -> str:
    # Hash the static block before substituting any source or criterion text.
    block = template.split(f"<{tag}>")[1].split(f"</{tag}>")[0]
    return b64encode(sha256(block.encode()).digest()).decode()


def render_review(inputs: R003ReviewInputs) -> str:
    review = R003ReviewInputs.model_validate(inputs.model_dump())
    template = Path(__file__).with_name("r003_label_review.html").read_text(encoding="utf-8")
    labels = review.proposal.labels
    relevant = sum(label.relevant for label in labels)
    counts = Counter(label.reason for label in labels)
    filters = {"all": "All lines", "relevant": "Relevant", **_REASONS}
    counts.update(all=len(labels), relevant=relevant)
    return Template(template).substitute(
        css_hash=_block_hash(template, "style"),
        js_hash=_block_hash(template, "script"),
        digest=canonical_sha256(review.proposal),
        case_count=len(review.criteria.cases),
        line_count=f"{len(labels):,}",
        relevant=f"{relevant:,}",
        gaps=len(review.proposal.expected_gaps),
        filters="".join(
            f'<option value="{key}">{title} ({counts[key]:,})</option>'
            for key, title in filters.items() if counts[key]
        ),
        options="".join(f'<option>{case.case_id}</option>' for case in review.criteria.cases),
        cases=_cases(review),
    )


class _ReviewParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "Invalid private review arguments. Use --help for supported options.\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _ReviewParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--manifest", type=Path, default=_R003 / "source-manifest.json")
    parser.add_argument("--proposal", type=Path, default=_R003 / "criteria-proposal.json")
    for flag in (
        "criteria-receipt", "private-statements", "parquet", "projection", "head-index",
        "head-root", "verified-evidence", "labels", "output",
    ):
        parser.add_argument("--" + flag, type=Path, required=True)
    paths = vars(parser.parse_args(argv))
    try:
        output = _private_output(paths.pop("output"))
        if output.suffix != ".html" or output.is_symlink() or output.exists():
            raise ValueError("invalid output")
    except (OSError, ValueError):
        print("Use a new .html file in an owner-only temporary directory.", file=sys.stderr)
        return 2
    try:
        review = load_review_inputs(**paths)
        atomic_create_text(output, render_review(review))
    except (OSError, ValueError):
        print("Could not verify the review inputs or write the private file.", file=sys.stderr)
        return 2
    print(f"Exported {len(review.sources)} verified lines. Owner label review remains pending.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
