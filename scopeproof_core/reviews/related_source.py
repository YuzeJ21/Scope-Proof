"""Read-only navigation for gaps in automatic retrieval. Never produces EvidenceItems."""

from __future__ import annotations

import ast
import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
from itertools import groupby
from pathlib import PurePosixPath

from scopeproof_core.provenance import candidate_permalink_matches
from scopeproof_core.retrieval.engine import (
    _line_terms,
    _support_path,
    classify_changed_path_evidence_type,
)
from scopeproof_core.reviews.selected_references import (
    MAX_REFERENCE_PAGE_LINES,
    _eligible_reference_lines,
)
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    CriterionRetrievalDiagnostic,
    EvidenceItem,
    EvidenceLevel,
    EvidenceType,
    PullRequestSnapshot,
    RetrievedFile,
    ReviewBundle,
    ReviewerSelectedReference,
    ReviewState,
    SelectableReferenceLine,
)

_WORD = re.compile(r"\b[^\W\d]\w*\b")
_BOUNDARY = re.compile(r"_+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_DECLARATION = re.compile(r"\s*(?:class|(?:async\s+)?def)\s+(\w+)")
_PYTHON_BASE = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){0,6}"
_PYTHON_CLASS = re.compile(
    r"\s*class\s+([A-Z][A-Za-z0-9]*)\s*"
    rf"(?:\(\s*(?:{_PYTHON_BASE}(?:\s*,\s*{_PYTHON_BASE}){{0,7}}\s*)?\)\s*)?:"
)
_PYTHON_TEST = re.compile(
    r"\s*(?:async\s+)?def\s+(?P<name>test(?:_|(?=[A-Z]))(?P<stem>\w+))\s*\("
)
_CALL_NAME = r"(?<![\w$])([a-z][A-Za-z0-9]*)"
_TITLE_SPELLING = re.compile(_CALL_NAME + r"(?![\w$])")
_CAMEL_CALL = re.compile(_CALL_NAME + r"[ \t]*(\?\.[ \t]*)?\(")
# Require adjacent delimiters, a simple type list and an actual argument list.
# Do not generalize spaced comparisons or nested expressions into call hints.
_SCRIPT_BASE = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*){0,6}"
_TYPE_NAME = _SCRIPT_BASE + r"(?:\[\]){0,3}"
_TYPE_ARGUMENTS = rf"<{_TYPE_NAME}(?:,[ \t]*{_TYPE_NAME}){{0,7}}>"
_TYPED_CALL = re.compile(_CALL_NAME + rf"(?:\?\.)?{_TYPE_ARGUMENTS}\(")
_SCRIPT_RETURN_TYPE = r"(?::\s*([\w$.\[\]<>]+(?:\s*\|\s*[\w$.\[\]<>]+)*)\s*)?"
_SCRIPT_CLASS = re.compile(
    r"\s*(?:export\s+(?:default\s+)?)?class\s+([A-Z][A-Za-z0-9]*)"
    rf"(?:\s+extends\s+{_SCRIPT_BASE})?"
    rf"(\s+implements\s+{_SCRIPT_BASE}(?:\s*,\s*{_SCRIPT_BASE}){{0,7}})?\s*\{{"
)
# A component name by itself (including JSX or a constructor call) is not
# a declaration. Require an opening body on this line, excluding overloads.
_FUNCTION_PREFIX = r"\s*(?:export\s+(?:default\s+)?)?"
_TS_SIGNATURE = re.compile(
    _FUNCTION_PREFIX + r"(?:declare\s+)?(?:async\s+)?function\s+[A-Za-z_$][\w$]*"
)
# Named functions and arrows share the same bounded list of simple type constraints.
_TYPE_PARAMETER = rf"[A-Za-z_$][\w$]*(?:[ \t]+extends[ \t]+{_SCRIPT_BASE})?"
_TYPE_PARAMETERS = rf"<{_TYPE_PARAMETER}(?:,[ \t]*{_TYPE_PARAMETER}){{0,7}},?>"
# Bodyless methods in ordinary TS files look like calls. Restrict the match to
# a member boundary and an explicit return type so ternaries and calls survive.
_TS_MEMBER = r"(?:^|(?<=[{;]))[ \t]*"
_TS_MODIFIER = r"public|private|protected|static|override|async"
# Allow a single callback parameter list. Keep commas within generic return
# types distinct from commas that terminate members of an interface.
_TS_PARAMS = r"[ \t]*\((?:[^();]++|\([^();]*\))*+\)[ \t]*"
_TS_RESULT_TYPE = r"[\w$.\[\]]+(?:<[\w$.\[\]<>]+(?:,[ \t]*[\w$.\[\]<>]+){0,7}>(?:\[\]){0,3})?"
_TS_RESULT = rf":[ \t]*{_TS_RESULT_TYPE}(?:[ \t]*\|[ \t]*{_TS_RESULT_TYPE})*[ \t]*"
_TS_METHOD_SIGNATURE = re.compile(
    _TS_MEMBER + rf"(?:(?:{_TS_MODIFIER}|abstract)[ \t]+){{0,4}}"
    + rf"[a-z][A-Za-z0-9]*(?:{_TYPE_ARGUMENTS})?"
    + _TS_PARAMS + _TS_RESULT + r"(?=[;},]|$)"
)
_TS_GENERIC_METHOD = re.compile(
    _TS_MEMBER + rf"(?:(?:{_TS_MODIFIER})[ \t]+){{0,4}}"
    + rf"([a-z][A-Za-z0-9]*){_TYPE_PARAMETERS}" + _TS_PARAMS
    + rf"(?:{_TS_RESULT})?\{{"
)
_SCRIPT_FUNCTION = re.compile(
    _FUNCTION_PREFIX + r"(?:async\s+)?function\s+([A-Za-z][A-Za-z0-9]*)"
    rf"({_TYPE_PARAMETERS})?\s*\(([^();]*)\)\s*{_SCRIPT_RETURN_TYPE}\{{"
)
# A type annotation can itself include an arrow. Only the initializer after
# the assignment can supply the implementation hint.
_TYPED_PARAMETER = rf"[A-Za-z_$][\w$]*\??[ \t]*:[ \t]*{_TYPE_NAME}"
_FUNCTION_TYPE = (
    rf"\([ \t]*(?:{_TYPED_PARAMETER}(?:[ \t]*,[ \t]*{_TYPED_PARAMETER}){{0,7}}[ \t]*)?\)"
    rf"[ \t]*=>[ \t]*{_TYPE_NAME}(?:{_TYPE_ARGUMENTS})?"
)
_SCRIPT_FUNCTION_BINDING = re.compile(
    r"\s*(?:export\s+)?(?:const|let)\s+([a-zA-Z][A-Za-z0-9]*)\s*"
    rf"(?::\s*({_FUNCTION_TYPE}|[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*"
    rf"(?:{_TYPE_ARGUMENTS})?)\s*)?"
    r"=\s*(?:async\b\s*)?"
    rf"(?:function(?:\s+[A-Za-z_$][\w$]*)?(?:\s*({_TYPE_PARAMETERS}))?"
    rf"\s*\([^();]*\)\s*{_SCRIPT_RETURN_TYPE}\{{"
    rf"|(?:[A-Za-z_$][\w$]*|(?:(?P<params>{_TYPE_PARAMETERS})\s*)?\([^();]*\))"
    rf"\s*{_SCRIPT_RETURN_TYPE}=>)"
)
_PYTHON_DELIMITER = re.compile(r"#|'{3}|\"{3}|['\"]")
_SCRIPT_DELIMITER = re.compile(r"//|/\*|['\"`]")
_SKIP = frozenset((
    "all", "and", "are", "assert", "can", "class", "def", "for", "from", "has", "have",
    "must", "not", "return", "self", "should", "test", "the", "this", "user", "when", "with",
))
# Recognize simple static registrations on one line. No inference about nested bodies.
_SCRIPT_CALLEE = (
    r"\s*(test\s*\.\s*describe(?:\s*\.\s*(?:serial|parallel))?|x?(?:it|test|describe)"
    r"|f(?:it|describe)(?=\s*(?:\(|\.\s*each\b)))"
    r"\s*(?:\.\s*("
    r"concurrent(?:\s*\.\s*(?:only|skip))?|(?:only|skip)(?:\s*\.\s*failing)?|"
    r"fail(?:\s*\.\s*only)?|fails|failing|todo|fixme"
    r")\s*)?"
)
# A visible marker is useful even when the title is an expression, never a case ID.
_SCRIPT_CALL = re.compile(_SCRIPT_CALLEE + r"\(")
# Retain only the marker. Conditions can be environment-specific, nested or incomplete.
_SCRIPT_CONDITIONAL = re.compile(r"\s*(it|test|describe)\s*\.\s*(skipIf|runIf)\s*\(")
# A table can represent many cases. The marker is visible, their identities are not.
# Recognize adjacent TypeScript arguments, including short tuple and object rows.
# Capture the actual table method separately from the quoted title.
_TABLE_TYPE = (
    rf"(?:{_TYPE_ARGUMENTS}"
    r"|<\[[\w$., \t\[\]]{1,160}\]>"
    r"|<\{[\w$.,;?: \t\[\]]{1,240}\}>)"
)
_TABLE_CALLEE = _SCRIPT_CALLEE + rf"\.\s*(?P<table>each|for){_TABLE_TYPE}?\s*"
_SCRIPT_TABLE = re.compile(_TABLE_CALLEE + r"(?=[(`])")
_TITLE_ARGUMENT = (
    r"\(\s*"
    r"""(?P<quote>["'`])(?P<title>(?:\\.|(?!(?P=quote))[^\\\r\n])*)(?P=quote)\s*(?=[,)])"""
)
_SCRIPT_TITLE = re.compile(_SCRIPT_CALLEE + _TITLE_ARGUMENT)
# A one-line table title can guide source lookup but cannot identify a JUnit
# case. Leave nested expressions and multi-line registrations uninterpreted.
_TABLE_ROWS = _TABLE_CALLEE + r"(?:\([^()\r\n]*\)|`(?:\\.|[^`\\\r\n])*`)\s*"
_TABLE_TITLE = re.compile(_TABLE_ROWS + _TITLE_ARGUMENT)
_TABLE_OPEN = re.compile(_TABLE_ROWS + r"\(")
EXPECTED_FAILURE_MARKERS = frozenset({"fail", "fails", "failing"})
_MAX_CONTEXT_DISTANCE = 8
_TYPESCRIPT_SUFFIXES = (".ts", ".tsx", ".mts", ".cts")
_SCRIPT_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", *_TYPESCRIPT_SUFFIXES)
_LOOKUP_SUFFIXES = frozenset((".py", *_SCRIPT_SUFFIXES))


