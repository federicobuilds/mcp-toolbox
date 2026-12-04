"""
Index and search past DSH conversations.

Single source of truth: the DSH session store (~/.dsh/sessions/<project>/<id>/session.v4.jsonl.zstd).
Kilo's kilo.db and the VSCodium task folders are NOT read here; their content already lives in
the DSH store after migration, so reading them too would index every chat twice.

Schema is byte-compatible with the original chat-search-mcp (conversations/messages/messages_fts),
so server.py and embedder.py are unchanged.
"""
import json
import codex_source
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
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH.resolve().as_uri() + '?mode=ro', uri=True)
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if ({'conversations', 'messages', 'messages_fts', 'index_state'} <= names
                and conn.execute('SELECT build_complete FROM index_state WHERE singleton = 1').fetchone() == (1,)):
            policy = codex_source.exclusions()
            conn.create_function('chat_visible', 3, lambda sid, title, project: int(not codex_source.excluded(
                'codex' if sid.startswith('codex:') else 'dsh', sid.removeprefix('codex:'), title or '', project or '', policy)))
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
    columns = {r[1] for r in conn.execute('PRAGMA table_info(conversations)')}
    for name, declaration in {'source': "TEXT NOT NULL DEFAULT 'dsh'", 'original_id': 'TEXT',
                              'project': 'TEXT', 'archived': 'INTEGER NOT NULL DEFAULT 0'}.items():
        if name not in columns:
            conn.execute(f'ALTER TABLE conversations ADD COLUMN {name} {declaration}')
    conn.execute("UPDATE conversations SET original_id=folder_id WHERE original_id IS NULL")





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
            # A native focused successor carries its opening context as a
            # reorganization user message. Other synthetic messages remain excluded.
            if data["source"]["kind"] not in {"user", "reorganization"}:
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
    return _store_messages(conn, session_id, messages, title, mtime, {'project': header.get('cwd')})


def _store_messages(conn, session_id, messages, title, mtime, metadata):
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
    conn.execute('UPDATE conversations SET source=?, original_id=?, project=?, archived=? WHERE folder_id=?',
                 (metadata.get('source', 'dsh'), metadata.get('original_id', session_id),
                  metadata.get('project'), metadata.get('archived', 0), session_id))
    return len(messages)


def _inventory(source=None):
    if source not in {None, 'dsh', 'codex'}:
        raise ValueError('source must be dsh or codex')
    if source == 'codex':
        return codex_source.inventory()
    live, present, failures = _iter_sessions()
    if source is None and codex_source.ENABLED:
        extra, codex_present, codex_failures = codex_source.inventory()
        live.update(extra)
        failures.extend(codex_failures)
        if not codex_present:
            failures.append({'session': None, 'reason': 'Codex catalog missing'})
    return live, present, failures


def _filter_private_dsh(conn, live):
    policy = codex_source.exclusions()
    known = {r[0]: (r[1] or '', r[2] or '') for r in conn.execute('SELECT folder_id,first_user_message,project FROM conversations')}
    return {sid: entry for sid, entry in live.items() if sid.startswith('codex:') or not codex_source.excluded('dsh', sid, *known.get(sid, ('', '')), policy)}


def _index_session(conn, sid, entry):
    log, stamp, *metadata = entry
    if sid.startswith('codex:'):
        details = metadata[0]
        messages = codex_source.read(log, details['original_id'])
        return _store_messages(conn, sid, messages, details['title'], stamp, details)
    previous = conn.execute('SELECT first_user_message,project FROM conversations WHERE folder_id=?', (sid,)).fetchone()
    if codex_source.excluded('dsh', sid, *(previous or ('', ''))):
        return 0
    return _index_dsh_session(conn, sid, log, stamp)


def _selected(sid, source):
    kind = 'codex' if sid.startswith('codex:') else 'dsh'
    return kind == source if source else (kind == 'dsh' or codex_source.ENABLED)


def rebuild_index() -> int:
    """Rebuild all indexed sessions and clear vectors atomically."""
    live, present, failures = _inventory()
    if not present or failures:
        raise RuntimeError('Session inventory missing or incomplete; rebuild refused')
    conn = _get_db()
    try:
        conn.execute('BEGIN IMMEDIATE')
        try:
            _ensure_tables(conn)
            live = _filter_private_dsh(conn, live)
            conn.execute('UPDATE index_state SET generation = generation + 1, build_complete = 0 WHERE singleton = 1')
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embeddings'").fetchone():
                for row in conn.execute('SELECT DISTINCT folder_id FROM embeddings').fetchall():
                    if _selected(row[0], None):
                        conn.execute('DELETE FROM embeddings WHERE folder_id=?', (row[0],))
            # A rebuild clears only configured sources, preserving a disabled source.
            ids = [r[0] for r in conn.execute('SELECT folder_id FROM conversations') if _selected(r[0], None)]
            for sid in ids:
                conn.execute('DELETE FROM messages WHERE folder_id=?', (sid,))
                conn.execute('DELETE FROM conversations WHERE folder_id=?', (sid,))
            count = sum(_index_session(conn, sid, entry) for sid, entry in live.items())
            conn.execute('UPDATE index_state SET build_complete = 1 WHERE singleton = 1')
            conn.commit()
            return count
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()


