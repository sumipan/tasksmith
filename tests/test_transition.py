"""Contracts of ``parse_pipeline_status``, the shared reader of PIPELINE_STATUS markers."""

from __future__ import annotations

import pytest

from tasksmith.model import PipelineState
from tasksmith.transition import parse_pipeline_status

_RUN_END = (PipelineState.DONE, PipelineState.BLOCKED)

_CASES = [
    # (text, state without accept, state with accept=DONE/BLOCKED)
    pytest.param("work\nPIPELINE_STATUS: DONE   \n", PipelineState.DONE, PipelineState.DONE, id="trailing-spaces"),
    pytest.param("work\nPIPELINE_STATUS:BLOCKED\n", PipelineState.BLOCKED, PipelineState.BLOCKED, id="no-space-after-colon"),
    pytest.param(
        "PIPELINE_STATUS: DONE\nmore\nPIPELINE_STATUS: BLOCKED\n",
        PipelineState.BLOCKED,
        PipelineState.BLOCKED,
        id="several-markers",
    ),
    pytest.param("PIPELINE_STATUS: DONE\nPIPELINE_STATUS: MAYBE\n", None, None, id="later-unknown"),
    pytest.param(
        "PIPELINE_STATUS: DONE\nPIPELINE_STATUS: REVIEW\n",
        PipelineState.REVIEW,
        None,
        id="later-outside-accept",
    ),
    pytest.param("PIPELINE_STATUS: done\n", None, None, id="lowercase"),
    pytest.param("PIPELINE_STATUS: DONE now\n", None, None, id="extra-words"),
    pytest.param("finished the work\n", None, None, id="no-marker"),
    pytest.param("PIPELINE_STATUS:\nDONE\n", None, None, id="value-on-next-line"),
]


@pytest.mark.parametrize(("text", "plain", "_accepted"), _CASES)
def test_reads_last_marker_without_accept(
    text: str, plain: PipelineState | None, _accepted: PipelineState | None
) -> None:
    mark = parse_pipeline_status(text)
    assert (mark.state if mark else None) is plain


@pytest.mark.parametrize(("text", "_plain", "accepted"), _CASES)
def test_reads_last_accepted_marker_with_accept(
    text: str, _plain: PipelineState | None, accepted: PipelineState | None
) -> None:
    mark = parse_pipeline_status(text, accept=_RUN_END)
    assert (mark.state if mark else None) is accepted


def test_detail_is_text_before_last_marker() -> None:
    text = "summary\nPIPELINE_STATUS: DONE\ntrailer\nPIPELINE_STATUS: BLOCKED\n"
    mark = parse_pipeline_status(text, accept=_RUN_END)
    assert mark is not None
    assert mark.detail == "summary\nPIPELINE_STATUS: DONE\ntrailer"


def test_last_marker_outside_accept_gives_none_even_after_accepted_one() -> None:
    text = "summary\nPIPELINE_STATUS: DONE\ntrailer\nPIPELINE_STATUS: REVIEW\n"
    assert parse_pipeline_status(text, accept=_RUN_END) is None
