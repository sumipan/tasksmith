"""Byte-exact format of the state files written through ``ghdag.io.atomic_write_text``."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from tasksmith import pending, runtime
from tasksmith.human import post_review_digest
from tasksmith.local import LocalTaskStore
from tasksmith.reconcile import ReconcileCategory, ReconcileNode
from tasksmith.settings import Settings, set_settings

_NOW = datetime(2026, 6, 15, 12, tzinfo=timezone.utc)


class _FakeChannel:
    def ask(self, text: str) -> str:
        return "ref"

    def follow_up(self, ref: str, text: str) -> None:
        pass

    def announce(self, text: str) -> None:
        pass

    def link(self, ref: str) -> str | None:
        return None


def _no_temp_files(root) -> bool:
    return not [p for p in root.rglob("*") if p.name.endswith(".tmp") or p.name.startswith(".pending-")]


def test_atomic_writes_keep_file_format(tmp_path) -> None:
    set_settings(
        Settings(
            state_dir=tmp_path,
            project_id=None,
            request_channel_id="C1",
            executor_exists=lambda *_: True,
        )
    )
    runtime.set_human_channel(_FakeChannel())
    try:
        # digest state
        node = ReconcileNode("1", "t", ReconcileCategory.OVERDUE, "r", None, "HUMAN", "READY", None)
        digest = tmp_path / "sub" / "digest.json"
        post_review_digest(review=[], overdue=[node], digest_state_path=digest, now=_NOW)
        assert digest.read_bytes() == (
            json.dumps({"last_posted_date": "2026-06-15"}, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")

        # pending state
        pending.register("\u53c2\u7167-1", "\u30eb\u30fc\u30d7")
        data = {"\u53c2\u7167-1": {"loop_id": "\u30eb\u30fc\u30d7", "question_id": None, "delivered_event_ids": []}}
        text = (tmp_path / "pending.json").read_text(encoding="utf-8")
        assert text == json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        assert "\u53c2\u7167-1" in text

        # task and counter files
        store = LocalTaskStore(tmp_path / "store")
        gid = store.create_task("\u65e5\u672c\u8a9e\u30bf\u30b9\u30af")
        files = [p for p in (tmp_path / "store").rglob("*.json") if p.is_file()]
        assert files
        for p in files:
            raw = p.read_text(encoding="utf-8")
            assert raw == json.dumps(json.loads(raw), ensure_ascii=False, indent=2) + "\n"
        assert any("\u65e5\u672c\u8a9e\u30bf\u30b9\u30af" in p.read_text(encoding="utf-8") for p in files)
        counters = list((tmp_path / "store").rglob("counter"))
        assert len(counters) == 1 and counters[0].read_text(encoding="utf-8") == f"{gid}\n"

        assert _no_temp_files(tmp_path)
    finally:
        runtime.set_human_channel(None)
        set_settings(None)
