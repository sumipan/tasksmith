"""Core vocabulary: owners, pipeline states, violations, and flow identifiers."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "FLOW_DAG",
    "FLOW_PERSONAL",
    "FlowType",
    "OwnerType",
    "PipelineState",
    "Violation",
]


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
