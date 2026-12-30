# SPDX-License-Identifier: AGPL-3.0
"""Reassess individual accepted evidence spans on closed SQLite copies, without writes."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from mneme.evidence_contract import assess_candidate, verify_source_snapshot


def _recheck(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[str, str]:
    """Reconstruct one source, not the (possibly merged) candidate's whole batch."""
    if row["candidate_type"] is None:
        return "unverifiable", "missing_candidate"
    provenance = json.loads(row["provenance_json"])
    snapshot = provenance["source_snapshot"]
    source_id = row["source_row_id"]
    if not isinstance(snapshot, dict) or not verify_source_snapshot(snapshot, row["source_digest"], conn=conn):
        return "unverifiable", "source_changed_or_missing"
    if (source_id != snapshot["id"] or source_id != provenance["source_id"]
            or row["source_conversation_key"] != provenance["conversation_key"]
            or row["fact_subject_key"] != provenance["fact_object_key"]
            or provenance["verification_status"] != "accepted"):
        return "unverifiable", "binding_mismatch"

    span = provenance["exact_support_span"]
    contract = {key: provenance[key] for key in (
        "predicate_key", "canonical_value", "statement_kind", "polarity",
        "context_qualifiers", "temporal_qualifiers",
    )}
    contract.update(fact_subject_user_id=row["user_id"],
                    supports=[{"source_message_id": source_id, "exact_support_span": span}])
    result = assess_candidate(
        conn, {"type": row["candidate_type"], "user_id": row["user_id"], "content": span,
               "owner_key": row["owner_key"], "audience": row["audience"],
               "source_message_ids": [source_id], "verification_contract": contract},
        group_id=int(snapshot["group_id"]), allowed_batch_ids={source_id},
        expected_conversation_key=row["source_conversation_key"], expected_bot_id=provenance["bot_id"],
    )
    if result["status"] != "accepted":
        return "flagged", result["reason"]
    if (result["fact_subject_key"] != row["fact_subject_key"]
            or result["claim_key"] != provenance["claim_key"]):
        return "unverifiable", "binding_mismatch"
    return "retained", "accepted"


def audit(copies: list[Path]) -> dict:
    counts: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    missing_tables = 0
    paths = {path.resolve(strict=True) for path in copies}
    if not paths or len(paths) != len(copies):
        raise ValueError("supply distinct, closed database copies")
    for path in paths:
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal", "-shm")):
            raise ValueError("use a standalone SQLite backup without transactional sidecars")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA trusted_schema=OFF")
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_evidence'"
            ).fetchone():
                missing_tables += 1
                continue
            for row in conn.execute("""
                SELECT e.source_row_id, e.source_conversation_key, e.source_digest, e.provenance_json,
                       e.fact_subject_key, e.owner_key, e.audience, c.type AS candidate_type, c.user_id
                FROM memory_evidence e LEFT JOIN memory_candidates c ON e.candidate_id = c.id
                WHERE e.verification_status = 'accepted'
            """):
                try:
                    status, reason = _recheck(conn, row)
                except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                    status, reason = "unverifiable", "invalid_provenance"
                counts[status] += 1
                reasons[reason] += 1
    return {"databases": len(paths), "missing_evidence_table": missing_tables,
            "accepted_rows": sum(counts.values()),
            "counts": dict(counts), "reasons": dict(reasons)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("copies", nargs="+", type=Path)
    print(json.dumps(audit(parser.parse_args().copies), sort_keys=True))


if __name__ == "__main__":
    main()
