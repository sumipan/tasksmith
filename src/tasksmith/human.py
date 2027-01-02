"""Human interaction: requests, replies, reminders, review digest."""

from __future__ import annotations

import json
import logging
import re
import string
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple, Protocol, runtime_checkable

from ghdag.io import atomic_write_text

from tasksmith._dates import DATE_RE, format_date, parse_date, parse_timestamp
from tasksmith.body import (
    build_controlled_notes,
    is_controlled_notes,
    objective_text,
    parse_meta_field,
    parse_sections,
    parse_start_on,
    remove_meta_field,
    replace_editable_sections,
    section_items,
    serialize_sections,
    update_meta_field,
)
from tasksmith.errors import InvalidValueError
from tasksmith.events import EventSink, emit_event, execution_id, first_line, utc_now_iso
from tasksmith.execution import thinker
from tasksmith.gates import check_design_doc, format_violations_comment
from tasksmith.language import language
from tasksmith.metrics import append_metrics
from tasksmith.model import HUMAN_DECISIONS, FlowType, OwnerType, PipelineState, Violation
from tasksmith.pending import clear_review_request
from tasksmith.reconcile import (
    ReconcileNode,
    body_depends_on,
    body_meta,
    index_all_tasks,
    resolve_project_gid,
)
from tasksmith.runtime import (
    NotConfiguredError,
    RequestChannelNotConfiguredError,
    human_channel,
    human_channel_installed,
    resolve_event_sink,
    task_store,
)
from tasksmith.settings import local_today, parse_hhmm, settings
from tasksmith.settings import local_tz as tz
from tasksmith.transition import (
    InvalidTaskStateError,
    parse_pipeline_status,
    pipeline_status_comment,
    transition_task,
)

_log = logging.getLogger(__name__)

_BODY_HINT = "run 'tasksmith show <gid>' to check the body"
_REQUEST_CHANNEL_HINT = "set Settings.request_channel_id (tasksmith.settings.set_settings)"
_HUMAN_CHANNEL_HINT = (
    "call tasksmith.runtime.set_human_channel(...) before requesting a human reply"
)


def _body_error(task_gid: str) -> InvalidValueError:
    return InvalidValueError(
        "Body is not in the fixed format",
        hint=_BODY_HINT.replace("<gid>", task_gid),
        details={"gid": task_gid},
    )

_OPEN_FENCE_RE = re.compile(r"^\s*```[\w-]*\s*$")
_CLOSE_FENCE_RE = re.compile(r"^\s*```\s*$")


def _fenced_blocks(text: str) -> list[tuple[str, bool]]:
    """Return (content, closed) for each whole-line fenced block in ``text``."""
    blocks: list[tuple[str, bool]] = []
    inside = False
    lines: list[str] = []
    for line in text.splitlines():
        if not inside:
            if _OPEN_FENCE_RE.match(line):
                inside = True
                lines = []
        elif _CLOSE_FENCE_RE.match(line):
            blocks.append(("\n".join(lines), True))
            inside = False
        else:
            lines.append(line)
    if inside:
        blocks.append(("\n".join(lines), False))
    return blocks


def _extract_payload(text: str) -> dict[str, Any] | None:
    """Read only the last fenced block; if it is not a JSON object, return None.

    Without any fenced block, read the outermost {...}.
    """
    if not text:
        return None
    blocks = _fenced_blocks(text)
    if blocks:
        content, closed = blocks[-1]
        if not closed or not content.strip():
            return None
        candidate = content
    else:
        candidate = text[text.find("{") : text.rfind("}") + 1]
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


@runtime_checkable
class HumanChannel(Protocol):
    """Deliver human requests and announcements; return opaque request refs."""

    def ask(self, text: str) -> str:
        """Post a new request and return a ref string the host can correlate."""

    def follow_up(self, ref: str, text: str) -> None:
        """Append follow-up text to an existing request.

        Implementations may raise ``FileNotFoundError`` (or similar) when
        ``ref`` is unknown.
        """

    def announce(self, text: str) -> None:
        """Broadcast text outside a single request thread."""

    def link(self, ref: str) -> str | None:
        """Return a URL for ``ref``, or ``None`` when the ref is not found."""


__all__ = [
    "HumanChannel",
    "RequestHumanResult",
    "RecordHumanReplyResult",
    "build_human_request_text",
    "request_human",
    "post_review_digest",
    "record_human_reply",
    "remind_waiting_humans",
    "clear_review_request",
    "request_review_batch",
    "review_reasons",
]

@dataclass(frozen=True)
class RequestHumanResult:
    task_gid: str
    channel_id: str | None
    thread_ts: str | None
    request_text: str
    dry_run: bool


@dataclass(frozen=True)
class RequestReviewResult:
    task_gid: str
    channel_id: str | None
    thread_ts: str | None
    request_text: str
    dry_run: bool
    skipped: bool = False
    skip_reason: str = ""


@dataclass(frozen=True)
class RecordHumanReplyResult:
    task_gid: str
    decision: str
    choice: str | None
    note: str | None
    transitioned_to: str
    violations: list[str] = field(default_factory=list)


def _colon_class() -> str:
    return "".join(re.escape(c) for c in language().word_lists["colons"])


def _choice_label_re() -> re.Pattern[str]:
    lead = "".join(re.escape(c) for c in language().word_lists["choice_label_lead"])
    return re.compile(rf"(?:^|[\s{lead}])([A-Z])\s*[{_colon_class()}]")


def _recommend_re() -> re.Pattern[str]:
    words = "|".join(re.escape(w) for w in language().word_lists["recommend"])
    return re.compile(rf"(?:{words})\s*[{_colon_class()}]?\s*([A-Z])", re.I)


_DIGEST_STATE_NAME = "digest.json"


def _meta_request_id(sections: dict[str, str] | None) -> str | None:
    """Read the _request_id control metadata."""
    if not sections:
        return None
    rid = parse_meta_field(sections, "_request_id")
    return str(rid) if rid else None



def _judgment_text(sections: dict[str, str]) -> str:
    """The stripped text of the judgments section."""
    return (sections.get("judgments") or "").strip()


def parse_judgment_choices(judgment_text: str) -> list[str]:
    """Return the choice labels (A, B, ...) from the judgments text."""
    block = judgment_text.strip()
    if not block:
        return []
    # drop "recommend: A" lines first, since a recommendation is not a choice, then collect the labels
    block_wo_rec = _recommend_re().sub("", block)
    labels: list[str] = []
    seen: set[str] = set()
    for m in _choice_label_re().finditer(block_wo_rec):
        label = m.group(1).upper()
        if label not in seen:
            seen.add(label)
            labels.append(label)
    return labels


def build_human_request_text(
    *,
    task_name: str,
    sections: dict[str, str],
) -> str:
    """Deterministically build the request text for a human from the sections (no LLM needed)."""
    objective_raw = objective_text(sections)
    deliverables_text = sections.get("deliverables") or ""
    acceptance_text = sections.get("acceptance") or ""
    objective_plain = objective_raw.strip()
    obj_cut = objective_plain
    deliverables_plain = deliverables_text.strip()
    if deliverables_plain:
        obj_cut = f"{obj_cut}\n\n{deliverables_plain}".strip() if obj_cut else deliverables_plain

    ac_items = section_items(acceptance_text)
    ac_lines = "\n".join(f"- {x}" for x in ac_items) if ac_items else language().messages["human_request.no_acceptance"]

    lines = [
        language().messages["human_request.title"].format(task_name=task_name),
        "",
        language().messages["human_request.heading_objective"],
        obj_cut or language().messages["human_request.no_objective"],
        "",
        language().messages["human_request.heading_acceptance"],
        ac_lines,
    ]
    judgment = _judgment_text(sections)
    if judgment:
        lines.extend(["", language().messages["human_request.heading_judgments"], judgment])
        rec = _recommend_re().search(judgment)
        choices = parse_judgment_choices(judgment)
        if choices:
            lines.append("")
            lines.append(language().messages["human_request.choices_prefix"] + " / ".join(choices))
        if rec:
            lines.append(language().messages["human_request.recommendation"].format(label=rec.group(1).upper()))
    lines.extend(
        [
            "",
            language().messages["human_request.footer"],
        ]
    )
    return "\n".join(lines)



