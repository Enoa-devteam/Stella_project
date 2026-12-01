# SPDX-License-Identifier: AGPL-3.0
# Copyright (c) 2026 Stella Project Contributors
# 本文件以 AGPL-3.0 许可证发布，全文见项目根目录 LICENSE。
"""Isolated tests for the explicit Markdown mirror of Mneme memories."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mneme import markdown_sync, migrations, schema


@pytest.fixture
def memory_store(tmp_path: Path) -> tuple[Path, Path]:
    db_path = tmp_path / "agent_memory.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(schema.MEMORIES_TABLE_DDL)
        conn.execute(
            "INSERT INTO memories "
            "(id, group_shared_space, user_id, type, content, content_raw, status, "
            "importance, confidence, usage_tags, visibility, owner_type, owner_key, "
            "subject_key, audience, behavior_rule, "
            "source_conversation_key, fact_key, policy_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "memory-25",
                "space-alpha",
                "user-private",
                "FACT",
                "用户喜欢咖啡。",
                "用户原话和来源保持在 SQLite。",
                "active",
                0.8,
                0.9,
                '["TOPIC_CONTINUE"]',
                "OPEN",
                "SPACE",
                "space:space-alpha",
                "",
                "CURRENT_SPACE",
                "",
                "conversation-private",
                "fact-private",
                "policy-private",
            ),
        )
        conn.execute(
            "CREATE TABLE schema_meta (k TEXT PRIMARY KEY, version INTEGER, "
            "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
        )
        conn.execute("INSERT INTO schema_meta (k, version) VALUES ('version', 24)")
        conn.commit()
    finally:
        conn.close()
    context = migrations.MigrationContext(
        resolver=lambda group_id: f"space_{group_id}",
        known_spaces=frozenset({"space-alpha"}),
    )
    report = schema.migrate_to_latest(db_path, ctx=context)
    assert report.ok, report.to_markdown()
    return db_path, tmp_path / "notes"


def _rows(db_path: Path, sql: str, parameters: tuple = ()) -> list[tuple]:
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, parameters).fetchall()
    finally:
        conn.close()


def _note_path(db_path: Path) -> str:
    relative = _rows(
        db_path,
        "SELECT relative_path FROM memory_markdown_sync_state WHERE memory_id='memory-25'",
    )[0][0]
    return str(relative)


def _edit_body(path: Path, body: str) -> None:
    frontmatter, _old_body = path.read_text(encoding="utf-8").split("\n---\n", 1)
    path.write_text(f"{frontmatter}\n---\n{body}", encoding="utf-8")


def test_export_dry_run_is_read_only(memory_store):
    db_path, notes = memory_store
    before_memory = _rows(db_path, "SELECT * FROM memories")
    before_outbox = _rows(db_path, "SELECT * FROM memory_markdown_outbox")

    report = markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=False
    )

    assert report.ok
    assert report.exported == 1
    assert not report.applied
    assert not notes.exists()
    assert _rows(db_path, "SELECT * FROM memories") == before_memory
    assert _rows(db_path, "SELECT * FROM memory_markdown_outbox") == before_outbox
    assert _rows(db_path, "SELECT * FROM memory_markdown_sync_state") == []
    assert _rows(db_path, "SELECT * FROM memory_markdown_revision_log") == []


def test_export_is_hashed_scoped_private_and_idempotent(memory_store):
    db_path, notes = memory_store
    report = markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=True
    )
    assert report.ok and report.exported == 1

    relative = _note_path(db_path)
    assert len(Path(relative).parts) == 2
    assert Path(relative).parts[0].startswith("scope-")
    assert relative.endswith(".md")
    note = notes / relative
    content = note.read_text(encoding="utf-8")
    assert "用户喜欢咖啡。" in content
    assert "memory-25" in content
    for private_value in (
        "space-alpha",
        "user-private",
        "conversation-private",
        "fact-private",
        "policy-private",
        "用户原话和来源保持在 SQLite。",
    ):
        assert private_value not in content

    repeated = markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=True
    )
    assert repeated.ok and repeated.unchanged == 1
    assert _rows(db_path, "SELECT revision FROM memory_markdown_sync_state") == [(1,)]
    assert note.stat().st_mode & 0o777 == 0o600
    assert notes.stat().st_mode & 0o777 == 0o700


def test_export_recovers_if_file_write_succeeds_before_ledger_commit(memory_store, monkeypatch):
    db_path, notes = memory_store
    original = markdown_sync._set_state_and_log

    def fail_ledger_write(*_args, **_kwargs):
        raise sqlite3.OperationalError("injected ledger failure")

    monkeypatch.setattr(markdown_sync, "_set_state_and_log", fail_ledger_write)
    with pytest.raises(sqlite3.OperationalError, match="injected"):
        markdown_sync.export_memories(
            db_path=db_path, notes_root=notes, mode="export", apply=True
        )
    assert _rows(db_path, "SELECT * FROM memory_markdown_sync_state") == []
    assert len(list(notes.rglob("*.md"))) == 1

    monkeypatch.setattr(markdown_sync, "_set_state_and_log", original)
    recovered = markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=True
    )

    assert recovered.ok and recovered.exported == 1
    assert _rows(db_path, "SELECT revision, sync_status FROM memory_markdown_sync_state") == [
        (1, "synced")
    ]
    assert _rows(db_path, "SELECT action FROM memory_markdown_revision_log") == [
        ("recover_export_write",)
    ]


def test_markdown_edit_updates_existing_row_fts_and_cache_versions(memory_store, monkeypatch):
    import mneme.retriever as retriever
    from mneme import retrieval_v2

    monkeypatch.setattr(retriever, "RAG_ENABLED", True)
    monkeypatch.setattr(retriever, "RAG_SQLITE_FTS_ENABLED", True)
    db_path, notes = memory_store
    monkeypatch.setattr(retrieval_v2, "DB_PATH", db_path)
    monkeypatch.setattr(retrieval_v2, "MEMORY_V2_ENABLED", True)
    monkeypatch.setattr(retrieval_v2, "RAG_ENABLED", True)
    markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=True
    )
    note = notes / _note_path(db_path)
    _edit_body(note, "用户喜欢可可。")

    preview = markdown_sync.sync_memories(
        db_path=db_path, notes_root=notes, mode="sync", apply=False
    )
    assert preview.ok and preview.imported == 1
    assert _rows(db_path, "SELECT content FROM memories") == [("用户喜欢咖啡。",)]

    report = markdown_sync.sync_memories(
        db_path=db_path, notes_root=notes, mode="sync", apply=True
    )

    assert report.ok and report.imported == 1
    assert _rows(db_path, "SELECT content, content_raw FROM memories") == [
        ("用户喜欢可可。", "用户原话和来源保持在 SQLite。")
    ]
    assert _rows(db_path, "SELECT mem_id FROM memories_fts") == [("memory-25",)]
    assert _rows(db_path, "SELECT source, action FROM memory_markdown_revision_log ORDER BY id") == [
        ("sqlite", "export"),
        ("markdown", "import_body"),
    ]
    assert _rows(db_path, "SELECT scope_key, version FROM memory_scope_versions ORDER BY scope_key") == [
        ("global", 1),
        ("space:space-alpha", 1),
    ]
    assert "用户喜欢可可。" in note.read_text(encoding="utf-8")
    retrieved = retrieval_v2.retrieve_memories(
        "space-alpha", "user-private", "可可", trigger="reply", _bypass_backend=True
    )
    assert [memory["id"] for memory in retrieved.conversation_memories] == ["memory-25"]
    assert retrieved.conversation_memories[0]["content"] == "用户喜欢可可。"


def test_two_sided_edits_are_preserved_as_conflict(memory_store):
    db_path, notes = memory_store
    markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=True
    )
    note = notes / _note_path(db_path)
    _edit_body(note, "Markdown 侧修改。")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE memories SET content='SQLite 侧修改。' WHERE id='memory-25'")
        conn.commit()
    finally:
        conn.close()

    report = markdown_sync.sync_memories(
        db_path=db_path, notes_root=notes, mode="sync", apply=True
    )

    assert not report.ok and report.conflicts == 1
    assert _rows(db_path, "SELECT content FROM memories") == [("SQLite 侧修改。",)]
    assert "Markdown 侧修改。" in note.read_text(encoding="utf-8")
    conflict_files = list((notes / "_conflicts").rglob("*.conflict.md"))
    assert len(conflict_files) == 1
    assert "SQLite 侧修改。" in conflict_files[0].read_text(encoding="utf-8")
    assert _rows(db_path, "SELECT sync_status FROM memory_markdown_sync_state") == [
        ("conflict",)
    ]


@pytest.mark.parametrize(
    ("accept", "expected_content"),
    (("sqlite", "SQLite 侧修改。"), ("markdown", "Markdown 侧修改。")),
)
def test_conflict_resolution_requires_explicit_source_and_advances_revision(
    memory_store, accept, expected_content
):
    db_path, notes = memory_store
    markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=True
    )
    note = notes / _note_path(db_path)
    _edit_body(note, "Markdown 侧修改。")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE memories SET content='SQLite 侧修改。' WHERE id='memory-25'")
        conn.commit()
    finally:
        conn.close()
    markdown_sync.sync_memories(
        db_path=db_path, notes_root=notes, mode="sync", apply=True
    )

    preview = markdown_sync.resolve_conflict(
        "memory-25",
        accept=accept,
        db_path=db_path,
        notes_root=notes,
        mode="sync",
        apply=False,
    )
    assert preview.ok
    assert _rows(db_path, "SELECT sync_status FROM memory_markdown_sync_state") == [
        ("conflict",)
    ]
    with pytest.raises(markdown_sync.MarkdownSyncError, match="requires"):
        markdown_sync.resolve_conflict(
            "memory-25",
            accept=accept,
            db_path=db_path,
            notes_root=notes,
            mode="export",
            apply=True,
        )

    resolved = markdown_sync.resolve_conflict(
        "memory-25",
        accept=accept,
        db_path=db_path,
        notes_root=notes,
        mode="sync",
        apply=True,
    )

    assert resolved.ok
    assert _rows(db_path, "SELECT content FROM memories") == [(expected_content,)]
    assert _rows(db_path, "SELECT revision, sync_status FROM memory_markdown_sync_state") == [
        (2, "synced")
    ]
    assert expected_content in note.read_text(encoding="utf-8")
    assert _rows(db_path, "SELECT action FROM memory_markdown_revision_log ORDER BY id") == [
        ("export",),
        ("resolve_conflict_" + accept,),
    ]


def test_removed_note_archive_dry_run_does_not_change_sqlite(memory_store):
    db_path, notes = memory_store
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE memories_fts USING fts5("
            "mem_id UNINDEXED, content, group_shared_space UNINDEXED, user_id UNINDEXED)"
        )
        conn.execute(
            "INSERT INTO memories_fts (mem_id, content, group_shared_space, user_id) "
            "VALUES ('memory-25', '咖啡', 'space-alpha', 'user-private')"
        )
        conn.commit()
    finally:
        conn.close()
    markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=True
    )
    note = notes / _note_path(db_path)
    note.unlink()
    before_outbox = _rows(db_path, "SELECT * FROM memory_markdown_outbox")

    preview = markdown_sync.sync_memories(
        db_path=db_path, notes_root=notes, mode="sync", apply=False
    )

    assert preview.ok and preview.archived == 1
    assert _rows(db_path, "SELECT status FROM memories") == [("active",)]
    assert _rows(db_path, "SELECT sync_status FROM memory_markdown_sync_state") == [
        ("synced",)
    ]
    assert _rows(db_path, "SELECT * FROM memory_markdown_outbox") == before_outbox

    applied = markdown_sync.sync_memories(
        db_path=db_path, notes_root=notes, mode="sync", apply=True
    )

    assert applied.ok and applied.archived == 1
    assert _rows(db_path, "SELECT status FROM memories") == [("archived",)]
    assert _rows(db_path, "SELECT sync_status FROM memory_markdown_sync_state") == [
        ("archived",)
    ]
    archive_files = list((notes / "_archive").rglob("*.md"))
    assert len(archive_files) == 1
    assert "用户喜欢咖啡。" in archive_files[0].read_text(encoding="utf-8")
    assert _rows(db_path, "SELECT mem_id FROM memories_fts") == []


def test_deleted_row_does_not_archive_markdown_with_mismatched_identity(memory_store):
    import json

    db_path, notes = memory_store
    markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=True
    )
    relative = _note_path(db_path)
    note = notes / relative
    frontmatter, body = note.read_text(encoding="utf-8").split("\n---\n", 1)
    header = json.loads(frontmatter[4:])
    header["stella"]["memory_id"] = "different-memory"
    note.write_text(
        f"---\n{json.dumps(header, ensure_ascii=False, sort_keys=True)}\n---\n{body}",
        encoding="utf-8",
    )
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DELETE FROM memories WHERE id='memory-25'")
        conn.commit()
    finally:
        conn.close()

    report = markdown_sync.sync_memories(
        db_path=db_path, notes_root=notes, mode="sync", apply=True
    )

    assert not report.ok
    assert any(issue.kind == "identity_mismatch" for issue in report.issues)
    assert note.exists()
    assert not (notes / "_archive" / relative).exists()
    assert _rows(
        db_path,
        "SELECT sync_status FROM memory_markdown_sync_state WHERE memory_id='memory-25'",
    ) == [("synced",)]
    assert _rows(
        db_path,
        "SELECT operation FROM memory_markdown_outbox WHERE memory_id='memory-25'",
    ) == [("delete",)]


def test_deleted_row_archive_collision_preserves_both_files(memory_store):
    db_path, notes = memory_store
    markdown_sync.export_memories(
        db_path=db_path, notes_root=notes, mode="export", apply=True
    )
    relative = _note_path(db_path)
    note = notes / relative
    archived = notes / "_archive" / relative
    archived.parent.mkdir(parents=True)
    archived.write_text("preserve existing archive", encoding="utf-8")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DELETE FROM memories WHERE id='memory-25'")
        conn.commit()
    finally:
        conn.close()

    report = markdown_sync.sync_memories(
        db_path=db_path, notes_root=notes, mode="sync", apply=True
    )

    assert not report.ok
    assert any(issue.kind == "archive_collision" for issue in report.issues)
    assert note.exists()
    assert archived.read_text(encoding="utf-8") == "preserve existing archive"
    assert _rows(
        db_path,
        "SELECT sync_status FROM memory_markdown_sync_state WHERE memory_id='memory-25'",
    ) == [("synced",)]


def test_apply_requires_explicit_mode_and_notes_root_rejects_symlink(memory_store, tmp_path):
    db_path, _notes = memory_store
    with pytest.raises(markdown_sync.MarkdownSyncError, match="requires"):
        markdown_sync.export_memories(
            db_path=db_path, notes_root=tmp_path / "notes", mode="off", apply=True
        )

    outside = tmp_path / "outside"
    outside.mkdir()
    linked_root = tmp_path / "linked-notes"
    linked_root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(markdown_sync.PathSafetyError, match="symlink"):
        markdown_sync.export_memories(
            db_path=db_path,
            notes_root=linked_root,
            mode="export",
            apply=True,
        )
    assert list(outside.iterdir()) == []
