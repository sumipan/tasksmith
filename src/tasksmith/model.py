"""Core vocabulary: owners, pipeline states, violations, and flow identifiers."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "FLOW_DAG",
    "FLOW_PERSONAL",
    "HUMAN_DECISIONS",
    "HUMAN_REPLY_KEYS",
    "FlowType",
    "OwnerType",
    "PipelineState",
    "Violation",
]


# Vocabulary of the JSON object a Thinker returns to record_human_reply.
HUMAN_DECISIONS: tuple[str, ...] = ("approve", "done", "revise", "reject", "defer", "unclear", "fill", "replan")
HUMAN_REPLY_KEYS: tuple[str, ...] = (
    "decision",
    "choice",
    "note",
    "due_on",
    "cascade",
    "split",
    "executor",
    "deliverables",
    "acceptance",
    "judgment_choice",
)


class FlowType(str, Enum):
    DAG = "dag"
    PERSONAL = "personal"

    @classmethod
    def parse(cls, raw: str | None) -> FlowType | None:
        if raw is None:
            return None
        if raw == cls.DAG.value:
            return cls.DAG
        return cls.PERSONAL


class OwnerType(str, Enum):
    AI = "AI"
    HUMAN = "HUMAN"
    EXTERNAL = "EXTERNAL"


class PipelineState(str, Enum):
    READY = "READY"
    RUNNING = "RUNNING"
    WAITING_HUMAN = "WAITING_HUMAN"
    REVIEW = "REVIEW"
    DONE = "DONE"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"
    # Completion marker of a normalize step; not a state-machine state.
    NORMALIZED = "NORMALIZED"


@dataclass(frozen=True)
class Violation:
    rule_id: str
    message: str
    auto_fixable: bool = False


FLOW_DAG = "dag"
FLOW_PERSONAL = "personal"
