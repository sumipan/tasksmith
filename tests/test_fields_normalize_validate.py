import pytest

from tasksmith import runtime
from tasksmith.body import (
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    update_meta_field,
)
from tasksmith.fields import apply, read, validate
from tasksmith.local import LocalTaskStore
from tasksmith.settings import Settings, set_settings


@pytest.fixture(autouse=True)
def _runtime(tmp_path, monkeypatch):
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)
    store = LocalTaskStore(tmp_path)
    runtime.set_task_store(store)
    set_settings(
        Settings(
            state_dir=tmp_path,
            project_id=None,
            executor_exists=lambda _: True,
            timezone="UTC",
        )
    )
    runtime.set_human_channel(None)
    try:
        yield store
    finally:
        runtime.set_task_store(None)
        set_settings(None)
        runtime.set_human_channel(None)


def _body(**meta: str) -> str:
    body = build_controlled_notes(objective="o", state="READY", flow="dag")
    for key, value in meta.items():
        body = update_meta_field(body, key, value, create=True)
    return body


def _v(store, **values):
    return validate(values, for_create=False, store=store)


def test_validate_normalizes_tags_executor_location(_runtime) -> None:
    out = _v(_runtime, tags=[" a ", "b", "a"], executor=" skill:x ", location=" office ")
    assert out == {"tags": ["a", "b"], "executor": "skill:x", "location": "office"}


def test_validate_clears_empty_values(_runtime) -> None:
    out = _v(_runtime, executor="", location="  ", not_before="", start_on="", tags=None)
    assert out == {
        "executor": None,
        "location": None,
        "not_before": None,
        "start_on": None,
        "tags": [],
    }


def test_validate_depends_on_string_and_list(_runtime) -> None:
    g1 = str(_runtime.create_task("a", body=_body()))
    g2 = str(_runtime.create_task("b", body=_body()))
    assert _v(_runtime, depends_on=f"{g1}, {g2}")["depends_on"] == [g1, g2]
    assert _v(_runtime, depends_on=[g2, g1])["depends_on"] == [g2, g1]
    assert _v(_runtime, depends_on=None)["depends_on"] == []


def test_validate_parses_dates(_runtime) -> None:
    out = _v(_runtime, start_on="2030-01-02", not_before="2030-01-02T09:30", due_on="2030-01-03")
    assert out["start_on"] == "2030-01-02"
    assert str(out["not_before"]).startswith("2030-01-02T09:30")
    assert out["due_on"] == "2030-01-03"


def test_validate_name_and_section(_runtime) -> None:
    assert _v(_runtime, name=" n ", section=" s ")["name"] == "n"
    with pytest.raises(ValueError, match="name"):
        _v(_runtime, name="  ")
    with pytest.raises(ValueError, match="section"):
        _v(_runtime, section="")


def test_validate_due_on_empty_policy(_runtime) -> None:
    assert validate({"due_on": ""}, for_create=True, store=_runtime) == {}
    with pytest.raises(ValueError, match="due_on"):
        _v(_runtime, due_on="")


def test_validate_parent_checked_on_create(_runtime) -> None:
    gid = str(_runtime.create_task("p", body=_body()))
    assert validate({"parent": f" {gid} "}, for_create=True, store=_runtime) == {"parent": gid}
    with pytest.raises(ValueError, match="parent"):
        validate({"parent": "999999"}, for_create=True, store=_runtime)
    with pytest.raises(ValueError, match="parent"):
        validate({"parent": ""}, for_create=True, store=_runtime)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tags", "a,b"),
        ("tags", ["a", ""]),
        ("tags", ["a,b"]),
        ("tags", [1]),
        ("tags", 5),
        ("depends_on", ["no-such-task"]),
        ("depends_on", 5),
        ("executor", "nocolon"),
        ("executor", 3),
        ("location", "a\nb"),
        ("location", 3),
        ("owner", "EXTERNAL"),
        ("owner", 3),
        ("not_before", "garbage"),
        ("not_before", 3),
        ("objective", 3),
        ("acceptance", 3),
    ],
)
def test_validate_rejects_malformed_value_naming_field(_runtime, field, value) -> None:
    with pytest.raises(ValueError, match=field.rstrip("s")):
        _v(_runtime, **{field: value})


