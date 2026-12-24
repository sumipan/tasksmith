import logging
import sys
from types import SimpleNamespace

import ghdag.quota
import pytest

from tasksmith.execution import QuotaSetupError, _engine_available


@pytest.mark.parametrize(
    "patch",
    [
        lambda m: m.setitem(sys.modules, "ghdag.quota", None),
        lambda m: m.delattr(ghdag.quota, "QuotaGate", raising=False),
        lambda m: m.delattr(ghdag.quota.QuotaGate, "snapshot", raising=False),
    ],
)
def test_quota_setup_error(monkeypatch, tmp_path, patch) -> None:
    patch(monkeypatch)
    with pytest.raises(QuotaSetupError) as exc:
        _engine_available("e", tmp_path / "quota.json")
    assert exc.value.code == QuotaSetupError.code and "QuotaGate" in exc.value.message


@pytest.mark.parametrize("exc", (OSError("read"), ValueError("bad")))
def test_unreadable_state(monkeypatch, tmp_path, caplog, exc) -> None:
    monkeypatch.setattr(ghdag.quota.QuotaGate, "snapshot", lambda _s: (_ for _ in ()).throw(exc))
    path = tmp_path / "quota.json"
    with caplog.at_level(logging.WARNING, logger="tasksmith.execution"):
        assert _engine_available("e", path) is True
    warnings = [r for r in caplog.records if r.name == "tasksmith.execution"]
    assert len(warnings) == 1 and str(path) in warnings[0].getMessage()


@pytest.mark.parametrize(("status", "ok"), (("paused", False), ("available", True)))
def test_engine_status(monkeypatch, tmp_path, status, ok) -> None:
    monkeypatch.setattr(
        ghdag.quota.QuotaGate,
        "snapshot",
        lambda _s: SimpleNamespace(engines={"e": SimpleNamespace(status=status)}),
    )
    assert _engine_available("e", tmp_path / "quota.json") is ok
