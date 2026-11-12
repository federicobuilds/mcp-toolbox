"""
Index and search past DSH conversations.

Single source of truth: the DSH session store (~/.dsh/sessions/<project>/<id>/session.v4.jsonl.zstd).
Kilo's kilo.db and the VSCodium task folders are NOT read here; their content already lives in
the DSH store after migration, so reading them too would index every chat twice.

Schema is byte-compatible with the original chat-search-mcp (conversations/messages/messages_fts),
so server.py and embedder.py are unchanged.
"""
import json
import os
import re
import sqlite3
import stat
import struct
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SESSIONS_DIR = Path(os.path.expanduser(os.environ.get("DSH_SESSIONS_DIR", "~/.dsh/sessions")))
DB_PATH = Path(os.path.expanduser(os.environ.get("DSH_CHAT_INDEX_DB", "~/.dsh/chat-index.db")))
ZSTD_BIN = os.environ.get("ZSTD_BIN", "zstd")
ZSTD_MAGIC = 0xFD2FB528


def _get_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        return conn
    except BaseException:
        conn.close()
        raise


def _get_read_db() -> sqlite3.Connection:
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH.resolve().as_uri() + '?mode=ro', uri=True)
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if ({'conversations', 'messages', 'messages_fts', 'index_state'} <= names
                and conn.execute('SELECT build_complete FROM index_state WHERE singleton = 1').fetchone() == (1,)):
            return conn
        conn.close()
    except sqlite3.Error as exc:
        if conn is not None:
            conn.close()
        raise RuntimeError('Index missing or unavailable; explicitly run update_index or rebuild_index from an external terminal') from exc
    raise RuntimeError('Index incomplete; explicitly run update_index or rebuild_index from an external terminal')


def _ensure_tables(conn: sqlite3.Connection) -> None:
    statements = ["""CREATE TABLE IF NOT EXISTS conversations (
            folder_id TEXT PRIMARY KEY,
            first_user_message TEXT,
            message_count INTEGER,
            last_updated TEXT,
            file_mtime REAL
        )""", """CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            folder_id TEXT NOT NULL,
            msg_index INTEGER NOT NULL,
            role TEXT,
            say_type TEXT,
            timestamp TEXT,
            message_text TEXT NOT NULL
        )""", """CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            message_text,
            content='messages',
            content_rowid='id',
            tokenize='porter unicode61'
        )""", """CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, message_text) VALUES (new.id, new.message_text);
        END""", """CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, message_text) VALUES('delete', old.id, old.message_text);
        END""", """CREATE TABLE IF NOT EXISTS index_state (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            generation INTEGER NOT NULL, build_complete INTEGER NOT NULL CHECK (build_complete IN (0, 1))
        )""", "INSERT OR IGNORE INTO index_state VALUES (1, 0, 0)"]
    for operation in ('INSERT', 'DELETE', 'UPDATE'):
        statements.append(f"""CREATE TRIGGER IF NOT EXISTS messages_generation_{operation.lower()}
            AFTER {operation} ON messages BEGIN
                UPDATE index_state SET generation = generation + 1 WHERE singleton = 1;
            END""")
    for statement in statements:
        conn.execute(statement)




# --------------------------------------------------------------------------------------
# DSH session store readers
# --------------------------------------------------------------------------------------

def _zstd_frames(buf: bytes) -> list[tuple[int, int]]:
    """Locate concatenated Zstandard frames without decompressing (mirrors DSH's scanner)."""
    frames, o, n = [], 0, len(buf)
    while o < n:
        s = o
        if n - o < 5:
            raise ValueError(f"truncated zstd frame at {o}")
        if struct.unpack_from("<I", buf, o)[0] != ZSTD_MAGIC:
            raise ValueError(f"bad zstd magic at {o}")
        o += 4
        d = buf[o]; o += 1
        if d & 0x18:
            raise ValueError(f"invalid zstd descriptor at {s}")
        cs, ss, ck, df = d >> 6, bool(d & 32), bool(d & 4), d & 3
        o += (0 if ss else 1) + (4 if df == 3 else df) + ((1 if ss else 0) if cs == 0 else (1 << cs))
        while True:
            if o + 3 > n:
                raise ValueError(f"truncated zstd block at {o}")
            h = int.from_bytes(buf[o:o + 3], "little"); o += 3
            last, bt, bs = h & 1, (h >> 1) & 3, h >> 3
            if bt == 3:
                raise ValueError(f"invalid zstd block at {o - 3}")
            o += 1 if bt == 1 else bs
            if o > n:
                raise ValueError(f"truncated zstd block at {o}")
            if last:
                break
        if ck:
            o += 4
        if o > n:
            raise ValueError(f"truncated zstd checksum at {o}")
        frames.append((s, o))
    if not frames:
        raise ValueError("empty session log")
    return frames


