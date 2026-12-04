"""
Indexer module that scans Kilo task folders and populates an FTS5 SQLite index.

Phases 1-3 of chat-search-improvements plan:
- Fixed role assignment (say="text" is assistant, not user)
- Added say_type column to messages table
- Porter stemmer enabled on FTS5
- Fixed ranking query (window function instead of double-MIN)
- recent() queries DB instead of filesystem
- Incremental indexing via update_index()
- file_mtime tracking per conversation
"""

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

TASKS_DIR = Path(os.path.expanduser(os.environ.get(
    "CHAT_SEARCH_TASKS_DIR",
    str(Path.home() / "Library" / "Application Support" / "VSCodium" / "User" / "globalStorage" / "kilocode.kilo-code" / "tasks"),
)))
KILO_DB = Path(os.path.expanduser(os.environ.get(
    "KILO_DB_PATH",
    str(Path.home() / ".local" / "share" / "kilo" / "kilo.db"),
)))
DB_PATH = Path(os.path.expanduser(os.environ.get(
    "CHAT_SEARCH_DB_PATH",
    str(Path.home() / ".kilocode" / "chat-index.db"),
)))

# Role mapping: say_type -> role
_SAY_ROLE_MAP = {
    "user_feedback": "user",
    "text": "assistant",
    "reasoning": "assistant",
    "tool": "tool",
    "command": "tool",
    "mcp_server_request": "tool",
    "mcp_server_response": "tool_output",
    "command_output": "tool_output",
}


def _keep_wal_sidecars(conn: sqlite3.Connection) -> None:
    """Let sandboxed readers open the WAL index after the last writer exits."""
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)


def _get_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    try:
        _keep_wal_sidecars(conn)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn
    except BaseException:
        conn.close()
        raise