@dataclass(frozen=True)
class RelatedLine:
    line: SelectableReferenceLine
    page_index: int
    explanation: str
    names: tuple[str, ...]


@dataclass(frozen=True)
class RelatedSource:
    suggestions: tuple[RelatedLine, ...] = ()
    examined: int = 0
    weak_matches: int = 0

    @property
    def shared_names(self) -> tuple[str, ...]:
        if len(self.suggestions) != 2:
            return ()
        implementation, test = self.suggestions
        return tuple(sorted(set(implementation.names).intersection(test.names)))


def _terms(text: str, *, test: bool = False) -> tuple[set[str], set[str]]:
    words, names = set(), set()
    for token in _WORD.findall(text):
        parts = [p.casefold() for p in _BOUNDARY.split(token) if p]
        if test and parts[:1] == ["test"]:
            parts = parts[1:]
        if len(parts) > 1:
            names.add("_".join(parts))
        words.update(p for p in parts if len(p) > 2 and p not in _SKIP)
    return words, names


def _word_variants(wanted: set[str]) -> dict[str, str]:
    """One possible singular or plural spelling alongside an exact word on the line."""
    variants = {}
    ambiguous = set()
    for word in wanted:
        if not word.isascii() or not word.isalpha():
            continue
        base = word.removesuffix("s")
        # Avoid treating common endings like -ss, -us and -is as plurals.
        if len(base) < 4 or base.endswith(("s", "u", "i")):
            continue
        # Keep regular -ie nouns and vowel + y (journeys) on the simple s rule.
        if word in {"series", "species"}:
            continue
        if word.endswith("ies") and base not in {"cookie", "movie", "selfie", "calorie"}:
            stem = word[:-3]
            if len(stem) < 3 or stem[-1] in "aeiou":
                continue
            variant = stem + "y"
        elif base.endswith("y") and base[-2] not in "aeiou":
            if word != base:
                continue
            variant = base[:-1] + "ies"
        else:
            variant = base if word != base else word + "s"
        # Two source words can yield the same spelling. Never choose by set order.
        if variant in variants:
            ambiguous.add(variant)
        elif variant not in wanted and variant not in _SKIP:
            variants[variant] = word
    return {form: word for form, word in variants.items() if form not in ambiguous}


def uncited_identifiers(bundle: ReviewBundle, criterion_id: str) -> tuple[str, ...]:
    """Identify partial matches using cited lines only, excluding adjacent context."""
    diagnostic = next(
        (d for d in bundle.retrieval_diagnostics if d.criterion_id == criterion_id), None,
    )
    if not (diagnostic and diagnostic.exact_identifiers and diagnostic.accepted_candidate_count):
        return ()
    cited = {
        token.casefold()
        for item in bundle.evidence if item.criterion_id == criterion_id
        for token in _WORD.findall(item.excerpt)
    }
    return tuple(name for name in diagnostic.exact_identifiers if name.casefold() not in cited)


@dataclass(frozen=True)
class AutomaticLineGaps:
    absent: tuple[str, ...] = ()
    comment_identifiers: tuple[str, ...] = ()
    comment_terms: tuple[str, ...] = ()
    declaration_identifiers: tuple[str, ...] = ()
    declaration_terms: tuple[str, ...] = ()
    support_identifiers: tuple[str, ...] = ()
    support_terms: tuple[str, ...] = ()

    @property
    def support_matches(self) -> tuple[str, ...]:
        return self.support_identifiers + self.support_terms

    @property
    def test_declarations(self) -> tuple[str, ...]:
        return self.declaration_identifiers + self.declaration_terms

    @property
    def comments_only(self) -> tuple[str, ...]:
        return self.comment_identifiers + self.comment_terms

    @property
    def targets(self) -> tuple[str, ...]:
        # Keywords are for the diagnostic, never for whole-identifier lookup.
        return (
            self.absent + self.comment_identifiers + self.declaration_identifiers
            + self.support_identifiers
        )


def _candidate_code(path: str, line: str) -> str:
    """Exclude clear comments without treating incomplete diff lines as programs."""
    if path.endswith(".go") and ("//" in line or "/*" in line):
        return _lookup_code(line, ".go", "")[0]
    if ("//" in line or "/*" in line) and path.casefold().endswith(_SCRIPT_SUFFIXES):
        quote = ""
        escaped = False
        parts = []
        start = 0
        for index, char in enumerate(line):
            if index < start:
                continue
            if escaped:
                escaped = False
            elif quote:
                if char == "\\":
                    escaped = True
                elif char == quote:
                    quote = ""
            elif char in ("'", '"', '`'):
                quote = char
            elif char == "/":
                if line.startswith("//", index):
                    return " ".join([*parts, line[start:index]])
                if line.startswith("/*", index):
                    end = line.find("*/", index + 2)
                    if end >= 0:
                        parts.append(line[start:index])
                        start = end + 2
                        continue
                # Preserve the remainder for ambiguous regexes and incomplete blocks.
                break
        return " ".join([*parts, line[start:]])
    if "#" not in line or not path.casefold().endswith(".py"):
        return line
    if line.lstrip().startswith("#"):
        return ""
    try:
        for token in tokenize.generate_tokens(StringIO(line).readline):
            if token.type == tokenize.COMMENT:
                return line[:token.start[1]]
            if token.type == tokenize.ERRORTOKEN:
                break
    except (tokenize.TokenError, SyntaxError, UnicodeError):
        # An incomplete string or expression is ambiguous. Keep the original text.
        pass
    return line


