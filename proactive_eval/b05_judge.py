# SPDX-License-Identifier: AGPL-3.0
"""Score frozen, local B05 generation rows after unloading the reply model."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

from memory_eval.b04 import (
    BudgetedEvalLLM,
    BudgetExceededError,
    _json_digest,
    _safe_endpoint,
    _sha256,
)
from memory_eval.judge import parse_verdict
from memory_eval.llm import EvalLLM
from proactive_eval import b05


def _load(workdir: Path, base_url: str, model: str):
    report = json.loads((workdir / "report/proactive_b05_report.json").read_text(encoding="utf-8"))
    meta = json.loads((workdir / "meta.json").read_text(encoding="utf-8"))
    cfg = report["fingerprint_inputs"]
    rows_path = workdir / "results.jsonl"
    if (not cfg.get("defer_judge") or not report["task_status"]
            or set(report["task_status"].values()) != {"COMPLETE"} or report["errors"]
            or report["run_fingerprint"] != _json_digest(cfg) or meta["fingerprint"] != report["run_fingerprint"]
            or meta.get("deferred_rows_sha256") != _sha256(rows_path)):
        raise ValueError("incomplete or changed generation run")
    if (cfg["judge_model"]["model"] != model or cfg["reply_model"]["model"] == model
            or cfg["judge_model"]["base_url"] != _safe_endpoint(base_url)):
        raise ValueError("judge must match the independently configured endpoint and model")
    for name in ("b05.py", "b05_prompts.py", "b05_data.py", "b05_judge.py", "memory_eval/judge.py"):
        path = b05._REPO / name if "/" in name else Path(__file__).with_name(name)
        if cfg["code_fingerprint"][name] != _sha256(path):
            raise ValueError(f"changed scoring code: {name}")
    ckpt = b05.Checkpoint(rows_path)
    if not ckpt.rows or Counter(r["task"] for r in ckpt.rows.values()) != report["rows_by_task"]:
        raise ValueError("generation row count mismatch")
    return report, ckpt, meta["deferred_rows_sha256"]


def score(args: argparse.Namespace) -> int:
    directory = args.workdir.resolve()
    if directory == b05._REPO or b05._REPO in directory.parents:
        raise ValueError("workdir must be outside the repository")
    url = b05._validate_endpoint(args.judge_base_url, "--judge-base-url", require_v1=True)
    report, ckpt, source_hash = _load(directory, url, args.judge_model)
    cfg = report["fingerprint_inputs"]
    preflight = b05._list_endpoint_models(url, [args.judge_model], args.judge_api_key, memory=False)
    seconds = args.max_runtime_seconds
    if args.stop_at_unix is not None:
        seconds = min(seconds, int(args.stop_at_unix - time.time()))
    budget = b05.RunBudget(args.max_calls, seconds)
    cap = cfg["judge_model"]["max_tokens"]
    judge = BudgetedEvalLLM(EvalLLM(url, args.judge_model, args.judge_api_key, timeout=300),
                            budget, "judge", cap, reasoning_effort=cfg["reply_model"]["reasoning_effort"])
    identity = _json_digest([source_hash, report["run_fingerprint"]])
    folder = directory / "judgments" / identity
    folder.mkdir(parents=True, exist_ok=True)
    scores = b05.Checkpoint(folder / "scores.jsonl")
    pending = 0
    failures = 0
    for key, row in ckpt.rows.items():
        request = row.get("judge_request")
        if not request:
            if row["generation"] != "FAILED":
                raise ValueError("missing judge request")
            continue
        if not scores.has(key):
            try:
                response = b05._chat(judge, budget, "judge", request["prompt"], None, cap)
            except BudgetExceededError:
                pending += 1
                continue
            if not response["ok"]:
                failures += 1
                pending += 1
                if failures >= 3:
                    raise RuntimeError("judge endpoint failed three times; resume with the same run")
                continue
            raw = response["text"]
            if row["task"] == "pairing":
                result = parse_verdict(raw)
            else:
                result = {"judge": b05.prompts.parse_judge(raw, request["fields"]), "raw": raw[:400]}
            scores.add({"key": key, **result})
        row.update(scores.rows[key])
    summary = b05.aggregate(ckpt, argparse.Namespace(**cfg), [])
    status = "PARTIAL" if pending else "MEASURED_IN_SCOPE"
    output = {
        "schema": "stella-b05-independent-judge/1", "status": status,
        "generation_fingerprint": report["run_fingerprint"], "generation_sha256": source_hash,
        "generated_at": b05._utcnow(), "judge": cfg["judge_model"], "reply": cfg["reply_model"],
        "preflight": preflight, "judgments": len(scores.rows), "pending": pending,
        "generation_states": dict(Counter(row["generation"] for row in ckpt.rows.values())),
        "calls_this_invocation": len(budget.calls), "errors_this_invocation": failures,
        "results": summary,
    }
    path = directory / "report/independent_judge.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(output, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    print(f"{status}: {len(scores.rows)} judgments, {pending} pending")
    return int(bool(pending))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workdir", type=Path, required=True)
    parser.add_argument("--judge-base-url", required=True)
    parser.add_argument("--judge-model", required=True)
    parser.add_argument("--judge-api-key", default="")
    parser.add_argument("--max-calls", type=int, default=200)
    parser.add_argument("--max-runtime-seconds", type=int, default=1800)
    parser.add_argument("--stop-at-unix", type=int)
    return score(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