def request_human(
    task_gid: str,
    *,
    project_gid: str | None = None,
    dry_run: bool = False,
    event_sink: EventSink | None = None,
) -> RequestHumanResult:
    """Put a HUMAN node into WAITING_HUMAN, request via the human channel and register it in pending."""
    from tasksmith import pending as loops_pending

    ch = settings().request_channel_id
    task = task_store().get_task(task_gid)
    body = task.get("body")
    if not isinstance(body, str) or not is_controlled_notes(body):
        raise _body_error(task_gid)
    sections = parse_sections(body)
    if sections is None:
        raise _body_error(task_gid)
    owner = parse_meta_field(sections, "owner")
    if owner != OwnerType.HUMAN.value:
        raise InvalidTaskStateError(f"owner is not HUMAN (current: {owner})", gid=task_gid)
    state = parse_meta_field(sections, "state")
    if state != PipelineState.READY.value:
        raise InvalidTaskStateError(f"task is not READY (current: {state})", gid=task_gid)

    task_name = str(task.get("name") or task_gid)
    request_text = build_human_request_text(task_name=task_name, sections=sections)
    now_iso = utc_now_iso()

    if dry_run:
        return RequestHumanResult(
            task_gid=task_gid,
            channel_id=ch if isinstance(ch, str) else None,
            thread_ts=None,
            request_text=request_text,
            dry_run=True,
        )

    if not ch:
        raise RequestChannelNotConfiguredError(
            "request_channel_id is not set (Settings.request_channel_id)",
            hint=_REQUEST_CHANNEL_HINT,
        )
    if not human_channel_installed():
        raise NotConfiguredError(
            "human channel is not installed", hint=_HUMAN_CHANNEL_HINT
        )

    exec_id = execution_id("request-human", task_gid)
    notes_with_since = update_meta_field(body, "_waiting_since", now_iso, create=True)
    notes_with_since = update_meta_field(notes_with_since, "_reminded_count", "0", create=True)
    notes_with_since = update_meta_field(notes_with_since, "_request_id", exec_id, create=True)
    notes_with_since = remove_meta_field(notes_with_since, _REMIND_OPTIONS_KEY)
    task_store().update_task(task_gid, body=notes_with_since)

    transition_task(
        task_gid,
        state=PipelineState.WAITING_HUMAN,
        actor="tasksmith-request-human",
        execution_id=exec_id,
        detail="request_human: READY → WAITING_HUMAN",
    )

    try:
        ref = human_channel().ask(request_text)
    except Exception as exc:
        detail = f"ask failed: {type(exc).__name__}: {(str(exc).splitlines() or [''])[0]}"
        transition_task(
            task_gid,
            state=PipelineState.BLOCKED,
            actor="tasksmith-request-human",
            execution_id=exec_id,
            detail=detail,
        )
        raise
    loops_pending.register(ref, f"tasksmith:{task_gid}")
    loops_pending.set_question(ref, task_gid)
    emit_event(
        resolve_event_sink(event_sink),
        "human_requested",
        task_gid=task_gid,
        task_name=task.get("name"),
        permalink_url=task.get("permalink_url"),
        summary=(
            language().messages["events.request_human.summary"].format(reason=first_line(request_text))
        ),
        execution_id=exec_id,
        actor="tasksmith-request-human",
    )

    permalink = human_channel().link(ref) or ""
    _judgment_choices = parse_judgment_choices(_judgment_text(sections) or "")
    options = _judgment_choices or ["resume", "abandon"]
    detail = request_text
    if permalink:
        detail = language().messages["request_human.detail_with_link"].format(detail=detail, permalink=permalink)
    detail = language().messages["request_human.detail_with_options"].format(detail=detail, exec_id=exec_id) + " / ".join(options)
    task_store().add_comment(
        task_gid,
        pipeline_status_comment(
            state=PipelineState.WAITING_HUMAN,
            actor="tasksmith-request-human",
            execution_id=execution_id("request-human-comment", task_gid),
            detail=detail,
        ),
    )
    channel_id, _, thread_ts = ref.partition(":")
    return RequestHumanResult(
        task_gid=task_gid,
        channel_id=channel_id or None,
        thread_ts=thread_ts or None,
        request_text=request_text,
        dry_run=False,
    )



def _jst_today(now: datetime | date | None = None) -> date:
    if now is None:
        return datetime.now(tz()).date()
    if isinstance(now, datetime):
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(tz()).date()
    return now  # already a date


def _meta_timestamp_on_jst_date(raw: str | None, *, day: date) -> bool:
    if not raw:
        return False
    dt = _parse_iso_utc(raw)
    if dt is None:
        # when it is only YYYY-MM-DD
        try:
            return parse_date(raw.strip()[:10]) == day
        except ValueError:
            return False
    return dt.astimezone(tz()).date() == day


def _review_detail_from_stories(stories: list[dict[str, Any]]) -> str:
    """Return the detail of the latest comment whose marker line is REVIEW."""
    latest = ""
    for story in stories:
        text = story.get("text") or ""
        mark = parse_pipeline_status(text)
        if mark is None or mark.state != PipelineState.REVIEW or not mark.detail:
            continue
        latest = mark.detail
    return latest


def review_reasons(
    sections: dict[str, str],
    *,
    body: str,
    stories: list[dict[str, Any]] | None = None,
    is_subtask: bool = False,
) -> list[str]:
    """REVIEW reasons a human can answer; empty when there is none."""
    violations = check_design_doc(
        sections, body=body,
        is_subtask=is_subtask,
    )
    if violations:
        def _violation_label(v: Any) -> str:
            label = language().violations.get(v.rule_id)
            if label:
                return f"{label}: {v.message}"
            return f"{v.rule_id}: {v.message}"

        reasons = [_violation_label(v) for v in violations]
        # for section_missing, add the lane list
        if any(v.rule_id == "design_doc.section_missing" for v in violations):
            sections_config = settings().sections
            if sections_config is not None:
                names = sections_config.non_default_section_names()
                if names:
                    reasons.append(language().messages["review_request.lane_prompt"] + " / ".join(names))
        return reasons
    judgment = _judgment_text(sections).strip()
    if judgment:
        return [language().messages["review_request.judgment_needed"].format(judgment=judgment)]
    drift = _review_detail_from_stories(stories or [])
    if drift:
        return [drift]
    return []


def build_review_request_reasons(
    sections: dict[str, str],
    *,
    body: str,
    stories: list[dict[str, Any]] | None = None,
    is_subtask: bool = False,
) -> list[str]:
    """Bullet list of REVIEW reasons (deterministic): violations -> judgments -> drift detail."""
    return review_reasons(
        sections, body=body, stories=stories, is_subtask=is_subtask,
    ) or [language().messages["review_request.reason_unknown"]]


def build_review_request_text(
    *,
    task_name: str,
    permalink: str | None,
    reasons: Sequence[str],
) -> str:
    """Fixed template of the REVIEW exit request."""
    lines = [
        language().messages["review_request.title"].format(task_name=task_name),
    ]
    if permalink:
        lines.append(permalink)
    lines.extend(["", language().messages["review_request.missing_heading"]])
    for reason in reasons:
        lines.append(f"- {reason}")
    lines.extend(["", language().messages["review_request.reply_hint"]])
    return "\n".join(lines)


