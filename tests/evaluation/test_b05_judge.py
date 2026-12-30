# SPDX-License-Identifier: AGPL-3.0
"""The second phase may read only complete, unmodified generation checkpoints."""

import json
from argparse import Namespace
from pathlib import Path

import pytest

from memory_eval.b04 import _json_digest, _safe_endpoint, _sha256
from proactive_eval import b05, b05_judge

_URL = "http://localhost:8081/v1"


def _generation(tmp_path):
    config = {
        "defer_judge": True,
        "judge_model": {"model": "judge", "base_url": _safe_endpoint(_URL), "max_tokens": 200},
        "reply_model": {"model": "reply", "reasoning_effort": "none"},
        "code_fingerprint": {name: _sha256(b05._REPO / name if "/" in name else Path(b05.__file__).with_name(name))
                             for name in ("b05.py", "b05_judge.py", "b05_prompts.py", "b05_data.py",
                                          "memory_eval/judge.py")},
        "bootstrap_replicates": 100, "seed": 123, "m6_extra_channels": ["hybrid"],
    }
    fingerprint = _json_digest(config)
    rows = b05.Checkpoint(tmp_path / "results.jsonl")
    for task, condition in [("joint-memuse", "M0"), ("m6", "M6"), ("m6-hybrid", "M6")]:
        rows.add({"task": task, "condition": condition, "item_id": "positive", "key": task,
                  "cluster": "cluster", "generation": "GENERATED", "polarity": "positive",
                  "pack_memory_count": 0, "judge_request": {"prompt": "private " + task, "fields": ["integration"]}})
    rows.add({"task": "pairing", "cell": "T0", "qid": "q", "key": "pairing", "cluster": "cluster",
              "generation": "GENERATED", "judge_request": {"prompt": "private question"}})
    meta = {"fingerprint": fingerprint, "deferred_rows_sha256": _sha256(rows.path)}
    (tmp_path / "meta.json").write_text(json.dumps(meta))
    (tmp_path / "report").mkdir()
    (tmp_path / "report/proactive_b05_report.json").write_text(json.dumps({
        "fingerprint_inputs": config, "run_fingerprint": fingerprint, "errors": [],
        "task_status": {"m6": "COMPLETE", "pairing": "COMPLETE"},
        "rows_by_task": {r["task"]: 1 for r in rows.rows.values()},
    }))
    return Namespace(workdir=tmp_path, judge_base_url=_URL, judge_model="judge", judge_api_key="",
                     max_runtime_seconds=30, max_calls=2, stop_at_unix=None)


def test_resume_without_regenerating_or_billing_prior_scores(tmp_path, monkeypatch):
    args = _generation(tmp_path)
    calls = []

    def chat(self, user, **kwargs):
        calls.append(user)
        assert self.model == "judge"
        return {"text": "CORRECT" if "question" in user else json.dumps({"integration": "m6" in user})}

    monkeypatch.setattr(b05_judge.EvalLLM, "chat", chat)
    monkeypatch.setattr(b05, "_list_endpoint_models", lambda *a, **kw: {})
    assert b05_judge.score(args) == 1
    assert b05_judge.score(args) == 0
    assert b05_judge.score(args) == 0
    assert len(set(calls)) == len(calls) == 4
    text = (tmp_path / "report/independent_judge.json").read_text()
    assert "private" not in text
    report = json.loads(text)
    assert report["pending"] == 0
    assert report["results"]["m6_by_channel"]["hybrid"]["paired"]["integration_M6_minus_M0"]["difference"] == 1


def test_refuse_substitution_and_modified_checkpoint(tmp_path):
    _generation(tmp_path)
    with pytest.raises(ValueError, match="independently"):
        b05_judge._load(tmp_path, _URL, "reply")
    (tmp_path / "results.jsonl").write_text("")
    with pytest.raises(ValueError, match="changed"):
        b05_judge._load(tmp_path, _URL, "judge")


def test_deferred_preflight_does_not_require_resident_judge(tmp_path, monkeypatch):
    args = b05.build_parser().parse_args(["--workdir", str(tmp_path), "--llm-base-url", _URL,
                                          "--llm-model", "reply", "--judge-model", "judge",
                                          "--tasks", "joint", "--channel", "rule", "--defer-judge"])
    monkeypatch.setattr(b05, "_list_endpoint_models", lambda url, ids, *a, **kw: ids)
    assert b05._model_preflight(args, b05.validate_args(args)[0]) == {"requested": True, "reply": ["reply"]}
    args.judge_model = "reply"
    with pytest.raises(ValueError, match="distinct"):
        b05.validate_args(args)
