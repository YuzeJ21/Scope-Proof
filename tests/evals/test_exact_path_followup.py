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
    ],
)
def test_declared_path_uses_one_unambiguous_literal(statement, expected):
    assert declared_path(statement) == expected