def request_review(
    task_gid: str,
    *,
    project_gid: str | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
    event_sink: EventSink | None = None,
) -> RequestReviewResult:
    """Request a REVIEW node via the human channel, register it in pending and write `_review_requested`. The state stays REVIEW."""
    from tasksmith import pending as loops_pending

    ch = settings().request_channel_id
    task = task_store().get_task(
        task_gid,
    )
    body = task.get("body")
    if not isinstance(body, str) or not is_controlled_notes(body):
        raise _body_error(task_gid)
    sections = parse_sections(body)
    if sections is None:
        raise _body_error(task_gid)
    state = parse_meta_field(sections, "state")
    if state != PipelineState.REVIEW.value:
        return RequestReviewResult(
            task_gid=task_gid,
            channel_id=ch if isinstance(ch, str) else None,
            thread_ts=None,
            request_text="",
            dry_run=dry_run,
            skipped=True,
            skip_reason=language().messages["request_review.skip.not_review"].format(state=state),
        )
    owner = parse_meta_field(sections, "owner")
    if owner not in (OwnerType.AI.value, OwnerType.HUMAN.value):
        return RequestReviewResult(
            task_gid=task_gid,
            channel_id=ch if isinstance(ch, str) else None,
            thread_ts=None,
            request_text="",
            dry_run=dry_run,
            skipped=True,
            skip_reason=language().messages["request_review.skip.owner_invalid"].format(owner=owner),
        )
    if parse_meta_field(sections, "_review_requested"):
        return RequestReviewResult(
            task_gid=task_gid,
            channel_id=ch if isinstance(ch, str) else None,
            thread_ts=None,
            request_text="",
            dry_run=dry_run,
            skipped=True,
            skip_reason=language().messages["request_review.skip.already_requested"],
        )

    stories = task_store().get_task_stories(task_gid)
    parent = task.get("parent")
    is_subtask = isinstance(parent, dict) and bool(parent.get("gid"))
    reasons = build_review_request_reasons(
        sections, body=body, stories=stories,
        is_subtask=is_subtask,
    )
    task_name = str(task.get("name") or task_gid)
    permalink = task.get("permalink_url") if isinstance(task.get("permalink_url"), str) else None
    request_text = build_review_request_text(
        task_name=task_name, permalink=permalink, reasons=reasons
    )
    now_iso = utc_now_iso(now)
    listing = "\n".join(f"- {r}" for r in reasons)

    if dry_run:
        return RequestReviewResult(
            task_gid=task_gid,
            channel_id=ch if isinstance(ch, str) else None,
            thread_ts=None,
            request_text=request_text,
            dry_run=True,
        )

    if not ch:
        raise RequestChannelNotConfiguredError(
            "request_channel_id is not set (Settings.request_channel_id)",
            hint=_REQUEST_CHANNEL_HINT,
        )

    if not human_channel_installed():
        raise NotConfiguredError(
            "human channel is not installed", hint=_HUMAN_CHANNEL_HINT
        )

    notes_with_meta = update_meta_field(
        body, "_review_requested", now_iso, create=True
    )
    task_store().update_task(task_gid, body=notes_with_meta)

    exec_id = execution_id("request-review", task_gid)
    ref = human_channel().ask(request_text)
    loops_pending.register(ref, f"tasksmith:{task_gid}")
    loops_pending.set_question(ref, task_gid)
    channel_id, _, thread_ts = ref.partition(":")
    emit_event(
        resolve_event_sink(event_sink),
        "review_requested",
        task_gid=task_gid,
        task_name=task.get("name"),
        permalink_url=permalink,
        summary=(
            language().messages["events.request_review.summary"].format(channel=ch, reason=first_line(reasons[0] if reasons else ''))
        ),
        execution_id=exec_id,
        actor="tasksmith-request-review",
    )

    request_link = human_channel().link(ref) or ""
    detail = listing
    if request_link:
        detail = language().messages["request_review.detail_with_link"].format(listing=listing, permalink=request_link)
    task_store().add_comment(
        task_gid,
        pipeline_status_comment(
            state=PipelineState.REVIEW,
            actor="tasksmith-request-review",
            execution_id=exec_id,
            detail=detail,
        ),
    )
    return RequestReviewResult(
        task_gid=task_gid,
        channel_id=ch,
        thread_ts=thread_ts,
        request_text=request_text,
        dry_run=False,
    )


def _cap_day_from_now(now: datetime, quiet_hours: list[str] | None = None) -> date:
    """"Today" for the cap count: computed with 08:00 JST as the day boundary (uses quiet_hours[1])."""
    now_jst = now.astimezone(tz())
    boundary_hour = 8
    boundary_min = 0
    if quiet_hours and len(quiet_hours) == 2:
        boundary_hour, boundary_min = parse_hhmm(quiet_hours[1])
    cur_min = now_jst.hour * 60 + now_jst.minute
    bnd_min = boundary_hour * 60 + boundary_min
    if cur_min < bnd_min:
        return (now_jst - timedelta(days=1)).date()
    return now_jst.date()


def _count_review_requested_today(
    review_nodes: list[ReconcileNode],
    *,
    day: date,
) -> int:
    count = 0
    for node in review_nodes:
        task = task_store().get_task(node.task_gid)
        body = task.get("body")
        if not isinstance(body, str):
            continue
        secs = parse_sections(body)
        if secs is None:
            continue
        if _meta_timestamp_on_jst_date(parse_meta_field(secs, "_review_requested"), day=day):
            count += 1
    return count



def _reject_removed_cfg(func_name: str, removed: dict[str, object]) -> None:
    if "cfg" in removed:
        raise TypeError(
            f"{func_name}() no longer accepts 'cfg'; caps, channel and digest time "
            "come from tasksmith.settings.Settings (install with set_settings)"
        )
    if removed:
        name = next(iter(removed))
        raise TypeError(f"{func_name}() got an unexpected keyword argument '{name}'")


def request_review_batch(
    review_nodes: list[ReconcileNode],
    *,
    project_gid: str | None,
    max_review: int,
    dry_run: bool,
    now: datetime | None = None,
    event_sink: EventSink | None = None,
    skip_gids: frozenset[str] | set[str] = frozenset(),
    **removed: object,
) -> list[str]:
    """request_review from the REVIEW list within the cap. Return a list of strings for messages.

    Nodes in skip_gids (e.g. made READY by elaborate in the same tick) are excluded from both the targets and the cap count.
    """
    _reject_removed_cfg("request_review_batch", removed)
    messages: list[str] = []
    if max_review < 0:
        raise InvalidValueError(
            "--max-review must be 0 or greater",
            hint="pass 0 or a positive integer to --max-review",
        )
    now_dt = now or datetime.now(tz())
    st = settings()
    quiet_hours = list(st.quiet_hours) if st.quiet_hours else None
    dag_nodes = [
        n for n in review_nodes if n.flow_type is FlowType.DAG and n.task_gid not in skip_gids
    ]
    day = _cap_day_from_now(now_dt, quiet_hours)
    daily_cap = int(st.review_daily_cap)
    already_today = _count_review_requested_today(dag_nodes, day=day)
    remaining_daily = max(0, daily_cap - already_today)
    budget = min(max_review, remaining_daily)
    if budget <= 0:
        if dag_nodes:
            if max_review == 0:
                messages.append("skip review: --max-review=0")
            elif remaining_daily <= 0:
                messages.append(
                    language().messages["request_review.batch.skip_cap"].format(daily_cap=daily_cap, already_today=already_today)
                )
            else:
                messages.append(f"skip review: budget=0 (max_review={max_review})")
        return messages

    posted = 0
    for node in dag_nodes:
        if posted >= budget:
            messages.append(
                language().messages["request_review.batch.skip_remaining"].format(task_gid=node.task_gid)
            )
            continue
        owner = node.owner_type
        if owner not in (OwnerType.AI.value, OwnerType.HUMAN.value):
            messages.append(f"skip review: gid={node.task_gid} owner={owner}")
            continue
        try:
            result = request_review(
                node.task_gid,
                project_gid=project_gid,
                dry_run=dry_run,
                now=now,
                event_sink=event_sink,
            )
        except Exception as exc:
            messages.append(f"skip review: gid={node.task_gid} error={type(exc).__name__}: {exc}")
            continue
        if result.skipped:
            messages.append(f"skip review: gid={node.task_gid} {result.skip_reason}")
            continue
        posted += 1
        if dry_run:
            messages.append(f"dry-run requested_review gid={node.task_gid}")
        else:
            messages.append(
                f"requested_review gid={result.task_gid} channel={result.channel_id} ts={result.thread_ts}"
            )
    return messages