def _decompress(frame: bytes) -> bytes:
    out = subprocess.run([ZSTD_BIN, "-d", "-q", "-c"], input=frame, capture_output=True, check=True)
    return out.stdout


def _read_session(log_path: Path) -> tuple[dict, list[dict]]:
    buf = log_path.read_bytes()
    frames = _zstd_frames(buf)
    header = json.loads(_decompress(buf[frames[0][0]:frames[0][1]]).decode("utf-8"))
    if not isinstance(header, dict):
        raise ValueError("invalid session header")
    rows: list[dict] = []
    for s, e in frames[1:]:
        for line in _decompress(buf[s:e]).decode("utf-8").split("\n"):
            if line:
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get("type"), str) or not isinstance(row.get("data"), dict):
                    raise ValueError("invalid session event")
                rows.append(row)
    return header, rows


def _iter_sessions() -> tuple[dict[str, tuple[Path, float]], bool, list[dict]]:
    """Return the inventory, whether the store exists, and any scan failures."""
    out: dict[str, tuple[Path, float]] = {}
    failures = []
    try:
        projects = list(SESSIONS_DIR.iterdir())
    except FileNotFoundError:
        return out, False, failures
    except OSError as exc:
        return out, True, [{'session': None, 'reason': type(exc).__name__}]
    for project in projects:
        try:
            if not stat.S_ISDIR(project.stat().st_mode):
                continue
            sessions = list(project.iterdir())
        except OSError as exc:
            failures.append({'session': None, 'reason': type(exc).__name__})
            continue
        for sdir in sessions:
            try:
                if not stat.S_ISDIR(sdir.stat().st_mode):
                    continue
                log = sdir / 'session.v4.jsonl.zstd'
                try:
                    mtime = log.stat().st_mtime
                except FileNotFoundError:
                    continue
                if sdir.name in out:
                    raise ValueError('duplicate session id')
                out[sdir.name] = (log, mtime)
            except (OSError, ValueError) as exc:
                failures.append({'session': None, 'reason': type(exc).__name__})
    return out, True, failures


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for b in content:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "text" and isinstance(b.get("text"), str):
            parts.append(b["text"])
        elif t == "reasoning" and isinstance(b.get("text"), str):
            parts.append(b["text"])
        elif t == "tool-call":
            parts.append(f"[tool-call {b.get('name','')}] {b.get('arguments','')}")
        elif t == "image":
            att = b.get("attachment", {})
            parts.append(f"[image {att.get('name','')}]")
        elif t == "file":
            att = b.get("attachment", {})
            parts.append(f"[file {att.get('name','')}]")
    return "\n".join(p for p in parts if p)


