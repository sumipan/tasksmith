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
        assert [(x.name, x.levelno) for x in caplog.records] == [("tasksmith.execution", logging.WARNING)] and str(p) in caplog.records[0].getMessage() and "quota state file" in caplog.records[0].getMessage()
    else:
        assert _engine_available("e", tmp_path / "q.json") is ok
@pytest.mark.parametrize("factory", (lambda: ExecutorKind(exists=lambda _: True, executor=object(), relaxed_design_doc=True), lambda: ExecutorKind((lambda _: True), object(), True)))
def test_executor_kind_rejects_relaxed_design_doc(factory):
    with pytest.raises(TypeError) as ei:
        factory()
    assert "relaxed_design_doc" in str(ei.value) and "design-doc gates" in str(ei.value)
def test_executor_kind_without_relaxed_flag():
    ExecutorKind(exists=lambda _: True, executor=object())
@pytest.mark.parametrize("perm,e", ((None, "readonly_observe"), ("dangerous_full_access", "dangerous_full_access"), ("readonly_observe", "readonly_observe"), ("nope", None)))
def test_ghdag_executor_permission(tmp_path, perm, e):
    from ghdag.llm import PERMISSIONS; from ghdag.pipeline import build_permission_flags; from tasksmith.execution import GhdagExecutor
    q, kw = tmp_path / "q", dict(state_dir=tmp_path / "s", route=[("claude", "m")], finish_template="echo x"); q.mkdir(); kw["queue_dir"] = q
    if e is None:
        with pytest.raises(ValueError, match="nope"): GhdagExecutor(**kw, permission=perm)
        assert not (q / "exec.jsonl").exists(); return
    ex = GhdagExecutor(**kw, **({} if perm is None else {"permission": perm})); k = "idk"; ex.submit("t", "p", idempotency_key=k, meta_digest="d")
    assert " ".join(build_permission_flags("claude", PERMISSIONS[e])) in next(r for r in ex._queue.find_records_by_idempotency_key(k) if (r.get("annotations") or {}).get("step_name") == "llm")["command"]


def test_enqueued_uuid_returns_uuid():
    from tasksmith.execution import _enqueued_uuid
    assert _enqueued_uuid(['{"uuid": "ABC-1"}']) == "abc-1"


@pytest.mark.parametrize("lines", ([], ['{"x": 1}'], ["not json"]))
def test_enqueued_uuid_rejects_reply_without_uuid(lines):
    from tasksmith.execution import EngineFailed, _enqueued_uuid
    with pytest.raises(EngineFailed):
        _enqueued_uuid(lines)


def test_ghdag_executor_unknown_permission_message(tmp_path):
    from ghdag.llm import PERMISSIONS
    from tasksmith.execution import GhdagExecutor
    q = tmp_path / "q"
    q.mkdir()
    with pytest.raises(ValueError) as ei:
        GhdagExecutor(queue_dir=q, state_dir=tmp_path / "s", route=[("claude", "m")], finish_template="echo x", permission="nope")
    assert str(ei.value) == f"unknown permission 'nope'; allowed: {', '.join(sorted(PERMISSIONS))}"


def test_permission_property_and_proxy(tmp_path):
    from tasksmith.execution import GhdagExecutor, _DefaultSkillExecutorProxy, set_executor
    q = tmp_path / "q"
    q.mkdir()
    ex = GhdagExecutor(queue_dir=q, state_dir=tmp_path / "s", route=[("claude", "m")], finish_template="echo x")
    assert ex.permission == "readonly_observe"
    proxy = _DefaultSkillExecutorProxy()
    try:
        set_executor(ex)
        assert proxy.permission == "readonly_observe"
        set_executor(object())
        assert proxy.permission is None
        set_executor(None)
        assert proxy.permission is None
    finally:
        set_executor(None)


def test_ghdag_executor_submit_creates_missing_queue_dir(tmp_path):
    from tasksmith.execution import GhdagExecutor
    q = tmp_path / "a" / "jobs"
    ex = GhdagExecutor(queue_dir=q, state_dir=tmp_path / "s", route=[("claude", "m")], finish_template="echo x")
    assert not q.exists()
    assert ex.submit("t", "p", idempotency_key="k1", meta_digest="d")
    assert q.is_dir() and ex._queue.find_records_by_idempotency_key("k1")
    assert ex.submit("t", "p", idempotency_key="k2", meta_digest="d")
    assert ex._queue.find_records_by_idempotency_key("k2")