def _lookup_code(line: str, suffix: str, closing: str) -> tuple[str, str, str]:
    """Keep inline event literals for name lookup, but only suggest calls outside literals."""
    delimiters = _PYTHON_DELIMITER if suffix == ".py" else _SCRIPT_DELIMITER
    names: list[str] = []
    calls: list[str] = []
    literal_start = None
    pos = 0
    while pos < len(line):
        if not closing:
            start = delimiters.search(line, pos)
            code = line[pos:start.start()] if start else line[pos:]
            calls.append(code)
            names.append(code)
            if not start or start[0] in ("#", "//"):
                break
            closing = "*/" if start[0] == "/*" else start[0]
            literal_start = start.start() if len(closing) == 1 else None
            pos = start.end()
        elif line.startswith(closing, pos):
            pos += len(closing)
            if literal_start is not None:
                names.append(line[literal_start:pos])
            closing = ""
        elif closing != "*/" and line[pos] == "\\" and not (suffix == ".go" and closing == "`"):
            pos += 2
        else:
            pos += 1
    # Only carry multiline delimiters across contiguous source lines.
    carry = closing if len(closing) > 1 or closing == "`" else ""
    return " ".join(names), ";".join(calls), carry


def _spelling_identifiers(code: str, file: PurePosixPath, kind: EvidenceType) -> Iterator[str]:
    """Inspect sanitized calls and simple declarations, never a bare assignment."""
    suffix = file.suffix.casefold()
    if kind is EvidenceType.IMPLEMENTATION and suffix == ".go":
        if not file.name.startswith((".", "_")) and (function := _GO_FUNCTION.match(code)):
            yield function[1]
        return
    if kind is EvidenceType.TEST and file.name.endswith("_test.go"):
        if file.name.startswith((".", "_")):
            return
        for call in _GO_EXPORTED_CALL.finditer(code):
            yield call[1]
    if (
        kind is EvidenceType.IMPLEMENTATION and suffix == ".py"
        and (declaration := _PYTHON_CLASS.match(code))
    ):
        yield declaration[1]
    typed = suffix in _TYPESCRIPT_SUFFIXES
    if typed and file.name.casefold().endswith((".d.ts", ".d.mts", ".d.cts")):
        return
    # A TypeScript overload or ambient signature can also look like a camelCase call.
    # Require a visible body before allowing a function header to supply a hint.
    function = _SCRIPT_FUNCTION.match(code) if suffix in _SCRIPT_SUFFIXES else None
    if typed and not function and (signature := _TS_SIGNATURE.match(code)):
        # A complex parameter list may precede a real call further along the line.
        code = code[signature.end():]
    if kind is EvidenceType.IMPLEMENTATION and suffix in _SCRIPT_SUFFIXES:
        if (script_class := _SCRIPT_CLASS.match(code)) and (typed or not script_class[2]):
            yield script_class[1]
        elif function and (typed or not (function[2] or ":" in function[3] or function[4])):
            yield function[1]
        elif (binding := _SCRIPT_FUNCTION_BINDING.match(code)) and (
            typed or not any(binding.groups()[1:])
        ):
            # TSX arrows need a comma or constraint to disambiguate a JSX opening tag.
            params = binding["params"]
            if (
                suffix != ".tsx" or not params or "," in params
                or re.search(r"\s+extends\s+", params)
            ):
                yield binding[1]
    if typed and ":" in code:
        code = _TS_METHOD_SIGNATURE.sub(";", code)
    if typed and kind is EvidenceType.IMPLEMENTATION and "<" in code and "{" in code:
        for method in _TS_GENERIC_METHOD.finditer(code):
            yield method[1]
    for call in _CAMEL_CALL.finditer(code):
        if not call[2] or suffix in _SCRIPT_SUFFIXES:
            yield call[1]
    if typed:
        for call in _TYPED_CALL.finditer(code):
            yield call[1]


def _candidate_names(item: EvidenceItem) -> tuple[set[str], set[str]]:
    code = _candidate_code(item.file_path, item.excerpt)
    names = {token.casefold() for token in _WORD.findall(code)}
    if code == item.excerpt:
        return names, set()
    return names, {token.casefold() for token in _WORD.findall(item.excerpt)} - names


def _keyword_gaps(
    bundle: ReviewBundle, diagnostic: CriterionRetrievalDiagnostic, kind: EvidenceType,
) -> AutomaticLineGaps:
    """Keep lookup open for prose found only in comments, titles or support files."""
    wanted = set(diagnostic.searched_terms)
    support: set[str] = set()
    comments: set[str] = set()
    declarations: set[str] = set()
    for item in bundle.evidence:
        if item.criterion_id != diagnostic.criterion_id or item.evidence_type is not kind:
            continue
        if kind is EvidenceType.IMPLEMENTATION and _support_path(PurePosixPath(item.file_path)):
            support.update(wanted.intersection(_line_terms(item.excerpt)))
            continue
        code = _candidate_code(item.file_path, item.excerpt)
        body = code
        if kind is EvidenceType.TEST:
            if item.file_path.casefold().endswith(_SCRIPT_SUFFIXES):
                body, _, _ = _script_references(code)
            elif _test_marker_line(item.file_path, item.excerpt, _preceding_go_code(item)):
                body = ""
        if body == item.excerpt or wanted.intersection(_line_terms(body)):
            return AutomaticLineGaps()
        if body != code:
            declarations.update(wanted.intersection(_line_terms(code)))
        if code != item.excerpt:
            comments.update(wanted.intersection(_line_terms(item.excerpt)))
    return AutomaticLineGaps(
        support_terms=tuple(sorted(support)),
        comment_terms=tuple(sorted(comments - declarations - support)),
        declaration_terms=tuple(sorted(declarations)),
    )


def automatic_implementation_gaps(bundle: ReviewBundle, criterion_id: str) -> AutomaticLineGaps:
    """Distinguish missing names from matches in comments or support files."""
    diagnostic = next(
        (d for d in bundle.retrieval_diagnostics if d.criterion_id == criterion_id), None,
    )
    if not diagnostic or EvidenceType.IMPLEMENTATION not in diagnostic.searched_evidence_types:
        return AutomaticLineGaps()
    if not diagnostic.exact_identifiers:
        return _keyword_gaps(bundle, diagnostic, EvidenceType.IMPLEMENTATION)
    implemented, elsewhere, comments, support = set(), set(), set(), set()
    for item in bundle.evidence:
        if item.criterion_id != criterion_id:
            continue
        if item.evidence_type is EvidenceType.IMPLEMENTATION:
            names, mentions = _candidate_names(item)
            if _support_path(PurePosixPath(item.file_path)):
                support.update(names | mentions)
                continue
            implemented.update(names)
            comments.update(mentions)
        else:
            elsewhere.update(token.casefold() for token in _WORD.findall(item.excerpt))
    missing = [name for name in diagnostic.exact_identifiers if name.casefold() not in implemented]
    comments.difference_update(support)
    absent = elsewhere - comments - support
    return AutomaticLineGaps(
        support_identifiers=tuple(name for name in missing if name.casefold() in support),
        absent=tuple(name for name in missing if name.casefold() in absent),
        comment_identifiers=tuple(name for name in missing if name.casefold() in comments),
    )


