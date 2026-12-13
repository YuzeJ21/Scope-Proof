"""Checks for unambiguous JSON input at model parsing boundaries."""

from __future__ import annotations

import json


def require_unique_json_fields(payload: str | bytes, *, artifact: str) -> None:
    """Reject ambiguous fields before passing the original JSON to Pydantic."""

    def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError(f"{artifact} contains a duplicate JSON field")
        return fields

    try:
        json.loads(payload, object_pairs_hook=unique_fields)
    except RecursionError:
        raise ValueError(f"{artifact} JSON exceeds the nesting limit") from None
