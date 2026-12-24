import logging, sys
from types import SimpleNamespace
import ghdag.quota, pytest
from tasksmith.execution import QuotaSetupError, _engine_available
_PATCHES = (lambda m: m.setitem(sys.modules, "ghdag.quota", None), lambda m: m.delattr(ghdag.quota, "QuotaGate", raising=False), lambda m: m.delattr(ghdag.quota.QuotaGate, "snapshot", raising=False))
@pytest.mark.parametrize("patch", _PATCHES)
def test_quota_setup_error(monkeypatch, tmp_path, patch):
    patch(monkeypatch)
    with pytest.raises(QuotaSetupError, match="QuotaGate"):
        _engine_available("e", tmp_path / "q.json")
@pytest.mark.parametrize("exc", (OSError("r"), ValueError("b")))
def test_unreadable_state(monkeypatch, tmp_path, caplog, exc):
    monkeypatch.setattr(ghdag.quota.QuotaGate, "snapshot", lambda _s: (_ for _ in ()).throw(exc))
    with caplog.at_level(logging.WARNING, logger="tasksmith.execution"):
        assert _engine_available("e", tmp_path / "q.json")
    assert caplog.records and "q.json" in caplog.records[0].getMessage()
@pytest.mark.parametrize(("s", "ok"), (("paused", False), ("available", True)))
def test_engine_status(monkeypatch, tmp_path, s, ok):
    monkeypatch.setattr(ghdag.quota.QuotaGate, "snapshot", lambda _s: SimpleNamespace(engines={"e": SimpleNamespace(status=s)}))
    assert _engine_available("e", tmp_path / "q.json") is ok