def _digest_state_path() -> Path:
    return settings().state_dir / _DIGEST_STATE_NAME


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _load_digest_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        _log.warning("digest state %s: read failed (%s); check the file permissions or delete the file to start from an empty digest state", path, e)
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        _log.warning("digest state %s: parse failed (%s); fix the JSON or delete the file to start from an empty digest state", path, e)
        return {}
    if not isinstance(data, dict):
        _log.warning("digest state %s: type invalid (expected object); replace the content with a JSON object or delete the file", path)
        return {}
    return data


def _review_stale_days(sections: dict[str, str] | None, *, now: datetime) -> int:
    if not sections:
        return 0
    raw = parse_meta_field(sections, "_review_requested")
    if not raw:
        return 0
    dt = _parse_iso_utc(raw)
    if dt is None:
        try:
            d = parse_date(raw.strip()[:10])
        except ValueError:
            return 0
        return max(0, (_jst_today(now) - d).days)
    return max(0, (_jst_today(now) - dt.astimezone(tz()).date()).days)


def post_review_digest(
    *,
    review: list[ReconcileNode],
    overdue: list[ReconcileNode],
    dry_run: bool = False,
    digest_state_path: Path | None = None,
    now: datetime | None = None,
    inverted_periods: list[ReconcileNode] | None = None,
    **removed: object,
) -> list[str]:
    """Daily digest of REVIEW / overdue / inverted periods. Posted once per JST date, at or after digest_at."""
    _reject_removed_cfg("post_review_digest", removed)
    messages: list[str] = []
    now_dt = now or datetime.now(tz())
    today = _jst_today(now_dt)
    # personal tasks are excluded from the REVIEW digest (inverted periods are not narrowed by flow)
    dag_review = [n for n in review if n.flow_type is FlowType.DAG]
    inverted = list(inverted_periods or [])
    if not dag_review and not overdue and not inverted:
        return messages
    state_path = digest_state_path or _digest_state_path()
    state = _load_digest_state(state_path)
    last = state.get("last_posted_date")
    if isinstance(last, str) and last == format_date(today):
        messages.append("skip digest: already posted today")
        return messages

    # when digest_at is set, post only on the first tick at or after the given time
    digest_at = settings().digest_at
    if digest_at:
        dh, dm = parse_hhmm(digest_at)
        now_jst = now_dt.astimezone(tz())
        cur_min = now_jst.hour * 60 + now_jst.minute
        digest_min = dh * 60 + dm
        if cur_min < digest_min:
            messages.append(language().messages["digest.skip_before"].format(digest_at=digest_at))
            return messages

    channel_id = settings().request_channel_id
    if not (isinstance(channel_id, str) and channel_id.strip()):
        messages.append(language().messages["digest.skip_no_channel"])
        return messages

    max_stale = 0
    lines = [
        language().messages["digest.title"].format(date=format_date(today)),
        "",
        language().messages["digest.review_count"].format(count=len(dag_review)),
        language().messages["digest.overdue_count"].format(count=len(overdue)),
        language().messages["digest.inverted_count"].format(count=len(inverted)),
        "",
    ]
    if dag_review:
        lines.append("## REVIEW")
        for node in dag_review:
            task = task_store().get_task(node.task_gid)
            body = task.get("body")
            secs = parse_sections(body) if isinstance(body, str) else None
            stale = _review_stale_days(secs, now=now_dt)
            max_stale = max(max_stale, stale)
            link = node.permalink_url or (
                task.get("permalink_url") if isinstance(task.get("permalink_url"), str) else None
            )
            entry = f"- {node.name} ({node.task_gid})"
            if link:
                entry += f" {link}"
            if stale:
                entry += language().messages["digest.stale_suffix"].format(stale=stale)
            lines.append(entry)
        lines.append("")
    lines.insert(3, language().messages["digest.max_stale"].format(max_stale=max_stale))
    if overdue:
        lines.append("## overdue")
        for node in overdue:
            link = node.permalink_url or ""
            entry = f"- {node.name} ({node.task_gid})"
            if link:
                entry += f" {link}"
            lines.append(entry)
        lines.append("")
    if inverted:
        lines.append(language().messages["digest.inverted_heading"])
        for node in inverted:
            start_on = parse_start_on(node.body)
            due_s = node.due_on or "?"
            start_s = start_on or "?"
            entry = (
                language().messages["digest.inverted_item"].format(name=node.name, start_s=start_s, due_s=due_s)
            )
            if node.permalink_url:
                entry += f" {node.permalink_url}"
            lines.append(entry)
    text = "\n".join(lines).strip()

    if dry_run:
        messages.append("dry-run digest posted")
        return messages

    if not human_channel_installed():
        messages.append("skip digest: human channel not installed")
        return messages
    try:
        human_channel().announce(text)
    except Exception:
        messages.append("skip digest: announce failed")
        return messages
    _atomic_write_json(state_path, {"last_posted_date": format_date(today)})
    messages.append("digest posted")
    return messages


_REMIND_OPTIONS_KEY = "_remind_options"
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_TASK_CHANGED_NOTICE = (
    "This reply was not applied because the task changed while it was being read. "
    "Send it again if the task still waits for you."
)


class _RemindOption(NamedTuple):
    label: str
    message_key: str
    action: str  # "restart" | "defer" | "reject"


_REMIND_OPTIONS = (
    _RemindOption("R1", "remind.option_a", "restart"),
    _RemindOption("R2", "remind.option_b", "defer"),
    _RemindOption("R3", "remind.option_c", "defer"),
    _RemindOption("R4", "remind.option_d", "reject"),
)
_REMIND_OPTION_BY_LABEL = {o.label: o for o in _REMIND_OPTIONS}


def _format_remind_options(options: Mapping[str, date | None]) -> str:
    parts = []
    for label, day in options.items():
        parts.append(label if day is None else f"{label}={format_date(day)}")
    return ", ".join(parts)


def _parse_remind_options(raw: str | None) -> dict[str, date | None] | None:
    """Parse the stored value; None when absent or unreadable."""
    if raw is None or not str(raw).strip():
        return None
    result: dict[str, date | None] = {}
    for part in str(raw).split(","):
        label, sep, day = part.strip().partition("=")
        option = _REMIND_OPTION_BY_LABEL.get(label)
        if option is None or (option.action == "defer") != bool(sep):
            return None
        if not sep:
            result[label] = None
            continue
        try:
            result[label] = parse_date(day.strip())
        except ValueError:
            return None
    return result


def _remind_option_line(option: _RemindOption, *, day: date | None) -> str:
    text = language().messages[option.message_key]
    shown = format_date(day) if day is not None else ""
    text = text.format(b_date=shown, c_date=shown)
    text = re.sub(rf"^\s*[A-Za-z]\s*[{_colon_class()}]\s*", "", text)
    colon = language().word_lists["colons"][0]
    return f"{option.label}{colon} {text}"