def names_without_implementation_lines(bundle: ReviewBundle, criterion_id: str) -> tuple[str, ...]:
    """Find exact names cited only outside the available implementation candidates."""
    return automatic_implementation_gaps(bundle, criterion_id).absent


def _script_title(line: str) -> re.Match[str] | None:
    title = _SCRIPT_TITLE.match(line)
    # "fit" also occurs as a normal function. Require a quoted title and the
    # start of a callback or handler name before treating it as a focused test.
    if (
        title and title[1] in {"fit", "fdescribe"}
        and not re.match(r",\s*(?!(?:null|true|false|undefined)\b)[(A-Za-z_$]", line[title.end():])
    ):
        return None
    return title


def _script_marker(line: str) -> re.Match[str] | None:
    match = _SCRIPT_CALL.match(line)
    if match and match[1] in {"fit", "fdescribe"}:
        return _script_title(line)
    return match or _SCRIPT_TABLE.match(line)


def _after_dynamic_title(line: str, start: int) -> str | None:
    """Find a visible callback separator without evaluating a constructed name."""
    closing = []
    pairs = {"(": ")", "[": "]", "{": "}"}
    quote = ""
    escaped = False
    for index in range(start, len(line)):
        char = line[index]
        if escaped:
            escaped = False
        elif quote:
            if char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
        elif char in ("'", '"', "`"):
            quote = char
        elif char in pairs:
            closing.append(pairs[char])
        elif char in ")]}":
            if not closing or closing.pop() != char:
                return None
        elif char in "/<>;":
            # Ambiguous regex, generic arguments or an incomplete expression.
            return None
        elif char == "," and not closing:
            return line[index:]
    return None


def _script_references(line: str) -> tuple[str, str, str]:
    """Separate same-line callback code, literal title and its test or suite label."""
    if _SCRIPT_CONDITIONAL.match(line):
        return "", "", ""
    match = _script_marker(line)
    if not match:
        return line, "", ""
    modifiers = {part.strip() for part in (match[2] or "").split(".")}
    if (
        match[1].startswith("x") or modifiers & {"skip", "todo", "fixme"}
        or modifiers & EXPECTED_FAILURE_MARKERS
    ):
        return "", "", ""
    label = "Suite title only" if "describe" in match[1] else "Test title only"
    table = match.re is _SCRIPT_TABLE
    if table:
        # Row values may be leads. Type fields and the title are not assertions.
        title = _TABLE_TITLE.match(line)
        if not title:
            opening = _TABLE_OPEN.match(line)
            if opening:
                callback = _after_dynamic_title(line, opening.end())
                if callback is not None:
                    return line[match.end():opening.end()] + callback, "", ""
            return line[match.end():], "", ""
    else:
        title = match if match.re is _SCRIPT_TITLE else _SCRIPT_TITLE.match(line)
        if not title:
            callback = _after_dynamic_title(line, match.end())
            return (line if callback is None else callback), "", ""
    prefix = line[match.end():title.start("quote")] if table else ""
    body = prefix + line[title.end():]
    if title["quote"] == "`" and "${" in title["title"]:
        return body, "", ""
    return body, title["title"], label


def _title_spelling(
    title: str, label: str, exact: set[str], line: SelectableReferenceLine, index: int,
) -> RelatedLine | None:
    """Keep a whole camelCase spelling below literal titles and body references."""
    if "\\" in title or "${" in title:
        return None
    for token in _TITLE_SPELLING.findall(title):
        name = "_".join(_BOUNDARY.split(token)).casefold()
        if name in exact and name != token.casefold():
            return RelatedLine(
                line, index // MAX_REFERENCE_PAGE_LINES,
                f"{label} · Possible spelling of {name} · {token}", (name,),
            )
    return None


def automatic_test_gaps(
    bundle: ReviewBundle, criterion_id: str, *, for_lookup: bool = False,
) -> AutomaticLineGaps:
    """Separate missing names, comments and title matches without reranking evidence."""
    diagnostic = next(
        (d for d in bundle.retrieval_diagnostics if d.criterion_id == criterion_id), None,
    )
    if not diagnostic:
        return AutomaticLineGaps()
    if not diagnostic.exact_identifiers:
        return _keyword_gaps(bundle, diagnostic, EvidenceType.TEST)
    anchors, tests, comments, declarations = set(), set(), set(), set()
    documented: set[str] = set()
    for item in bundle.evidence:
        if item.criterion_id != criterion_id:
            continue
        if item.evidence_type is EvidenceType.IMPLEMENTATION:
            names, _ = _candidate_names(item)
            anchors.update(names)
        elif item.evidence_type in (EvidenceType.DOCUMENTATION, EvidenceType.CONTRACT):
            names, _ = _candidate_names(item)
            documented.update(names)
        elif item.evidence_type is EvidenceType.TEST:
            names, mentions = _candidate_names(item)
            if item.file_path.casefold().endswith(_SCRIPT_SUFFIXES):
                code = _candidate_code(item.file_path, item.excerpt)
                body, _, _ = _script_references(code)
                if body != code:
                    references = {token.casefold() for token in _WORD.findall(body)}
                    declarations.update(names - references)
                    names = references
            elif _test_marker_line(item.file_path, item.excerpt, _preceding_go_code(item)):
                # Skip conditions and reasons can mention the target without checking it.
                declarations.update(names)
                names = set()
            tests.update(names)
            comments.update(mentions)
            # A spelling alternative cannot close the exact-identifier gap.
            if (
                item.file_path.casefold().endswith(".py")
                and (match := _PYTHON_TEST.match(item.excerpt))
                and match["name"].startswith("test_")
            ):
                tests.add(match["stem"].casefold())
    # A title can prompt a search for the actual assertion, even when no
    # implementation was cited. A comment alone warrants a warning only.
    anchors.update(declarations)
    if documented and test_source_suffixes(bundle, criterion_id):
        anchors.update(documented)
    missing = (anchors if for_lookup else anchors | comments) - tests
    comments.difference_update(declarations)
    names = [name for name in diagnostic.exact_identifiers if name.casefold() in missing]
    return AutomaticLineGaps(
        absent=tuple(name for name in names if name.casefold() not in comments | declarations),
        comment_identifiers=tuple(name for name in names if name.casefold() in comments),
        declaration_identifiers=tuple(name for name in names if name.casefold() in declarations),
    )


def names_without_test_lines(bundle: ReviewBundle, criterion_id: str) -> tuple[str, ...]:
    """Return names wholly absent from cited test lines, including comments."""
    return automatic_test_gaps(bundle, criterion_id).absent


def _supports_lookup(path: str, suffix: str) -> bool:
    return suffix in _LOOKUP_SUFFIXES or path.endswith("_test.go")


def test_source_suffixes(bundle: ReviewBundle, criterion_id: str) -> frozenset[str]:
    """Limit test-specific lookup to supported source files from this analysis."""
    return frozenset(
        suffix
        for diagnostic in bundle.retrieval_diagnostics
        if diagnostic.criterion_id == criterion_id and diagnostic.exact_identifiers
        for path in diagnostic.searched_paths
        if _supports_lookup(path, suffix := PurePosixPath(path).suffix.casefold())
        and classify_changed_path_evidence_type(path) is EvidenceType.TEST
    )


def python_test_marker(item: EvidenceItem) -> str | None:
    """Read an adjacent one-line marker without evaluating its conditions."""
    if (
        not item.file_path.endswith(".py") or not _PYTHON_TEST.match(item.excerpt)
        or item.line_start < 2 or item.line_start != item.line_end or not item.context_excerpt
    ):
        return None
    lines = item.context_excerpt.split("\n")
    if (
        len(lines) not in (2, 3) or lines[1].strip() != item.excerpt
        or sum(line.strip() == item.excerpt for line in lines) != 1
    ):
        return None
    preceding, declaration = lines[:2]
    indent = declaration[:len(declaration) - len(declaration.lstrip(" \t"))]
    if not preceding.startswith(indent + "@"):
        return None
    return _python_marker_line(item.file_path, preceding)


