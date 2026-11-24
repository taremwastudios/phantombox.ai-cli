"""Chat session persistence using SQLite (sessions.db) for PhantomBox.

Supports per-session project directories, token counts, creation timestamps,
model persistence, and title renaming.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from phantombox.env import get_data_dir, get_default_project_dir

DB_PATH = get_data_dir() / "sessions.db"


def _get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_sessions_db() -> None:
    """Initialize SQLite table and migrate legacy JSON sessions if needed."""
    conn = _get_connection()
    try:
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    model TEXT NOT NULL,
                    project_dir TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    token_count INTEGER NOT NULL DEFAULT 0,
                    messages_json TEXT NOT NULL DEFAULT '[]',
                    settings_json TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            # Older databases predate per-session settings. Add the column in
            # place instead of recreating the table so no chat history is lost.
            try:
                cols = {row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
                if "settings_json" not in cols:
                    conn.execute("ALTER TABLE sessions ADD COLUMN settings_json TEXT NOT NULL DEFAULT '{}'")
            except Exception:
                pass
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at DESC)")

            # Shared model memory: short notes that survive across sessions.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shared_memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'general',
                    content TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_memory_updated ON shared_memory(updated_at DESC)")

            # Tombstones for deleted sessions. save_chat_session() upserts, so
            # without this a session that was deleted while still loaded came
            # straight back on the next autosave (this is what happened to the
            # router sessions). The tombstone makes deletion stick.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS deleted_sessions (
                    id TEXT PRIMARY KEY,
                    deleted_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "DELETE FROM deleted_sessions WHERE deleted_at < ?",
                (time.time() - 60 * 60 * 24 * 30,),
            )
    finally:
        conn.close()

    _migrate_legacy_json_sessions()


def _migrate_legacy_json_sessions() -> None:
    """Migrate legacy sessions/*.json into SQLite database if not already present.

    Successfully imported files are moved into ``sessions/_migrated``.  Without
    that step deleting an imported session from SQLite brought it right back on
    the next start, because every ``init_sessions_db`` re-imported the JSON file
    that was still sitting in the old directory.
    """
    legacy_dir = get_data_dir() / "sessions"
    if not legacy_dir.exists():
        return

    migrated_dir = legacy_dir / "_migrated"
    conn = _get_connection()
    try:
        with conn:
            for file in legacy_dir.glob("*.json"):
                try:
                    data = json.loads(file.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        continue
                    sid = str(data.get("id") or file.stem)
                    existing = conn.execute("SELECT id FROM sessions WHERE id = ?", (sid,)).fetchone()
                    if existing:
                        # Already in SQLite: keep the original data but stop
                        # re-checking this file on every database init.
                        _archive_legacy_file(file, migrated_dir)
                        continue
                    title = data.get("name") or data.get("title") or file.stem
                    model = data.get("model", "unknown")
                    msgs = data.get("messages", [])
                    ts = float(data.get("timestamp") or file.stat().st_mtime)
                    project_dir = str(get_default_project_dir())
                    tok_count = count_tokens(msgs)
                    conn.execute(
                        """
                        INSERT INTO sessions (id, title, model, project_dir, created_at, updated_at, token_count, messages_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (sid, title, model, project_dir, ts, ts, tok_count, json.dumps(msgs)),
                    )
                    _archive_legacy_file(file, migrated_dir)
                except Exception:
                    continue
    finally:
        conn.close()


def _archive_legacy_file(file: Path, migrated_dir: Path) -> None:
    """Move an imported legacy JSON session out of the re-import directory."""
    try:
        migrated_dir.mkdir(parents=True, exist_ok=True)
        target = migrated_dir / file.name
        if target.exists():
            target.unlink()
        file.replace(target)
    except Exception:
        pass


def _delete_legacy_session_files(session_id: str) -> None:
    """Remove legacy JSON copies of a session so migration cannot resurrect it."""
    legacy_dir = get_data_dir() / "sessions"
    if not legacy_dir.exists():
        return
    for file in list(legacy_dir.glob("*.json")):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            sid = str(data.get("id") or file.stem) if isinstance(data, dict) else file.stem
            if sid == session_id or file.stem == session_id:
                file.unlink()
        except Exception:
            if file.stem == session_id:
                try:
                    file.unlink()
                except Exception:
                    pass


def count_tokens(messages: list) -> int:
    """Estimate total tokens across conversation context (approx 4 chars per token + overhead)."""
    if not messages:
        return 0
    total_chars = 0
    for m in messages:
        if isinstance(m, dict):
            c = m.get("content") or ""
            total_chars += len(str(c)) + 16
            tc = m.get("tool_calls") or []
            if isinstance(tc, list):
                total_chars += sum(len(json.dumps(t)) for t in tc)
    return max(1, total_chars // 4)


def list_saved_sessions() -> List[Dict[str, Any]]:
    """List all saved chat sessions ordered by updated_at (newest first)."""
    init_sessions_db()
    conn = _get_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, title, model, project_dir, created_at, updated_at, token_count, messages_json
            FROM sessions
            ORDER BY updated_at DESC
            """
        ).fetchall()
        result = []
        for r in rows:
            try:
                msgs = json.loads(r["messages_json"])
            except Exception:
                msgs = []
            result.append({
                "id": r["id"],
                "filename": f"{r['id']}.json",
                "name": r["title"],
                "title": r["title"],
                "model": r["model"],
                "project_dir": r["project_dir"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "timestamp": r["updated_at"],
                "token_count": r["token_count"],
                "message_count": len(msgs),
            })
        return result
    finally:
        conn.close()


def get_session(session_id: str) -> Optional[Dict[str, Any]]:
    """Get full session record by ID."""
    init_sessions_db()
    conn = _get_connection()
    try:
        r = conn.execute(
            """
            SELECT id, title, model, project_dir, created_at, updated_at, token_count, messages_json
            FROM sessions
            WHERE id = ?
            """,
            (session_id,),
        ).fetchone()
        if not r:
            return None
        try:
            msgs = json.loads(r["messages_json"])
        except Exception:
            msgs = []
        return {
            "id": r["id"],
            "title": r["title"],
            "name": r["title"],
            "model": r["model"],
            "project_dir": r["project_dir"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "timestamp": r["updated_at"],
            "token_count": r["token_count"],
            "message_count": len(msgs),
            "messages": msgs,
        }
    finally:
        conn.close()


def load_chat_session(session_id: str) -> Optional[Dict[str, Any]]:
    """Alias for get_session for backward compatibility."""
    return get_session(session_id)


def create_session(
    title: str = "New Session",
    model: str = "(no model selected)",
    project_dir: str = "",
) -> str:
    """Create a new empty chat session and return its ID."""
    init_sessions_db()
    sid = f"sess_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    now = time.time()
    p_dir = project_dir.strip() if project_dir else str(get_default_project_dir())

    conn = _get_connection()
    try:
        with conn:
            # A brand new session id is never tombstoned, but clear any stale
            # tombstone defensively so create_session always succeeds.
            conn.execute("DELETE FROM deleted_sessions WHERE id = ?", (sid,))
            conn.execute(
                """
                INSERT INTO sessions (id, title, model, project_dir, created_at, updated_at, token_count, messages_json)
                VALUES (?, ?, ?, ?, ?, ?, 0, '[]')
                """,
                (sid, title.strip() or "New Session", model, p_dir, now, now),
            )
    finally:
        conn.close()

    try:
        from phantombox.rules import ensure_rules_file

        ensure_rules_file(p_dir)
    except Exception:
        pass
    return sid


def save_chat_session(
    title: str,
    model: str,
    messages: List[Dict[str, Any]],
    project_dir: str = "",
    session_id: str | None = None,
    token_count: int | None = None,
) -> str:
    """Save or update conversation messages in SQLite. Returns session ID."""
    init_sessions_db()
    now = time.time()
    sid = session_id or f"sess_{int(now)}_{uuid.uuid4().hex[:8]}"
    toks = token_count if token_count is not None else count_tokens(messages)
    p_dir = project_dir.strip() if project_dir else str(get_default_project_dir())
    clean_title = title.strip() or "New Session"
    msgs_json = json.dumps(messages)

    conn = _get_connection()
    try:
        with conn:
            existing = conn.execute("SELECT id, created_at, project_dir FROM sessions WHERE id = ?", (sid,)).fetchone()
            if not existing and session_id:
                # Refuse to resurrect a session the user deleted. Autosaves and
                # shutdown saves arrive after the delete and would otherwise
                # re-insert it.
                dead = conn.execute("SELECT 1 FROM deleted_sessions WHERE id = ?", (sid,)).fetchone()
                if dead:
                    return sid
            if existing:
                # Keep existing project_dir if not explicitly specified
                final_project = p_dir if project_dir else existing["project_dir"]
                conn.execute(
                    """
                    UPDATE sessions
                    SET title = ?, model = ?, project_dir = ?, updated_at = ?, token_count = ?, messages_json = ?
                    WHERE id = ?
                    """,
                    (clean_title, model, final_project, now, toks, msgs_json, sid),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO sessions (id, title, model, project_dir, created_at, updated_at, token_count, messages_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (sid, clean_title, model, p_dir, now, now, toks, msgs_json),
                )
        return sid
    finally:
        conn.close()


def update_session_title(session_id: str, new_title: str) -> bool:
    """Rename a session."""
    init_sessions_db()
    conn = _get_connection()
    try:
        with conn:
            cur = conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (new_title.strip() or "Untitled Session", time.time(), session_id),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


def update_session_project(session_id: str, new_project_dir: str) -> bool:
    """Attach a new directory to a session."""
    init_sessions_db()
    clean_dir = str(Path(new_project_dir).expanduser().resolve())
    conn = _get_connection()
    try:
        with conn:
            cur = conn.execute(
                "UPDATE sessions SET project_dir = ?, updated_at = ? WHERE id = ?",
                (clean_dir, time.time(), session_id),
            )
            ok = cur.rowcount > 0
    finally:
        conn.close()
    try:
        from phantombox.rules import ensure_rules_file

        ensure_rules_file(clean_dir)
    except Exception:
        pass
    return ok


def get_session_settings(session_id: str) -> Dict[str, Any]:
    """Return the per-session settings overrides for a session."""
    if not session_id:
        return {}
    init_sessions_db()
    conn = _get_connection()
    try:
        row = conn.execute(
            "SELECT settings_json FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if not row:
            return {}
        try:
            data = json.loads(row["settings_json"] or "{}")
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    finally:
        conn.close()


def save_session_settings(session_id: str, settings: Dict[str, Any]) -> bool:
    """Persist per-session settings overrides (permissions, search, thinking…)."""
    if not session_id:
        return False
    init_sessions_db()
    conn = _get_connection()
    try:
        with conn:
            cur = conn.execute(
                "UPDATE sessions SET settings_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(settings), time.time(), session_id),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Shared model memory
# ---------------------------------------------------------------------------

MAX_MEMORY_NOTE_CHARS = 700
MAX_MEMORY_NOTES = 120


def add_memory_note(content: str, category: str = "general") -> Optional[int]:
    """Add or refresh one short memory note. Returns its row id (or None).

    Returns None (instead of truncating) when the note exceeds
    MAX_MEMORY_NOTE_CHARS, so the caller gets a chance to shorten it rather
    than silently losing the tail of the note.
    """
    clean = " ".join((content or "").split()).strip()
    if not clean:
        return None
    if len(clean) > MAX_MEMORY_NOTE_CHARS:
        return None
    cat = " ".join((category or "general").split()).strip().lower()[:40] or "general"
    init_sessions_db()
    now = time.time()
    conn = _get_connection()
    try:
        with conn:
            # NOCASE keeps "User prefers X" and "user prefers X" one note.
            existing = conn.execute(
                "SELECT id FROM shared_memory WHERE content = ? COLLATE NOCASE", (clean,)
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE shared_memory SET category = ?, updated_at = ? WHERE id = ?",
                    (cat, now, existing["id"]),
                )
                return int(existing["id"])
            cur = conn.execute(
                "INSERT INTO shared_memory (category, content, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (cat, clean, now, now),
            )
            # Keep memory short: drop the oldest notes beyond the cap.
            conn.execute(
                """
                DELETE FROM shared_memory
                WHERE id NOT IN (
                    SELECT id FROM shared_memory ORDER BY updated_at DESC LIMIT ?
                )
                """,
                (MAX_MEMORY_NOTES,),
            )
            return int(cur.lastrowid or 0)
    finally:
        conn.close()


def list_memory_notes(query: str = "", limit: int = 30) -> List[Dict[str, Any]]:
    """Return recent shared-memory notes, optionally filtered by a substring."""
    init_sessions_db()
    conn = _get_connection()
    try:
        if query and query.strip():
            pattern = f"%{query.strip()}%"
            rows = conn.execute(
                """
                SELECT id, category, content, created_at, updated_at
                FROM shared_memory
                WHERE content LIKE ? OR category LIKE ?
                ORDER BY updated_at DESC LIMIT ?
                """,
                (pattern, pattern, max(1, int(limit))),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, category, content, created_at, updated_at
                FROM shared_memory
                ORDER BY updated_at DESC LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def delete_memory_note(note_id: int) -> bool:
    """Delete a single shared-memory note by id."""
    init_sessions_db()
    conn = _get_connection()
    try:
        with conn:
            cur = conn.execute("DELETE FROM shared_memory WHERE id = ?", (int(note_id),))
            return cur.rowcount > 0
    finally:
        conn.close()


def clear_memory_notes() -> int:
    """Delete every shared-memory note. Returns the number removed."""
    init_sessions_db()
    conn = _get_connection()
    try:
        with conn:
            cur = conn.execute("DELETE FROM shared_memory")
            return cur.rowcount
    finally:
        conn.close()


def delete_chat_session(session_id: str) -> bool:
    """Delete a session by ID and block it from being recreated by autosave."""
    init_sessions_db()
    conn = _get_connection()
    try:
        with conn:
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            removed = cur.rowcount > 0
            conn.execute(
                "INSERT OR REPLACE INTO deleted_sessions (id, deleted_at) VALUES (?, ?)",
                (session_id, time.time()),
            )
    finally:
        conn.close()
    _delete_legacy_session_files(session_id)
    return removed


# Backward compatibility aliases
rename_session = update_session_title
set_session_project_dir = update_session_project
estimate_token_count = count_tokens
