"""
Indexer module that scans document directories and populates an FTS5 SQLite index.

Indexes files from two scopes: 'resumes' (previous resumes/) and 'knowledgebase' (Knowledgebase/).
Each document is chunked at paragraph boundaries for FTS5 and embedding storage.
"""

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

RESUMES_DIR = Path(os.path.expanduser(os.environ.get(
    "RESUME_SEARCH_RESUMES_DIR",
    str(Path.home() / "Documents" / "RESUMES" / "previous resumes"),
)))
KNOWLEDGEBASE_DIR = Path(os.path.expanduser(os.environ.get(
    "RESUME_SEARCH_KNOWLEDGEBASE_DIR",
    str(Path.home() / "Documents" / "RESUMES" / "Knowledgebase"),
)))
PORTFOLIO_DIR = Path(os.path.expanduser(os.environ.get(
    "RESUME_SEARCH_PORTFOLIO_DIR",
    str(Path.home() / "Documents" / "Portfolio" / "projects"),
)))
DB_PATH = Path(os.path.expanduser(os.environ.get(
    "RESUME_SEARCH_DB",
    str(Path.home() / ".kilocode" / "resume-search.db"),
)))

CHUNK_SIZE = 800

SKIP_EXTENSIONS = {".DS_Store", ".odg", ".css"}