def _index_dsh_session(conn: sqlite3.Connection, session_id: str, log: Path, mtime: float) -> int:
    """Index one DSH session. Returns the number of messages indexed."""
    header, rows = _read_session(log)
    messages, title = [], None
    for ev in rows:
        et = ev.get("type")
        data = ev.get("data", {})
        ts = str(ev.get("time")) if ev.get("time") is not None else None
        if et == "session/title":
            if not isinstance(data.get("title"), str):
                raise ValueError("invalid session title")
            title = data["title"]
        elif et == "user/message":
            if not isinstance(data.get("source"), dict) or not isinstance(data["source"].get("kind"), str) or not isinstance(data.get("content"), (str, list)):
                raise ValueError("invalid user message")
            if data.get("source", {}).get("kind") != "user":
                continue
            text = _text_of(data.get("content"))
            if text.strip():
                messages.append({"text": text, "ts": ts, "role": "user", "say_type": "text"})
        elif et == "assistant/message":
            msg = data.get("message", {})
            if not isinstance(msg, dict) or not isinstance(msg.get("content"), list):
                raise ValueError("invalid assistant message")
            for b in msg.get("content", []) if isinstance(msg.get("content"), list) else []:
                if not isinstance(b, dict):
                    continue
                t = b.get("type")
                if t == "text" and b.get("text", "").strip():
                    messages.append({"text": b["text"], "ts": ts, "role": "assistant", "say_type": "text"})
                elif t == "reasoning" and b.get("text", "").strip():
                    messages.append({"text": b["text"], "ts": ts, "role": "assistant", "say_type": "reasoning"})
                elif t == "tool-call":
                    messages.append({"text": f"{b.get('name','')} {b.get('arguments','')}", "ts": ts, "role": "assistant", "say_type": "tool"})
        elif et == "tool/result":
            msg = data.get("message", {})
            if not isinstance(msg, dict) or not isinstance(msg.get("content"), (str, list)):
                raise ValueError("invalid tool result")
            text = _text_of(msg.get("content"))
            if text.strip():
                messages.append({"text": text[:20000], "ts": ts, "role": "tool", "say_type": "tool_output" if not msg.get("isError") else "tool"})
    new_rows = [(i, m["role"], m["say_type"], m["ts"], m["text"]) for i, m in enumerate(messages)]
    new_keys = set(new_rows)
    old_rows = conn.execute(
        "SELECT id, msg_index, role, say_type, timestamp, message_text FROM messages WHERE folder_id = ?", (session_id,)
    ).fetchall()
    old_by_key = {tuple(row[1:]): row[0] for row in old_rows}
    removed_ids = [(row[0],) for row in old_rows if tuple(row[1:]) not in new_keys]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embeddings'").fetchone():
        conn.executemany("DELETE FROM embeddings WHERE message_id = ?", removed_ids)
    conn.executemany("DELETE FROM messages WHERE id = ?", removed_ids)
    conn.executemany(
        "INSERT INTO messages (folder_id, msg_index, role, say_type, timestamp, message_text) VALUES (?, ?, ?, ?, ?, ?)",
        [(session_id, *row) for row in new_rows if row not in old_by_key],
    )
    if messages:
        first_user = next((m["text"][:300] for m in messages if m["role"] == "user"), "")
        summary = (title or first_user or messages[0]["text"][:300])[:300]
        last_ts = next((m["ts"] for m in reversed(messages) if m["ts"]), None)
        conn.execute(
            "INSERT OR REPLACE INTO conversations (folder_id, first_user_message, message_count, last_updated, file_mtime) VALUES (?, ?, ?, ?, ?)",
            (session_id, summary, len(messages), last_ts, mtime),
        )
    else:
        conn.execute("DELETE FROM conversations WHERE folder_id = ?", (session_id,))
    return len(messages)


def rebuild_index() -> int:
    """Rebuild all indexed sessions and clear vectors atomically."""
    live, present, failures = _iter_sessions()
    if not present or failures:
        raise RuntimeError('Session inventory missing or incomplete; rebuild refused')
    conn = _get_db()
    try:
        conn.execute('BEGIN IMMEDIATE')
        try:
            _ensure_tables(conn)
            conn.execute('UPDATE index_state SET generation = generation + 1, build_complete = 0 WHERE singleton = 1')
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embeddings'").fetchone():
                conn.execute('DELETE FROM embeddings')
            conn.execute('DELETE FROM messages')
            conn.execute('DELETE FROM conversations')
            count = sum(_index_dsh_session(conn, sid, log, mtime) for sid, (log, mtime) in live.items())
            conn.execute('UPDATE index_state SET build_complete = 1 WHERE singleton = 1')
            conn.commit()
            return count
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()


def update_index() -> dict:
    """Incremental update: only sessions whose log mtime changed are re-indexed."""
    conn = _get_db()
    stats = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "failed": 0, "failures": [], "coverage": "incomplete"}
    try:
        conn.execute('BEGIN IMMEDIATE')
        _ensure_tables(conn)
        conn.execute('UPDATE index_state SET build_complete = 0 WHERE singleton = 1')
        conn.commit()
        existing = {r[0]: r[1] for r in conn.execute("SELECT folder_id, file_mtime FROM conversations")}
        has_items = bool(existing) or bool(conn.execute('SELECT 1 FROM messages LIMIT 1').fetchone())
        has_embeddings = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embeddings'").fetchone()
        if has_embeddings:
            has_items = has_items or bool(conn.execute('SELECT 1 FROM embeddings LIMIT 1').fetchone())
        live, present, failures = _iter_sessions()
        stats['failures'].extend(failures)
        if not live and has_items and not failures:
            stats['failures'].append({'session': None, 'reason': 'missing store' if not present else 'purge guard: empty inventory'})
        for sid, (log, mtime) in live.items():
            if sid in existing and existing[sid] == mtime:
                stats['unchanged'] += 1
                continue
            try:
                conn.execute('BEGIN IMMEDIATE')
                count = _index_dsh_session(conn, sid, log, mtime)
                conn.commit()
                if count:
                    stats['updated' if sid in existing else 'added'] += 1
            except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError, subprocess.SubprocessError, sqlite3.Error) as exc:
                conn.rollback()
                stats['failures'].append({'session': sid, 'reason': type(exc).__name__})
        conn.execute('BEGIN IMMEDIATE')
        if present and live and not stats['failures']:
            for sid in existing:
                if sid not in live:
                    if has_embeddings:
                        conn.execute('DELETE FROM embeddings WHERE folder_id = ?', (sid,))
                    conn.execute('DELETE FROM messages WHERE folder_id = ?', (sid,))
                    stats['removed'] += conn.execute('DELETE FROM conversations WHERE folder_id = ?', (sid,)).rowcount
        stats['failed'] = len(stats['failures'])
        if not stats['failed']:
            conn.execute('UPDATE index_state SET build_complete = 1 WHERE singleton = 1')
            stats['coverage'] = 'current'
        conn.commit()
        return stats
    finally:
        conn.close()


