"""Runtime settings (Issue #8657 sub1 / #8675)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tasksmith.execution import ExecutorKind
from tasksmith.settings import Settings


def test_settings_rejects_builtin_skill_executor_kind(tmp_path: Path) -> None:
    """Refs: #9811 AC1."""
    with pytest.raises(ValueError) as exc_info:
        Settings(
            state_dir=tmp_path,
            project_id=None,
            executor_exists=lambda _: True,
            executor_kinds={
                "skill": ExecutorKind(
                    exists=lambda _n: True,
                    executor=object(),  # type: ignore[arg-type]
                )
            },
        )
    message = str(exc_info.value)
    assert "skill" in message
    assert "executor_exists" in message
    assert "set_executor" in message


def test_settings_rejects_positional_arguments() -> None:
    """Refs: #8675 AC3."""
    with pytest.raises(TypeError):
        Settings(Path("x"), None, lambda _: True)