def _get_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope TEXT NOT NULL,
            file_path TEXT NOT NULL UNIQUE,
            file_name TEXT NOT NULL,
            file_ext TEXT NOT NULL,
            file_mtime REAL NOT NULL,
            char_count INTEGER NOT NULL,
            indexed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS document_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id),
            chunk_index INTEGER NOT NULL,
            chunk_text TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            chunk_text,
            content='document_chunks',
            content_rowid='id',
            tokenize='porter unicode61'
        );
        CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON document_chunks BEGIN
            INSERT INTO chunks_fts(rowid, chunk_text) VALUES (new.id, new.chunk_text);
        END;
        CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON document_chunks BEGIN
            INSERT INTO chunks_fts(chunks_fts, rowid, chunk_text) VALUES('delete', old.id, old.chunk_text);
        END;
    """)


def _extract_text(file_path: Path) -> str | None:
    ext = file_path.suffix.lower()

    if ext == ".pdf":
        try:
            import fitz
            doc = fitz.open(str(file_path))
            text = "\n".join(page.get_text() for page in doc)
            doc.close()
            return text
        except Exception:
            return None

    if ext == ".docx":
        try:
            from docx import Document
            doc = Document(str(file_path))
            return "\n".join(p.text for p in doc.paragraphs if p.text.strip())
        except Exception:
            return None

    if ext == ".xlsx":
        try:
            from openpyxl import load_workbook
            wb = load_workbook(str(file_path), read_only=True, data_only=True)
            parts = []
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                for row in ws.iter_rows(values_only=True):
                    row_text = " ".join(str(c) for c in row if c is not None)
                    if row_text.strip():
                        parts.append(row_text)
            wb.close()
            return "\n".join(parts)
        except Exception:
            return None

    if ext == ".md":
        try:
            return file_path.read_text(encoding="utf-8")
        except Exception:
            return None

    if ext == ".json":
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return _extract_json_strings(data)
        except Exception:
            return None

    if ext == ".odt":
        try:
            from odf.opendocument import load
            from odf.text import P
            doc = load(str(file_path))
            paragraphs = doc.getElementsByType(P)
            text = "\n".join(
                "".join(node.data for node in p.childNodes if node.nodeType == node.TEXT_NODE)
                for p in paragraphs
            )
            return text
        except Exception:
            return None

    if ext in (".html", ".htm"):
        try:
            from html.parser import HTMLParser
            raw = file_path.read_text(encoding="utf-8")
            parts = []
            class _TextExtractor(HTMLParser):
                def handle_data(self, data):
                    stripped = data.strip()
                    if stripped:
                        parts.append(stripped)
            _TextExtractor().feed(raw)
            return "\n".join(parts)
        except Exception:
            return None

    return None


def _extract_json_strings(obj, depth=0) -> str:
    if depth > 10:
        return ""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        parts = []
        for v in obj.values():
            s = _extract_json_strings(v, depth + 1)
            if s.strip():
                parts.append(s)
        return "\n".join(parts)
    if isinstance(obj, list):
        parts = []
        for item in obj:
            s = _extract_json_strings(item, depth + 1)
            if s.strip():
                parts.append(s)
        return "\n".join(parts)
    if isinstance(obj, (int, float, bool)):
        return str(obj)
    return ""


def _chunk_text(text: str) -> list[str]:
    paragraphs = re.split(r"\n\s*\n", text)
    chunks = []
    current = ""
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        if len(current) + len(para) < CHUNK_SIZE:
            current = (current + "\n\n" + para).strip()
        else:
            if current:
                chunks.append(current)
            current = para
    if current:
        chunks.append(current)
    return chunks


def _index_file(conn: sqlite3.Connection, file_path: Path, scope: str) -> int:
    ext = file_path.suffix.lower()
    if ext in SKIP_EXTENSIONS:
        return 0

    text = _extract_text(file_path)
    if not text or not text.strip():
        return 0

    mtime = os.path.getmtime(str(file_path))
    chunks = _chunk_text(text)
    if not chunks:
        return 0

    now = datetime.now(timezone.utc).isoformat()

    # Delete old chunks before replacing document row to avoid orphans
    old_doc = conn.execute("SELECT id FROM documents WHERE file_path = ?", (str(file_path),)).fetchone()
    if old_doc:
        conn.execute("DELETE FROM document_chunks WHERE document_id = ?", (old_doc[0],))
        conn.execute("DELETE FROM documents WHERE id = ?", (old_doc[0],))

    cursor = conn.execute(
        "INSERT INTO documents (scope, file_path, file_name, file_ext, file_mtime, char_count, indexed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (scope, str(file_path), file_path.name, ext, mtime, len(text), now),
    )
    doc_id = cursor.lastrowid

    for idx, chunk in enumerate(chunks):
        conn.execute(
            "INSERT INTO document_chunks (document_id, chunk_index, chunk_text) VALUES (?, ?, ?)",
            (doc_id, idx, chunk),
        )

    return len(chunks)


def rebuild_index() -> int:
    conn = _get_db()

    conn.executescript("""
        DROP TABLE IF EXISTS chunks_fts;
        DROP TABLE IF EXISTS document_chunks;
        DROP TABLE IF EXISTS documents;
        DROP TRIGGER IF EXISTS chunks_ai;
        DROP TRIGGER IF EXISTS chunks_ad;
    """)
    _ensure_tables(conn)

    count = 0
    for directory, scope in [(RESUMES_DIR, "resumes"), (KNOWLEDGEBASE_DIR, "knowledgebase"), (PORTFOLIO_DIR, "portfolio")]:
        if not directory.exists():
            continue
        for file_path in directory.rglob("*"):
            if not file_path.is_file():
                continue
            count += _index_file(conn, file_path, scope)

    conn.commit()
    conn.close()
    return count


def update_index() -> dict:
    conn = _get_db()
    _ensure_tables(conn)

    stats = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0}

    existing = {}
    for row in conn.execute("SELECT file_path, file_mtime FROM documents").fetchall():
        existing[row[0]] = row[1]

    on_disk = set()
    for directory, scope in [(RESUMES_DIR, "resumes"), (KNOWLEDGEBASE_DIR, "knowledgebase"), (PORTFOLIO_DIR, "portfolio")]:
        if not directory.exists():
            continue
        for file_path in directory.rglob("*"):
            if not file_path.is_file():
                continue
            ext = file_path.suffix.lower()
            if ext in SKIP_EXTENSIONS:
                continue

            path_str = str(file_path)
            on_disk.add(path_str)
            current_mtime = os.path.getmtime(path_str)

            if path_str in existing:
                if existing[path_str] == current_mtime:
                    stats["unchanged"] += 1
                    continue
                conn.execute("DELETE FROM document_chunks WHERE document_id IN (SELECT id FROM documents WHERE file_path = ?)", (path_str,))
                conn.execute("DELETE FROM documents WHERE file_path = ?", (path_str,))
                n = _index_file(conn, file_path, scope)
                if n:
                    stats["updated"] += 1
            else:
                n = _index_file(conn, file_path, scope)
                if n:
                    stats["added"] += 1

    for path_str in existing:
        if path_str not in on_disk:
            conn.execute("DELETE FROM document_chunks WHERE document_id IN (SELECT id FROM documents WHERE file_path = ?)", (path_str,))
            conn.execute("DELETE FROM documents WHERE file_path = ?", (path_str,))
            stats["removed"] += 1

    conn.commit()
    conn.close()
    return stats


def ensure_index() -> None:
    conn = _get_db()
    cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='documents'")
    has_tables = cursor.fetchone() is not None
    conn.close()

    if has_tables:
        update_index()
    else:
        rebuild_index()


def _sanitize_fts5_query(query: str) -> str:
    tokens = re.findall(r"\S+", query)
    return " ".join(f'"{t}"' for t in tokens) if tokens else query


def _sanitize_fts5_query_or(query: str) -> str:
    tokens = re.findall(r"\S+", query)
    return " OR ".join(f'"{t}"' for t in tokens) if tokens else query


def search(
    query: str,
    scope: str,
    max_results: int = 5,
    file_type: str | None = None,
) -> list[dict]:
    ensure_index()
    conn = _get_db()

    results = _search_inner(conn, query, scope, max_results, file_type, use_or=False)

    if len(results) < max_results:
        or_results = _search_inner(conn, query, scope, max_results, file_type, use_or=True)
        seen = {r["document_id"] for r in results}
        for r in or_results:
            if r["document_id"] not in seen:
                results.append(r)
                seen.add(r["document_id"])
                if len(results) >= max_results:
                    break

    conn.close()
    return results[:max_results]


def _search_inner(
    conn: sqlite3.Connection,
    query: str,
    scope: str,
    max_results: int,
    file_type: str | None,
    use_or: bool,
) -> list[dict]:
    safe_query = _sanitize_fts5_query_or(query) if use_or else _sanitize_fts5_query(query)

    filters = ["AND d.scope = ?"]
    params: list = [safe_query, scope]

    if file_type:
        filters.append("AND d.file_ext = ?")
        params.append(file_type if file_type.startswith(".") else f".{file_type}")

    filter_sql = " ".join(filters)

    grouped = conn.execute(
        f"""
        WITH ranked AS (
            SELECT c.document_id, f.rowid as chunk_rowid, rank,
                   ROW_NUMBER() OVER (PARTITION BY c.document_id ORDER BY rank) as rn
            FROM chunks_fts f
            JOIN document_chunks c ON f.rowid = c.id
            JOIN documents d ON c.document_id = d.id
            WHERE chunks_fts MATCH ?
            {filter_sql}
        )
        SELECT document_id, chunk_rowid, rank
        FROM ranked
        WHERE rn = 1
        ORDER BY rank
        LIMIT ?
        """,
        (*params, max_results),
    ).fetchall()

    results = []
    for doc_id, best_rowid, _ in grouped:
        snippet_row = conn.execute(
            "SELECT snippet(chunks_fts, 0, '**', '**', '...', 40) FROM chunks_fts WHERE rowid = ?",
            (best_rowid,),
        ).fetchone()

        doc_row = conn.execute(
            "SELECT file_path, file_name, file_ext, char_count FROM documents WHERE id = ?",
            (doc_id,),
        ).fetchone()

        if doc_row:
            results.append({
                "document_id": doc_id,
                "file_path": doc_row[0],
                "file_name": doc_row[1],
                "file_type": doc_row[2],
                "char_count": doc_row[3],
                "excerpt": snippet_row[0] if snippet_row else "",
            })

    return results


def read_document(document_id: int, max_chars: int = 3000) -> dict:
    ensure_index()
    conn = _get_db()

    doc_row = conn.execute(
        "SELECT file_path, file_name, file_ext, char_count FROM documents WHERE id = ?",
        (document_id,),
    ).fetchone()

    if not doc_row:
        conn.close()
        return {"error": f"Document {document_id} not found in index."}

    chunks = conn.execute(
        "SELECT chunk_text FROM document_chunks WHERE document_id = ? ORDER BY chunk_index",
        (document_id,),
    ).fetchall()

    conn.close()

    full_text = "\n\n".join(c[0] for c in chunks)
    truncated = full_text[:max_chars]

    return {
        "document_id": document_id,
        "file_path": doc_row[0],
        "file_name": doc_row[1],
        "file_type": doc_row[2],
        "total_chars": doc_row[3],
        "showing_chars": len(truncated),
        "text": truncated,
    }