def _stored_remind_options(sections: dict[str, str], task_gid: str) -> dict[str, date | None] | None:
    raw = parse_meta_field(sections, _REMIND_OPTIONS_KEY)
    if raw is None or not str(raw).strip():
        return None
    options = _parse_remind_options(raw)
    if options is None:
        _log.warning(
            "task %s: unreadable %s %r; reminder options are ignored until the next reminder",
            task_gid,
            _REMIND_OPTIONS_KEY,
            raw,
        )
    return options


def _placeholders(template: str) -> set[str]:
    return {name.split(".")[0].split("[")[0] for _, name, _, _ in string.Formatter().parse(template) if name}


def collect_human_reply_violations(
    payload: dict[str, Any] | None,
    *,
    choices: list[str],
    today: date | None = None,
    reminder_options: Mapping[str, date | None] | None = None,
) -> list[str]:
    """Deterministic verification of record_human_reply."""
    if payload is None:
        return [language().violations["human_reply.json_missing"]]
    v: list[str] = []
    decision = payload.get("decision")
    if decision not in HUMAN_DECISIONS:
        v.append(
            language().violations["human_reply.decision_invalid"]
        )
    choice = payload.get("choice")
    reminder_labels = {k.upper() for k in (reminder_options or {})}
    if isinstance(choice, str) and choice.strip().upper() in reminder_labels:
        note = payload.get("note")
        if note is not None and not isinstance(note, str):
            v.append(language().violations["human_reply.note_not_string"])
        return v
    shown_choices = list(choices) + sorted(reminder_labels)
    if choice is not None and choice != "":
        if not isinstance(choice, str):
            v.append(language().violations["human_reply.choice_not_string"])
        elif choices and choice.upper() not in {c.upper() for c in choices}:
            v.append(language().violations["human_reply.choice_not_in_options"].format(choice=choice, choices=shown_choices))
    elif choices and decision in ("approve", "done"):
        v.append(language().violations["human_reply.choice_not_in_options"].format(choice="", choices=shown_choices))
    jchoice = payload.get("judgment_choice")
    if choices and jchoice is not None and jchoice != "":
        if not isinstance(jchoice, str):
            v.append(language().violations["human_reply.choice_not_string"])
        elif jchoice.strip().upper() not in {c.upper() for c in choices}:
            v.append(language().violations["human_reply.choice_not_in_options"].format(choice=jchoice, choices=shown_choices))
    due_on = payload.get("due_on")
    if decision in ("defer", "replan") and (due_on is None or due_on == ""):
        v.append(language().violations["human_reply.due_on_format"])
    elif due_on is not None and due_on != "":
        if not isinstance(due_on, str) or not DATE_RE.match(due_on):
            v.append(language().violations["human_reply.due_on_format"])
        else:
            base = today if today is not None else local_today()
            try:
                d = parse_date(due_on)
            except ValueError:
                v.append(language().violations["human_reply.due_on_format"])
            else:
                if d <= base:
                    v.append(language().violations["human_reply.due_on_future"])
    if decision == "replan":
        cascade = payload.get("cascade")
        if not isinstance(cascade, bool):
            v.append(language().violations["human_reply.cascade_bool"])
        if "split" in payload and not isinstance(payload.get("split"), list):
            v.append(language().violations["human_reply.split_array"])
    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        v.append(language().violations["human_reply.note_not_string"])
    return v


def _build_human_reply_prompt(
    *,
    message: str,
    sections: dict[str, str],
    choices: list[str],
    reminder_options: Mapping[str, date | None] | None,
    today: date,
) -> str:
    objective = objective_text(sections).strip()
    draft = (sections.get("draft") or "").strip()
    acceptance = "\n".join(section_items(sections.get("acceptance") or ""))
    judgment = _judgment_text(sections)
    none_text = language().prompts["human_reply.none"]
    choice_hint = ", ".join(choices) if choices else none_text
    today_text = f"{format_date(today)} ({_WEEKDAYS[today.weekday()]})"
    if reminder_options:
        option_text = "\n".join(
            _remind_option_line(_REMIND_OPTION_BY_LABEL[label], day=day)
            for label, day in reminder_options.items()
        )
    else:
        option_text = none_text
    template = language().prompts["human_reply.prompt"]
    text = template.format(
        choice_hint=choice_hint,
        objective=objective,
        judgment=judgment or none_text,
        draft=draft,
        acceptance=acceptance,
        message=message,
        today=today_text,
        reminder_options=option_text,
    )
    present = _placeholders(template)
    if "today" not in present:
        text += f"\n\nToday: {today_text}"
    if "reminder_options" not in present:
        text += (
            '\n\nReminder options (not task choices; to pick one, put its label such as R2 in "choice"):\n'
            + option_text
        )
    return text


def _append_draft(draft: str, addition: str) -> str:
    addition = (addition or "").strip()
    if not addition:
        return draft
    draft = (draft or "").strip()
    return f"{draft}\n{addition}".strip() if draft else addition