def test_ghdag_thinker_ask_creates_missing_queue_dir(tmp_path):
    from tasksmith.execution import GhdagThinker
    q = tmp_path / "a" / "jobs"
    routes = {"light": [("claude", "m")], "heavy": [("claude", "m")]}
    th = GhdagThinker(queue_dir=q, state_dir=tmp_path / "s", routes=routes)
    assert not q.exists()
    with pytest.raises(TimeoutError):
        th.ask("p", weight="light", timeout=0)
    assert q.is_dir() and list(q.glob("*-order-*.md"))


def _route_kwargs(tmp_path):
    q = tmp_path / "q"
    q.mkdir()
    return dict(queue_dir=q, state_dir=tmp_path / "s")


_BAD_ENTRIES = ("claude", ("claude", "m", "x"), ("claude", 1), ("", "m"), ("  ", "m"))


@pytest.mark.parametrize("entry", _BAD_ENTRIES)
def test_executor_route_shape_refused(tmp_path, entry):
    from tasksmith.errors import InvalidValueError
    from tasksmith.execution import GhdagExecutor

    kw = _route_kwargs(tmp_path)
    with pytest.raises(InvalidValueError, match=r"route\[1\]") as ei:
        GhdagExecutor(**kw, route=[("claude", "m"), entry], finish_template="x")
    assert ei.value.hint
    assert not any(kw["queue_dir"].iterdir())


@pytest.mark.parametrize("entry", _BAD_ENTRIES)
@pytest.mark.parametrize("weight", ("light", "heavy"))
def test_thinker_route_shape_refused(tmp_path, entry, weight):
    from tasksmith.errors import InvalidValueError
    from tasksmith.execution import GhdagThinker

    kw = _route_kwargs(tmp_path)
    routes = {"light": [("claude", "m")], "heavy": [("claude", "m")]}
    routes[weight] = [entry]
    with pytest.raises(InvalidValueError, match=rf"routes\['{weight}'\]\[0\]") as ei:
        GhdagThinker(**kw, routes=routes)
    assert ei.value.hint
    assert not any(kw["queue_dir"].iterdir())


def test_unknown_engine_refused_and_hint_lists_engines(tmp_path):
    from ghdag.llm import ENGINE_SPECS
    from tasksmith.errors import InvalidValueError
    from tasksmith.execution import GhdagExecutor, GhdagThinker

    kw = _route_kwargs(tmp_path)
    with pytest.raises(InvalidValueError, match="nosuchengine") as ei:
        GhdagExecutor(**kw, route=[("nosuchengine", "")], finish_template="x")
    assert all(name in ei.value.hint for name in ENGINE_SPECS)
    with pytest.raises(InvalidValueError, match="nosuchengine"):
        GhdagThinker(**kw, routes={"light": [("claude", "")], "heavy": [("nosuchengine", "")]})


def test_registered_engine_and_empty_model_accepted(tmp_path):
    import dataclasses

    from ghdag.llm import ENGINE_SPECS, engines as engines_mod, register_engine
    from tasksmith.execution import GhdagExecutor, GhdagThinker

    kw = _route_kwargs(tmp_path)
    register_engine(dataclasses.replace(ENGINE_SPECS["claude"], name="fake-engine"))
    try:
        ex = GhdagExecutor(**kw, route=[["fake-engine", ""], ("claude", "")], finish_template="x")
        assert ex.route == (("fake-engine", ""), ("claude", ""))
        th = GhdagThinker(**kw, routes={"light": [("fake-engine", "m")], "heavy": [("claude", "")]})
        assert th.routes["light"] == (("fake-engine", "m"),)
    finally:
        ENGINE_SPECS.pop("fake-engine", None)
        engines_mod.ENGINE_DEFAULTS.pop("fake-engine", None)
        engines_mod._ENGINE_MODELS = None


