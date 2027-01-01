"""The decision words of a human reply, for modules that cannot import a higher layer.

The owner is ``tasksmith.model.HUMAN_DECISIONS``; this module passes it on.
"""

from __future__ import annotations

from tasksmith.model import HUMAN_DECISIONS

__all__ = ["HUMAN_DECISIONS"]
