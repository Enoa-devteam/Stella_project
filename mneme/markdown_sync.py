# SPDX-License-Identifier: AGPL-3.0
# Copyright (c) 2026 Stella Project Contributors
"""Explicit, conflict-safe Markdown views for active Mneme memories.

SQLite remains authoritative for ownership, evidence, lifecycle and retrieval.
This module exports only ``memories.content`` and imports body edits onto an
existing row after a revision/hash compare-and-swap. It never creates evidence
or candidates from Markdown.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from config.settings import DB_PATH, STELLA_HOME
from mneme.schema import SCHEMA_VERSION

FORMAT_VERSION = 1
MODE_ENV = "MEMORY_MARKDOWN_SYNC_MODE"
VALID_MODES = frozenset({"off", "export", "sync"})
LEASE_SECONDS = 300
NOTES_DIR = STELLA_HOME / "memory" / "notes"

_MEMORY_SELECT = """
SELECT id, content, type, status, group_shared_space, user_id, owner_type,
       owner_key, subject_key, audience, visibility, behavior_rule,
       source_conversation_key, fact_key, policy_version
FROM memories
ORDER BY id
"""


class MarkdownSyncError(RuntimeError):
    """A local sync condition that must stop without writing memory data."""


class PathSafetyError(MarkdownSyncError):
    """A notes path is invalid, a symlink, or escapes the notes directory."""


class SyncLockError(MarkdownSyncError):
    """Another Markdown sync command currently owns the database lease."""


@dataclass(frozen=True)
class MemoryRecord:
    memory_id: str
    content: str
    memory_type: str
    status: str
    group_shared_space: str
    user_id: str
    owner_type: str
    owner_key: str
    subject_key: str
    audience: str
    visibility: str
    behavior_rule: str
    source_conversation_key: str
    fact_key: str
    policy_version: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "MemoryRecord":
        return cls(
            memory_id=str(row["id"]),
            content=_normalise_content(row["content"]),
            memory_type=str(row["type"] or "FACT"),
            status=str(row["status"] or "active"),
            group_shared_space=str(row["group_shared_space"] or ""),
            user_id=str(row["user_id"] or ""),
            owner_type=str(row["owner_type"] or "SPACE"),
            owner_key=str(row["owner_key"] or ""),
            subject_key=str(row["subject_key"] or ""),
            audience=str(row["audience"] or "CURRENT_SPACE"),
            visibility=str(row["visibility"] or "OPEN"),
            behavior_rule=str(row["behavior_rule"] or ""),
            source_conversation_key=str(row["source_conversation_key"] or ""),
            fact_key=str(row["fact_key"] or ""),
            policy_version=str(row["policy_version"] or ""),
        )

    @property
    def canonical_owner_key(self) -> str:
        if self.owner_key:
            return self.owner_key
        if self.owner_type.upper() == "PERSON":
            return f"legacy-person:{self.group_shared_space}:{self.user_id}"
        return f"space:{self.group_shared_space}"

    @property
    def scope_ref(self) -> str:
        digest = hashlib.sha256(self.canonical_owner_key.encode("utf-8")).hexdigest()
        return f"scope-{digest}"

    @property
    def relative_path(self) -> str:
        name = hashlib.sha256(self.memory_id.encode("utf-8")).hexdigest() + ".md"
        return str(PurePosixPath(self.scope_ref) / name)

    @property
    def content_hash(self) -> str:
        return _sha256(self.content)

    @property
    def metadata_hash(self) -> str:
        # Hash protected ownership and source metadata without writing it to disk.
        values = {
            "memory_id": self.memory_id,
            "type": self.memory_type,
            "status": self.status,
            "group_shared_space": self.group_shared_space,
            "user_id": self.user_id,
            "owner_type": self.owner_type,
            "owner_key": self.canonical_owner_key,
            "subject_key": self.subject_key,
            "audience": self.audience,
            "visibility": self.visibility,
            "behavior_rule": self.behavior_rule,
            "source_conversation_key": self.source_conversation_key,
            "fact_key": self.fact_key,
            "policy_version": self.policy_version,
        }
        encoded = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return _sha256(encoded)


@dataclass(frozen=True)
class SyncState:
    memory_id: str
    revision: int
    common_content_hash: str
    common_metadata_hash: str
    common_scope_ref: str
    common_type: str
    relative_path: str
    sync_status: str


@dataclass(frozen=True)
class MarkdownDocument:
    header: dict[str, Any]
    body: str

    @property
    def body_hash(self) -> str:
        return _sha256(self.body)


@dataclass
class SyncIssue:
    memory_id: str
    kind: str
    detail: str
    path: str = ""


@dataclass
class SyncReport:
    command: str
    applied: bool = False
    exported: int = 0
    imported: int = 0
    archived: int = 0
    unchanged: int = 0
    conflicts: int = 0
    issues: list[SyncIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.conflicts and not self.issues


def _normalise_content(value: Any) -> str:
    return str(value or "").replace("\r\n", "\n").replace("\r", "\n")


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def configured_mode() -> str:
    mode = os.getenv(MODE_ENV, "off").strip().lower() or "off"
    if mode not in VALID_MODES:
        raise MarkdownSyncError(
            f"invalid {MODE_ENV}={mode!r}; expected one of {', '.join(sorted(VALID_MODES))}"
        )
    return mode


def _connect(db_path: Path) -> sqlite3.Connection:
    if not Path(db_path).is_file():
        raise MarkdownSyncError(f"SQLite database does not exist: {db_path}")
    conn = sqlite3.connect(Path(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT version FROM schema_meta WHERE k = 'version'").fetchone()
    except sqlite3.Error as exc:
        conn.close()
        raise MarkdownSyncError("memory schema is unavailable; migrate the database first") from exc
    if row is None or int(row[0]) != SCHEMA_VERSION:
        conn.close()
        actual = int(row[0]) if row else "missing"
        raise MarkdownSyncError(
            f"Markdown sync requires memory schema {SCHEMA_VERSION}; found {actual}. "
            "Run the normal Stella migration command first."
        )
    required = {
        "memory_markdown_sync_state",
        "memory_markdown_outbox",
        "memory_markdown_revision_log",
        "memory_markdown_sync_lock",
    }
    found = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if not required <= found:
        conn.close()
        raise MarkdownSyncError("Markdown sync ledger is incomplete; rerun the normal migration")
    return conn


def _read_memories(conn: sqlite3.Connection) -> list[MemoryRecord]:
    try:
        return [MemoryRecord.from_row(row) for row in conn.execute(_MEMORY_SELECT)]
    except sqlite3.Error as exc:
        raise MarkdownSyncError(f"could not read Mneme memories: {exc}") from exc


def _read_state(conn: sqlite3.Connection, memory_id: str) -> SyncState | None:
    row = conn.execute(
        "SELECT memory_id, revision, common_content_hash, common_metadata_hash, "
        "common_scope_ref, common_type, relative_path, sync_status "
        "FROM memory_markdown_sync_state WHERE memory_id = ?",
        (memory_id,),
    ).fetchone()
    if row is None:
        return None
    return SyncState(
        memory_id=str(row["memory_id"]),
        revision=int(row["revision"]),
        common_content_hash=str(row["common_content_hash"] or ""),
        common_metadata_hash=str(row["common_metadata_hash"] or ""),
        common_scope_ref=str(row["common_scope_ref"] or ""),
        common_type=str(row["common_type"] or ""),
        relative_path=str(row["relative_path"] or ""),
        sync_status=str(row["sync_status"] or "pending"),
    )


def _upsert_state(
    conn: sqlite3.Connection,
    record: MemoryRecord,
    *,
    revision: int,
    content_hash: str,
    metadata_hash: str,
    relative_path: str,
    status: str,
) -> None:
    conn.execute(
        "INSERT INTO memory_markdown_sync_state "
        "(memory_id, revision, common_content_hash, common_metadata_hash, "
        "common_scope_ref, common_type, relative_path, sync_status, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(memory_id) DO UPDATE SET revision=excluded.revision, "
        "common_content_hash=excluded.common_content_hash, "
        "common_metadata_hash=excluded.common_metadata_hash, "
        "common_scope_ref=excluded.common_scope_ref, common_type=excluded.common_type, "
        "relative_path=excluded.relative_path, sync_status=excluded.sync_status, "
        "updated_at=CURRENT_TIMESTAMP",
        (
            record.memory_id,
            revision,
            content_hash,
            metadata_hash,
            record.scope_ref,
            record.memory_type,
            relative_path,
            status,
        ),
    )


def _record_revision(
    conn: sqlite3.Connection,
    *,
    memory_id: str,
    revision: int,
    action: str,
    source: str,
    old_hash: str,
    new_hash: str,
) -> None:
    conn.execute(
        "INSERT INTO memory_markdown_revision_log "
        "(memory_id, revision, action, source, old_hash, new_hash) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (memory_id, revision, action, source, old_hash, new_hash),
    )


def _document_text(record: MemoryRecord, revision: int, *, archive: bool = False) -> str:
    header = {
        "stella": {
            "format": FORMAT_VERSION,
            "memory_id": record.memory_id,
            "revision": revision,
            "scope_ref": record.scope_ref,
            "type": record.memory_type,
            "content_sha256": record.content_hash,
            "archive": archive,
        }
    }
    # JSON is valid YAML front matter and keeps the protected header parser strict.
    frontmatter = json.dumps(header, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"---\n{frontmatter}\n---\n{record.content}"


def _parse_document(path: Path) -> MarkdownDocument:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise MarkdownSyncError(f"cannot read Markdown file: {type(exc).__name__}") from exc
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.startswith("---\n"):
        raise MarkdownSyncError("missing protected front matter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise MarkdownSyncError("unterminated protected front matter")
    try:
        payload = json.loads(text[4:end])
    except (json.JSONDecodeError, TypeError) as exc:
        raise MarkdownSyncError("front matter must be the generated JSON/YAML object") from exc
    if not isinstance(payload, dict) or set(payload) != {"stella"}:
        raise MarkdownSyncError("front matter has an unsupported shape")
    header = payload["stella"]
    allowed = {
        "format",
        "memory_id",
        "revision",
        "scope_ref",
        "type",
        "content_sha256",
        "archive",
    }
    if not isinstance(header, dict) or set(header) != allowed:
        raise MarkdownSyncError("front matter has missing or protected fields")
    if header.get("format") != FORMAT_VERSION:
        raise MarkdownSyncError("unsupported Markdown format version")
    if not isinstance(header.get("memory_id"), str) or not isinstance(header.get("revision"), int):
        raise MarkdownSyncError("front matter identity or revision is invalid")
    if not isinstance(header.get("archive"), bool):
        raise MarkdownSyncError("archive must be an explicit boolean")
    body = _normalise_content(text[end + 5 :])
    return MarkdownDocument(header=header, body=body)


def _validate_document(
    document: MarkdownDocument,
    record: MemoryRecord,
    state: SyncState,
) -> str | None:
    header = document.header
    if header["memory_id"] != record.memory_id or state.memory_id != record.memory_id:
        return "memory id does not match the SQLite row"
    if header["revision"] != state.revision:
        return "front matter revision was edited or is stale"
    if header["content_sha256"] != state.common_content_hash:
        return "front matter baseline hash was edited or is stale"
    if header["scope_ref"] != state.common_scope_ref or header["type"] != state.common_type:
        return "protected scope or memory type was edited"
    return None


def _ensure_root(root: Path, *, create: bool) -> Path:
    root = Path(root).expanduser()
    if root.is_symlink():
        raise PathSafetyError("the Markdown notes root may not be a symlink")
    if create:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not root.exists():
        return root.resolve()
    if not root.is_dir():
        raise PathSafetyError("the Markdown notes root is not a directory")
    if create:
        with contextlib.suppress(OSError):
            root.chmod(0o700)
    return root.resolve()


def _safe_path(root: Path, relative: str, *, create_parent: bool = False) -> Path:
    rel = PurePosixPath(relative)
    if rel.is_absolute() or not rel.parts or any(part in {"", ".", ".."} for part in rel.parts):
        raise PathSafetyError("unsafe relative Markdown path")
    root_real = root.resolve()
    current = root
    for part in rel.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise PathSafetyError("symlink found inside the Markdown notes tree")
        if not current.exists() and create_parent:
            current.mkdir(mode=0o700)
        if current.exists() and not current.is_dir():
            raise PathSafetyError("Markdown path parent is not a directory")
        if current.exists() and not current.resolve().is_relative_to(root_real):
            raise PathSafetyError("Markdown path escapes the notes root")
    target = current / rel.parts[-1]
    if target.is_symlink():
        raise PathSafetyError("Markdown target may not be a symlink")
    if target.exists() and not target.resolve().is_relative_to(root_real):
        raise PathSafetyError("Markdown target escapes the notes root")
    return target


def _atomic_write(root: Path, relative: str, text: str) -> Path:
    target = _safe_path(root, relative, create_parent=True)
    fd, temporary = tempfile.mkstemp(prefix=".stella-memory-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        with contextlib.suppress(OSError):
            Path(temporary).chmod(0o600)
        Path(temporary).replace(target)
        with contextlib.suppress(OSError):
            target.chmod(0o600)
        return target
    finally:
        with contextlib.suppress(FileNotFoundError):
            Path(temporary).unlink()


def _archive_relative(record: MemoryRecord) -> str:
    return str(PurePosixPath("_archive") / record.relative_path)


def _conflict_relative(record: MemoryRecord) -> str:
    return str(
        PurePosixPath("_conflicts")
        / record.scope_ref
        / (Path(record.relative_path).name + ".conflict.md")
    )


def _write_conflict(
    root: Path,
    record: MemoryRecord,
    document: MarkdownDocument | None,
    revision: int,
) -> None:
    disk_body = document.body if document else "[Markdown file missing]"
    report = (
        f"# Stella memory conflict\n\n"
        f"Memory: `{record.memory_id}`\n\n"
        "SQLite and Markdown both changed since their last shared revision. "
        "Choose the authoritative side explicitly. Accept SQLite with "
        f"`python -m mneme.markdown_sync resolve {record.memory_id} "
        "--accept sqlite --apply`, or accept Markdown with "
        f"`python -m mneme.markdown_sync resolve {record.memory_id} "
        "--accept markdown --apply`.\n\n"
        "## Current SQLite content\n\n"
        f"{record.content}\n\n"
        "## Current Markdown content\n\n"
        f"{disk_body}"
    )
    _atomic_write(root, _conflict_relative(record), report)


def _acquire_lock(conn: sqlite3.Connection) -> str:
    token = uuid.uuid4().hex
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute(
        "SELECT token, lease_expires_at FROM memory_markdown_sync_lock WHERE lock_id = 1"
    ).fetchone()
    if row and row["token"] and float(row["lease_expires_at"] or 0) > now:
        conn.rollback()
        raise SyncLockError("another Markdown sync command still holds the database lease")
    conn.execute(
        "UPDATE memory_markdown_sync_lock SET token = ?, lease_expires_at = ? WHERE lock_id = 1",
        (token, now + LEASE_SECONDS),
    )
    conn.commit()
    return token


def _renew_lock(conn: sqlite3.Connection, token: str) -> None:
    cursor = conn.execute(
        "UPDATE memory_markdown_sync_lock SET lease_expires_at = ? "
        "WHERE lock_id = 1 AND token = ?",
        (time.time() + LEASE_SECONDS, token),
    )
    conn.commit()
    if cursor.rowcount != 1:
        raise SyncLockError("Markdown sync lease expired or was replaced")


def _release_lock(conn: sqlite3.Connection, token: str) -> None:
    with contextlib.suppress(sqlite3.Error):
        conn.execute(
            "UPDATE memory_markdown_sync_lock SET token = NULL, lease_expires_at = 0 "
            "WHERE lock_id = 1 AND token = ?",
            (token,),
        )
        conn.commit()


def _ack_outbox(conn: sqlite3.Connection, memory_id: str) -> None:
    row = conn.execute(
        "SELECT sequence FROM memory_markdown_outbox WHERE memory_id = ?", (memory_id,)
    ).fetchone()
    if row is not None:
        sequence = int(row[0])
        conn.execute(
            "DELETE FROM memory_markdown_outbox WHERE memory_id = ? AND sequence = ?",
            (memory_id, sequence),
        )
        conn.commit()


def _archive_db_row(
    conn: sqlite3.Connection,
    record: MemoryRecord,
    *,
    expected_content: str,
) -> MemoryRecord:
    conn.execute("BEGIN IMMEDIATE")
    latest = conn.execute(_MEMORY_SELECT.replace("ORDER BY id", "WHERE id = ?"), (record.memory_id,)).fetchone()
    if latest is None:
        conn.rollback()
        return record
    current = MemoryRecord.from_row(latest)
    if (
        current.status != "active"
        or current.content != expected_content
        or current.metadata_hash != record.metadata_hash
    ):
        conn.rollback()
        raise MarkdownSyncError("memory changed during archive compare-and-swap")
    cursor = conn.execute(
        "UPDATE memories SET status = 'archived', updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ? AND status = 'active' AND content = ?",
        (record.memory_id, expected_content),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        raise MarkdownSyncError("memory changed during archive compare-and-swap")
    fts = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories_fts'"
    ).fetchone()
    if fts:
        conn.execute("DELETE FROM memories_fts WHERE mem_id = ?", (record.memory_id,))
    from mneme import scope_versions

    scope_versions.bump(current.canonical_owner_key, conn=conn, strict=True)
    scope_versions.bump("global", conn=conn, strict=True)
    conn.commit()
    from mneme.cache_keys import bump_memory_history

    bump_memory_history()
    latest = conn.execute(_MEMORY_SELECT.replace("ORDER BY id", "WHERE id = ?"), (record.memory_id,)).fetchone()
    return MemoryRecord.from_row(latest)


def _import_body(
    conn: sqlite3.Connection,
    record: MemoryRecord,
    *,
    expected_content: str,
    new_content: str,
) -> MemoryRecord:
    if not new_content.strip():
        raise MarkdownSyncError("empty body cannot replace a memory; use explicit archive instead")
    conn.execute("BEGIN IMMEDIATE")
    latest = conn.execute(_MEMORY_SELECT.replace("ORDER BY id", "WHERE id = ?"), (record.memory_id,)).fetchone()
    if latest is None:
        conn.rollback()
        raise MarkdownSyncError("memory no longer exists")
    current = MemoryRecord.from_row(latest)
    if (
        current.status != "active"
        or current.content != expected_content
        or current.metadata_hash != record.metadata_hash
    ):
        conn.rollback()
        raise MarkdownSyncError("memory changed during Markdown import compare-and-swap")
    cursor = conn.execute(
        "UPDATE memories SET content = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ? AND status = 'active' AND content = ?",
        (new_content, record.memory_id, expected_content),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        raise MarkdownSyncError("memory changed during Markdown import compare-and-swap")
    from mneme.retriever import _upsert_fts_record

    _upsert_fts_record(
        conn.cursor(),
        record.memory_id,
        record.group_shared_space,
        record.user_id,
        new_content,
    )
    from mneme import scope_versions

    scope_versions.bump(record.canonical_owner_key, conn=conn, strict=True)
    scope_versions.bump("global", conn=conn, strict=True)
    conn.commit()
    from mneme.cache_keys import bump_memory_history

    bump_memory_history()
    latest = conn.execute(_MEMORY_SELECT.replace("ORDER BY id", "WHERE id = ?"), (record.memory_id,)).fetchone()
    return MemoryRecord.from_row(latest)


def _set_state_and_log(
    conn: sqlite3.Connection,
    record: MemoryRecord,
    *,
    old_state: SyncState | None,
    revision: int,
    relative_path: str,
    status: str,
    action: str,
    source: str,
    old_hash: str,
    new_hash: str,
) -> None:
    conn.execute("BEGIN IMMEDIATE")
    _upsert_state(
        conn,
        record,
        revision=revision,
        content_hash=record.content_hash,
        metadata_hash=record.metadata_hash,
        relative_path=relative_path,
        status=status,
    )
    if action:
        _record_revision(
            conn,
            memory_id=record.memory_id,
            revision=revision,
            action=action,
            source=source,
            old_hash=old_hash,
            new_hash=new_hash,
        )
    conn.commit()


def _mark_conflict(conn: sqlite3.Connection, record: MemoryRecord, state: SyncState | None) -> None:
    if state is None:
        return
    conn.execute(
        "UPDATE memory_markdown_sync_state SET sync_status='conflict', updated_at=CURRENT_TIMESTAMP "
        "WHERE memory_id = ?",
        (record.memory_id,),
    )
    conn.commit()


def _index_markdown_files(root: Path, report: SyncReport) -> dict[str, list[tuple[str, MarkdownDocument]]]:
    found: dict[str, list[tuple[str, MarkdownDocument]]] = {}
    if not root.exists():
        return found
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        safe_dirs: list[str] = []
        for name in dirs:
            path = current_path / name
            if path.is_symlink():
                report.issues.append(SyncIssue("", "symlink", "symlink directory skipped", str(path.relative_to(root))))
            else:
                safe_dirs.append(name)
        dirs[:] = safe_dirs
        if current_path == root:
            dirs[:] = [name for name in dirs if name not in {"_archive", "_conflicts"}]
        for name in files:
            path = current_path / name
            if path.suffix.lower() != ".md" or "_archive" in path.parts or "_conflicts" in path.parts:
                continue
            if path.is_symlink():
                report.issues.append(SyncIssue("", "symlink", "symlink file skipped", str(path.relative_to(root))))
                continue
            try:
                document = _parse_document(path)
            except MarkdownSyncError as exc:
                report.issues.append(SyncIssue("", "invalid_file", str(exc), str(path.relative_to(root))))
                continue
            memory_id = str(document.header["memory_id"])
            relative = path.relative_to(root).as_posix()
            found.setdefault(memory_id, []).append((relative, document))
    for memory_id, files_for_id in found.items():
        if len(files_for_id) > 1:
            for relative, _ in files_for_id:
                report.issues.append(
                    SyncIssue(memory_id, "duplicate_id", "multiple Markdown files contain this memory id", relative)
                )
    return found


def _conflict(
    conn: sqlite3.Connection,
    root: Path,
    report: SyncReport,
    record: MemoryRecord,
    state: SyncState | None,
    document: MarkdownDocument | None,
    reason: str,
    *,
    apply: bool,
) -> None:
    report.conflicts += 1
    report.issues.append(SyncIssue(record.memory_id, "conflict", reason, state.relative_path if state else ""))
    if apply and state is not None:
        _write_conflict(root, record, document, state.revision)
        _mark_conflict(conn, record, state)


def _recover_export_write(
    conn: sqlite3.Connection,
    record: MemoryRecord,
    state: SyncState | None,
    document: MarkdownDocument | None,
    *,
    apply: bool,
    report: SyncReport,
) -> bool:
    """Adopt a complete file write whose following SQLite acknowledgement failed."""
    if document is None or record.status != "active":
        return False
    expected_revision = 1 if state is None else state.revision + 1
    header = document.header
    if (
        header["memory_id"] != record.memory_id
        or header["revision"] != expected_revision
        or header["scope_ref"] != record.scope_ref
        or header["type"] != record.memory_type
        or header["content_sha256"] != record.content_hash
        or header["archive"]
        or document.body_hash != record.content_hash
    ):
        return False
    report.exported += 1
    if not apply:
        return True
    _set_state_and_log(
        conn,
        record,
        old_state=state,
        revision=expected_revision,
        relative_path=record.relative_path,
        status="synced",
        action="recover_export_write",
        source="sqlite",
        old_hash=state.common_content_hash if state else "",
        new_hash=record.content_hash,
    )
    _ack_outbox(conn, record.memory_id)
    return True


def _export_record(
    conn: sqlite3.Connection,
    root: Path,
    record: MemoryRecord,
    state: SyncState | None,
    document: MarkdownDocument | None,
    *,
    apply: bool,
    report: SyncReport,
) -> None:
    if record.status != "active":
        return
    if state is None:
        target = _safe_path(root, record.relative_path, create_parent=False)
        if target.exists():
            if _recover_export_write(
                conn, record, state, document, apply=apply, report=report
            ):
                return
            _conflict(conn, root, report, record, state, document, "untracked Markdown file blocks export", apply=apply)
            return
        report.exported += 1
        if not apply:
            return
        root = _ensure_root(root, create=True)
        revision = 1
        _atomic_write(root, record.relative_path, _document_text(record, revision))
        _set_state_and_log(
            conn,
            record,
            old_state=None,
            revision=revision,
            relative_path=record.relative_path,
            status="synced",
            action="export",
            source="sqlite",
            old_hash="",
            new_hash=record.content_hash,
        )
        _ack_outbox(conn, record.memory_id)
        return

    relative = state.relative_path or record.relative_path
    target = _safe_path(root, relative, create_parent=False)
    if not target.exists():
        report.exported += 1
        if not apply:
            return
        root = _ensure_root(root, create=True)
        revision = state.revision + 1
        _atomic_write(root, record.relative_path, _document_text(record, revision))
        _set_state_and_log(
            conn,
            record,
            old_state=state,
            revision=revision,
            relative_path=record.relative_path,
            status="synced",
            action="export_recreated",
            source="sqlite",
            old_hash=state.common_content_hash,
            new_hash=record.content_hash,
        )
        _ack_outbox(conn, record.memory_id)
        return
    if document is None:
        return
    if relative == record.relative_path and _recover_export_write(
        conn, record, state, document, apply=apply, report=report
    ):
        return
    invalid = _validate_document(document, record, state)
    if invalid:
        _conflict(conn, root, report, record, state, document, invalid, apply=apply)
        return
    if document.body_hash != state.common_content_hash:
        _conflict(conn, root, report, record, state, document, "Markdown body has an unapplied edit", apply=apply)
        return
    if record.content_hash == state.common_content_hash and record.metadata_hash == state.common_metadata_hash:
        report.unchanged += 1
        if apply:
            _ack_outbox(conn, record.memory_id)
        return
    report.exported += 1
    if not apply:
        return
    revision = state.revision + 1
    new_path = record.relative_path
    root = _ensure_root(root, create=True)
    _atomic_write(root, new_path, _document_text(record, revision))
    if relative != new_path:
        old_target = _safe_path(root, relative)
        with contextlib.suppress(FileNotFoundError):
            old_target.unlink()
    _set_state_and_log(
        conn,
        record,
        old_state=state,
        revision=revision,
        relative_path=new_path,
        status="synced",
        action="export_update",
        source="sqlite",
        old_hash=state.common_content_hash,
        new_hash=record.content_hash,
    )
    _ack_outbox(conn, record.memory_id)


def _archive_record(
    conn: sqlite3.Connection,
    root: Path,
    record: MemoryRecord,
    state: SyncState,
    document: MarkdownDocument | None,
    *,
    apply: bool,
    report: SyncReport,
    action: str,
    archive_body: str | None = None,
) -> None:
    relative = state.relative_path or record.relative_path
    target = _safe_path(root, relative)
    # A preview must never write either side of the dual store. In particular,
    # archiving used to update SQLite before reaching the apply check below.
    if not apply:
        report.archived += 1
        return
    if record.status == "active":
        try:
            record = _archive_db_row(conn, record, expected_content=record.content)
        except MarkdownSyncError as exc:
            _conflict(conn, root, report, record, state, document, str(exc), apply=apply)
            return
    report.archived += 1
    root = _ensure_root(root, create=True)
    body = archive_body if archive_body is not None else (document.body if document else record.content)
    archived_record = MemoryRecord(
        **{**record.__dict__, "content": body, "status": "archived"}
    )
    archive_path = _archive_relative(archived_record)
    _atomic_write(root, archive_path, _document_text(archived_record, state.revision + 1, archive=True))
    if target.exists() and target != _safe_path(root, archive_path):
        target.unlink()
    _set_state_and_log(
        conn,
        archived_record,
        old_state=state,
        revision=state.revision + 1,
        relative_path=archive_path,
        status="archived",
        action=action,
        source="markdown" if action.startswith("markdown") else "sqlite",
        old_hash=state.common_content_hash,
        new_hash=archived_record.content_hash,
    )
    _ack_outbox(conn, record.memory_id)


def _sync_active_record(
    conn: sqlite3.Connection,
    root: Path,
    record: MemoryRecord,
    state: SyncState | None,
    document: MarkdownDocument | None,
    *,
    relative: str | None,
    apply: bool,
    mode: str,
    report: SyncReport,
) -> None:
    if state is None:
        _export_record(conn, root, record, state, document, apply=apply, report=report)
        return
    if not relative:
        if state.sync_status == "synced" and state.common_content_hash and mode == "sync":
            _archive_record(
                conn,
                root,
                record,
                state,
                document,
                apply=apply,
                report=report,
                action="markdown_delete_archive",
                archive_body=record.content,
            )
        else:
            _export_record(conn, root, record, state, document, apply=apply, report=report)
        return
    if document is None:
        return
    if relative == record.relative_path and _recover_export_write(
        conn, record, state, document, apply=apply, report=report
    ):
        return
    invalid = _validate_document(document, record, state)
    if invalid:
        _conflict(conn, root, report, record, state, document, invalid, apply=apply)
        return

    db_changed = record.content_hash != state.common_content_hash
    md_changed = document.body_hash != state.common_content_hash
    metadata_changed = record.metadata_hash != state.common_metadata_hash
    if document.header["archive"]:
        if db_changed and md_changed and record.content_hash != document.body_hash:
            _conflict(conn, root, report, record, state, document, "archive action conflicts with two different body edits", apply=apply)
            return
        if not apply:
            report.archived += 1
            return
        if md_changed and record.content_hash == state.common_content_hash:
            record = _import_body(
                conn, record, expected_content=record.content, new_content=document.body
            )
        state = _read_state(conn, record.memory_id) or state
        _archive_record(
            conn,
            root,
            record,
            state,
            document,
            apply=True,
            report=report,
            action="markdown_archive",
            archive_body=(
                document.body
                if document.body_hash != state.common_content_hash
                else record.content
            ),
        )
        return

    if md_changed and metadata_changed:
        _conflict(conn, root, report, record, state, document, "Markdown edit overlaps a protected database ownership change", apply=apply)
        return
    if db_changed and md_changed:
        if record.content_hash != document.body_hash:
            _conflict(conn, root, report, record, state, document, "both SQLite and Markdown changed", apply=apply)
            return
        # Both sides reached identical content; only publish the new shared revision.
        report.exported += 1
        if not apply:
            return
        revision = state.revision + 1
        root = _ensure_root(root, create=True)
        _atomic_write(root, record.relative_path, _document_text(record, revision))
        _set_state_and_log(
            conn,
            record,
            old_state=state,
            revision=revision,
            relative_path=record.relative_path,
            status="synced",
            action="reconcile_equal_edits",
            source="sqlite",
            old_hash=state.common_content_hash,
            new_hash=record.content_hash,
        )
        _ack_outbox(conn, record.memory_id)
        return
    if db_changed or metadata_changed:
        report.exported += 1
        if not apply:
            return
        revision = state.revision + 1
        root = _ensure_root(root, create=True)
        _atomic_write(root, record.relative_path, _document_text(record, revision))
        old_target = _safe_path(root, state.relative_path)
        if state.relative_path != record.relative_path and old_target.exists():
            old_target.unlink()
        _set_state_and_log(
            conn,
            record,
            old_state=state,
            revision=revision,
            relative_path=record.relative_path,
            status="synced",
            action="export_update",
            source="sqlite",
            old_hash=state.common_content_hash,
            new_hash=record.content_hash,
        )
        _ack_outbox(conn, record.memory_id)
        return
    if md_changed:
        if mode != "sync":
            _conflict(conn, root, report, record, state, document, "Markdown edit requires MEMORY_MARKDOWN_SYNC_MODE=sync", apply=apply)
            return
        if not apply:
            report.imported += 1
            return
        try:
            record = _import_body(
                conn, record, expected_content=record.content, new_content=document.body
            )
        except MarkdownSyncError as exc:
            _conflict(conn, root, report, record, state, document, str(exc), apply=True)
            return
        revision = state.revision + 1
        root = _ensure_root(root, create=True)
        _atomic_write(root, record.relative_path, _document_text(record, revision))
        _set_state_and_log(
            conn,
            record,
            old_state=state,
            revision=revision,
            relative_path=record.relative_path,
            status="synced",
            action="import_body",
            source="markdown",
            old_hash=state.common_content_hash,
            new_hash=record.content_hash,
        )
        _ack_outbox(conn, record.memory_id)
        report.imported += 1
        return
    report.unchanged += 1
    if apply:
        _ack_outbox(conn, record.memory_id)


def _sync_deleted_database_rows(
    conn: sqlite3.Connection,
    root: Path,
    records: dict[str, MemoryRecord],
    states: list[SyncState],
    *,
    apply: bool,
    report: SyncReport,
) -> None:
    for state in states:
        if state.memory_id in records or state.sync_status == "archived":
            continue
        path = _safe_path(root, state.relative_path)
        if not path.exists():
            if apply:
                conn.execute(
                    "UPDATE memory_markdown_sync_state SET revision=revision+1, sync_status='archived', "
                    "updated_at=CURRENT_TIMESTAMP "
                    "WHERE memory_id = ?",
                    (state.memory_id,),
                )
                _record_revision(
                    conn,
                    memory_id=state.memory_id,
                    revision=state.revision + 1,
                    action="sqlite_delete_no_markdown_file",
                    source="sqlite",
                    old_hash=state.common_content_hash,
                    new_hash="",
                )
                conn.commit()
                _ack_outbox(conn, state.memory_id)
            continue
        report.archived += 1
        if not apply:
            continue
        try:
            document = _parse_document(path)
        except MarkdownSyncError as exc:
            report.issues.append(SyncIssue(state.memory_id, "invalid_file", str(exc), state.relative_path))
            continue
        if document.header["memory_id"] != state.memory_id:
            report.issues.append(
                SyncIssue(
                    state.memory_id,
                    "identity_mismatch",
                    "Markdown identity does not match the deleted SQLite memory",
                    state.relative_path,
                )
            )
            continue
        archived_relative = str(PurePosixPath("_archive") / state.relative_path)
        destination = _safe_path(root, archived_relative, create_parent=True)
        if destination.exists():
            report.issues.append(
                SyncIssue(
                    state.memory_id,
                    "archive_collision",
                    "an archived Markdown file already exists at the destination",
                    archived_relative,
                )
            )
            continue
        path.replace(destination)
        conn.execute(
            "UPDATE memory_markdown_sync_state SET revision=revision+1, sync_status='archived', "
            "relative_path=?, updated_at=CURRENT_TIMESTAMP WHERE memory_id=?",
            (archived_relative, state.memory_id),
        )
        _record_revision(
            conn,
            memory_id=state.memory_id,
            revision=state.revision + 1,
            action="sqlite_delete_archive_file",
            source="sqlite",
            old_hash=state.common_content_hash,
            new_hash=document.body_hash,
        )
        conn.commit()
        _ack_outbox(conn, state.memory_id)


def resolve_conflict(
    memory_id: str,
    *,
    accept: str,
    db_path: Path = DB_PATH,
    notes_root: Path = NOTES_DIR,
    apply: bool = False,
    mode: str | None = None,
) -> SyncReport:
    """Resolve one recorded conflict by explicitly accepting SQLite or Markdown."""
    if accept not in {"sqlite", "markdown"}:
        raise MarkdownSyncError("accept must be 'sqlite' or 'markdown'")
    selected_mode = mode or configured_mode()
    if apply and selected_mode != "sync":
        raise MarkdownSyncError(f"resolve apply requires {MODE_ENV}=sync")

    report = SyncReport(command="resolve", applied=apply)
    conn = _connect(Path(db_path))
    token: str | None = None
    try:
        if apply:
            token = _acquire_lock(conn)
        root = _ensure_root(Path(notes_root), create=apply)
        state = _read_state(conn, memory_id)
        if state is None or state.sync_status != "conflict":
            report.issues.append(
                SyncIssue(memory_id, "not_conflicted", "memory has no recorded conflict")
            )
            return report
        row = conn.execute(
            _MEMORY_SELECT.replace("ORDER BY id", "WHERE id = ?"), (memory_id,)
        ).fetchone()
        if row is None:
            report.issues.append(
                SyncIssue(memory_id, "missing_memory", "SQLite memory no longer exists")
            )
            return report
        record = MemoryRecord.from_row(row)
        if record.status != "active":
            report.issues.append(
                SyncIssue(memory_id, "inactive_memory", "only active memories can resolve a sync conflict")
            )
            return report
        relative = state.relative_path or record.relative_path
        note_path = _safe_path(root, relative)
        document: MarkdownDocument | None = None
        if note_path.exists():
            try:
                document = _parse_document(note_path)
            except MarkdownSyncError as exc:
                report.issues.append(SyncIssue(memory_id, "invalid_file", str(exc), relative))
                return report

        invalid = _validate_document(document, record, state) if document else None
        if document is not None and invalid:
            report.issues.append(SyncIssue(memory_id, "invalid_file", invalid, relative))
            return report

        if accept == "sqlite":
            report.exported += 1
            if not apply:
                return report
            revision = state.revision + 1
            root = _ensure_root(root, create=True)
            _atomic_write(root, record.relative_path, _document_text(record, revision))
            if relative != record.relative_path and note_path.exists():
                note_path.unlink()
            _set_state_and_log(
                conn,
                record,
                old_state=state,
                revision=revision,
                relative_path=record.relative_path,
                status="synced",
                action="resolve_conflict_sqlite",
                source="sqlite",
                old_hash=state.common_content_hash,
                new_hash=record.content_hash,
            )
            _ack_outbox(conn, memory_id)
            return report

        if document is None:
            report.issues.append(
                SyncIssue(memory_id, "missing_markdown", "Markdown side is unavailable to accept", relative)
            )
            return report
        if document.header["archive"]:
            report.issues.append(
                SyncIssue(memory_id, "archive_pending", "resolve the explicit archive action with sync --apply", relative)
            )
            return report
        if not document.body.strip():
            report.issues.append(
                SyncIssue(memory_id, "empty_body", "empty Markdown body cannot replace a memory", relative)
            )
            return report
        report.imported += 1
        if not apply:
            return report
        updated = _import_body(
            conn,
            record,
            expected_content=record.content,
            new_content=document.body,
        )
        revision = state.revision + 1
        root = _ensure_root(root, create=True)
        _atomic_write(root, updated.relative_path, _document_text(updated, revision))
        if relative != updated.relative_path and note_path.exists():
            note_path.unlink()
        _set_state_and_log(
            conn,
            updated,
            old_state=state,
            revision=revision,
            relative_path=updated.relative_path,
            status="synced",
            action="resolve_conflict_markdown",
            source="markdown",
            old_hash=record.content_hash,
            new_hash=updated.content_hash,
        )
        _ack_outbox(conn, memory_id)
        return report
    except MarkdownSyncError as exc:
        report.issues.append(SyncIssue(memory_id, "resolve_failed", str(exc)))
        return report
    finally:
        if token:
            _release_lock(conn, token)
        conn.close()


def _run(
    command: str,
    *,
    db_path: Path,
    notes_root: Path,
    apply: bool,
    mode: str,
) -> SyncReport:
    report = SyncReport(command=command, applied=apply)
    if apply:
        allowed = mode == "sync" if command == "sync" else mode in {"export", "sync"}
        if not allowed:
            raise MarkdownSyncError(
                f"{command} apply requires {MODE_ENV}="
                f"{'sync' if command == 'sync' else 'export or sync'}"
            )
    conn = _connect(Path(db_path))
    token: str | None = None
    try:
        if apply:
            token = _acquire_lock(conn)
        root = _ensure_root(Path(notes_root), create=apply)
        file_index = _index_markdown_files(root, report)
        records_list = _read_memories(conn)
        records = {record.memory_id: record for record in records_list}
        state_rows = [
            SyncState(
                memory_id=str(row["memory_id"]),
                revision=int(row["revision"]),
                common_content_hash=str(row["common_content_hash"] or ""),
                common_metadata_hash=str(row["common_metadata_hash"] or ""),
                common_scope_ref=str(row["common_scope_ref"] or ""),
                common_type=str(row["common_type"] or ""),
                relative_path=str(row["relative_path"] or ""),
                sync_status=str(row["sync_status"] or "pending"),
            )
            for row in conn.execute("SELECT * FROM memory_markdown_sync_state")
        ]
        states = {state.memory_id: state for state in state_rows}

        for memory_id, files_for_id in file_index.items():
            if len(files_for_id) != 1:
                continue
            if memory_id not in records:
                report.issues.append(
                    SyncIssue(memory_id, "orphan_file", "Markdown does not match an existing SQLite memory", files_for_id[0][0])
                )

        if command == "conflicts":
            rows = conn.execute(
                "SELECT memory_id, relative_path FROM memory_markdown_sync_state "
                "WHERE sync_status='conflict' ORDER BY memory_id"
            ).fetchall()
            for row in rows:
                report.conflicts += 1
                report.issues.append(SyncIssue(str(row[0]), "conflict", "unresolved sync conflict", str(row[1])))
            return report

        for record in records_list:
            if record.status != "active" and command == "export":
                continue
            if token:
                _renew_lock(conn, token)
            state = states.get(record.memory_id)
            files_for_id = file_index.get(record.memory_id, [])
            if len(files_for_id) > 1:
                continue
            relative, document = files_for_id[0] if files_for_id else (None, None)
            expected_path = state.relative_path if state and state.relative_path else record.relative_path
            if relative and relative != expected_path and relative != record.relative_path:
                _conflict(conn, root, report, record, state, document, "Markdown file was moved outside its recorded scope path", apply=apply)
                continue
            if command == "export":
                _export_record(conn, root, record, state, document, apply=apply, report=report)
            elif record.status != "active":
                if state is None:
                    continue
                if not relative:
                    if apply:
                        conn.execute(
                            "UPDATE memory_markdown_sync_state SET sync_status='archived', updated_at=CURRENT_TIMESTAMP "
                            "WHERE memory_id = ?",
                            (record.memory_id,),
                        )
                        conn.commit()
                        _ack_outbox(conn, record.memory_id)
                    continue
                invalid = _validate_document(document, record, state)
                if invalid:
                    _conflict(conn, root, report, record, state, document, invalid, apply=apply)
                    continue
                if document.header["archive"] and document.body_hash == record.content_hash:
                    _archive_record(
                        conn,
                        root,
                        record,
                        state,
                        document,
                        apply=apply,
                        report=report,
                        action="recover_markdown_archive",
                        archive_body=record.content,
                    )
                    continue
                if document.body_hash != state.common_content_hash:
                    _conflict(conn, root, report, record, state, document, "archived SQLite row overlaps a Markdown edit", apply=apply)
                    continue
                _archive_record(
                    conn,
                    root,
                    record,
                    state,
                    document,
                    apply=apply,
                    report=report,
                    action="sqlite_archive",
                )
            else:
                _sync_active_record(
                    conn,
                    root,
                    record,
                    state,
                    document,
                    relative=relative,
                    apply=apply,
                    mode=mode,
                    report=report,
                )
        if command == "sync":
            _sync_deleted_database_rows(
                conn, root, records, state_rows, apply=apply, report=report
            )
        return report
    finally:
        if token:
            _release_lock(conn, token)
        conn.close()


def export_memories(
    *,
    db_path: Path = DB_PATH,
    notes_root: Path = NOTES_DIR,
    apply: bool = False,
    mode: str | None = None,
) -> SyncReport:
    return _run("export", db_path=Path(db_path), notes_root=Path(notes_root), apply=apply, mode=mode or configured_mode())


def sync_memories(
    *,
    db_path: Path = DB_PATH,
    notes_root: Path = NOTES_DIR,
    apply: bool = False,
    mode: str | None = None,
) -> SyncReport:
    return _run("sync", db_path=Path(db_path), notes_root=Path(notes_root), apply=apply, mode=mode or configured_mode())


def list_conflicts(*, db_path: Path = DB_PATH, notes_root: Path = NOTES_DIR) -> SyncReport:
    return _run("conflicts", db_path=Path(db_path), notes_root=Path(notes_root), apply=False, mode="off")


def _print_report(report: SyncReport) -> None:
    print(
        f"{report.command}: exported={report.exported} imported={report.imported} "
        f"archived={report.archived} unchanged={report.unchanged} conflicts={report.conflicts} "
        f"issues={len(report.issues)} apply={str(report.applied).lower()}"
    )
    for issue in report.issues:
        identity = f" [{issue.memory_id}]" if issue.memory_id else ""
        path = f" ({issue.path})" if issue.path else ""
        print(f"- {issue.kind}{identity}{path}: {issue.detail}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export and reconcile Mneme Markdown memory notes")
    parser.add_argument("--db", type=Path, default=DB_PATH, help=argparse.SUPPRESS)
    parser.add_argument("--notes", type=Path, default=NOTES_DIR, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("export", "preview or export SQLite memories to Markdown"),
        ("sync", "preview or reconcile Markdown body edits with SQLite"),
        ("conflicts", "list unresolved conflicts"),
    ):
        child = sub.add_parser(name, help=help_text, description=help_text)
        child.add_argument("--apply", action="store_true", help="write changes; otherwise preview only")
    resolve_parser = sub.add_parser(
        "resolve", help="resolve one recorded conflict by choosing its source of truth"
    )
    resolve_parser.add_argument("memory_id")
    resolve_parser.add_argument("--accept", choices=("sqlite", "markdown"), required=True)
    resolve_parser.add_argument("--apply", action="store_true", help="write changes; otherwise preview only")
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            report = export_memories(db_path=args.db, notes_root=args.notes, apply=args.apply)
        elif args.command == "sync":
            report = sync_memories(db_path=args.db, notes_root=args.notes, apply=args.apply)
        elif args.command == "resolve":
            report = resolve_conflict(
                args.memory_id,
                accept=args.accept,
                db_path=args.db,
                notes_root=args.notes,
                apply=args.apply,
            )
        else:
            report = list_conflicts(db_path=args.db, notes_root=args.notes)
    except MarkdownSyncError as exc:
        print(f"error: {exc}")
        return 2
    _print_report(report)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "FORMAT_VERSION",
    "MarkdownSyncError",
    "SyncIssue",
    "SyncReport",
    "configured_mode",
    "export_memories",
    "list_conflicts",
    "main",
    "resolve_conflict",
    "sync_memories",
]