def test_cli_route_with_bare_engine_still_works(tmp_path):
    from tasksmith import cli, runtime

    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    try:
        assert cli.main(["--root", str(tmp_path), "--route", "claude", "list"]) == 0
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)


def test_executor_kind_callable_checks():
    from tasksmith.errors import InvalidValueError

    with pytest.raises(InvalidValueError) as ei:
        ExecutorKind(exists="no", executor=object())
    assert ei.value.hint and ei.value.details["field"] == "exists"
    with pytest.raises(InvalidValueError) as ei:
        ExecutorKind(exists=lambda _: True, executor=object(), names=["a"])
    assert ei.value.hint and ei.value.details["field"] == "names"
    ExecutorKind(exists=lambda _: True, executor=object(), names=None)
    ExecutorKind(exists=lambda _: True, executor=object(), names=lambda: ["a"])


def _ghdag(tmp_path):
    from tasksmith.execution import GhdagExecutor

    q = tmp_path / "q"
    (q / "done").mkdir(parents=True)
    return GhdagExecutor(queue_dir=q, state_dir=tmp_path / "s", route=[("claude", "m")], finish_template="echo x")


def _step_uuids(ex, key):
    return {r["annotations"]["step_name"]: r["uuid"] for r in ex._queue.find_records_by_idempotency_key(key)}


def _end(ex, uuid, code):
    (ex._queue_dir / "done" / uuid).write_text(f"{code}\n", encoding="utf-8")


def test_submit_stores_meta_digest_annotation(tmp_path):
    ex = _ghdag(tmp_path)
    ex.submit("t", "p", idempotency_key="k", meta_digest="dig1")
    records = ex._queue.find_records_by_idempotency_key("k")
    assert records and all(r["annotations"]["tasksmith_meta_digest"] == "dig1" for r in records)


def test_finish_retry_returns_result_only_when_llm_succeeded_and_finish_failed(tmp_path):
    ex = _ghdag(tmp_path)
    assert ex.finish_retry("missing") is None
    ex.submit("t", "p", idempotency_key="k", meta_digest="dig1")
    ids = _step_uuids(ex, "k")
    assert ex.finish_retry("k") is None  # nothing ended
    _end(ex, ids["llm"], 0)
    assert ex.finish_retry("k") is None  # finish not ended
    _end(ex, ids["finish"], 1)
    found = ex.finish_retry("k")
    assert found is not None
    path, digest = found
    assert digest == "dig1" and path.name.endswith(f"-claude-result-{ids['llm']}.md")


def test_finish_retry_is_none_when_llm_failed_or_finish_succeeded(tmp_path):
    ex = _ghdag(tmp_path)
    ex.submit("t", "p", idempotency_key="k1", meta_digest="d")
    ids = _step_uuids(ex, "k1")
    _end(ex, ids["llm"], 1)
    _end(ex, ids["finish"], 1)
    assert ex.finish_retry("k1") is None
    ex.submit("t", "p", idempotency_key="k2", meta_digest="d")
    ids = _step_uuids(ex, "k2")
    _end(ex, ids["llm"], 0)
    _end(ex, ids["finish"], 0)
    assert ex.finish_retry("k2") is None


def test_finish_retry_is_none_without_digest_annotation(tmp_path):
    ex = _ghdag(tmp_path)
    ex.submit("t", "p", idempotency_key="k", meta_digest="")
    ids = _step_uuids(ex, "k")
    _end(ex, ids["llm"], 0)
    _end(ex, ids["finish"], 1)
    assert ex.finish_retry("k") is None


def test_proxy_finish_retry_forwards_or_gives_none(tmp_path):
    from tasksmith.execution import _DefaultSkillExecutorProxy, set_executor

    ex = _ghdag(tmp_path)
    ex.submit("t", "p", idempotency_key="k", meta_digest="dig1")
    ids = _step_uuids(ex, "k")
    _end(ex, ids["llm"], 0)
    _end(ex, ids["finish"], 1)
    proxy = _DefaultSkillExecutorProxy()
    try:
        set_executor(ex)
        assert proxy.finish_retry("k") == ex.finish_retry("k") != None  # noqa: E711
        set_executor(object())
        assert proxy.finish_retry("k") is None
    finally:
        set_executor(None)