def update_index(source=None) -> dict:
    """Incremental update: only sessions whose log mtime changed are re-indexed."""
    conn = _get_db()
    stats = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "failed": 0, "failures": [], "coverage": "incomplete"}
    try:
        conn.execute('BEGIN IMMEDIATE')
        _ensure_tables(conn)
        previous_complete = conn.execute('SELECT build_complete FROM index_state WHERE singleton=1').fetchone()[0]
        conn.execute('UPDATE index_state SET build_complete = 0 WHERE singleton = 1')
        conn.commit()
        existing = {r[0]: r[1] for r in conn.execute("SELECT folder_id, file_mtime FROM conversations") if _selected(r[0], source)}
        has_items = bool(existing)
        has_embeddings = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embeddings'").fetchone()
        if source is None:
            has_items = has_items or bool(conn.execute('SELECT 1 FROM messages LIMIT 1').fetchone())
            if has_embeddings:
                has_items = has_items or bool(conn.execute('SELECT 1 FROM embeddings LIMIT 1').fetchone())
        live, present, failures = _inventory(source)
        live = _filter_private_dsh(conn, live)
        stats['failures'].extend(failures)
        if not live and has_items and not failures:
            stats['failures'].append({'session': None, 'reason': 'missing store' if not present else 'purge guard: empty inventory'})
        for sid, entry in live.items():
            log, mtime = entry[:2]
            if sid in existing and existing[sid] == mtime:
                stats['unchanged'] += 1
                continue
            try:
                conn.execute('BEGIN IMMEDIATE')
                count = _index_session(conn, sid, entry)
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
        if not stats['failed'] and (source is None or previous_complete):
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
    source: str | None = None,
) -> list[dict]:
    """FTS5 keyword search, grouped by conversation.

    Uses AND matching first. Falls back to OR if AND yields fewer than max_results.
    Returns one result per conversation with best-ranked excerpt.
    """
    conn = _get_read_db()

    try:
        results = _search_inner(conn, query, max_results, role, say_type, before, after, use_or=False, source=source)

        if len(results) < max_results:
            or_results = _search_inner(conn, query, max_results, role, say_type, before, after, use_or=True, source=source)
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
    source: str | None = None,
) -> list[dict]:
    """Core search logic. Returns list of conversation results."""
    safe_query = _sanitize_fts5_query_or(query) if use_or else _sanitize_fts5_query(query)

    # Build filter clauses
    filters = ['AND chat_visible(c.folder_id,c.first_user_message,c.project)=1']
    params: list = [safe_query]
    if source is not None:
        if source not in {'codex', 'dsh'}:
            raise ValueError('source must be dsh or codex')
        filters.append('AND c.source = ?')
        params.append(source)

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
            JOIN conversations c ON c.folder_id=m.folder_id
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
            "SELECT first_user_message, message_count, source, original_id, project, archived FROM conversations WHERE folder_id = ?",
            (folder_id,),
        ).fetchone()

        if conv_row:
            results.append({
                "folder_id": folder_id,
                "topic": conv_row[0] or "",
                "message_count": conv_row[1],
                "source": conv_row[2], "original_id": conv_row[3], "project": conv_row[4], "archived": bool(conv_row[5]),
                "excerpt": snippet_row[0] if snippet_row else "",
            })

    return results



def recent(n: int = 10, before: str | None = None, after: str | None = None, source: str | None = None) -> list[dict]:
    """Return the n most recent conversations by indexed last_updated timestamp."""
    conn = _get_read_db()

    try:
        filters = ['AND chat_visible(folder_id,first_user_message,project)=1']
        params: list = []
        if source is not None:
            if source not in {'codex', 'dsh'}:
                raise ValueError('source must be dsh or codex')
            filters.append('AND source=?')
            params.append(source)
        if before is not None:
            filters.append("AND CAST(last_updated AS INTEGER) < ?")
            params.append(_to_epoch_ms(before))
        if after is not None:
            filters.append("AND CAST(last_updated AS INTEGER) > ?")
            params.append(_to_epoch_ms(after))
        filter_sql = " ".join(filters)
        rows = conn.execute(
        f"""
        SELECT folder_id, first_user_message, message_count, last_updated, source, original_id, project, archived
        FROM conversations
        WHERE last_updated IS NOT NULL
        {filter_sql}
        ORDER BY CAST(last_updated AS INTEGER) DESC
        LIMIT ?
        """,
        (*params, n),
        ).fetchall()
        return [{
            "folder_id": row[0],
            "summary": (row[1] or "")[:300],
            "message_count": row[2],
            "updated_at": row[3] or "",
            "source": row[4], "original_id": row[5], "project": row[6], "archived": bool(row[7]),
        } for row in rows]
    finally:
        conn.close()



def read_conversation(folder_id: str, offset: int = 0, limit: int = 20, max_chars: int = 2000) -> dict:
    """Read messages from a specific conversation with character budget control."""
    conn = _get_read_db()

    try:
        total_row = conn.execute(
            "SELECT message_count, source, original_id, project, archived FROM conversations WHERE folder_id = ? AND chat_visible(folder_id,first_user_message,project)=1", (folder_id,)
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

    metadata = {"source": total_row[1], "original_id": total_row[2], "project": total_row[3], "archived": bool(total_row[4])}
    if not rows:
        return {"folder_id": folder_id, "total": total, "offset": offset, "showing": "empty", "messages": [], **metadata}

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
        **metadata,
        "messages": messages,
    }


def main() -> int:
    if sys.argv[1:] not in [['update-index'], ['update-index', 'codex'], ['update-index', 'dsh']]:
        raise SystemExit('Usage: python indexer.py update-index [codex|dsh]')
    stats = update_index(sys.argv[2]) if len(sys.argv) > 2 else update_index()
    print(format_update_stats(stats))
    print(json.dumps(stats))
    return int(bool(stats['failed']) or stats['coverage'] != 'current')


if __name__ == '__main__':
    sys.exit(main())
