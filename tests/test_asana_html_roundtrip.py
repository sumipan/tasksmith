"""Contracts of the plain body <-> Asana html_notes conversion."""

from __future__ import annotations

import re

import pytest

from tasksmith.asana.html import MAX_HTML_CHARS, body_to_html, html_to_body, linkify_text
from tasksmith.body import build_controlled_notes
from tasksmith.language import language
from tasksmith.store import TaskStoreError


def _body(**kw: str) -> str:
    kw.setdefault("objective", "do the thing")
    return build_controlled_notes(**kw)


def test_round_trip_preserves_body() -> None:
    body = build_controlled_notes(
        objective="Ship it\nsecond line",
        deliverables="- first\n- second",
        procedure="step one\n### Sub\n```\ncode here\n```\nstep two",
        acceptance=["works", "is fast"],
        context="see https://example.com/a for more",
        original_notes="original text\nwith lines",
    )
    assert html_to_body(body_to_html(body)) == body


def test_deliverables_dash_lines_become_one_list() -> None:
    html = body_to_html(_body(deliverables="- one\n- two\n- three"))
    assert "<ul><li>one</li><li>two</li><li>three</li></ul>" in html


def test_dash_line_outside_list_section_stays_text() -> None:
    html = body_to_html(_body(objective="- not a list"))
    assert "<li>not a list</li>" not in html
    assert "- not a list" in html


@pytest.mark.parametrize("punct", list(".,;:!?'"))
def test_trailing_punctuation_stays_outside_link(punct: str) -> None:
    out = linkify_text(f"see https://example.com/a{punct}")
    assert 'href="https://example.com/a">https://example.com/a</a>' in out
    assert out.startswith("see <a ")
    assert out.endswith("</a>" + punct)


def test_unmatched_closing_paren_stays_outside_link() -> None:
    out = linkify_text("(https://example.com/a)")
    assert out == '(<a href="https://example.com/a">https://example.com/a</a>)'


def test_balanced_parens_stay_inside_link() -> None:
    out = linkify_text("https://example.com/x_(y)")
    assert 'href="https://example.com/x_(y)"' in out
    assert out.endswith(">https://example.com/x_(y)</a>")


def test_bare_scheme_is_not_linked() -> None:
    assert "<a" not in linkify_text("http://.")


def test_ampersand_in_href_is_escaped() -> None:
    out = linkify_text("https://example.com/?a=1&b=2")
    assert 'href="https://example.com/?a=1&amp;b=2"' in out


def test_special_characters_escaped_and_restored() -> None:
    raw = "a < b > c & d"
    body = build_controlled_notes(
        objective=raw,
        deliverables=f"- {raw}",
        procedure=f"### {raw}\n```\n{raw}\n```",
        context=raw,
    )
    html = body_to_html(body)
    assert "a &lt; b &gt; c &amp; d" in html
    assert "<h3>a &lt; b &gt; c &amp; d</h3>" in html
    assert "<pre>a &lt; b &gt; c &amp; d</pre>" in html
    assert "<li>a &lt; b &gt; c &amp; d</li>" in html
    assert " < " not in html
    assert html_to_body(html) == body


def _swap_heading(html: str) -> str:
    return html.replace(language().headings["objective"], "Something else", 1)


def _drop_heading(html: str) -> str:
    return html.replace(f"<h2>{language().headings['references']}</h2>", "", 1)


def _no_format(html: str) -> str:
    return html.replace("format:", "fmt:", 1)


def _other_version(html: str) -> str:
    return re.sub(r"tasksmith/v\d+", "tasksmith/v999", html, count=1)


def _no_wrapper(html: str) -> str:
    return html.removeprefix("<body>").removesuffix("</body>")


@pytest.mark.parametrize(
    "mutate",
    [_swap_heading, _drop_heading, _no_format, _other_version, _no_wrapper],
)
def test_unsupported_html_returns_none(mutate) -> None:  # type: ignore[no-untyped-def]
    assert html_to_body(mutate(body_to_html(_body()))) is None


@pytest.mark.parametrize("value", [None, ""])
def test_empty_input_returns_none(value: str | None) -> None:
    assert html_to_body(value) is None


def test_body_outside_fixed_format_is_rejected() -> None:
    with pytest.raises(ValueError):
        body_to_html("just some free text")


def test_oversized_html_is_rejected() -> None:
    with pytest.raises(TaskStoreError):
        body_to_html(_body(objective="x" * MAX_HTML_CHARS))


def test_heading_line_in_objective_survives_html_round_trip() -> None:
    body = build_controlled_notes(objective="a\n## References\nb", procedure="## Objective")
    assert html_to_body(body_to_html(body)) == body


def test_round_trip_inline_code_span_line() -> None:
    body = build_controlled_notes(objective="o", draft="a\n```foo``` is the name\nb")
    assert html_to_body(body_to_html(body)) == body


def test_html_to_body_returns_none_and_warns_when_unwritable(monkeypatch, caplog) -> None:
    import logging

    from tasksmith.errors import InvalidValueError

    html_notes = body_to_html(build_controlled_notes(objective="o"))

    def boom(_sections):
        raise InvalidValueError("bad", hint="fix")

    monkeypatch.setattr("tasksmith.asana.html.body_format.serialize_sections", boom)
    with caplog.at_level(logging.WARNING, logger="tasksmith.asana.html"):
        assert html_to_body(html_notes) is None
    assert any(
        r.levelno == logging.WARNING and r.name == "tasksmith.asana.html" for r in caplog.records
    )