def record_human_reply(
    task_gid: str,
    message: str,
    *,
    ref: str,
    project_gid: str | None = None,
    dry_run: bool = False,
    today: date | None = None,
    metrics_path: Path | None = None,
    event_sink: EventSink | None = None,
) -> RecordHumanReplyResult:
    """Interpret the human's reply on the human channel, then transition the state, update the body and clean up pending."""
    from tasksmith import pending as loops_pending

    exec_id = execution_id("human-reply", task_gid)

    def _finish(
        result: RecordHumanReplyResult,
        *,
        interpretation: dict[str, Any] | None,
    ) -> RecordHumanReplyResult:
        if not dry_run:
            emit_event(
                resolve_event_sink(event_sink),
                "human_reply",
                task_gid=task_gid,
                task_name=task.get("name"),
                permalink_url=task.get("permalink_url"),
                summary=(
                    language().messages["events.record_human_reply.summary"].format(reply=message.strip()[:80], decision=result.decision, transitioned_to=result.transitioned_to)
                ),
                execution_id=exec_id,
                actor="tasksmith-record-human-reply",
            )
        append_metrics(
            {
                "kind": "tasksmith_human_reply",
                "timestamp": utc_now_iso(),
                "task_gid": task_gid,
                "raw_message": message,
                "interpretation": interpretation,
                "decision": result.decision,
                "violations": list(result.violations),
                "transitioned_to": result.transitioned_to,
            },
            metrics_path=metrics_path,
        )
        return result

    task = task_store().get_task(
        task_gid,
    )
    body = task.get("body")
    if not isinstance(body, str) or not is_controlled_notes(body):
        raise _body_error(task_gid)
    sections = parse_sections(body)
    if sections is None:
        raise _body_error(task_gid)

    state = parse_meta_field(sections, "state")
    if state not in (PipelineState.WAITING_HUMAN.value, PipelineState.REVIEW.value):
        raise InvalidTaskStateError(
            f"task is not WAITING_HUMAN or REVIEW (current: {state})", gid=task_gid
        )
    pending_entry = loops_pending.lookup(ref)
    expected_loop = f"tasksmith:{task_gid}"
    if pending_entry is None or pending_entry.loop_id != expected_loop:
        raise InvalidTaskStateError(f"ref does not match task {task_gid}", gid=task_gid)

    if state == PipelineState.WAITING_HUMAN.value:
        if parse_meta_field(sections, "_andon_id") and not parse_meta_field(sections, "_request_id"):
            raise InvalidValueError(
                f"task {task_gid}: control metadata has _andon_id but no _request_id; "
                "rename the key to _request_id",
                hint="rename _andon_id to _request_id in the task body",
            )
        if any(
            v.rule_id == "design_doc.judgment_in_objective"
            for v in check_design_doc(sections, body=body)
        ):
            raise InvalidValueError(
                f"task {task_gid}: {language().violations['design_doc.judgment_in_objective.detail']}",
                hint="move the decisions block from the objective to the Open decisions section",
            )

    if dry_run:
        return RecordHumanReplyResult(
            task_gid=task_gid,
            decision="not_interpreted",
            choice=None,
            note=None,
            transitioned_to=state,
            violations=[],
        )

    choices = parse_judgment_choices(_judgment_text(sections))
    reminder_options = _stored_remind_options(sections, task_gid)
    today_d = today if today is not None else local_today()
    prompt = _build_human_reply_prompt(
        message=message,
        sections=sections,
        choices=choices,
        reminder_options=reminder_options,
        today=today_d,
    )

    try:
        engine_stdout = thinker().ask(prompt, weight="light", timeout=600)
    except Exception:
        # Any thinker failure (EngineUnavailable, EngineFailed, TimeoutError, ...)
        # pauses the reply: notify once and re-raise without touching state.
        if not dry_run and human_channel_installed():
            human_channel().follow_up(ref, language().messages["human_reply.engine_paused"])
        raise

    stdout = engine_stdout

    fresh = task_store().get_task(task_gid)
    if fresh.get("body") != body or bool(fresh.get("completed")) != bool(task.get("completed")):
        fresh_body = fresh.get("body")
        fresh_sections = parse_sections(fresh_body) if isinstance(fresh_body, str) else None
        fresh_state = (parse_meta_field(fresh_sections, "state") if fresh_sections else None) or ""
        notice = language().messages.get("human_reply.task_changed", _TASK_CHANGED_NOTICE)
        if human_channel_installed():
            human_channel().follow_up(ref, notice)
        return _finish(
            RecordHumanReplyResult(
                task_gid=task_gid,
                decision="not_applied",
                choice=None,
                note=None,
                transitioned_to=fresh_state,
                violations=[notice],
            ),
            interpretation=_extract_payload(stdout),
        )

    payload = _extract_payload(stdout)
    violations = collect_human_reply_violations(
        payload, choices=choices, today=today, reminder_options=reminder_options
    )
    can_clarify = pending_entry.question_id is not None

    def _comment(detail: str, state: PipelineState) -> None:
        if dry_run:
            return
        task_store().add_comment(
            task_gid,
            pipeline_status_comment(
                state=state,
                actor="tasksmith-record-human-reply",
                execution_id=exec_id,
                detail=detail,
            ),
        )

    def _post_clarify(text: str) -> None:
        if dry_run:
            return
        if human_channel_installed():
            human_channel().follow_up(ref, text)

    if violations:
        clarify = (
            language().messages["human_reply.clarify_unresolved"].format(reasons='; '.join(violations))
        )
        if can_clarify:
            _post_clarify(clarify)
            if not dry_run:
                loops_pending.clear_question(ref)
        if not dry_run:
            transition_task(
                task_gid,
                state=PipelineState.REVIEW,
                actor="tasksmith-record-human-reply",
                execution_id=exec_id,
                detail=language().messages["human_reply.verify_failed_detail"].format(message=message, interpretation=stdout[:2000], violations=violations),
            )
        return _finish(
            RecordHumanReplyResult(
                task_gid=task_gid,
                decision="unclear",
                choice=None,
                note=None,
                transitioned_to=PipelineState.REVIEW.value,
                violations=violations,
            ),
            interpretation=payload if isinstance(payload, dict) else None,
        )

    assert payload is not None
    decision = str(payload["decision"])
    choice_raw = payload.get("choice")
    choice = str(choice_raw).strip() if isinstance(choice_raw, str) and choice_raw.strip() else None
    note_raw = payload.get("note")
    note = str(note_raw).strip() if isinstance(note_raw, str) and note_raw.strip() else None
    due_on_raw = payload.get("due_on")
    due_on = (
        str(due_on_raw).strip()
        if isinstance(due_on_raw, str) and due_on_raw.strip()
        else None
    )

    interpretation = json.dumps(payload, ensure_ascii=False)
    audit = language().messages["human_reply.interpretation_audit"].format(message=message, interpretation=interpretation)

    restart_only = False
    remind_label = choice.upper() if choice and reminder_options else None
    if remind_label is not None and remind_label in reminder_options:  # type: ignore[operator]
        option = _REMIND_OPTION_BY_LABEL[remind_label]
        choice = None
        note = None
        if option.action == "reject":
            decision = "reject"
        else:
            decision = "defer"
            if option.action == "restart":
                restart_only = True
                due_on = None
            else:
                stored_day = reminder_options[remind_label]  # type: ignore[index]
                assert stored_day is not None
                due_on = format_date(stored_day)
        payload = {**payload, "decision": decision, "cascade": False, "split": []}

    if decision == "unclear":
        if can_clarify:
            _post_clarify(
                language().messages["human_reply.clarify_unclear"]
            )
            if not dry_run:
                loops_pending.clear_question(ref)
        if not dry_run:
            transition_task(
                task_gid,
                state=PipelineState.REVIEW,
                actor="tasksmith-record-human-reply",
                execution_id=exec_id,
                detail=audit,
            )
        # unclear keeps pending (no unregister); the question is cleared when the clarification is sent
        return _finish(
            RecordHumanReplyResult(
                task_gid=task_gid,
                decision=decision,
                choice=choice,
                note=note,
                transitioned_to=PipelineState.REVIEW.value,
                violations=[],
            ),
            interpretation=payload,
        )

    bad_executor: list[str] = []

    def _apply_fill_notes(base_notes: str) -> str:
        """Apply only the non-empty fields of the fill payload to the body."""
        updated = base_notes
        executor_raw = payload.get("executor")
        if isinstance(executor_raw, str) and executor_raw.strip():
            try:
                updated = update_meta_field(updated, "executor", executor_raw.strip(), create=True)
            except InvalidValueError:
                bad_executor.append(executor_raw.strip())
        deliverables_raw = payload.get("deliverables")
        if isinstance(deliverables_raw, list):
            items = [str(x).strip() for x in deliverables_raw if str(x).strip()]
            if items:
                updated = replace_editable_sections(updated, deliverables=items)
        elif isinstance(deliverables_raw, str) and deliverables_raw.strip():
            updated = replace_editable_sections(updated, deliverables=deliverables_raw.strip())
        acceptance_raw = payload.get("acceptance")
        if isinstance(acceptance_raw, list):
            items = [str(x).strip() for x in acceptance_raw if str(x).strip()]
            if items:
                updated = replace_editable_sections(updated, acceptance=items)
        elif isinstance(acceptance_raw, str) and acceptance_raw.strip():
            updated = replace_editable_sections(updated, acceptance=acceptance_raw.strip())

        judgment_choice_raw = payload.get("judgment_choice")
        jchoice = (
            str(judgment_choice_raw).strip()
            if isinstance(judgment_choice_raw, str) and judgment_choice_raw.strip()
            else None
        )
        # choice fallback when judgment_choice is not given (the LLM returned only choice)
        if jchoice is None and choice:
            jchoice = choice

        secs = parse_sections(updated)
        assert secs is not None
        draft_cur = secs.get("draft") or ""
        if jchoice:
            # move judgments to draft, empty the section and let it pass the READY gate
            decision_line = language().messages["judgment_replace.decided"].format(choice=jchoice)
            if note:
                decision_line += language().messages["common.note_suffix"].format(note=note)
            draft_cur = _append_draft(draft_cur, decision_line)
            secs["judgments"] = ""
            secs["draft"] = draft_cur
            updated = serialize_sections(secs)
        elif note:
            draft_cur = _append_draft(draft_cur, note)
            updated = replace_editable_sections(updated, draft=draft_cur)
        return updated

    if decision == "fill":
        filled_notes = _apply_fill_notes(body)
        filled_sections = parse_sections(filled_notes)
        assert filled_sections is not None

        parent = task.get("parent")
        is_subtask = isinstance(parent, dict) and bool(parent.get("gid"))
        design_violations = check_design_doc(
            filled_sections, body=filled_notes, is_subtask=is_subtask
        )
        if bad_executor and not any(
            v.rule_id == "design_doc.executor_not_found" for v in design_violations
        ):
            design_violations.append(
                Violation(
                    rule_id="design_doc.executor_not_found",
                    message=language().violations["design_doc.executor_not_found.bad_format"],
                )
            )
        if dry_run:
            target = (
                PipelineState.READY.value
                if not design_violations
                else PipelineState.REVIEW.value
            )
            return _finish(
                RecordHumanReplyResult(
                    task_gid=task_gid,
                    decision=decision,
                    choice=choice,
                    note=note,
                    transitioned_to=target,
                    violations=[f"{v.rule_id}: {v.message}" for v in design_violations],
                ),
                interpretation=payload,
            )
        task_store().update_task(task_gid, body=filled_notes)
        if not design_violations:
            transition_task(
                task_gid,
                state=PipelineState.READY,
                actor="tasksmith-fill",
                execution_id=execution_id("human-reply-fill", task_gid),
                detail=audit,
            )
            loops_pending.clear_question(ref)
            loops_pending.unregister(ref)
            return _finish(
                RecordHumanReplyResult(
                    task_gid=task_gid,
                    decision=decision,
                    choice=choice,
                    note=note,
                    transitioned_to=PipelineState.READY.value,
                ),
                interpretation=payload,
            )
        # remaining violations -> stay in REVIEW, ask back only once
        listing = format_violations_comment(design_violations)
        clarify = (
            language().messages["human_reply.fill_incomplete"] + listing
        )
        if can_clarify:
            _post_clarify(clarify)
            loops_pending.clear_question(ref)
        _comment(audit + language().messages["human_reply.fill_remaining"].format(listing=listing), PipelineState(state))
        return _finish(
            RecordHumanReplyResult(
                task_gid=task_gid,
                decision=decision,
                choice=choice,
                note=note,
                transitioned_to=state,
                violations=[f"{v.rule_id}: {v.message}" for v in design_violations],
            ),
            interpretation=payload,
        )

    if dry_run:
        target_map = {
            "approve": PipelineState.DONE.value,
            "done": PipelineState.DONE.value,
            "revise": PipelineState.READY.value,
            "reject": PipelineState.BLOCKED.value,
            "defer": PipelineState.WAITING_HUMAN.value,
            "replan": PipelineState.WAITING_HUMAN.value,
        }
        if decision in ("defer", "replan"):
            old_due = task.get("due_on")
            delta_days: int | None = None
            if (
                isinstance(old_due, str)
                and DATE_RE.match(old_due)
                and due_on
                and DATE_RE.match(due_on)
            ):
                delta_days = (parse_date(due_on) - parse_date(old_due)).days
            split_raw = payload.get("split") if decision == "replan" else []
            if not isinstance(split_raw, list):
                split_raw = []
            count_raw = parse_meta_field(sections, "_replan_count")
            replan_n = int(count_raw) if count_raw and str(count_raw).isdigit() else 0
            append_metrics(
                {
                    "kind": "tasksmith_replan",
                    "timestamp": utc_now_iso(),
                    "task_gid": task_gid,
                    "delta_days": delta_days,
                    "cascaded": [],
                    "split_count": len([s for s in split_raw if str(s).strip()]),
                    "replan_count": replan_n + 1,
                },
                metrics_path=metrics_path,
            )
        return _finish(
            RecordHumanReplyResult(
                task_gid=task_gid,
                decision=decision,
                choice=choice,
                note=note,
                transitioned_to=target_map[decision],
                violations=[],
            ),
            interpretation=payload,
        )

    draft = sections.get("draft") or ""
    updated_notes = body

    if decision in ("approve", "done"):
        draft_add = language().messages["human_reply.decision_draft_line"].format(decision_label=choice or decision)
        if note:
            draft_add += f" / {note}"
        draft = _append_draft(draft, draft_add)
        secs = dict(sections)
        secs["judgments"] = ""
        secs["draft"] = draft
        updated_notes = serialize_sections(secs)
        task_store().update_task(task_gid, body=updated_notes)
        transition_task(
            task_gid,
            state=PipelineState.DONE,
            actor="tasksmith-record-human-reply",
            execution_id=exec_id,
            detail=audit,
        )
        loops_pending.clear_question(ref)
        loops_pending.unregister(ref)
        # request answer: approve/done → resume
        _request_id_val = _meta_request_id(sections)
        if _request_id_val:
            task_store().add_comment(task_gid, f"request {_request_id_val} answered: resume")
        return _finish(
            RecordHumanReplyResult(
                task_gid=task_gid,
                decision=decision,
                choice=choice,
                note=note,
                transitioned_to=PipelineState.DONE.value,
            ),
            interpretation=payload,
        )

    if decision == "revise":
        draft = _append_draft(draft, note or language().messages["human_reply.revise_note"])
        updated_notes = replace_editable_sections(body, draft=draft)
        task_store().update_task(task_gid, body=updated_notes)
        stored = transition_task(
            task_gid,
            state=PipelineState.READY,
            actor="tasksmith-record-human-reply",
            execution_id=exec_id,
            detail=audit,
        )
        loops_pending.clear_question(ref)
        loops_pending.unregister(ref)
        return _finish(
            RecordHumanReplyResult(
                task_gid=task_gid,
                decision=decision,
                choice=choice,
                note=note,
                transitioned_to=stored.value,
            ),
            interpretation=payload,
        )

    if decision == "reject":
        draft = _append_draft(draft, note or language().messages["human_reply.reject_note"])
        updated_notes = replace_editable_sections(body, draft=draft)
        updated_notes = remove_meta_field(updated_notes, _REMIND_OPTIONS_KEY)
        task_store().update_task(task_gid, body=updated_notes)
        transition_task(
            task_gid,
            state=PipelineState.BLOCKED,
            actor="tasksmith-record-human-reply",
            execution_id=exec_id,
            detail=audit,
        )
        loops_pending.clear_question(ref)
        loops_pending.unregister(ref)
        # request answer: reject → abandon
        _request_id_val = _meta_request_id(sections)
        if _request_id_val:
            task_store().add_comment(task_gid, f"request {_request_id_val} answered: abandon")
        return _finish(
            RecordHumanReplyResult(
                task_gid=task_gid,
                decision=decision,
                choice=choice,
                note=note,
                transitioned_to=PipelineState.BLOCKED.value,
            ),
            interpretation=payload,
        )

    # defer / replan (defer is a compatibility wrapper for cascade=False, split=[])
    assert decision in ("defer", "replan")
    assert due_on is not None or restart_only
    cascade = False if decision == "defer" else bool(payload.get("cascade"))
    split_titles: list[str] = []
    if decision == "replan":
        split_raw = payload.get("split")
        if isinstance(split_raw, list):
            split_titles = [str(s).strip() for s in split_raw if str(s).strip()]

    old_due_raw = task.get("due_on")
    old_due = (
        str(old_due_raw).strip()
        if isinstance(old_due_raw, str) and DATE_RE.match(str(old_due_raw).strip())
        else None
    )
    delta_days = None
    if old_due is not None and due_on is not None:
        delta_days = (parse_date(due_on) - parse_date(old_due)).days

    count_raw = parse_meta_field(sections, "_replan_count")
    replan_count = int(count_raw) if count_raw and str(count_raw).isdigit() else 0
    now_iso = utc_now_iso()
    updated_notes = body
    if not restart_only:
        replan_count += 1
        updated_notes = update_meta_field(updated_notes, "_replan_count", str(replan_count), create=True)
    updated_notes = update_meta_field(updated_notes, "_waiting_since", now_iso, create=True)
    updated_notes = update_meta_field(updated_notes, "_reminded_count", "0", create=True)
    updated_notes = remove_meta_field(updated_notes, _REMIND_OPTIONS_KEY)
    task_store().update_task(task_gid, due_on=due_on, body=updated_notes)

    cascaded: list[str] = []
    if cascade and delta_days is not None and due_on is not None:
        pid = resolve_project_gid(project_gid)
        rows = task_store().list_tasks(pid)
        all_by_gid = index_all_tasks(rows)
        new_due_d = parse_date(due_on)
        for gid, row in all_by_gid.items():
            if gid == task_gid:
                continue
            notes_s = row.get("body")
            deps = body_depends_on(notes_s if isinstance(notes_s, str) else None)
            if task_gid not in deps:
                continue
            notes_state, _ = body_meta(notes_s if isinstance(notes_s, str) else None)
            if notes_state in (PipelineState.DONE.value, PipelineState.BLOCKED.value):
                continue
            row_due = row.get("due_on")
            if not isinstance(row_due, str) or not DATE_RE.match(row_due):
                continue
            row_due_d = parse_date(row_due)
            if row_due_d >= new_due_d:
                continue
            shifted = format_date(row_due_d + timedelta(days=delta_days))
            task_store().update_task(gid, due_on=shifted)
            task_store().add_comment(
                gid,
                pipeline_status_comment(
                    state=PipelineState.WAITING_HUMAN,
                    actor="tasksmith-replan",
                    execution_id=execution_id("replan-cascade", gid),
                    detail=f"cascade from {task_gid}: due_on {row_due} → {shifted}",
                ),
            )
            cascaded.append(gid)

    for title in split_titles:
        sub_notes = build_controlled_notes(
            objective=title, owner=OwnerType.HUMAN, state=PipelineState.REVIEW
        )
        task_store().create_subtask(task_gid, title, due_on=due_on, body=sub_notes)

    detail = audit + (f"\ndue_on → {due_on}" if due_on is not None else "\nwaiting restarted")
    if cascaded:
        detail += f"\ncascaded: {', '.join(cascaded)}"
    if split_titles:
        detail += f"\nsplit: {len(split_titles)}"
    task_store().add_comment(
        task_gid,
        pipeline_status_comment(
            state=PipelineState(state),
            actor="tasksmith-replan",
            execution_id=execution_id("replan", task_gid),
            detail=detail,
        ),
    )
    loops_pending.clear_question(ref)
    loops_pending.set_question(ref, task_gid)
    if not restart_only:
        append_metrics(
            {
                "kind": "tasksmith_replan",
                "timestamp": now_iso,
                "task_gid": task_gid,
                "delta_days": delta_days,
                "cascaded": cascaded,
                "split_count": len(split_titles),
                "replan_count": replan_count,
            },
            metrics_path=metrics_path,
        )
    return _finish(
        RecordHumanReplyResult(
            task_gid=task_gid,
            decision=decision,
            choice=choice,
            note=note,
            transitioned_to=state,
        ),
        interpretation=payload,
    )


