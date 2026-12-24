# ruff: noqa: I001
import logging
import sys
from types import SimpleNamespace
import ghdag.quota
import pytest
from tasksmith.execution import ExecutorKind, QuotaSetupError, _engine_available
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
_GATE_MIGRATION = "design-doc gates (acceptance criteria and deliverable location)"
_EXISTS = lambda _: True
_EXEC = object()


@pytest.mark.parametrize(
    "factory,expect_error",
    (
        (lambda: ExecutorKind(exists=_EXISTS, executor=_EXEC, relaxed_design_doc=True), True),
        (lambda: ExecutorKind(_EXISTS, _EXEC, True), True),
        (lambda: ExecutorKind(exists=_EXISTS, executor=_EXEC), False),
    ),
    ids=("keyword_relaxed", "positional_bool", "valid"),
)
def test_executor_kind_relaxed_design_doc_removed(factory, expect_error):
    if expect_error:
        with pytest.raises(TypeError) as exc_info:
            factory()
        msg = str(exc_info.value)
        assert "relaxed_design_doc" in msg
        assert _GATE_MIGRATION in msg
    else:
        factory()
@pytest.mark.parametrize("perm,e", ((None, "dangerous_full_access"), ("readonly_observe", "readonly_observe"), ("nope", None)))
def test_ghdag_executor_permission(tmp_path, perm, e):
    from ghdag.core.capabilities import PERMISSIONS; from ghdag.core.command import build_permission_flags; from tasksmith.execution import GhdagExecutor
    q, kw = tmp_path / "q", dict(state_dir=tmp_path / "s", route=[("claude", "m")], finish_template="echo x"); q.mkdir(); kw["queue_dir"] = q
    if e is None:
        with pytest.raises(ValueError, match="nope"): GhdagExecutor(**kw, permission=perm)
        assert not (q / "exec.jsonl").exists(); return
    ex = GhdagExecutor(**kw, **({} if perm is None else {"permission": perm})); k = "idk"; ex.submit("t", "p", idempotency_key=k, meta_digest="d")
    assert " ".join(build_permission_flags("claude", PERMISSIONS[e])) in next(r for r in ex._queue.find_records_by_idempotency_key(k) if (r.get("annotations") or {}).get("step_name") == "llm")["command"]
