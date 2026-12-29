"""In-memory JUnit name lookup. No outcomes, evidence credit or saved assignments."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from itertools import pairwise
from math import fsum, log, sqrt

from scopeproof_core.importers.ci_attempt import (
    NUMERIC_EXCLUSION,
    SYMBOLIC_LIMIT,
    JUnitOperators,
    JUnitVariant,
    ParsedCIAttempt,
    is_opaque_junit_id,
    junit_display_label,
)
from scopeproof_core.reviews.related_source import cited_test_declarations
from scopeproof_core.schemas.models import EvidenceItem, ReviewBundle

_JUNIT_ID = re.compile(r"junit\.([a-zA-Z0-9_.-]{1,120})\.[0-9a-f]{24}")
_WORD = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^a-zA-Z]|$)|[A-Z]?[a-z]+")
_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_NAME_PARTS = re.compile(_WORD.pattern + "|" + _NUMBER)
_DECIMAL_POINT = re.compile(r"(?<=[0-9])\.(?=[0-9])")
_FORMATS = frozenset({"csv", "tsv", "json", "xml", "pdf", "xlsx", "docx"})
_METHODS = frozenset({"get", "head", "post", "put", "patch", "delete", "options"})
_HTTP_CONTEXT = frozenset({"http", "https", "endpoint", "endpoints"})
_METHOD_PATH = re.compile(r"\b(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS)\s+/\S*")
_HTTP_REASON = "Check conflicting HTTP status codes in the name, requirement or saved examples"
_LIMIT_REASON = "Check different numeric limits in the name, requirement or saved examples"
_SCOPE_REASON = "Check different rate scopes in the name, requirement or saved examples"
_WINDOW_REASON = "Check different numeric limits · rate windows differ"
_EXCLUSION_REASON = "Check different numeric exclusions in the name, requirement or saved examples"
# Inspect the adjacent unit and an explicit rate period without consuming the
# next limit. JUnit labels can use an underscore in place of a space.
_QUALIFIER = r"(?=(?:[\s_]*(?!per(?![a-z]))([a-z]+))?(?:[\s_]+per[\s_]+([a-z]+))?)"
_EXCLUDED_VALUE = re.compile(
    NUMERIC_EXCLUSION.pattern + rf"\s*(-?{_NUMBER})" + _QUALIFIER, re.IGNORECASE,
)
_LIMIT_WORDS = {
    "inclusive upper": (
        "at most", "up to", "within", "max", "maximum", "limit", "limit to", "limited to",
        "less than or equal to",
    ),
    "inclusive lower": ("at least", "min", "minimum", "greater than or equal to"),
    "exclusive upper": ("under", "below", "less than", "fewer than"),
    "exclusive lower": ("over", "above", "more than", "greater than"),
    "exact": ("exactly",),
}
_LIMIT_KIND = {word: kind for kind, words in _LIMIT_WORDS.items() for word in words}
_HTTP_STATUS = re.compile(
    r"\b(?:http(?: response)?(?: status)?|status)(?: code)?(?: is)? "
    r"(?:(" + "|".join(_LIMIT_KIND) + r")(?: of| is)? )?([1-5][0-9]{2})\b"
)
_ALTERNATE_STATUS = re.compile(r" or ([1-5][0-9]{2})(?= ([a-z]*)|$)")
_COMPARATORS = {
    "<": "under", "<=": "at most", "≤": "at most",
    ">": "over", ">=": "at least", "≥": "at least",
    "==": "exactly", "===": "exactly",
}
# The veto pass keeps binary unit symbols together and treats a hyphen
# following a word (max-10) as a separator, unlike a leading sign (max -10).
_LIMIT_PARTS = re.compile(
    r"(?i:[kmgt]ib)(?![a-zA-Z])|(?<![a-zA-Z0-9])-" + _NUMBER + "|" + _NAME_PARTS.pattern
)
_LIMIT = re.compile(
    r"\b(" + "|".join(_LIMIT_KIND) + rf")(?: of| is)? (-?{_NUMBER}(?: -?{_NUMBER})*)\b"
    + _QUALIFIER
)
# "10 or fewer files" and "10 files or fewer" both include the endpoint.
# A following "than" instead introduces a separate comparison.
_POSTFIX_LIMIT = re.compile(
    rf"(?<!\S)(-?{_NUMBER}) (?:or (more|fewer|less) ([a-z]+)|"
    r"([a-z]+) or (more|fewer|less)(?! than\b))(?: per ([a-z]+))?(?= |$)"
)
_BETWEEN = re.compile(
    rf"\bbetween (-?{_NUMBER}) (?:([a-z]+) )?and (-?{_NUMBER})\b" + _QUALIFIER
)
# Keep units as qualifications only. A missing unit cannot identify a match.
_UNIT = {
    alias: unit for unit, aliases in {
        "ms": ("ms", "millisecond", "milliseconds"),
        "s": ("s", "sec", "secs", "second", "seconds"),
        "min": ("min", "mins", "minute", "minutes"),
        "h": ("h", "hr", "hrs", "hour", "hours"),
        "day": ("day", "days"),
        "week": ("week", "weeks"),
        "month": ("month", "months"),
        "year": ("year", "years"),
        "b": ("byte", "bytes"),
        "kb": ("kb", "kilobyte", "kilobytes"),
        "mb": ("mb", "megabyte", "megabytes"),
        "gb": ("gb", "gigabyte", "gigabytes"),
        "tb": ("tb", "terabyte", "terabytes"),
        "kib": ("kib", "kibibyte", "kibibytes"),
        "mib": ("mib", "mebibyte", "mebibytes"),
        "gib": ("gib", "gibibyte", "gibibytes"),
        "tib": ("tib", "tebibyte", "tebibytes"),
    }.items() for alias in aliases
}
_DURATIONS = {"ms", "s", "min", "h", "day", "week", "month", "year"}
_SCOPES = {"account", "user", "client", "tenant", "device", "workspace", "project", "key"}
# Preserve both qualifiers regardless of their order. These terms can only veto a link.
_RATE = re.compile(
    rf"(?<!\S)(-?{_NUMBER})(?: (?:or (?:more|less|fewer) )?((?!per )[a-z]+)"
    r"(?: or (?:more|less|fewer))?)? per ([a-z]+)(?: per ([a-z]+))?(?= |$)"
)
# Keep the measured quantity separate from its time window. A missing noun
# cannot erase a conflicting window or imply that a report counted the same thing.
_MEASURE = {
    **_UNIT,
    **{
        form: noun for noun in (
            "file", "attachment", "row", "record", "item", "page", "request", "character",
            "selection", "attempt", "entry", "retry",
        )
        for form in (noun, noun[:-1] + "ies" if noun.endswith("y") else noun + "s")
    },
}
# Limit this exception to an explicit amount and known measure. Preserve every
# other negation, including one in the action beside the numeric comparison.
_NEGATED_BOUND = re.compile(
    r"(?<![a-z0-9])(?:no|not)[ _]+(more|fewer|less)[ _]+than"
    rf"(?=[ _]+{_NUMBER}[ _]+(?:{'|'.join(_MEASURE)})(?![a-z0-9]))", re.IGNORECASE,
)
_MAX_OVERLAPS = 5
_NEGATION = {"no", "not", "never", "without", "cannot", "neither", "nor"}
# JUnit display IDs replace apostrophes with underscores.
_CONTRACTION = re.compile(
    r"(?:can|won|don|doesn|didn|isn|aren|wasn|weren|mustn|shouldn|couldn|wouldn|hasn|haven|hadn)"
    r"['\u2019_]t(?![a-z])", re.IGNORECASE,
)
_NEGATION_REASON = "Check negation in the test name, requirement or saved examples"
_ACTION_REASON = "Check opposing actions, states or conditions in the name, rule or saved examples"
_CONDITION_WORDS = {"if", "when", "whenever"}
# Exact words only. These contrasts can veto a hint, never add similarity or evidence.
_ACTION_PAIRS = (
    (
        {"allow", "allows", "allowed", "allowing", "permit", "permits", "permitted",
         "permitting", "accept", "accepts", "accepted", "accepting"},
        {"deny", "denies", "denied", "denying", "reject", "rejects", "rejected", "rejecting",
         "forbid", "forbids", "forbidden", "block", "blocks", "blocked", "blocking",
         "disallow", "disallows", "disallowed", "disallowing"},
    ),
    ({"true"}, {"false"}),
    ({"valid"}, {"invalid"}),
    ({"public"}, {"private"}),
    ({"active"}, {"inactive"}),
    ({"locked"}, {"unlocked"}),
    ({"required"}, {"optional"}),
    ({"authenticated", "signed in", "logged in"},
     {"unauthenticated", "signed out", "logged out"}),
    ({"authorized", "authorised"}, {"unauthorized", "unauthorised"}),
    ({"success", "successful", "succeeds", "succeeded", "succeed"},
     {"failure", "unsuccessful", "fails", "failed", "fail"}),
    ({"enable", "enables", "enabled", "enabling"},
     {"disable", "disables", "disabled", "disabling"}),
    ({"import", "imports", "imported", "importing"},
     {"export", "exports", "exported", "exporting"}),
    ({"upload", "uploads", "uploaded", "uploading"},
     {"download", "downloads", "downloaded", "downloading"}),
    ({"inclusive"}, {"exclusive"}),
    ({"before"}, {"after"}),
    (_CONDITION_WORDS, {"unless", "except if", "except when", "except whenever"}),
    ({"include", "includes", "included", "including"},
     {"exclude", "excludes", "excluded", "excluding"}),
    ({"show", "shows", "showed", "shown", "showing", "visible"},
     {"hide", "hides", "hid", "hidden", "hiding", "invisible"}),
)
_ACTION_WORDS = frozenset().union(
    *(side for pair in _ACTION_PAIRS for side in pair)
) - _CONDITION_WORDS
_COMMON = {
    "all", "and", "are", "can", "case", "check", "checks", "current", "does", "for",
    "from", "has", "have", "junit", "must", "only", "pytest", "should", "shows",
    "suite", "test", "tests", "that", "the", "then", "this", "use", "user", "users",
    "verify", "when", "with",
}


@dataclass(frozen=True)
class WordingOverlap:
    criterion_id: str
    words: tuple[str, ...]


@dataclass(frozen=True)
class CompetingWording(WordingOverlap):
    distinct: tuple[str, ...]


@dataclass(frozen=True)
class RequirementSuggestion(WordingOverlap):
    examples: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Numbers:
    statuses: frozenset[tuple[str, str]]
    limits: frozenset[tuple[str, str]]
    units: frozenset[tuple[str, str, str]]
    measures: frozenset[tuple[str, str, str]]
    exclusions: frozenset[tuple[str, str]]
    negated_bound: bool
    unresolved_rate: bool
    scopes: frozenset[tuple[str, str]]
    windows: frozenset[tuple[str, str]]
    scoped_windows: frozenset[tuple[str, str, str]]
    rate_terms: dict[tuple[str, str, str], frozenset[str]]

    def different_bound(self, other: _Numbers) -> bool:
        return (
            self.unresolved_rate or other.unresolved_rate or not self.measures
            or self.limits != other.limits or self.measures != other.measures
            or self.units != other.units
        )

    def conflict(self, *others: _Numbers) -> str | None:
        # Only reconcile "no more than" with an equivalent, explicit bound.
        if any((self.negated_bound or n.negated_bound) and self.different_bound(n) for n in others):
            return _LIMIT_REASON
        if self.statuses and any(n.statuses and n.statuses != self.statuses for n in others):
            return _HTTP_REASON
        # A case excluding a value cannot support a plain or differently excluded claim.
        if any(n.exclusions != self.exclusions for n in others):
            return _EXCLUSION_REASON
        if self.limits and any(n.limits and n.limits != self.limits for n in others):
            return _LIMIT_REASON
        if self.scopes and any(n.scopes and n.scopes != self.scopes for n in others):
            return _SCOPE_REASON
        if self.windows and any(n.windows and n.windows != self.windows for n in others):
            return _WINDOW_REASON
        if self.scoped_windows and any(
            n.scoped_windows and n.scoped_windows != self.scoped_windows for n in others
        ):
            return _SCOPE_REASON
        # Compare only explicit terms for the same amount and qualifier.
        # An absent operator or noun cannot establish a contradiction.
        for other in others:
            if any(
                self.rate_terms[key] != other.rate_terms[key]
                for key in self.rate_terms.keys() & other.rate_terms.keys()
            ):
                return _LIMIT_REASON
        if self.units and any(n.units and n.units != self.units for n in others):
            return _LIMIT_REASON
        if self.measures and any(n.measures and n.measures != self.measures for n in others):
            return _LIMIT_REASON
        return None


def _qualification(unit: str, period: str, *, exclusion: bool = False) -> str:
    """Recognize explicit time windows only. No conversion or inferred rate."""
    measure = (_MEASURE if exclusion else _UNIT).get(unit.lower(), "")
    duration = _UNIT.get(period.lower())
    if duration in _DURATIONS:
        return f"{measure}/{duration}"
    return measure


def _normalize_amount(value: str) -> str:
    # Never round, convert units or interpret multi-number phrases as a single quantity.
    return value.rstrip("0").rstrip(".") if "." in value and " " not in value else value


def _status_claims(text: str) -> frozenset[tuple[str, str]]:
    """Read 'HTTP 200 or 403' like repeated exact claims, excluding measurements."""
    claims = set()
    for match in _HTTP_STATUS.finditer(text):
        kind = _LIMIT_KIND.get(match[1], "exact")
        claims.add((kind, match[2]))
        if kind != "exact":
            continue
        end = match.end()
        while alternative := _ALTERNATE_STATUS.match(text, end):
            if alternative[2] in _UNIT:
                break
            claims.add(("exact", alternative[1]))
            end = alternative.end()
    return frozenset(claims)


def _features(value: str) -> tuple[frozenset[str], bool, _Numbers, frozenset[str]]:
    """Numbers may veto a suggestion. Never use their values to rank or break ties."""
    value = _CONTRACTION.sub(" not ", value)
    parts = [w.lower() for w in _NAME_PARTS.findall(value)]
    words = {w for w in parts if w.isalpha()}
    terms = frozenset(w for w in words - _NEGATION - _COMMON if len(w) >= 3)
    # Expand only for numeric vetoes. Inserted words cannot change the wording
    # score, override a conflicting HTTP code or help resolve a tie.
    expanded, negated_bounds = _NEGATED_BOUND.subn(
        lambda m: "at most" if m[1].lower() == "more" else "at least", value,
    )
    expanded = SYMBOLIC_LIMIT.sub(lambda m: f" {_COMPARATORS[m[0]]} ", expanded)
    limit_text = " ".join(w.lower() for w in _LIMIT_PARTS.findall(expanded.replace("\u2212", "-")))
    # An explicit HTTP equality and a bare status code are the same status
    # claim. Neither supplies a second limit alongside a duration or size.
    measurements = _HTTP_STATUS.sub(lambda m: " " if m[1] == "exactly" else m[0], limit_text)
    limits = []
    bound_at = {}
    for match in _LIMIT.finditer(measurements):
        word, n, unit, period = match.groups("")
        kind = _LIMIT_KIND[word]
        bound_at[match.start(2)] = kind
        limits.append((
            kind, _normalize_amount(n), _qualification(unit, period), _MEASURE.get(unit),
        ))
    for match in _POSTFIX_LIMIT.finditer(measurements):
        n, modifier, unit, noun, trailing, period = match.groups("")
        measure = unit or noun
        if measure not in _MEASURE:
            continue
        kind = "inclusive lower" if (modifier or trailing) == "more" else "inclusive upper"
        bound_at[match.start(1)] = kind
        limits.append((
            kind, _normalize_amount(n), _qualification(measure, period), _MEASURE[measure],
        ))
    for first, first_unit, last, last_unit, period in _BETWEEN.findall(measurements):
        if first_unit and first_unit not in _MEASURE:
            continue
        # Keep each pair intact, including its order. "Between" does not tell
        # us whether the endpoints count. A trailing unit can qualify both.
        pair = f"{_normalize_amount(first)}..{_normalize_amount(last)}"
        for side, unit in (("first", first_unit or last_unit), ("last", last_unit)):
            limits.append((
                f"between {side}", pair, _qualification(unit, period), _MEASURE.get(unit),
            ))
    scopes, windows, scoped_windows = set(), set(), set()
    rate_terms: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for match in _RATE.finditer(measurements):
        amount, noun, first, second = match.groups("")
        n = _normalize_amount(amount)
        labels = {first, second}
        named = labels & _SCOPES
        durations = {_UNIT[p] for p in labels if _UNIT.get(p) in _DURATIONS}
        # Equal counts can hide a swapped maximum/minimum or measured noun.
        pairs = {f"{scope}/{window}" for scope in named for window in durations}
        for qualifier in named | durations | pairs:
            if bound := bound_at.get(match.start(1)):
                rate_terms[n, qualifier, "bound"].add(bound)
            if noun in _MEASURE:
                rate_terms[n, qualifier, "measure"].add(_MEASURE[noun])
        scopes.update((n, scope) for scope in named)
        windows.update((n, window) for window in durations)
        # Two rates can have identical counts and still swap their time windows.
        scoped_windows.update((n, scope, window) for scope in named for window in durations)
    numbers = _Numbers(
        # Keep the operator attached to the status code. A separate duration
        # or size limit on the same line must not qualify an exact status.
        _status_claims(limit_text),
        frozenset((kind, n) for kind, n, _, _ in limits),
        frozenset((kind, n, u) for kind, n, u, _ in limits if u),
        frozenset((kind, n, m) for kind, n, _, m in limits if m),
        frozenset(
            (_normalize_amount(n), _qualification(unit, period, exclusion=True))
            for n, unit, period in _EXCLUDED_VALUE.findall(value.replace("\u2212", "-"))
        ),
        negated_bound=bool(negated_bounds),
        # A missing or unknown rate period must not turn a negated bound
        # into an unqualified match ("per account" versus a total count).
        unresolved_rate=parts.count("per") > sum("/" in unit for _, _, unit, _ in limits),
        scopes=frozenset(scopes), windows=frozenset(windows),
        scoped_windows=frozenset(scoped_windows),
        rate_terms={key: frozenset(values) for key, values in rate_terms.items()},
    )
    # Common words such as "shows" can contradict a mapping even when excluded
    # from both the wording score and the saved-example similarity calculation.
    # Require adjacent words for session states. "Out of order" alone says
    # nothing about sign-in, and a phrase must never supply a scoring term.
    actions = words & _ACTION_WORDS
    # "Except when" is one exclusion. Counting "when" separately would make
    # even an identical title look self-contradictory.
    actions.update(
        f"except {word}" if i and parts[i - 1] == "except" else word
        for i, word in enumerate(parts) if word in _CONDITION_WORDS
    )
    actions.update(
        f"{verb} {direction}" for verb, direction in pairwise(parts)
        if verb in {"signed", "logged"} and direction in {"in", "out"}
    )
    negated = bool(_NEGATION.intersection(limit_text.split() if negated_bounds else words))
    return terms, negated, numbers, frozenset(actions)


@dataclass(frozen=True)
class _Example:
    test_id: str
    criterion_id: str
    words: frozenset[str]
    options: frozenset[str]
    negated: bool
    numbers: _Numbers
    actions: frozenset[str]
    disputed: bool
    same_label_ids: tuple[str, ...]
    uncertain_suffix: bool
    incomplete: bool


@dataclass(frozen=True)
class SuggestionReview:
    reason: str
    hint: RequirementSuggestion | None = None
    overlaps: tuple[CompetingWording, ...] = ()
    same_name_ids: tuple[str, ...] = ()
    # Saved criterion and test IDs for inspection only, never assignment candidates.
    saved_conflicts: tuple[tuple[str, str], ...] = ()
    edited_examples: tuple[str, ...] = ()
    ambiguous_examples: tuple[str, ...] = ()
    checked_examples: tuple[tuple[str, str], ...] = ()
    wording_conflict: WordingOverlap | None = None


def _link_options(value: str, terms: frozenset[str]) -> frozenset[str]:
    """Use method words only with an explicit HTTP context, never a suite name."""
    options = terms & _FORMATS
    methods = terms & _METHODS
    if not methods:
        return options
    # Ignore path components such as /post in GET /post. Keep methods
    # preceding the route, including alternatives such as GET or POST.
    if "/" in value and _METHOD_PATH.search(value):
        remaining = _METHOD_PATH.sub(r"\1", value)
        return options | methods.intersection(word.lower() for word in _WORD.findall(remaining))
    return options | methods if terms & _HTTP_CONTEXT else options


def _different_options(*groups: frozenset[str]) -> str | None:
    """A missing qualifier adds no restriction. A shared option permits further checks."""
    for label, choices in (("file formats", _FORMATS), ("HTTP methods", _METHODS)):
        common = choices
        seen: set[str] = set()
        for words in groups:
            if given := words & choices:
                common &= given
                seen.update(given)
        if not common:
            return f"Check different {label} · " + " / ".join(sorted(seen)).upper()
    return None


def _opposing(actions: frozenset[str]) -> str | None:
    """Name one deterministic pair of recognized words without copying raw titles."""
    for left, right in _ACTION_PAIRS:
        if (positive := actions & left) and (negative := actions & right):
            return f"{min(positive)} / {min(negative)}"
    return None


def _neighbors(
    words: frozenset[str], negated: bool, numbers: _Numbers, examples: list[_Example],
    criterion_numbers: dict[str, _Numbers], *, wording_match: str | None,
    actions: frozenset[str], criterion_actions: dict[str, frozenset[str]],
    options: frozenset[str], criterion_options: dict[str, frozenset[str]],
) -> SuggestionReview | None:
    """Two nearest distinct names by Jaccard similarity. Veto any competing close label."""
    similar: list[tuple[_Example, float]] = []
    for example in examples:
        overlap = len(words & example.words)
        if overlap < 2:
            continue
        size = len(words) + len(example.words) - overlap
        if 2 * overlap < size:
            continue
        similar.append((example, overlap / size))
    if not similar:
        return None
    edited = {item.test_id for item, _ in similar if item.disputed}
    if edited:
        if len(edited) > _MAX_OVERLAPS:
            return SuggestionReview(
                f"{len(edited)} similar saved assignments were edited. Check the draft links."
            )
        return SuggestionReview(
            "Similar saved links were edited. Compare the draft with the saved assignments.",
            edited_examples=tuple(sorted(edited)),
        )

    def withhold(reason: str) -> SuggestionReview:
        # The conflict may span several names and the confirmed wording. Show
        # the complete comparison group, never a ranked subset or a guessed culprit.
        if len(similar) > _MAX_OVERLAPS:
            return SuggestionReview(f"{reason} · {len(similar)} similar saved links")
        links = tuple(sorted((item.criterion_id, item.test_id) for item, _ in similar))
        return SuggestionReview(reason, checked_examples=links)

    if any(item.incomplete for item, _ in similar):
        return withhold("A similar saved test name is incomplete. Check its report.")
    if any(item.negated != negated for item, _ in similar):
        return withhold(_NEGATION_REASON)
    label = similar[0][0].criterion_id
    if any(item.criterion_id != label for item, _ in similar):
        # Do not display a ranked or incomplete subset of a disagreement.
        if len(similar) > _MAX_OVERLAPS:
            return SuggestionReview(
                f"{len(similar)} similar saved links point to different requirements. "
                "Check the saved assignments."
            )
        return SuggestionReview(
            "Similar saved tests point to different requirements",
            saved_conflicts=tuple(sorted((item.criterion_id, item.test_id) for item, _ in similar)),
        )

    if reason := _different_options(
        options, criterion_options[label], *(item.options for item, _ in similar),
    ):
        return withhold(reason)
    # Check all original names before merging claims so a missing measure
    # cannot inherit a compatible bound from a previously visited example.
    group = [numbers, criterion_numbers[label], *(item.numbers for item, _ in similar)]
    if any(item.negated_bound for item in group) and any(numbers.different_bound(n) for n in group):
        return withhold(_LIMIT_REASON)
    nearest: dict[frozenset[str], tuple[float, str]] = {}
    uncertain = False
    collisions: dict[str, tuple[str, ...]] = {}
    for example, similarity in similar:
        # A neutral test name cannot bridge two mutually exclusive saved examples.
        actions = actions | example.actions | criterion_actions[label]
        if pair := _opposing(actions):
            return withhold(f"{_ACTION_REASON} · {pair}")
        # An unnumbered name must not bridge incompatible saved cases.
        for claims in (example.numbers, criterion_numbers[label]):
            if reason := numbers.conflict(claims):
                return withhold(reason)
            numbers = _Numbers(
                numbers.statuses or claims.statuses, numbers.limits or claims.limits,
                numbers.units or claims.units, numbers.measures or claims.measures,
                numbers.exclusions, numbers.negated_bound or claims.negated_bound,
                numbers.unresolved_rate or claims.unresolved_rate,
                numbers.scopes or claims.scopes, numbers.windows or claims.windows,
                numbers.scoped_windows or claims.scoped_windows,
                numbers.rate_terms | claims.rate_terms,
            )
        # Keep vetoes above even when the saved name no longer identifies one case.
        if len(example.same_label_ids) > 1:
            collisions[example.same_label_ids[0]] = example.same_label_ids
            continue
        # A saved label ending in "_" may come from a closing parameter bracket.
        # It can still contradict a link but cannot establish an independent example.
        if example.uncertain_suffix:
            uncertain = True
            continue
        candidate = (-similarity, example.test_id)
        nearest[example.words] = min(candidate, nearest.get(example.words, candidate))
    if len(nearest) < 2:
        if collisions and label != wording_match:
            count = sum(map(len, collisions.values()))
            return SuggestionReview(
                f"{count} IDs share displayed names with similar saved examples. "
                "Check the suite, file and case before using these links.",
                ambiguous_examples=tuple(sorted(
                    test for group in collisions.values() for test in group
                )) if count <= _MAX_OVERLAPS else (),
            )
        if uncertain and label != wording_match:
            return withhold(
                "Saved names may be parameter variants. Check two independent test cases."
            )
        return None
    first, second = sorted(nearest, key=nearest.get)[:2]
    shared = words & first & second
    if len(shared) < 2:
        return None
    return SuggestionReview(
        "Two similar saved test names",
        RequirementSuggestion(
            label, tuple(sorted(shared)), (nearest[first][1], nearest[second][1]),
        ),
    )


def saved_test_declarations(
    bundle: ReviewBundle, test_ids: list[str], *, name_sha256: dict[str, str] | None = None,
    variants: dict[str, JUnitVariant] | None = None,
) -> dict[str, tuple[EvidenceItem, ...]]:
    """Use original titles for uploads. Saved IDs only support normalized label hints."""
    test_ids = [test for test in test_ids if not is_opaque_junit_id(test)]
    if not any(test.startswith("junit.") for test in test_ids):
        return {}
    declarations = cited_test_declarations(bundle)
    if name_sha256 is not None:
        by_digest = {sha256(name.encode()).hexdigest(): hits for name, hits in declarations.items()}
        hits_by_id = {}
        for test in test_ids:
            if not _JUNIT_ID.fullmatch(test) or test not in name_sha256:
                continue
            hits = by_digest.get(name_sha256[test])
            if not hits and variants and test in variants and variants[test].pytest_style:
                # A literal script title wins. Only Python definitions are candidates
                # after dropping a bracketed parameter from the actual uploaded name.
                hits = tuple(
                    item for item in by_digest.get(variants[test].function_sha256, ())
                    if item.file_path.endswith(".py")
                )
            if hits:
                hits_by_id[test] = hits
        return hits_by_id
    # Saved reports lose original case names. Keep all possible matches, never
    # resolve a collision by order or mistake a suite label for part of a title.
    by_label: dict[str, list[EvidenceItem]] = defaultdict(list)
    for name in sorted(declarations):
        label = junit_display_label(name)
        if "." not in label and any(c.isalnum() for c in label):
            by_label[label].extend(declarations[name])
    matches = {}
    for test in test_ids:
        if match := _JUNIT_ID.fullmatch(test):
            suffix = match[1].rpartition(".")[2]
            if suffix in by_label:
                matches[test] = tuple(by_label[suffix])
    return matches


def suggest_requirements(
    bundle: ReviewBundle, test_ids: list[str], *, saved: dict[str, list[str]] | None = None,
) -> dict[str, RequirementSuggestion]:
    """Return only actionable reading suggestions, never a mapping."""
    reviews = review_suggestions(bundle, test_ids, saved=saved)
    return {test: result.hint for test, result in reviews.items() if result.hint is not None}


_INCOMPLETE = "The displayed test name is incomplete. Inspect the original report."
_UNCERTAIN_PARAMETERS = "Bracketed inputs are ambiguous. Check the original case and assertions."


def _case_parts(
    label: str, variant: JUnitVariant | None, title_length: int | None,
    operators: JUnitOperators,
) -> tuple[str, str, str] | None:
    if title_length is not None and not 0 < title_length <= len(label):
        return None
    # Split before the parameter. A decimal point is not a suite separator.
    end = len(label) - variant.suffix_length if variant else len(label)
    if title_length and not variant:
        # A point between digits in a known title is not a class separator.
        # Never cross the measured boundary, even for a class ending in a digit.
        measured = label[-title_length:]
        tail = _DECIMAL_POINT.sub("_", measured).rpartition(".")[2]
        name = measured[-len(tail):] if tail else ""
        prefix = label[:len(label) - len(name)].removesuffix(".")
    else:
        prefix, _, name = label[:end].rpartition(".")
    if variant and sha256(name.encode()).hexdigest() != variant.function_sha256:
        return None
    # Preserve the original scoring terms. Only vetoes may use extra wording
    # from the case title. Never read the suite or class as part of a claim.
    title = label[-title_length:] if title_length else name + label[end:]
    # Restore comparisons only in the veto pass, never in the scoring terms.
    for offset, sign in reversed(operators):
        if not title_length or not 0 < offset < title_length:
            return None
        if not re.match(r"[-\u2212]?[0-9]", title[offset:]):
            return None
        title = title[:offset] + sign + title[offset:]
    return prefix, name, title


@dataclass(frozen=True)
class AssignedNameCaution:
    test_id: str
    criterion_id: str
    words: tuple[str, ...]
    reason: str


def searchable_titles(attempt: ParsedCIAttempt) -> Iterator[tuple[str, list[str]]]:
    """Yield complete title tokens without suite, class or parameters."""
    for test in attempt.junit_name_sha256.keys() - attempt.junit_uncertain_parameters:
        match = _JUNIT_ID.fullmatch(test)
        if not match or is_opaque_junit_id(test) or test not in attempt.junit_title_lengths:
            continue
        parts = _case_parts(
            match[1], attempt.junit_variants.get(test), attempt.junit_title_lengths[test],
            attempt.junit_title_operators.get(test, ()),
        )
        if not parts:
            continue
        yield test, [word.lower() for word in _NAME_PARTS.findall(parts[1])]


def matching_titles(attempt: ParsedCIAttempt, words: list[str]) -> set[str]:
    """Find adjacent complete title tokens. Ignore result, suite, class and parameters."""
    expected = _NAME_PARTS.findall("_".join(words))
    if not expected:
        return set()
    found = set()
    for test, tokens in searchable_titles(attempt):
        if any(tokens[i:i + len(expected)] == expected for i in range(len(tokens))):
            found.add(test)
    return found


def _display_ids(tests: frozenset[str]) -> dict[str, tuple[str, ...]]:
    by_label: dict[str, list[str]] = defaultdict(list)
    for test in sorted(tests):
        if match := _JUNIT_ID.fullmatch(test):
            by_label[match[1]].append(test)
    return {label: tuple(ids) for label, ids in by_label.items()}


def _identity_caution(test: str, ids: tuple[str, ...], *, include_related_ids: bool) -> str:
    if len(ids) < 2:
        return ""
    if include_related_ids and len(ids) == 2:
        other = ids[1] if ids[0] == test else ids[0]
        return f"Same displayed name as {other}. Check both IDs separately."
    return f"{len(ids)} distinct IDs share this displayed name. Check each case separately."


def assigned_name_cautions(
    bundle: ReviewBundle, mapping: dict[str, list[str]], *,
    named_ids: frozenset[str], variants: dict[str, JUnitVariant],
    title_lengths: dict[str, int] | None = None,
    title_operators: dict[str, JUnitOperators] | None = None,
    uncertain_parameters: frozenset[str] = frozenset(),
    include_related_ids: bool = True,
) -> tuple[AssignedNameCaution, ...]:
    """Spot conflicting wording on actual links without ranking alternatives or using outcomes."""
    if not bundle.review.can_analyze:
        return ()
    display_ids = _display_ids(named_ids.union(*mapping.values()))
    checks = []
    for criterion in bundle.criteria:
        cid = criterion.criterion_id
        linked = named_ids.intersection(mapping.get(cid, ()))
        if not linked:
            continue
        terms, negated, numbers, actions = _features(criterion.text)
        options = _link_options(criterion.text, terms)
        for test in sorted(linked):
            match = _JUNIT_ID.fullmatch(test)
            if not match or is_opaque_junit_id(test):
                continue
            identity = _identity_caution(
                test, display_ids[match[1]], include_related_ids=include_related_ids,
            )
            if test in uncertain_parameters:
                reason = " · ".join(filter(None, (identity, _UNCERTAIN_PARAMETERS)))
                checks.append(AssignedNameCaution(test, cid, (), reason))
                continue
            parts = _case_parts(
                match[1], variants.get(test), (title_lengths or {}).get(test),
                (title_operators or {}).get(test, ()),
            )
            if not parts:
                reason = " · ".join(filter(None, (identity, _INCOMPLETE)))
                checks.append(AssignedNameCaution(test, cid, (), reason))
                continue
            _, name, title = parts
            # A parameter can be a reason to look closer, never the basis for overlap.
            words, negative, claims, verbs = _features(name)
            shared = words & terms
            if len(shared) < 2:
                if identity:
                    checks.append(AssignedNameCaution(test, cid, (), identity))
                continue
            title_terms = words
            if title != name:
                title_terms, negative, claims, verbs = _features(title)
            if negative != negated:
                reason = "Check negation in the test name and requirement"
            elif pair := _opposing(verbs | actions):
                reason = f"Check opposing actions, states or conditions in this link · {pair}"
            elif mismatch := _different_options(_link_options(title, title_terms), options):
                reason = mismatch
            elif conflict := numbers.conflict(claims):
                reason = {
                    _HTTP_REASON: "Check different HTTP status codes",
                    _EXCLUSION_REASON: "Check different numeric exclusions",
                    _LIMIT_REASON: "Check different numeric limits",
                    _SCOPE_REASON: "Check different rate scopes",
                    _WINDOW_REASON: _WINDOW_REASON,
                }[conflict]
            else:
                reason = ""
            if reason or identity:
                message = " · ".join(filter(None, (identity, reason)))
                checks.append(AssignedNameCaution(test, cid, tuple(sorted(shared)), message))
    return tuple(checks)


def _competing_wording(
    competing: list[str], shared: dict[str, set[str]], terms: dict[str, frozenset[str]],
) -> tuple[CompetingWording, ...]:
    """Explain a bounded tie using confirmed wording only, after ranking and vetoes."""
    counts = Counter(word for cid in competing for word in terms[cid])
    rows = []
    for cid in sorted(competing):
        distinct = sorted(word for word in terms[cid] - shared[cid] if counts[word] == 1)
        rows.append(CompetingWording(cid, tuple(sorted(shared[cid])), tuple(distinct[:5])))
    return tuple(rows)


def review_suggestions(
    bundle: ReviewBundle, test_ids: list[str], *, saved: dict[str, list[str]] | None = None,
    prior_ids: frozenset[str] = frozenset(), disputed_ids: frozenset[str] = frozenset(),
    reported_ids: frozenset[str] = frozenset(), variants: dict[str, JUnitVariant] | None = None,
    title_lengths: dict[str, int] | None = None,
    title_operators: dict[str, JUnitOperators] | None = None,
    uncertain_parameters: frozenset[str] = frozenset(),
) -> dict[str, SuggestionReview]:
    """Rank confirmed text by binary TF-IDF cosine similarity and explain abstentions."""
    if not bundle.review.can_analyze:
        return {}
    index: dict[str, list[str]] = defaultdict(list)
    negations = {}
    criterion_numbers = {}
    criterion_actions = {}
    criterion_terms = {}
    criterion_options = {}
    for criterion in bundle.criteria:
        key = criterion.criterion_id
        terms, negations[key], criterion_numbers[key], criterion_actions[key] = _features(
            criterion.text,
        )
        criterion_terms[key] = terms
        criterion_options[key] = _link_options(criterion.text, terms)
        for term in terms:
            index[term].append(criterion.criterion_id)
    weights = {
        term: (1 + log((1 + len(bundle.criteria)) / (1 + len(ids)))) ** 2
        for term, ids in index.items()
    }
    lengths: dict[str, float] = defaultdict(float)
    for term in sorted(index):
        for cid in index[term]:
            lengths[cid] += weights[term]

    # Include linked and filtered cases. Repeated observations of one ID count once.
    known = {test for ids in (saved or {}).values() for test in ids}
    earlier = prior_ids | known
    display_ids = _display_ids(earlier.union(reported_ids, test_ids))
    same_name = {
        label: tuple(test for test in ids if test in earlier)
        for label, ids in display_ids.items() if len(ids) > 1
    }

    examples: dict[str, list[_Example]] = defaultdict(list)
    for cid, ids in (saved or {}).items():
        for test in ids:
            match = _JUNIT_ID.fullmatch(test)
            if match and cid in negations and not is_opaque_junit_id(test):
                # A repeated ID can recover vetoes lost from the saved display label.
                # As for new cases, only the function name supplies similarity terms.
                variant = (variants or {}).get(test)
                parts = _case_parts(
                    match[1], variant, (title_lengths or {}).get(test),
                    (title_operators or {}).get(test, ()),
                )
                if parts:
                    prefix, name, title = parts
                else:
                    prefix, _, name = match[1].rpartition(".")
                    title = name
                words, negated, numbers, actions = _features(name)
                title_terms = words
                if title != name:
                    title_terms, negated, numbers, actions = _features(title)
                examples[prefix].append(_Example(
                    test, cid, words, _link_options(title, title_terms), negated, numbers, actions,
                    disputed=test in disputed_ids,
                    uncertain_suffix=(
                        variant is not None or name.endswith("_") or test in uncertain_parameters
                    ),
                    same_label_ids=display_ids[match[1]], incomplete=parts is None,
                ))

    suggestions = {}
    for test in test_ids:
        match = _JUNIT_ID.fullmatch(test)
        if not match or test in known:
            continue
        if is_opaque_junit_id(test):
            suggestions[test] = SuggestionReview(
                "Opaque ID. Check the original report locally before linking this case."
            )
            continue
        if test in prior_ids:
            suggestions[test] = SuggestionReview("This ID already has a saved assignment")
            continue
        if same_name.get(match[1]):
            suggestions[test] = SuggestionReview(
                "Same displayed name, different ID. Check the original test attributes.",
                same_name_ids=same_name[match[1]],
            )
            continue
        if (count := len(display_ids[match[1]])) > 1:
            suggestions[test] = SuggestionReview(
                f"{count} distinct test IDs share this displayed name. "
                "Check the suite, file and case before linking."
            )
            continue
        if test in uncertain_parameters:
            suggestions[test] = SuggestionReview(_UNCERTAIN_PARAMETERS)
            continue
        variant = variants.get(test) if variants else None
        parts = _case_parts(
            match[1], variant, (title_lengths or {}).get(test),
            (title_operators or {}).get(test, ()),
        )
        if not parts:
            suggestions[test] = SuggestionReview(
                "The parameterized function name is incomplete. Inspect the original report."
                if variant else _INCOMPLETE
            )
            continue
        prefix, name, title = parts
        words, negated, numbers, actions = _features(name)
        shared: dict[str, set[str]] = defaultdict(set)
        for word in words:
            for cid in index.get(word, ()):
                shared[cid].add(word)
        combined = words
        if variant or title != name:
            combined, has_negative, numbers, actions = _features(title)
            if has_negative != negated:
                suggestions[test] = SuggestionReview(_NEGATION_REASON)
                continue
        if not variant and name.endswith("_") and numbers.negated_bound:
            suggestions[test] = SuggestionReview(
                "The limit may come from parameter text. Check the original case."
            )
            continue
        if variant:
            # Parameter values can contradict a link, never supply positive features.
            extra = Counter(cid for word in combined - words for cid in index.get(word, ()))
            if any(len(shared[cid]) < 2 <= len(shared[cid]) + n for cid, n in extra.items()):
                suggestions[test] = SuggestionReview(
                    "A wording match depends on parameter text. Check the case assertion."
                )
                continue
        # Query length is constant across candidates for this test.
        ranked = sorted(
            (fsum(weights[w] for w in terms) / sqrt(lengths[cid]), cid)
            for cid, terms in shared.items() if len(terms) >= 2
        )
        options = _link_options(title, combined)
        neighbor = _neighbors(
            words, negated, numbers, examples.get(prefix, []), criterion_numbers,
            wording_match=ranked[-1][1] if ranked else None,
            actions=actions, criterion_actions=criterion_actions,
            options=options, criterion_options=criterion_options,
        )
        if neighbor:
            if not neighbor.hint:
                suggestions[test] = neighbor
                continue
            if negations[neighbor.hint.criterion_id] != negated:
                suggestions[test] = SuggestionReview(
                    _NEGATION_REASON,
                    checked_examples=tuple(
                        (neighbor.hint.criterion_id, name)
                        for name in sorted(neighbor.hint.examples)
                    ),
                )
                continue
        if not ranked:
            suggestions[test] = neighbor or SuggestionReview(
                "The function alone has too little overlap. Check the parameterized case."
                if variant else "Fewer than two shared words with any requirement"
            )
            continue
        score, best = ranked[-1]
        enough_words = 2 * len(shared[best]) >= len(words)
        if negations[best] != negated:
            conflict = _NEGATION_REASON
        elif pair := _opposing(actions | criterion_actions[best]):
            conflict = f"{_ACTION_REASON} · {pair}"
        elif mismatch := _different_options(options, criterion_options[best]):
            conflict = mismatch
        else:
            conflict = numbers.conflict(criterion_numbers[best])
        if conflict:
            # Explain a single strong overlap. Never single out a winner among
            # conflicting alternatives, even if another requirement scored lower.
            overlap = (
                WordingOverlap(best, tuple(sorted(shared[best])))
                if len(ranked) == 1 and enough_words else None
            )
            suggestions[test] = SuggestionReview(conflict, wording_conflict=overlap)
            continue
        if neighbor and neighbor.hint and neighbor.hint.criterion_id != best:
            suggestions[test] = SuggestionReview(
                "Saved examples disagree with the wording match",
                saved_conflicts=tuple(
                    (neighbor.hint.criterion_id, name) for name in sorted(neighbor.hint.examples)
                ),
            )
            continue
        if not enough_words:
            suggestions[test] = SuggestionReview("Too little of the test name matches")
            continue
        # A shorter criterion must not win on identical words. Distinct competing
        # matches and close scores also need a reviewer to disambiguate.
        competing = [
            cid for other, cid in ranked[:-1]
            if other >= score * 0.8 or not shared[cid] < shared[best]
        ]
        if competing:
            competing.append(best)
            # Show the whole tie in ID order or none of it. Never promote a runner-up.
            if any(negations[cid] != negated for cid in competing):
                suggestions[test] = SuggestionReview(_NEGATION_REASON)
            elif any(_opposing(actions | criterion_actions[cid]) for cid in competing):
                suggestions[test] = SuggestionReview(_ACTION_REASON)
            elif any(
                mismatch := _different_options(options, criterion_options[cid])
                for cid in sorted(competing)
            ):
                suggestions[test] = SuggestionReview(mismatch)
            elif reason := numbers.conflict(*(criterion_numbers[cid] for cid in competing)):
                suggestions[test] = SuggestionReview(reason)
            elif len(competing) > _MAX_OVERLAPS:
                suggestions[test] = SuggestionReview(
                    f"{len(competing)} requirements match the name. Check the test assertion."
                )
            else:
                suggestions[test] = SuggestionReview(
                    "Multiple requirements match the name",
                    overlaps=_competing_wording(competing, shared, criterion_terms),
                )
            continue
        suggestions[test] = SuggestionReview(
            "Confirmed wording", RequirementSuggestion(best, tuple(sorted(shared[best]))),
        )
    return suggestions
