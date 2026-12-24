# ruff: noqa: I001
import logging
import sys
from types import SimpleNamespace
import ghdag.quota
import pytest
from tasksmith.execution import QuotaSetupError, _engine_available
@pytest.mark.parametrize("patch", (lambda m: m.setitem(sys.modules, "ghdag.quota", None), lambda m: m.delattr(ghdag.quota, "QuotaGate", raising=False), lambda m: m.delattr(ghdag.quota.QuotaGate, "snapshot", raising=False)))
def test_quota_setup_error(monkeypatch, tmp_path, patch):
    patch(monkeypatch)
    with pytest.raises(QuotaSetupError, match="QuotaGate"):
        _engine_available("e", tmp_path / "q.json")
@pytest.mark.parametrize("exc,s,ok", ((OSError("r"), None, None), (ValueError("b"), None, None), (None, "paused", False), (None, "available", True)))
def test_engine_state(monkeypatch, tmp_path, caplog, exc, s, ok):
    monkeypatch.setattr(ghdag.quota.QuotaGate, "snapshot", (lambda _s: (_ for _ in ()).throw(exc)) if exc else (lambda _s: SimpleNamespace(engines={"e": SimpleNamespace(status=s)})))
    if exc:
        with caplog.at_level(logging.WARNING, logger="tasksmith.execution"):
            assert _engine_available("e", p := tmp_path / "q.json")
        assert [(x.name, x.levelno) for x in caplog.records] == [("tasksmith.execution", logging.WARNING)] and str(p) in caplog.records[0].getMessage()
    else:
        assert _engine_available("e", tmp_path / "q.json") is ok
