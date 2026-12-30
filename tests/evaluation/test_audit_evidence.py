# SPDX-License-Identifier: AGPL-3.0
"""Offline evidence recheck must not disclose, rewrite or silently drop rows."""

import json
import sqlite3
from contextlib import closing

import pytest

from mneme.evidence_contract import assess_candidate
from proactive_eval.audit_evidence import audit


def _fixture(path, text="I like tea"):
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE group_messages(id, group_id, user_id, content, bot_id, conversation_key);
            CREATE TABLE memory_candidates(id, type, user_id);
            CREATE TABLE memory_evidence(candidate_id, source_row_id, source_conversation_key,
                source_digest, provenance_json, fact_subject_key, owner_key, audience, verification_status);
            INSERT INTO memory_candidates VALUES ('c', 'PREFERENCE', '42');
        """)
        conn.execute("INSERT INTO group_messages VALUES(1,'5','42',?,'7','qq:7:group:5')", (text,))
        result = assess_candidate(conn, {
            "content": "I like tea", "user_id": "42", "source_message_ids": [1],
            "statement_kind": "explicit_preference", "type": "PREFERENCE",
        }, group_id=5, allowed_batch_ids={1})
        source = result["sources"][0]
        provenance = json.loads(source["provenance_json"])
        provenance["verification_status"] = "accepted"
        conn.execute("""INSERT INTO memory_evidence VALUES
            ('c', 1, 'qq:7:group:5', ?, ?, 'qq:42', '', '', 'accepted')""",
                     (source["source_digest"], json.dumps(provenance)))
        conn.commit()


@pytest.mark.parametrize(("text", "status"), [
    ("I like tea", "retained"),
    ("If I like tea, I will drink it.", "flagged"),
])
def test_review_uses_whole_source_without_writes(tmp_path, text, status):
    db = tmp_path / "copy #.db"
    _fixture(db, text)
    before = db.read_bytes()
    summary = audit([db])
    assert summary["counts"] == {status: 1}
    assert "tea" not in json.dumps(summary)
    assert db.read_bytes() == before
    assert list(tmp_path.iterdir()) == [db]


@pytest.mark.parametrize("change", [
    "UPDATE group_messages SET content='changed'",
    "UPDATE memory_evidence SET provenance_json='{'",
    "UPDATE memory_evidence SET fact_subject_key='qq:43'",
    "DELETE FROM memory_candidates",
])
def test_bad_evidence_is_unverifiable(tmp_path, change):
    db = tmp_path / "copy.db"
    _fixture(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(change)
        conn.commit()
    assert audit([db])["counts"] == {"unverifiable": 1}


def test_missing_table_and_unsafe_copy(tmp_path):
    db = tmp_path / "empty.db"
    sqlite3.connect(db).close()
    assert audit([db])["missing_evidence_table"] == 1
    with pytest.raises(ValueError, match="distinct"):
        audit([db, db])
    (tmp_path / "empty.db-wal").touch()
    with pytest.raises(ValueError, match="standalone"):
        audit([db])