def test_validate_names_every_unknown_field(_runtime) -> None:
    with pytest.raises(ValueError) as exc:
        _v(_runtime, zzz=1, aaa=2, name="n")
    assert "aaa" in str(exc.value) and "zzz" in str(exc.value)


def test_validate_names_every_disallowed_field(_runtime) -> None:
    with pytest.raises(ValueError) as exc:
        _v(_runtime, parent="1", **{"name": "n"})
    assert "parent" in str(exc.value) and "name" not in str(exc.value)
    # allowed on create, so only update refuses it
    gid = str(_runtime.create_task("p", body=_body()))
    assert validate({"parent": gid}, for_create=True, store=_runtime)["parent"] == gid


def test_apply_store_fields_returned_not_written(_runtime) -> None:
    body = _body()
    new_body, args = apply(body, {"name": "n", "due_on": "2030-01-01", "section": "s1"})
    assert new_body == body
    assert args == {"name": "n", "due_on": "2030-01-01", "section_gid": "s1"}


def test_apply_meta_fields_round_trip(_runtime) -> None:
    gid = str(_runtime.create_task("dep", body=_body()))
    values = {
        "owner": "HUMAN",
        "executor": "skill:x",
        "depends_on": [gid],
        "start_on": "2030-01-02",
        "location": "office",
        "not_before": "2030-01-02T09:30",
        "tags": ["t1", "t2"],
    }
    body, _ = apply(_body(), values)
    sections = parse_sections(body)
    assert parse_meta_field(sections, "owner") == "HUMAN"
    assert parse_meta_field(sections, "flow") == "personal"
    task = {"body": body, "name": "x"}
    out = read(task)
    assert out["owner"] == "HUMAN"
    assert out["executor"] == "skill:x"
    assert out["depends_on"] == [gid]
    assert out["start_on"] == "2030-01-02"
    assert out["location"] == "office"
    assert str(out["not_before"]).startswith("2030-01-02T09:30")
    assert out["tags"] == ["t1", "t2"]


def test_apply_owner_ai_sets_dag_flow(_runtime) -> None:
    body, _ = apply(_body(owner="HUMAN"), {"owner": "AI"})
    assert parse_meta_field(parse_sections(body), "flow") == "dag"


def test_apply_owner_human_sets_personal_flow(_runtime) -> None:
    body, _ = apply(_body(owner="AI"), {"owner": "HUMAN"})
    assert parse_meta_field(parse_sections(body), "flow") == "personal"


@pytest.mark.parametrize(
    "values",
    [{"owner": "HUMAN", "flow": "dag"}, {"flow": "dag", "owner": "HUMAN"}],
)
def test_apply_explicit_flow_wins_over_owner_in_any_order(_runtime, values) -> None:
    body, _ = apply(_body(owner="AI"), values)
    sections = parse_sections(body)
    assert parse_meta_field(sections, "owner") == "HUMAN"
    assert parse_meta_field(sections, "flow") == "dag"


def test_flow_round_trip_through_apply_and_read(_runtime) -> None:
    body, _ = apply(_body(owner="HUMAN", flow="personal"), {"flow": "dag"})
    assert read({"name": "n", "body": body})["flow"] == "dag"


def test_validate_rejects_bad_flow(_runtime) -> None:
    with pytest.raises(ValueError, match="invalid flow") as info:
        _v(_runtime, flow="graph")
    assert info.value.code == "INVALID_VALUE"
    assert "dag" in info.value.hint
    assert "personal" in info.value.hint


def test_apply_refuses_flow_change_on_external(_runtime) -> None:
    with pytest.raises(ValueError, match="EXTERNAL"):
        apply(_body(owner="EXTERNAL"), {"flow": "personal"})


def test_apply_clearing_removes_meta_lines(_runtime) -> None:
    gid = str(_runtime.create_task("dep", body=_body()))
    full, _ = apply(
        _body(),
        {
            "executor": "skill:x",
            "depends_on": [gid],
            "start_on": "2030-01-02",
            "location": "office",
            "not_before": "2030-01-02T09:30",
            "tags": ["t"],
        },
    )
    cleared, _ = apply(
        full,
        {
            "executor": None,
            "depends_on": [],
            "start_on": None,
            "location": None,
            "not_before": None,
            "tags": [],
        },
    )
    out = read({"body": cleared})
    assert out["executor"] is None
    assert out["depends_on"] == []
    assert out["start_on"] is None
    assert out["location"] is None
    assert out["not_before"] is None
    assert out["tags"] == []


