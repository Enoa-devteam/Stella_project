# SPDX-License-Identifier: AGPL-3.0
"""Replay sanitized 0.172.0 App Server evidence recorded on 2026-12-03."""

import json
from collections import defaultdict
from pathlib import Path

import pytest

from cometa.backends.codex_events import notification_to_event


@pytest.fixture(scope="module")
def scenarios():
    pytest.importorskip("openai_codex")
    from openai_codex.generated.notification_registry import NOTIFICATION_MODELS
    from openai_codex.models import Notification

    grouped = defaultdict(list)
    fixture = Path(__file__).parent / "fixtures" / "codex_events_0172.jsonl"
    for line in fixture.read_text(encoding="utf-8").splitlines():
        raw = json.loads(line)
        model = NOTIFICATION_MODELS.get(raw["method"])
        payload = model.model_validate(raw["payload"]) if model else raw["payload"]
        grouped[raw["__scenario__"]].append(
            notification_to_event(Notification(method=raw["method"], payload=payload))
        )
    return grouped


@pytest.mark.parametrize("scenario,text", [("completed", "M0_READY"), ("command", "m0-probe-ok")])
def test_completed_turn_keeps_final_text_and_usage(scenarios, scenario, text):
    events = scenarios[scenario]
    assert events[-1].kind == "completed"
    assert events[-1].payload["text"] == text
    kinds = [event.kind for event in events]
    assert "message_delta" in kinds and "message_final" in kinds and "usage" in kinds
    if scenario == "command":
        records = [event.payload for event in events if event.kind == "command_record"]
        assert any("echo m0-probe-ok" in json.dumps(record) for record in records)


def test_cancelled_turn_is_not_success(scenarios):
    events = scenarios["interrupt"]
    assert events[-1].kind == "interrupted"
    assert not any(event.kind in {"completed", "failed"} for event in events)