def format_update_stats(stats: dict) -> str:
    status = 'Index update incomplete.' if stats['failed'] or stats['coverage'] != 'current' else 'Index updated.'
    return f"{status} Added: {stats['added']}, updated: {stats['updated']}, removed: {stats['removed']}, unchanged: {stats['unchanged']}, failed: {stats['failed']}, coverage: {stats['coverage']}. Failures: {stats['failures']}"


def ensure_index() -> None:
    """Require a complete index, trying only a non-destructive update if needed."""
    try:
        conn = _get_read_db()
    except RuntimeError:
        if update_index()['coverage'] != 'current':
            raise RuntimeError('Index incomplete after update; explicit maintenance required')
        conn = _get_read_db()
    try:
        pass
    finally:
        conn.close()

def _sanitize_fts5_query(query: str) -> str:
    """Quote each word to prevent FTS5 syntax errors from special characters."""
    tokens = re.findall(r'\S+', query)
    return " ".join(f'"{t}"' for t in tokens) if tokens else query



def _sanitize_fts5_query_or(query: str) -> str:
    """Quote each word and join with OR for relaxed matching."""
    tokens = re.findall(r'\S+', query)
    return " OR ".join(f'"{t}"' for t in tokens) if tokens else query



def _to_epoch_ms(value: str) -> int:
    """Convert an epoch-ms string or ISO datetime string to epoch milliseconds.

    All-digit values are treated as epoch ms directly. Naive ISO datetimes are
    treated as local time. Invalid values raise ValueError.
    """
    if value.isdigit():
        return int(value)
    dt = datetime.fromisoformat(value)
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

    try:
        results = _search_inner(conn, query, max_results, role, say_type, before, after, use_or=False)

        if len(results) < max_results:
            or_results = _search_inner(conn, query, max_results, role, say_type, before, after, use_or=True)
            seen = {r["folder_id"] for r in results}
            for r in or_results:
                if r["folder_id"] not in seen:
                    results.append(r)
                    seen.add(r["folder_id"])
                    if len(results) >= max_results:
                        break
        return results[:max_results]
    finally:
        conn.close()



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
    if before is not None:
        filters.append("AND CAST(m.timestamp AS INTEGER) < ?")
        params.append(_to_epoch_ms(before))
    if after is not None:
        filters.append("AND CAST(m.timestamp AS INTEGER) > ?")
        params.append(_to_epoch_ms(after))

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

    try:
        filters = []
        params: list = []
        if before is not None:
            filters.append("AND CAST(last_updated AS INTEGER) < ?")
            params.append(_to_epoch_ms(before))
        if after is not None:
            filters.append("AND CAST(last_updated AS INTEGER) > ?")
            params.append(_to_epoch_ms(after))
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
        return [{
            "folder_id": row[0],
            "summary": (row[1] or "")[:300],
            "message_count": row[2],
            "updated_at": row[3] or "",
        } for row in rows]
    finally:
        conn.close()



def read_conversation(folder_id: str, offset: int = 0, limit: int = 20, max_chars: int = 2000) -> dict:
    """Read messages from a specific conversation with character budget control."""
    conn = _get_read_db()

    try:
        total_row = conn.execute(
            "SELECT message_count FROM conversations WHERE folder_id = ?", (folder_id,)
        ).fetchone()
        if not total_row:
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
    finally:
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


def main() -> int:
    if sys.argv[1:] != ['update-index']:
        raise SystemExit('Usage: python indexer.py update-index')
    stats = update_index()
    print(format_update_stats(stats))
    print(json.dumps(stats))
    return int(bool(stats['failed']) or stats['coverage'] != 'current')


if __name__ == '__main__':
    sys.exit(main())