def _next_monday(day: date) -> date:
    """The first Monday after day (the following week if day is a Monday)."""
    days_ahead = 0 - day.weekday()  # Monday=0
    if days_ahead <= 0:
        days_ahead += 7
    return day + timedelta(days=days_ahead)


def _parse_reminded_count(sections: dict[str, str] | None) -> int:
    if not sections:
        return 0
    raw = parse_meta_field(sections, "_reminded_count")
    if raw is None or not str(raw).strip():
        return 0
    try:
        return max(0, int(str(raw).strip()))
    except ValueError:
        return 0


def _remind_threshold_hours(remind_after_hours: int, reminded_count: int) -> int:
    """Cumulative interval: remind_after_hours * (2^(count+1) - 1)."""
    return int(remind_after_hours) * ((2 ** (reminded_count + 1)) - 1)


def _parse_iso_utc(value: str) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        return parse_timestamp(raw, naive_tz=timezone.utc).astimezone(timezone.utc)
    except ValueError:
        return None


def remind_waiting_humans(
    waiting: list[ReconcileNode],
    *,
    remind_after_hours: int,
    remind_max_count: int = 3,
    dry_run: bool = False,
    now: datetime | None = None,
    project_gid: str | None = None,
) -> list[str]:
    """Remind overdue WAITING_HUMAN nodes with choices, or move them to REVIEW when the cap is exceeded."""
    from tasksmith import pending as loops_pending

    acted: list[str] = []
    now_utc = now or datetime.now(timezone.utc)
    for node in waiting:
        task = task_store().get_task(
            node.task_gid
        )
        body = task.get("body")
        notes_s = body if isinstance(body, str) else None
        secs = parse_sections(notes_s) if notes_s else None
        if secs and parse_meta_field(secs, "_remind") == "off":
            continue
        since_raw = parse_meta_field(secs, "_waiting_since") if secs else None
        if not since_raw:
            continue
        since_dt = _parse_iso_utc(since_raw)
        if since_dt is None:
            continue
        count = _parse_reminded_count(secs)
        elapsed = now_utc - since_dt
        threshold = timedelta(hours=_remind_threshold_hours(remind_after_hours, count))
        if elapsed < threshold:
            continue
        ref = loops_pending.find_by_loop_id(f"tasksmith:{node.task_gid}")
        if ref is None:
            if not dry_run:
                transition_task(
                    node.task_gid,
                    state=PipelineState.BLOCKED,
                    actor="tasksmith-remind",
                    execution_id=execution_id("remind", node.task_gid),
                    detail="no pending ref for WAITING_HUMAN",
                )
            continue

        if count >= remind_max_count:
            escalate_text = (
                language().messages["remind.escalated"].format(name=node.name)
            )
            if not dry_run:
                try:
                    if human_channel_installed():
                        human_channel().follow_up(ref, escalate_text)
                except Exception:
                    _log.exception("remind follow_up failed gid=%s", node.task_gid)
                    continue
                if notes_s is not None and secs is not None:
                    cleaned = remove_meta_field(notes_s, _REMIND_OPTIONS_KEY)
                    if cleaned != notes_s:
                        task_store().update_task(node.task_gid, body=cleaned)
                transition_task(
                    node.task_gid,
                    state=PipelineState.REVIEW,
                    actor="tasksmith-remind-escalate",
                    execution_id=execution_id("remind-escalate", node.task_gid),
                    detail=escalate_text,
                )
                loops_pending.unregister(ref)
            acted.append(node.task_gid)
            continue

        due_on_raw = task.get("due_on")
        due_on = (
            str(due_on_raw).strip()
            if isinstance(due_on_raw, str) and DATE_RE.match(str(due_on_raw).strip())
            else None
        )
        shown: dict[str, date | None] = {"R1": None}
        if due_on is not None:
            shown["R2"] = parse_date(due_on) + timedelta(days=1)
            shown["R3"] = _next_monday(now_utc.astimezone(tz()).date())
        shown["R4"] = None
        lines = [language().messages["remind.waiting"].format(name=node.name)]
        lines.extend(
            _remind_option_line(_REMIND_OPTION_BY_LABEL[label], day=day)
            for label, day in shown.items()
        )
        text = "\n".join(lines)
        new_count = count + 1
        if not dry_run:
            try:
                if human_channel_installed():
                    human_channel().follow_up(ref, text)
            except Exception:
                _log.exception("remind follow_up failed gid=%s", node.task_gid)
                continue
            assert notes_s is not None
            updated = update_meta_field(
                notes_s, "_reminded_count", str(new_count), create=True
            )
            updated = update_meta_field(
                updated, _REMIND_OPTIONS_KEY, _format_remind_options(shown), create=True
            )
            task_store().update_task(node.task_gid, body=updated)
            task_store().add_comment(
                node.task_gid,
                f"{text}\n\n_reminded_count: {new_count}\n"
                f"ACTOR: tasksmith-tick\n"
                f"EXECUTION_ID: {execution_id('remind', node.task_gid)}",
            )
        acted.append(node.task_gid)
    return acted