def _python_marker_line(path: str, line: str) -> str | None:
    """Read a single visible Python decorator without retaining its arguments."""
    if (
        not path.endswith(".py") or len(line) > 2048 or not line.lstrip(" \t").startswith("@")
        or line.splitlines() != [line]
    ):
        return None
    code = _candidate_code(path, line).strip()[1:]
    marker = re.fullmatch(
        r"(pytest\.mark\.(?:xfail|skip|skipif)|unittest\.(?:expectedFailure|skip|skipIf|skipUnless))"
        r"(?:[ \t]*\([^\r\n]*\))?", code,
    )
    if not marker:
        return None
    if code == marker[1]:
        return code
    return _exact_python_call(code, marker[1])


def _exact_python_call(code: str, callee: str) -> str | None:
    """Parse a bounded expression. Ignore chained calls and never evaluate arguments."""
    try:
        expr = ast.parse(code, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        return None
    if isinstance(expr, ast.Call) and ast.get_source_segment(code, expr.func) == callee:
        return callee
    return None


def _pytest_call(path: str, line: str) -> str | None:
    if not path.endswith(".py") or len(line) > 2048 or line.splitlines() != [line]:
        return None
    match = re.match(r"[ \t]*(pytest\.(?:skip|xfail))[ \t]*\(", line)
    if not match:
        return None
    return _exact_python_call(line.strip(), match[1])


def _pytest_after_header(item: EvidenceItem) -> str | None:
    """Require a single cited header followed by its indented first statement."""
    if (
        not item.file_path.endswith(".py") or not item.context_excerpt
        or not _PYTHON_TEST.match(item.excerpt) or len(item.excerpt) > 2048
    ):
        return None
    lines = item.context_excerpt.split("\n")
    if (
        len(lines) not in (2, 3) or (len(lines) == 3 and item.line_start == 1)
        or lines[-2].strip() != item.excerpt
        or sum(line.strip() == item.excerpt for line in lines) != 1
    ):
        return None
    header, following = lines[-2:]
    indent = header[:len(header) - len(header.lstrip(" \t"))]
    if not following.startswith((indent + " ", indent + "\t")):
        return None
    if not _candidate_code(item.file_path, header).rstrip().endswith(":"):
        return None
    return _pytest_call(item.file_path, following)


def _script_call_name(match: re.Match[str]) -> str:
    """Only the matched callee and modifiers, never the title or its arguments."""
    call = "".join(match[1].split())
    if match[2]:
        call += "." + "".join(match[2].split())
    return call + "." + match["table"] if match.re is _SCRIPT_TABLE else call


def script_test_registration(
    item: EvidenceItem | ReviewerSelectedReference | SelectableReferenceLine,
) -> tuple[str, str] | None:
    """Return the static case title and visible call, without interpreting script code."""
    if not item.file_path.endswith(_SCRIPT_SUFFIXES):
        return None
    match = _script_title(item.excerpt)
    if not match or match[1] not in {"it", "test", "fit", "xit", "xtest"}:
        return None
    title = match["title"]
    if not title.strip() or not title.isprintable() or "\\" in title or "${" in title:
        return None
    return title, _script_call_name(match)


# Require a visible body opener. A call, interface method or external
# declaration alone does not locate an implementation.
_GO_FUNCTION = re.compile(
    r"[ \t]*func[ \t]+(?:\([ \t]*(?:[A-Za-z_]\w*[ \t]+)?\*?[A-Za-z_]\w*[ \t]*\)[ \t]*)?"
    r"([A-Za-z][A-Za-z0-9]*)[ \t]*\([^(){};\r\n]{0,256}\)[ \t]*"
    r"(?:\([^(){};\r\n]{1,128}\)|\*?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)?[ \t]*\{"
)
# A selector or expression prefix keeps exported-name hints away from
# function headers and bare interface signatures in Go test files.
_GO_EXPORTED_CALL = re.compile(
    r"(?:(?<=[\w)\]])\.|(?<=[(,=!])|&&|\|\||\b(?:if|return)\b)"
    r"[ \t]*([A-Z][A-Za-z0-9]*)[ \t]*(?=\()"
)
# Only simple, single-line top-level test declarations. Subtests have separate names.
_GO_TEST = re.compile(
    r"\s*func\s+(Test[A-Z0-9_][a-zA-Z0-9_]*)\s*\(\s*(?:(?P<receiver>[a-zA-Z_]\w*)\s*)?"
    r"\*testing\.T\s*\)\s*\{"
)
_GO_SKIP_CALL = re.compile(
    r"\s*(?:if\s+testing\.Short\(\)\s*\{\s*)?"
    r"([a-zA-Z_]\w*)\s*\.\s*(SkipNow|Skipf|Skip)\s*\("
)


def _go_test_name(path: str, line: str) -> str | None:
    if not path.endswith("_test.go") or PurePosixPath(path).name.startswith((".", "_")):
        return None
    match = _GO_TEST.match(line)
    return match[1] if match else None


def _go_skip_call(code: str, receiver: str | None) -> str | None:
    match = _GO_SKIP_CALL.match(code)
    if not match or receiver == "_" or match[1] != receiver:
        return None
    # Keep custom identifiers and arguments out of the warning.
    label = "t" if receiver == "t" else "testing.T"
    return f"{label}.{match[2]}"


def _preceding_go_code(item: EvidenceItem | ReviewerSelectedReference) -> str:
    """Read only a unique, adjacent line from the citation's saved context."""
    if (
        not isinstance(item, EvidenceItem) or not item.file_path.endswith("_test.go")
        or "Skip" not in item.excerpt or item.line_start < 2
        or item.line_start != item.line_end or not item.context_excerpt
    ):
        return ""
    lines = item.context_excerpt.split("\n")
    if (
        len(lines) not in (2, 3) or lines[1].strip() != item.excerpt
        or sum(line.strip() == item.excerpt for line in lines) != 1
    ):
        return ""
    return _candidate_code(item.file_path, lines[0])


def _go_skip_line(path: str, line: str, preceding: str = "") -> str | None:
    """Trust a custom receiver only when the matching test header is visible."""
    if not path.endswith("_test.go") or "Skip" not in line or line.splitlines() != [line]:
        return None
    code = _candidate_code(path, line)
    if header := _GO_TEST.match(code):
        return _go_skip_call(code[header.end():], header["receiver"])
    if preceding and (header := _GO_TEST.fullmatch(preceding.rstrip())):
        return _go_skip_call(code, header["receiver"])
    return _go_skip_call(code, "t")


def _go_skip_after_header(item: EvidenceItem) -> str | None:
    """Only use the next saved line when it belongs to this open test body."""
    if not item.file_path.endswith("_test.go") or not item.context_excerpt:
        return None
    header = _GO_TEST.fullmatch(_candidate_code(item.file_path, item.excerpt).rstrip())
    if not header or not header["receiver"]:
        return None
    lines = item.context_excerpt.split("\n")
    if (
        len(lines) not in (2, 3) or (len(lines) == 3 and item.line_start == 1)
        or lines[-2].strip() != item.excerpt
        or sum(line.strip() == item.excerpt for line in lines) != 1
    ):
        return None
    following = _candidate_code(item.file_path, lines[-1])
    return _go_skip_call(following, header["receiver"])


def _test_marker_line(path: str, line: str, preceding_go: str = "") -> str | None:
    return (
        _go_skip_line(path, line, preceding_go)
        or _python_marker_line(path, line) or _pytest_call(path, line)
    )


def saved_test_cautions(item: EvidenceItem | ReviewerSelectedReference) -> tuple[str, ...]:
    """Explain only markers visible in the citation. Never infer an outcome."""
    if item.evidence_type is not EvidenceType.TEST:
        return ()
    if isinstance(item, EvidenceItem) and item.line_start != item.line_end:
        return ()
    call = _go_skip_line(item.file_path, item.excerpt, _preceding_go_code(item))
    if not call and isinstance(item, EvidenceItem):
        call = _go_skip_after_header(item)
    if call:
        return (
            f"{call} can indicate a skip. Check the conditions and original Go test report. "
            "The source cannot show whether this call ran or whether the test already failed.",
        )
    if item.file_path.endswith(_SCRIPT_SUFFIXES) and (
        conditional := _SCRIPT_CONDITIONAL.match(item.excerpt)
    ):
        return (
            f"{_script_call_name(conditional)} marks conditional execution. "
            "Check the exact case and environment in the original report.",
        )
    # A suite or dynamic title can show a marker without identifying a case.
    if item.file_path.endswith(_SCRIPT_SUFFIXES) and (
        match := _script_marker(item.excerpt)
    ):
        call = _script_call_name(match)
        modifiers = set(call.split(".")[1:])
        warnings = []
        if modifiers & EXPECTED_FAILURE_MARKERS:
            warnings.append(
                f"{call} can mark an expected failure. A reported pass can mean the test "
                "failed as expected. Check the original report and the assertion."
            )
        if call.startswith("x") or modifiers & {"skip", "fixme", "todo"}:
            warnings.append(
                f"{call} can mark a disabled or unfinished test. Check the original report "
                "and the exact case before relying on this result."
            )
        elif "only" in modifiers or match[1] in {"fit", "fdescribe"}:
            warnings.append(f"{call} may limit which other tests run. Check the original report.")
        return tuple(warnings)
    # A cited decorator alone cannot establish the identity of a test.
    direct = _python_marker_line(item.file_path, item.excerpt)
    marker = direct or (python_test_marker(item) if isinstance(item, EvidenceItem) else None)
    if marker:
        meaning = (
            "an expected failure"
            if marker in {"pytest.mark.xfail", "unittest.expectedFailure"} else "a skip"
        )
        if direct:
            return (
                f"@{marker} can indicate {meaning}. Check which test it marks, its conditions "
                "and the original report. Source alone cannot tell whether the marker applied.",
            )
        warnings = [
            f"@{marker} can indicate {meaning}. Check its conditions and the original "
            "report for this case. Source alone cannot tell whether the marker applied.",
        ]
    else:
        warnings = []
    call = _pytest_call(item.file_path, item.excerpt)
    if not call and isinstance(item, EvidenceItem):
        call = _pytest_after_header(item)
    if call:
        meaning = "an expected failure" if call == "pytest.xfail" else "a skip"
        warnings.append(
            f"{call} can indicate {meaning}. Check which test reached this call in the "
            "original report. Source alone cannot tell whether it ran."
        )
    return tuple(warnings)


@dataclass(frozen=True)
class LoadedTestLocations:
    """Bounded reading leads. Identical names do not identify a test execution."""

    count: int
    locations: tuple[SelectableReferenceLine, ...]
    function_only: bool


def find_loaded_tests(
    state: ReviewState, snapshot: PullRequestSnapshot, title_sha256: str, *,
    python_function: str | None = None, unchanged_files: list[RetrievedFile] | None = None,
) -> LoadedTestLocations:
    """Check original title digests only. Never guess from normalized CI identifiers."""
    if not re.fullmatch(r"[a-f0-9]{64}", title_sha256) or (
        python_function is not None and not re.fullmatch(r"[a-f0-9]{64}", python_function)
    ):
        raise ValueError("Use an original JUnit title fingerprint.")
    exact: list[SelectableReferenceLine] = []
    fallback: list[SelectableReferenceLine] = []
    exact_count = fallback_count = 0
    eligible = _eligible_reference_lines(state, snapshot, unchanged_files)
    for (_, path), lines in groupby(eligible, key=lambda line: (line.source_scope, line.file_path)):
        file = PurePosixPath(path)
        suffix = file.suffix.casefold()
        if not _supports_lookup(path, suffix) or _support_path(file):
            continue
        closing = ""
        previous = 0
        for line in lines:
            if line.evidence_type != EvidenceType.TEST:
                continue
            inside = closing if line.line_number == previous + 1 else ""
            _, _, closing = _lookup_code(line.excerpt, suffix, inside)
            previous = line.line_number
            if inside:
                continue
            if suffix == ".py" and (match := _PYTHON_TEST.match(line.excerpt)):
                name = match["name"]
            elif go := _go_test_name(path, line.excerpt):
                name = go
            elif registration := script_test_registration(line):
                name = registration[0]
            else:
                continue
            digest = sha256(name.encode()).hexdigest()
            if digest == title_sha256:
                exact_count += 1
                if len(exact) < 20:
                    exact.append(line)
            elif suffix == ".py" and digest == python_function:
                fallback_count += 1
                if len(fallback) < 20:
                    fallback.append(line)
    return LoadedTestLocations(
        exact_count or fallback_count, tuple(exact or fallback), bool(fallback and not exact),
    )


def source_location_context(
    state: ReviewState, snapshot: PullRequestSnapshot, location: SelectableReferenceLine,
    *, unchanged_files: list[RetrievedFile] | None = None,
) -> tuple[SelectableReferenceLine, ...]:
    """Retain actual line numbers. Gaps can include omitted source or other cases."""
    nearby = tuple(
        row for row in _eligible_reference_lines(
            state, snapshot, unchanged_files, source=(location.source_scope, location.file_path),
        ) if -3 <= row.line_number - location.line_number <= 10
    )
    if location not in nearby:
        raise ValueError("This source location is no longer available.")
    return nearby


def test_location_context(
    state: ReviewState, snapshot: PullRequestSnapshot, location: SelectableReferenceLine,
    *, unchanged_files: list[RetrievedFile] | None = None,
) -> tuple[SelectableReferenceLine, ...]:
    if location.evidence_type != EvidenceType.TEST:
        raise ValueError("This test location is no longer available.")
    return source_location_context(state, snapshot, location, unchanged_files=unchanged_files)


@dataclass(frozen=True)
class CallTarget:
    name: str
    lines: tuple[int, ...]
    declaration: SelectableReferenceLine


@dataclass(frozen=True)
class NearbyDeclarations:
    count: int
    matches: tuple[CallTarget, ...]


_NEARBY_CALL = re.compile(
    rf"(?<![\w$])([a-zA-Z_]\w*)[ \t]*(?:\?\.)?(?:{_TYPE_ARGUMENTS})?\("
)


def _calls_after_test(
    test: SelectableReferenceLine, nearby: tuple[SelectableReferenceLine, ...], suffix: str,
) -> dict[str, list[int]]:
    """Bound the search to visible, contiguous lines. Never assume real call resolution."""
    calls: dict[str, list[int]] = {}
    closing = ""
    previous = test.line_number - 1
    indent = len(test.excerpt) - len(test.excerpt.lstrip())
    for row in nearby:
        if row.line_number < test.line_number:
            continue
        if row.line_number != previous + 1:
            break
        previous = row.line_number
        _, code, closing = _lookup_code(row.excerpt, suffix, closing)
        if not code.strip():
            continue
        if row == test:
            if suffix == ".py":
                code = code.partition(":")[2]
            elif suffix == ".go":
                code = code.partition("{")[2]
            elif match := _SCRIPT_CALL.match(code):
                code = code[match.end():]
        elif (
            (suffix == ".py" and len(code) - len(code.lstrip()) <= indent)
            or (suffix == ".go" and (_GO_TEST.match(code) or code.startswith("}")))
            or (suffix in _SCRIPT_SUFFIXES and _SCRIPT_CALL.match(code))
        ):
            break
        for match in _NEARBY_CALL.finditer(code):
            name = match[1]
            if name in {"if", "for", "while", "switch", "return", "assert", "function"}:
                continue
            lines = calls.setdefault(name, [])
            if not lines or lines[-1] != previous:
                lines.append(previous)
    return calls


def _definition_name(file: PurePosixPath, code: str) -> str | None:
    suffix = file.suffix.casefold()
    if suffix == ".py":
        match = _DECLARATION.match(code)
    elif suffix == ".go":
        match = None if file.name.startswith((".", "_")) else _GO_FUNCTION.match(code)
    else:
        match = (
            _SCRIPT_FUNCTION.match(code) or _SCRIPT_FUNCTION_BINDING.match(code)
            or _SCRIPT_CLASS.match(code)
        )
    return match[1] if match else None


def nearby_declarations(
    state: ReviewState, snapshot: PullRequestSnapshot, test: SelectableReferenceLine,
    *, unchanged_files: list[RetrievedFile] | None = None,
) -> NearbyDeclarations:
    """Same-spelling declarations only. Exclude test, support and non-source files."""
    suffix = PurePosixPath(test.file_path).suffix.casefold()
    if not _supports_lookup(test.file_path, suffix):
        raise ValueError("Choose a loaded test declaration.")
    nearby = test_location_context(state, snapshot, test, unchanged_files=unchanged_files)
    calls = _calls_after_test(test, nearby, suffix)
    if not calls:
        return NearbyDeclarations(0, ())
    suffixes = _SCRIPT_SUFFIXES if suffix in _SCRIPT_SUFFIXES else (suffix,)
    count, matches = 0, []
    eligible = _eligible_reference_lines(state, snapshot, unchanged_files)
    for (_, path), lines in groupby(eligible, key=lambda line: (line.source_scope, line.file_path)):
        file = PurePosixPath(path)
        if file.suffix.casefold() not in suffixes or _support_path(file):
            continue
        closing = ""
        previous = 0
        for line in lines:
            if line.evidence_type != EvidenceType.IMPLEMENTATION:
                continue
            inside = closing if line.line_number == previous + 1 else ""
            _, code, closing = _lookup_code(line.excerpt, file.suffix.casefold(), inside)
            previous = line.line_number
            if inside or not (name := _definition_name(file, code)) or name not in calls:
                continue
            count += 1
            if len(matches) < 20:
                matches.append(CallTarget(name, tuple(calls[name]), line))
    return NearbyDeclarations(count, tuple(matches))


def cited_test_declarations(bundle: ReviewBundle) -> dict[str, tuple[EvidenceItem, ...]]:
    """Index only cited declaration lines. Context and name overlap cannot establish identity."""
    review = bundle.review
    if not review.can_analyze or not re.fullmatch(EXACT_HEAD_PATTERN, review.head_sha):
        return {}
    cited = {
        (finding.criterion_id, evidence_id)
        for finding in bundle.findings for evidence_id in finding.evidence_ids
    }
    matches: dict[str, dict[tuple[str, int, str, str], EvidenceItem]] = {}
    for item in bundle.evidence:
        if (
            item.evidence_type is not EvidenceType.TEST
            or item.evidence_level is not EvidenceLevel.E2
            or item.commit_sha != review.head_sha or item.line_start != item.line_end
            or (item.criterion_id, item.evidence_id) not in cited
            or not item.file_path.isprintable()
            or classify_changed_path_evidence_type(item.file_path) is not EvidenceType.TEST
            or item.excerpt.splitlines() != [item.excerpt]
        ):
            continue
        if item.file_path.endswith(".py") and (declaration := _PYTHON_TEST.match(item.excerpt)):
            name = declaration["name"]
        elif go_test := _go_test_name(item.file_path, item.excerpt):
            name = go_test
        elif registration := script_test_registration(item):
            name = registration[0]
        else:
            continue
        if not candidate_permalink_matches(
            item.permalink, repository=review.repository, commit_sha=review.head_sha,
            file_path=item.file_path, line_start=item.line_start, line_end=item.line_end,
        ):
            continue
        locations = matches.setdefault(name, {})
        locations[item.file_path, item.line_start, item.criterion_id, item.evidence_id] = item
    return {
        name: tuple(locations[key] for key in sorted(locations))
        for name, locations in matches.items()
    }


def test_definition_identifiers(bundle: ReviewBundle, criterion_id: str) -> tuple[str, ...]:
    """Offer test source lookup for identifiers lacking their own test citation."""
    if not test_source_suffixes(bundle, criterion_id):
        return ()
    return automatic_test_gaps(bundle, criterion_id, for_lookup=True).targets


_SOURCE_TYPES = (EvidenceType.IMPLEMENTATION, EvidenceType.TEST)


def related_source_types(bundle: ReviewBundle, criterion_id: str) -> tuple[EvidenceType, ...]:
    """Scope general lookup to gaps. Explicit identifier lookup has its own rules."""
    cited = {e.evidence_type for e in bundle.evidence if e.criterion_id == criterion_id}
    if not cited:
        return _SOURCE_TYPES
    diagnostic = next(
        (d for d in bundle.retrieval_diagnostics if d.criterion_id == criterion_id), None,
    )
    if not diagnostic or diagnostic.exact_identifiers:
        return ()
    gaps = []
    for kind in _SOURCE_TYPES:
        if kind in diagnostic.searched_evidence_types:
            keywords = _keyword_gaps(bundle, diagnostic, kind)
            if (
                kind not in cited or keywords.comments_only or keywords.test_declarations
                or keywords.support_matches
            ):
                gaps.append(kind)
    return tuple(gaps)


def find_related_source(
    state: ReviewState,
    snapshot: PullRequestSnapshot,
    criterion_id: str,
    unchanged_files: list[RetrievedFile] | None = None,
    *,
    identifier: str | None = None,
) -> RelatedSource:
    """Find at most one implementation and one test location in eligible loaded source.

    A named compound must occur in order as a whole identifier, allowing spelling
    variants such as snake_case and camelCase. Prose needs two different words,
    at least one directly on the line. Paths and nearby declarations alone never
    qualify. This is a text lookup, without target imports, execution or scoring
    of the criterion. The caller must still request an explicit line selection.
    """
    if state.bundle is None or not state.criteria_revision.confirmed:
        raise ValueError("Related source requires a confirmed active analysis")
    criterion = next((c for c in state.bundle.criteria if c.criterion_id == criterion_id), None)
    if criterion is None:
        raise ValueError("Select a criterion from the active analysis")
    missing = uncited_identifiers(state.bundle, criterion_id)
    test_names = test_definition_identifiers(state.bundle, criterion_id)
    implementation_names = automatic_implementation_gaps(state.bundle, criterion_id).targets
    # Prefer wholly omitted names, then search only the missing type of source.
    targets = missing or implementation_names or test_names
    if identifier is not None and identifier not in (*missing, *implementation_names, *test_names):
        raise ValueError("Choose an uncited identifier or a missing source type for this criterion")
    kinds = _SOURCE_TYPES if targets else related_source_types(state.bundle, criterion_id)
    if not kinds:
        return RelatedSource()
    selected = (identifier,) if identifier else targets
    # A title can leave both source types open for the same identifier.
    # Keep each search limited to names still missing from that type.
    selected_names = set(selected)
    test_lookup = bool(selected_names.intersection(test_names))
    exact_by_kind = {
        kind: {name.casefold() for name in (*missing, *names) if name in selected_names}
        for kind, names in (
            (EvidenceType.IMPLEMENTATION, implementation_names), (EvidenceType.TEST, test_names),
        )
    }
    wanted, identifiers = _terms(criterion.text)
    variants = {} if selected or identifiers else _word_variants(wanted)
    wording: dict[EvidenceType, RelatedLine] = {}
    best: dict[EvidenceType, RelatedLine] = {}
    test_declaration: RelatedLine | None = None
    test_spelling: RelatedLine | None = None
    script_title: RelatedLine | None = None
    title_spelling: RelatedLine | None = None
    spellings: dict[EvidenceType, RelatedLine] = {}
    ranks: dict[EvidenceType, tuple[int, int]] = {}
    examined = weak = 0
    # Same validated source inventory, filtering and physical ordering as the manual selector.
    eligible = _eligible_reference_lines(state, snapshot, unchanged_files)
    for (_, path), lines in groupby(eligible, key=lambda line: (line.source_scope, line.file_path)):
        file = PurePosixPath(path)
        # Leave support files available for manual inspection only.
        if _support_path(file):
            continue
        suffix = file.suffix.casefold()
        supported = _supports_lookup(path, suffix)
        module = wanted & _terms(file.stem)[0]
        declaration: SelectableReferenceLine | None = None
        previous = indent = 0
        previous_go = ""
        closing = ""
        nearby: set[str] = set()
        for index, line in enumerate(lines):
            kind = line.evidence_type
            if kind not in kinds:
                continue
            exact = exact_by_kind[kind]
            if selected and not exact:
                continue
            if test_lookup and kind is EvidenceType.TEST and not supported:
                continue
            examined += 1
            number, raw = line.line_number, line.excerpt
            spelling_code = ""
            if supported or (kind is EvidenceType.IMPLEMENTATION and file.suffix == ".go"):
                raw, spelling_code, closing = _lookup_code(
                    raw, suffix, closing if previous + 1 == number else ""
                )
            if (
                exact and kind is EvidenceType.TEST and suffix == ".py"
                and test_declaration is None and (match := _PYTHON_TEST.match(raw))
            ):
                function, stem = match["name"], match["stem"]
                if function.startswith("test_") and stem.casefold() in exact:
                    test_declaration = RelatedLine(
                        line, index // MAX_REFERENCE_PAGE_LINES,
                        f"Matching Python test name {function}", (stem.casefold(),),
                    )
                elif test_spelling is None and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9]*", stem):
                    name = "_".join(_BOUNDARY.split(stem)).casefold()
                    if name in exact:
                        test_spelling = RelatedLine(
                            line, index // MAX_REFERENCE_PAGE_LINES,
                            f"Possible Python test name for {name} · {function}", (name,),
                        )
            if kind is EvidenceType.TEST and suffix in _SCRIPT_SUFFIXES:
                original = raw
                raw, title, label = _script_references(raw)
                if raw != original:
                    # Never recover helper calls from a discarded title via camelCase lookup.
                    spelling_code = _lookup_code(raw, suffix, "")[1] if raw else ""
                if title and script_title is None:
                    title_words, title_names = _terms(title)
                    if exact:
                        named = exact.intersection(w.casefold() for w in _WORD.findall(title))
                        if not named and title_spelling is None:
                            title_spelling = _title_spelling(title, label, exact, line, index)
                    elif identifiers:
                        named = identifiers & title_names
                    else:
                        named = wanted & title_words
                        if len(named) < 2:
                            named.clear()
                    if named:
                        script_title = RelatedLine(
                            line, index // MAX_REFERENCE_PAGE_LINES,
                            label + " · " + ", ".join(sorted(named)), tuple(sorted(named)),
                        )
            text = raw.lstrip()
            if declaration and (
                previous + 1 != number or number - declaration.line_number > _MAX_CONTEXT_DISTANCE
                or len(raw) - len(text) <= indent
            ):
                declaration = None
            preceding_go = previous_go if previous + 1 == number else ""
            previous_go = raw if suffix == ".go" else ""
            previous = number
            if text.startswith(("#", "//", "/*", "*")):
                continue
            if kind is EvidenceType.TEST and _test_marker_line(path, line.excerpt, preceding_go):
                continue
            if (
                exact and kind is EvidenceType.TEST and test_spelling is None
                and (function := _go_test_name(path, raw))
            ):
                stem = function.removeprefix("Test").removeprefix("_")
                name = "_".join(_BOUNDARY.split(stem)).casefold()
                if name in exact:
                    test_spelling = RelatedLine(
                        line, index // MAX_REFERENCE_PAGE_LINES,
                        f"Possible Go test name for {name} · {function}", (name,),
                    )
            # Partial matches use the same whole tokens as the original exact search.
            if exact:
                matches = exact.intersection(token.casefold() for token in _WORD.findall(raw))
                if matches and (kind not in best or len(matches) > len(best[kind].names)):
                    best[kind] = RelatedLine(
                        line, index // MAX_REFERENCE_PAGE_LINES,
                        "Matching identifier " + ", ".join(sorted(matches)), tuple(sorted(matches)),
                    )
                elif spelling_code and kind not in best and kind not in spellings:
                    # Keep spelling suggestions below exact references and declared test names.
                    for token in _spelling_identifiers(spelling_code, file, kind):
                        name = "_".join(_BOUNDARY.split(token)).casefold()
                        if name in exact:
                            spellings[kind] = RelatedLine(
                                line, index // MAX_REFERENCE_PAGE_LINES,
                                f"Possible spelling of {name} · {token}", (name,),
                            )
                            break
                continue
            header = _DECLARATION.match(raw) if file.suffix in {".py", ".pyi"} else None
            if header:
                declaration = line
                indent = len(raw) - len(text)
                nearby = wanted & _terms(header[1])[0]
            terms, names = _terms(raw, test=kind is EvidenceType.TEST)
            direct = wanted & terms
            matches = identifiers & names
            if not direct and not matches:
                continue
            context = nearby - direct if declaration and line != declaration else set()
            filename = module - direct - context
            if (identifiers and not matches) or (
                not identifiers and len(direct | context | filename) < 2
            ):
                if variants and len(direct) == 1:
                    # Never combine two variants or count two forms of the same word.
                    other = min(
                        (w for w in terms if w in variants and variants[w] not in direct),
                        default=None,
                    )
                    if other and kind not in wording:
                        wording[kind] = RelatedLine(
                            line, index // MAX_REFERENCE_PAGE_LINES,
                            f"Line matches {next(iter(direct))} · possible wording variant "
                            f"of {variants[other]}: {other}", tuple(sorted(names)),
                        )
                    if other:
                        continue
                weak += 1
                continue
            # Stable tie-breaks follow the manual selector's scope, path and line order.
            rank = (len(matches), len(direct))
            if kind in ranks and rank <= ranks[kind]:
                continue
            if matches:
                reason = "Matching identifier " + ", ".join(sorted(matches))
            else:
                reason = "Line matches " + ", ".join(sorted(direct))
                if context and declaration:
                    reason += (
                        f" · nearby declaration on line {declaration.line_number} matches "
                        + ", ".join(sorted(context))
                    )
                if filename:
                    reason += " · file name matches " + ", ".join(sorted(filename))
            best[kind] = RelatedLine(
                line, index // MAX_REFERENCE_PAGE_LINES, reason, tuple(sorted(names)),
            )
            ranks[kind] = rank
    # A whole-token test reference outranks a matching declaration, even if found later.
    if test_declaration:
        best.setdefault(EvidenceType.TEST, test_declaration)
    for kind, spelling in spellings.items():
        best.setdefault(kind, spelling)
    if test_spelling:
        best.setdefault(EvidenceType.TEST, test_spelling)
    if script_title:
        best.setdefault(EvidenceType.TEST, script_title)
    elif title_spelling:
        best.setdefault(EvidenceType.TEST, title_spelling)
    for kind, hint in wording.items():
        best.setdefault(kind, hint)
    return RelatedSource(tuple(best[k] for k in kinds if k in best), examined, weak)