def test_apply_section_fields_round_trip(_runtime) -> None:
    body, _ = apply(
        _body(),
        {
            "objective": " new objective ",
            "acceptance": ["first", "second"],
            "deliverables": ["a.txt"],
            "procedure": "do it",
            "judgments": "j",
            "references": "r",
        },
    )
    out = read({"body": body})
    assert out["objective"].strip() == "new objective"
    assert out["acceptance"] == ["first", "second"]
    assert out["deliverables"] == ["a.txt"]
    assert out["procedure"].strip() == "do it"
    assert out["judgments"].strip() == "j"
    assert out["references"].strip() == "r"


def test_apply_clearing_section_empties_it(_runtime) -> None:
    body, _ = apply(_body(), {"procedure": "x", "objective": "y"})
    body, _ = apply(body, {"procedure": "", "objective": None})
    out = read({"body": body})
    assert out["procedure"].strip() == ""
    assert out["objective"].strip() == ""


def test_apply_skips_parent_and_unknown(_runtime) -> None:
    body = _body()
    new_body, args = apply(body, {"parent": "1", "bogus": 1})
    assert new_body == body and args == {}


def test_apply_rejects_uncontrolled_body() -> None:
    with pytest.raises(ValueError, match="controlled"):
        apply("plain text", {"tags": ["a"]})


def test_apply_refuses_owner_change_on_external() -> None:
    body = _body(owner="EXTERNAL")
    with pytest.raises(ValueError, match="EXTERNAL"):
        apply(body, {"owner": "AI"})


def test_read_without_controlled_body_gives_empty_values() -> None:
    out = read({"name": "n", "body": "plain", "due_on": "2030-01-01", "section_gid": "s"})
    assert out["name"] == "n"
    assert out["due_on"] == "2030-01-01"
    assert out["section"] == "s"
    assert out["owner"] is None
    assert out["acceptance"] == []
    assert out["objective"] == ""


def test_read_parent_gid() -> None:
    assert read({"parent": {"gid": "7"}})["parent"] == "7"
    assert read({"parent": None})["parent"] is None


def test_apply_executor_set_clear_set(_runtime) -> None:
    body, _ = apply(_body(), {"executor": "skill:x"})
    assert read({"body": body})["executor"] == "skill:x"
    body, _ = apply(body, {"executor": None})
    assert read({"body": body})["executor"] is None
    assert "- executor:" in body
    body, _ = apply(body, {"executor": "skill:y"})
    assert read({"body": body})["executor"] == "skill:y"


def test_apply_executor_on_body_without_line(_runtime) -> None:
    body = _body(executor="skill:x")
    from tasksmith.body import remove_meta_field

    body = remove_meta_field(body, "executor")
    body, _ = apply(body, {"executor": "skill:z"})
    assert read({"body": body})["executor"] == "skill:z"


def _flow(body: str) -> str | None:
    return parse_meta_field(parse_sections(body), "flow")


def test_apply_same_owner_keeps_flow(_runtime) -> None:
    body = build_controlled_notes(objective="o", state="READY", owner="HUMAN", flow="dag")
    assert _flow(apply(body, {"owner": "HUMAN"})[0]) == "dag"
    body = build_controlled_notes(objective="o", state="READY", owner="AI", flow="personal")
    assert _flow(apply(body, {"owner": "AI"})[0]) == "personal"


def test_apply_owner_creates_missing_flow(_runtime) -> None:
    for owner, flow in (("HUMAN", "personal"), ("AI", "dag")):
        body = build_controlled_notes(objective="o", state="READY", owner="AI")
        assert _flow(body) is None
        assert _flow(apply(body, {"owner": owner})[0]) == flow


def test_apply_owner_change_sets_flow(_runtime) -> None:
    body = build_controlled_notes(objective="o", state="READY", owner="HUMAN", flow="personal")
    body, _ = apply(body, {"owner": "AI"})
    assert _flow(body) == "dag"
    body, _ = apply(body, {"owner": "HUMAN"})
    assert _flow(body) == "personal"
