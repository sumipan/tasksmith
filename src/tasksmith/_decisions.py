"""Decision words a human reply may carry (shared by the prompt and the validator)."""

from __future__ import annotations

__all__ = ["HUMAN_DECISIONS"]

HUMAN_DECISIONS: tuple[str, ...] = (
    "approve",
    "done",
    "revise",
    "reject",
    "defer",
    "unclear",
    "fill",
    "replan",
)
