"""Runtime settings (Issue #8657 sub1 / #8675)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tasksmith.settings import Settings


def test_settings_rejects_positional_arguments() -> None:
    """Refs: #8675 AC3."""
    with pytest.raises(TypeError):
        Settings(Path("x"), None, lambda _: True)
