"""Portable instructions for reviewer-selected checks. No assistant prose or results."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Focus = Literal["overlap", "order", "exception"]
_Id = Annotated[str, Field(pattern=r"^AC-\d{2,}$")]
QUESTIONS = {
    "overlap": (
        "Find a case where both apply. Compare with a control where only {a} applies and "
        "a control where only {b} applies. Which observable effect belongs to each rule?"
    ),
    "order": (
        "Start from a known state. Check {a} then {b}. Reset to the same state and reverse "
        "the order. Compare intermediate and final effects. Which state must persist?"
    ),
    "exception": (
        "Could {b} limit when {a} applies? Hold the action fixed and vary only that condition. "
        "Check both the allowed effect and the absence of any prohibited side effect. "
        "Confirm the observation method with a safe control."
    ),
}


class InteractionGuide(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)

    checks: tuple[_Id, _Id]
    focus: Focus
    question: str

    @classmethod
    def for_pair(cls, checks: tuple[str, str], focus: Focus) -> InteractionGuide:
        first, second = checks
        return cls(
            checks=checks, focus=focus, question=QUESTIONS[focus].format(a=first, b=second),
        )

    @model_validator(mode="after")
    def exact_question(self) -> InteractionGuide:
        a, b = self.checks
        if a == b or self.question != QUESTIONS[self.focus].format(a=a, b=b):
            raise ValueError("Keep the selected interaction and order unchanged.")
        return self

    def instruction(self, present: set[str]) -> str:
        lines = [
            f"Interaction to check · {self.focus} · {' and '.join(self.checks)}",
            self.question,
            "Record each observation separately. Explain any untested combination.",
        ]
        for cid in self.checks:
            if cid not in present:
                lines.append(f"{cid} is outside this sheet. Check its original context separately.")
        return "\n".join(lines)
