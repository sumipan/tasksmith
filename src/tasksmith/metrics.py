"""Metrics JSONL: path and append."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from tasksmith.settings import settings

_log = logging.getLogger(__name__)

__all__ = ["append_metrics", "default_metrics_path"]


def default_metrics_path() -> Path:
    return settings().state_dir / "metrics.jsonl"


def append_metrics(record: dict[str, Any], *, metrics_path: Path | None = None) -> None:
    """Append one tasksmith JSONL line. Store state is not rolled back on failure."""
    path = metrics_path if metrics_path is not None else default_metrics_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        _log.exception("tasksmith metrics write failed path=%s", path)