def _get_read_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        has_tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='conversations'"
        ).fetchone() is not None
        if not has_tables or "say_type" not in [
            row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()
        ]:
            raise RuntimeError("Chat search index schema is missing or outdated; run rebuild_index explicitly.")
    except Exception:
        conn.close()
        raise
    return conn


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS conversations (
            folder_id TEXT PRIMARY KEY,
            first_user_message TEXT,
            message_count INTEGER,
            last_updated TEXT,
            file_mtime REAL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            folder_id TEXT NOT NULL,
            msg_index INTEGER NOT NULL,
            role TEXT,
            say_type TEXT,
            timestamp TEXT,
            message_text TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            message_text,
            content='messages',
            content_rowid='id',
            tokenize='porter unicode61'
        );
        CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, message_text) VALUES (new.id, new.message_text);
        END;
        CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, message_text) VALUES('delete', old.id, old.message_text);
        END;
    """)


def _extract_messages(ui_messages_path: Path) -> list[dict]:
    """Extract message text, timestamps, roles, and say_types from a ui_messages.json file."""
    try:
        with open(ui_messages_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, ValueError):
        return []

    if not isinstance(data, list):
        return []

    results = []
    for msg in data:
        if not isinstance(msg, dict):
            continue
        text = msg.get("text", "")
        if not text:
            continue
        ts = msg.get("ts")
        say = msg.get("say", "")
        msg_type = msg.get("type", "")

        if msg_type == "say":
            role = _SAY_ROLE_MAP.get(say, "system")
        elif msg_type == "ask":
            role = "assistant"
        else:
            role = "system"

        results.append({
            "text": text,
            "ts": str(ts) if ts else None,
            "role": role,
            "say_type": say if msg_type == "say" else msg_type,
        })
    return results


def _kilo_db_conn() -> sqlite3.Connection | None:
    """Open the new-platform Kilo CLI database read-only. Returns None if absent."""
    if not KILO_DB.exists():
        return None
    return sqlite3.connect(f"file:{KILO_DB}?mode=ro", uri=True)


def _kilo_sessions(kconn: sqlite3.Connection) -> dict[str, float]:
    """Return {session_id: time_updated_ms} for all new-platform sessions."""
    return {
        row[0]: float(row[1])
        for row in kconn.execute("SELECT id, time_updated FROM session").fetchall()
    }


def _index_kilo_session(conn: sqlite3.Connection, kconn: sqlite3.Connection, session_id: str, time_updated: float) -> int:
    """Index one new-platform session from kilo.db. Returns count of messages indexed.

    Indexes three part kinds, mirroring kilo.db's recall_part_search_idx:
    - type='text' (excluding synthetic/ignored): text as-is, say_type='text'
    - type='file': filename + url + source fields (data: URLs excluded), say_type='file'
    - type='tool' with state.status='error': state.error, say_type='tool', role='tool'
    """
    rows = kconn.execute(
        """
        SELECT m.id, m.time_created, json_extract(m.data, '$.role'),
               json_extract(p.data, '$.type'),
               CASE json_extract(p.data, '$.type')
                   WHEN 'text' THEN json_extract(p.data, '$.text')
                   WHEN 'file' THEN trim(
                       coalesce(json_extract(p.data, '$.filename'), '') || ' ' ||
                       CASE WHEN json_extract(p.data, '$.url') LIKE 'data:%' THEN ''
                            ELSE coalesce(json_extract(p.data, '$.url'), '') END || ' ' ||
                       coalesce(json_extract(p.data, '$.source.path'), '') || ' ' ||
                       coalesce(json_extract(p.data, '$.source.name'), '') || ' ' ||
                       CASE WHEN json_extract(p.data, '$.source.uri') LIKE 'data:%' THEN ''
                            ELSE coalesce(json_extract(p.data, '$.source.uri'), '') END || ' ' ||
                       coalesce(json_extract(p.data, '$.source.clientName'), '')
                   )
                   WHEN 'tool' THEN json_extract(p.data, '$.state.error')
               END
        FROM message m
        JOIN part p ON p.message_id = m.id
        WHERE m.session_id = ?
          AND json_valid(p.data)
          AND (
              (json_extract(p.data, '$.type') = 'text'
               AND coalesce(json_extract(p.data, '$.synthetic'), 0) = 0
               AND coalesce(json_extract(p.data, '$.ignored'), 0) = 0)
              OR json_extract(p.data, '$.type') = 'file'
              OR (json_extract(p.data, '$.type') = 'tool'
                  AND json_extract(p.data, '$.state.status') = 'error')
          )
        ORDER BY m.time_created, m.id, p.id
        """,
        (session_id,),
    ).fetchall()

    messages = []
    for _mid, ts_ms, msg_role, part_type, text in rows:
        if not text or not text.strip():
            continue
        if part_type == "tool":
            role = "tool"
        else:
            role = msg_role if msg_role in ("user", "assistant") else "system"
        messages.append({
            "text": text,
            "ts": str(ts_ms) if ts_ms else None,
            "role": role,
            "say_type": part_type,
        })

    if not messages:
        return 0

    first_user_msg = ""
    first_msg_text = ""
    last_ts = None
    for msg in messages:
        if not first_msg_text:
            first_msg_text = msg["text"][:300]
        if msg["role"] == "user" and not first_user_msg:
            first_user_msg = msg["text"][:300]
        if msg["ts"]:
            last_ts = msg["ts"]
    if not first_user_msg:
        title_row = kconn.execute("SELECT title FROM session WHERE id = ?", (session_id,)).fetchone()
        first_user_msg = (title_row[0] if title_row and title_row[0] else first_msg_text)[:300]

    conn.execute(
        "INSERT OR REPLACE INTO conversations (folder_id, first_user_message, message_count, last_updated, file_mtime) VALUES (?, ?, ?, ?, ?)",
        (session_id, first_user_msg, len(messages), last_ts, time_updated),
    )

    for idx, msg in enumerate(messages):
        conn.execute(
            "INSERT INTO messages (folder_id, msg_index, role, say_type, timestamp, message_text) VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, idx, msg["role"], msg["say_type"], msg["ts"], msg["text"]),
        )

    return len(messages)


def _index_folder(conn: sqlite3.Connection, folder: Path) -> int:
    """Index a single task folder. Returns count of messages indexed."""
    ui_path = folder / "ui_messages.json"
    if not ui_path.exists():
        return 0

    folder_id = folder.name
    messages = _extract_messages(ui_path)
    if not messages:
        return 0

    mtime = os.path.getmtime(str(ui_path))

    first_user_msg = ""
    first_msg_text = ""
    last_ts = None
    for msg in messages:
        if not first_msg_text and msg["role"] in ("user", "assistant"):
            first_msg_text = msg["text"][:300]
        if msg["role"] == "user" and not first_user_msg:
            first_user_msg = msg["text"][:300]
        if msg["ts"]:
            last_ts = msg["ts"]
    # Use first user message as topic; fall back to first message overall
    # (in native Kilo tasks, task prompt is say="text" -> role="assistant")
    if not first_user_msg:
        first_user_msg = first_msg_text

    conn.execute(
        "INSERT OR REPLACE INTO conversations (folder_id, first_user_message, message_count, last_updated, file_mtime) VALUES (?, ?, ?, ?, ?)",
        (folder_id, first_user_msg, len(messages), last_ts, mtime),
    )

    for idx, msg in enumerate(messages):
        conn.execute(
            "INSERT INTO messages (folder_id, msg_index, role, say_type, timestamp, message_text) VALUES (?, ?, ?, ?, ?, ?)",
            (folder_id, idx, msg["role"], msg["say_type"], msg["ts"], msg["text"]),
        )

    return len(messages)


def rebuild_index() -> int:
    """Drop and recreate the FTS5 index, scanning all task folders. Returns count of indexed messages."""
    conn = _get_db()

    conn.executescript("""
        DROP TABLE IF EXISTS messages_fts;
        DROP TABLE IF EXISTS messages;
        DROP TABLE IF EXISTS conversations;
        DROP TRIGGER IF EXISTS messages_ai;
        DROP TRIGGER IF EXISTS messages_ad;
    """)
    _ensure_tables(conn)

    count = 0
    if TASKS_DIR.exists():
        for folder in TASKS_DIR.iterdir():
            if not folder.is_dir():
                continue
            count += _index_folder(conn, folder)

    kconn = _kilo_db_conn()
    if kconn is not None:
        try:
            for session_id, time_updated in _kilo_sessions(kconn).items():
                count += _index_kilo_session(conn, kconn, session_id, time_updated)
        finally:
            kconn.close()

    conn.commit()
    conn.close()
    return count


def update_index() -> dict:
    """Incremental index update. Only re-indexes conversations with changed mtime.
    Returns dict with counts: added, updated, removed, unchanged."""
    conn = _get_db()
    _ensure_tables(conn)

    stats = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0}

    # Get existing indexed mtimes
    existing = {}
    for row in conn.execute("SELECT folder_id, file_mtime FROM conversations").fetchall():
        existing[row[0]] = row[1]

    # Scan disk (old extension task folders)
    on_disk = set()
    tasks_scanned = TASKS_DIR.exists()
    if tasks_scanned:
        for folder in TASKS_DIR.iterdir():
            if not folder.is_dir():
                continue
            ui_path = folder / "ui_messages.json"
            if not ui_path.exists():
                continue

            folder_id = folder.name
            on_disk.add(folder_id)
            current_mtime = os.path.getmtime(str(ui_path))

            if folder_id in existing:
                if existing[folder_id] == current_mtime:
                    stats["unchanged"] += 1
                    continue
                # Changed -- delete old messages and re-index
                conn.execute("DELETE FROM messages WHERE folder_id = ?", (folder_id,))
                conn.execute("DELETE FROM conversations WHERE folder_id = ?", (folder_id,))
                n = _index_folder(conn, folder)
                if n:
                    stats["updated"] += 1
            else:
                # New folder
                n = _index_folder(conn, folder)
                if n:
                    stats["added"] += 1

    # Scan new-platform kilo.db sessions
    kconn = _kilo_db_conn()
    kilo_scanned = kconn is not None
    if kconn is not None:
        try:
            for session_id, time_updated in _kilo_sessions(kconn).items():
                on_disk.add(session_id)
                if session_id in existing:
                    if existing[session_id] == time_updated:
                        stats["unchanged"] += 1
                        continue
                    conn.execute("DELETE FROM messages WHERE folder_id = ?", (session_id,))
                    conn.execute("DELETE FROM conversations WHERE folder_id = ?", (session_id,))
                    n = _index_kilo_session(conn, kconn, session_id, time_updated)
                    if n:
                        stats["updated"] += 1
                else:
                    n = _index_kilo_session(conn, kconn, session_id, time_updated)
                    if n:
                        stats["added"] += 1
        finally:
            kconn.close()

    # Remove deleted folders/sessions. Only sweep a source that was actually
    # scanned this run, so a missing source directory or database can never
    # mass-purge its conversations from the index.
    for folder_id in existing:
        if folder_id in on_disk:
            continue
        is_kilo = folder_id.startswith("ses_")
        if is_kilo and not kilo_scanned:
            continue
        if not is_kilo and not tasks_scanned:
            continue
        conn.execute("DELETE FROM messages WHERE folder_id = ?", (folder_id,))
        conn.execute("DELETE FROM conversations WHERE folder_id = ?", (folder_id,))
        stats["removed"] += 1

    conn.commit()
    conn.close()
    return stats


def ensure_index() -> None:
    """Create the index if it is missing or on the old schema; otherwise do nothing.

    Index maintenance is explicit via the update tools (update_index and
    rebuild_index in server.py). Search, recent, and read_conversation call
    this only to guarantee the schema exists -- they never modify the index.
    """
    conn = _get_db()
    has_tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='conversations'"
    ).fetchone() is not None

    needs_rebuild = not has_tables
    if has_tables:
        # Old schema without say_type needs a full rebuild
        cols = [r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()]
        needs_rebuild = "say_type" not in cols
    conn.close()

    if needs_rebuild:
        rebuild_index()


def _sanitize_fts5_query(query: str) -> str:
    """Quote each word to prevent FTS5 syntax errors from special characters."""
    tokens = re.findall(r'\S+', query)
    return " ".join(f'"{t}"' for t in tokens) if tokens else query


def _sanitize_fts5_query_or(query: str) -> str:
    """Quote each word and join with OR for relaxed matching."""
    tokens = re.findall(r'\S+', query)
    return " OR ".join(f'"{t}"' for t in tokens) if tokens else query


def _to_epoch_ms(value: str) -> int | None:
    """Convert an epoch-ms string or ISO datetime string to epoch milliseconds.

    All-digit values are treated as epoch ms directly. Naive ISO datetimes are
    treated as local time. Returns None if the value cannot be parsed.
    """
    if value.isdigit():
        return int(value)
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return int(dt.timestamp() * 1000)


def search(
    query: str,
    max_results: int = 5,
    role: str | None = None,
    say_type: str | None = None,
    before: str | None = None,
    after: str | None = None,
) -> list[dict]:
    """FTS5 keyword search, grouped by conversation.

    Uses AND matching first. Falls back to OR if AND yields fewer than max_results.
    Returns one result per conversation with best-ranked excerpt.
    """
    conn = _get_read_db()

    results = _search_inner(conn, query, max_results, role, say_type, before, after, use_or=False)

    # OR fallback if AND yields too few
    if len(results) < max_results:
        or_results = _search_inner(conn, query, max_results, role, say_type, before, after, use_or=True)
        # Merge: keep AND results first, add OR results that aren't duplicates
        seen = {r["folder_id"] for r in results}
        for r in or_results:
            if r["folder_id"] not in seen:
                results.append(r)
                seen.add(r["folder_id"])
                if len(results) >= max_results:
                    break

    conn.close()
    return results[:max_results]


def _search_inner(
    conn: sqlite3.Connection,
    query: str,
    max_results: int,
    role: str | None,
    say_type: str | None,
    before: str | None,
    after: str | None,
    use_or: bool,
) -> list[dict]:
    """Core search logic. Returns list of conversation results."""
    safe_query = _sanitize_fts5_query_or(query) if use_or else _sanitize_fts5_query(query)

    # Build filter clauses
    filters = []
    params: list = [safe_query]

    if role:
        filters.append("AND m.role = ?")
        params.append(role)
    if say_type:
        filters.append("AND m.say_type = ?")
        params.append(say_type)
    if before:
        before_ms = _to_epoch_ms(before)
        if before_ms is not None:
            filters.append("AND CAST(m.timestamp AS INTEGER) < ?")
            params.append(before_ms)
    if after:
        after_ms = _to_epoch_ms(after)
        if after_ms is not None:
            filters.append("AND CAST(m.timestamp AS INTEGER) > ?")
            params.append(after_ms)

    filter_sql = " ".join(filters)

    # Window function to get best-ranked message per conversation
    grouped = conn.execute(
        f"""
        WITH ranked AS (
            SELECT m.folder_id, f.rowid as msg_rowid, rank,
                   ROW_NUMBER() OVER (PARTITION BY m.folder_id ORDER BY rank) as rn
            FROM messages_fts f
            JOIN messages m ON f.rowid = m.id
            WHERE messages_fts MATCH ?
            {filter_sql}
        )
        SELECT folder_id, msg_rowid, rank
        FROM ranked
        WHERE rn = 1
        ORDER BY rank
        LIMIT ?
        """,
        (*params, max_results),
    ).fetchall()

    results = []
    for folder_id, best_rowid, _ in grouped:
        # Get snippet for best match
        snippet_row = conn.execute(
            "SELECT snippet(messages_fts, 0, '**', '**', '...', 40) FROM messages_fts WHERE rowid = ?",
            (best_rowid,),
        ).fetchone()

        conv_row = conn.execute(
            "SELECT first_user_message, message_count FROM conversations WHERE folder_id = ?",
            (folder_id,),
        ).fetchone()

        if conv_row:
            results.append({
                "folder_id": folder_id,
                "topic": conv_row[0] or "",
                "message_count": conv_row[1],
                "excerpt": snippet_row[0] if snippet_row else "",
            })

    return results


def recent(n: int = 10, before: str | None = None, after: str | None = None) -> list[dict]:
    """Return the n most recent conversations by indexed last_updated timestamp."""
    conn = _get_read_db()

    filters = []
    params: list = []

    if before:
        before_ms = _to_epoch_ms(before)
        if before_ms is not None:
            filters.append("AND CAST(last_updated AS INTEGER) < ?")
            params.append(before_ms)
    if after:
        after_ms = _to_epoch_ms(after)
        if after_ms is not None:
            filters.append("AND CAST(last_updated AS INTEGER) > ?")
            params.append(after_ms)

    filter_sql = " ".join(filters)

    rows = conn.execute(
        f"""
        SELECT folder_id, first_user_message, message_count, last_updated
        FROM conversations
        WHERE last_updated IS NOT NULL
        {filter_sql}
        ORDER BY last_updated DESC
        LIMIT ?
        """,
        (*params, n),
    ).fetchall()

    results = []
    for row in rows:
        results.append({
            "folder_id": row[0],
            "summary": (row[1] or "")[:300],
            "message_count": row[2],
            "updated_at": row[3] or "",
        })

    conn.close()
    return results


def read_conversation(folder_id: str, offset: int = 0, limit: int = 20, max_chars: int = 2000) -> dict:
    """Read messages from a specific conversation with character budget control."""
    conn = _get_read_db()

    total_row = conn.execute(
        "SELECT message_count FROM conversations WHERE folder_id = ?", (folder_id,)
    ).fetchone()

    if not total_row:
        conn.close()
        return {"error": f"Conversation {folder_id} not found in index."}

    total = total_row[0]

    rows = conn.execute(
        """
        SELECT msg_index, role, say_type, timestamp, message_text
        FROM messages
        WHERE folder_id = ?
        ORDER BY msg_index
        LIMIT ? OFFSET ?
        """,
        (folder_id, limit, offset),
    ).fetchall()

    conn.close()

    if not rows:
        return {"folder_id": folder_id, "total": total, "offset": offset, "messages": []}

    chars_per_msg = max_chars // len(rows)

    messages = []
    for r in rows:
        text = r[4][:chars_per_msg]
        if len(r[4]) > chars_per_msg:
            text += "..."
        messages.append({
            "index": r[0],
            "role": r[1],
            "say_type": r[2],
            "ts": r[3],
            "text": text,
        })

    return {
        "folder_id": folder_id,
        "total": total,
        "offset": offset,
        "showing": f"{offset}-{offset + len(rows) - 1}",
        "messages": messages,
    }
