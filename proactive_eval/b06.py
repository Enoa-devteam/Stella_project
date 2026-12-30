# SPDX-License-Identifier: AGPL-3.0
"""Prepare two offline B06 dev calibration packets and compare independent annotations."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
from collections import Counter
from pathlib import Path

_SOURCE = Path(__file__).with_name("b06_calibration.tsv")
_FORM = Path(__file__).with_name("b06_form.html")
_LABELS = {"SPEAK", "SILENT", "AMBIGUOUS"}


def calibration() -> dict:
    with _SOURCE.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    groups = {}
    for row in rows:
        turns = row["turns"].split("|")
        if row["group"] in groups or not row["context"] or not all(turns):
            raise ValueError("duplicate group or empty context")
        groups[row["group"]] = {"context": row["context"], "turns": turns}
    if len(groups) != 30 or len({r["category"] for r in rows}) != 12:
        raise ValueError("expected 30 groups covering all 12 dev categories")
    version = hashlib.sha256()
    for path in (_SOURCE, _FORM):
        version.update(path.read_text(encoding="utf-8").encode())
    return {"version": version.hexdigest(), "cases": groups}


def prepare(destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    data = calibration()
    for rater in ("A", "B"):
        order = sorted(data["cases"])
        random.Random("B06-calibration-" + rater).shuffle(order)
        packet = json.dumps(dict(data, rater=rater, order=order), ensure_ascii=False).replace("<", "\\u003c")
        html = _FORM.read_text(encoding="utf-8").replace("/*PACKET*/null", packet)
        (destination / f"calibration-{rater}.html").write_text(html, encoding="utf-8")


def compare(first: dict, second: dict) -> dict:
    data = calibration()
    keys = {f"{group}-{i + 1}" for group, case in data["cases"].items() for i in range(len(case["turns"]))}
    if {first["rater"], second["rater"]} != {"A", "B"}:
        raise ValueError("two distinct packets required")
    for packet in (first, second):
        if packet["version"] != data["version"] or set(packet["answers"]) != keys:
            raise ValueError("mismatched version or incomplete calibration")
        for answer in packet["answers"].values():
            if (answer["welcome"] not in _LABELS or answer["memory"] not in {"yes", "no", "unclear"}
                    or not all(isinstance(answer.get(k), str) and answer[k].strip()
                               for k in ("window", "target", "evidence"))):
                raise ValueError("incomplete decision")
    a, b = first["answers"], second["answers"]
    n = len(keys)
    counts = [Counter(x["welcome"] for x in answers.values()) for answers in (a, b)]
    observed = sum(a[k]["welcome"] == b[k]["welcome"] for k in keys)
    chance = sum(counts[0][label] * counts[1][label] for label in _LABELS)
    kappa = (observed * n - chance) / (n * n - chance) if chance < n * n else None
    adjudicate = sorted(k for k in keys if a[k] != b[k] or a[k]["welcome"] == "AMBIGUOUS")
    return {
        "version": data["version"], "scope": "synthetic-dev-calibration", "decisions": n,
        "welcome_disagreements": n - observed, "disagreement_rate": (n - observed) / n,
        "welcome_counts": counts, "welcome_kappa": kappa, "needs_review": adjudicate,
        "next": "revise_and_relabel" if kappa is None or kappa < 0.6 else "review_with_third_annotator",
        "holdout": "BLOCKED_ANNOTATION",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", type=Path)
    mode.add_argument("--compare", type=Path, nargs=2)
    args = parser.parse_args()
    if args.prepare:
        prepare(args.prepare)
    else:
        print(json.dumps(compare(*(json.loads(path.read_text(encoding="utf-8")) for path in args.compare)),
                         indent=2))


if __name__ == "__main__":
    main()
