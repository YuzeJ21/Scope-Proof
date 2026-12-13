from __future__ import annotations

import pytest

from scripts.prepare_exact_path_followup import declared_path


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("Read the example in `src/format.py`.", ("src/format.py", 1)),
        ("Intro\nSee `config/lint.toml`. Use `config/lint.toml`.", ("config/lint.toml", 2)),
        ("Likely `src/first.py` or `src/second.py`.", None),
        ("See `https://example.test/src/main.py`, `../src/main.py`, and `/a/b.py`.", None),
        ("    Paste `src/main.py`", None),
        ("\n~~~python\n`src/not-prose.py`\n~~~\nSee `src/main.py`.", ("src/main.py", 5)),
        ("See ``src/not-a-single-span.py`` and the file src/not-marked.py.", None),
        ("<!--\n`src/comment.py`\n-->\nSee `src/main.py`.", ("src/main.py", 4)),
        ("Escaped \\`src/not-an-inline-span.py`.", None),
        ("See ``inline `src/main.py` code``.", None),
        ("See ``inline `src/no.py` code`` or `src/yes.py`.", ("src/yes.py", 1)),
        ("See `src/<!--comment-->main.py`.", None),
        ("See `<!--` and `src/main.py`.", ("src/main.py", 1)),
        ("~~~\n<!--\n~~~\nSee `src/main.py`.", ("src/main.py", 4)),
        ("    <!--\nSee `src/main.py`.", ("src/main.py", 2)),
        ("<!--\n```\n--> See `src/main.py`.", ("src/main.py", 3)),
        (r"Escaped \`src/not-prose.py\` and `src/main.py`.", ("src/main.py", 1)),
    ],
)
def test_declared_path_uses_one_unambiguous_literal(statement, expected):
    assert declared_path(statement) == expected


@pytest.mark.parametrize(
    ("start", "end"),
    [("<!--", "-->"), ("~~~", "~~~"), ("See ``example", "ends here``.")],
)
def test_source_range_retains_markup_context_and_original_line_numbers(start, end):
    statement = f"{start}\r\n`src/hidden.py`\r\n{end}\r\nCheck `src/main.py`."
    assert declared_path(statement, line_range=(2, 2)) is None
    assert declared_path(statement, line_range=(2, 4)) == ("src/main.py", 4)
