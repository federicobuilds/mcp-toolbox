"""
Embedder module for semantic vector search.

The stored profile selects the OpenAI-compatible embedding endpoint.
Vectors from different models must never be mixed in one table.
Vectors stored as BLOBs in SQLite, searched via numpy.
"""

import json
import logging
import os
import sqlite3
import struct
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

logger = logging.getLogger("chat-search.embedder")

EMBEDDING_DIM = int(os.environ.get("CHAT_SEARCH_EMBED_DIM", "768"))
BATCH_SIZE = 256

EMBED_BACKEND = os.environ.get("CHAT_SEARCH_EMBED_BACKEND", "local")
EMBED_API_BASE_URL = os.environ.get("CHAT_SEARCH_EMBED_BASE_URL", "http://127.0.0.1:11434/v1")
EMBED_API_MODEL = os.environ.get("CHAT_SEARCH_EMBED_API_MODEL", "embeddinggemma:300m")
EMBED_API_TIMEOUT = float(os.environ.get("CHAT_SEARCH_EMBED_TIMEOUT", "120"))
EMBED_API_BATCH_SIZE = int(os.environ.get("CHAT_SEARCH_EMBED_REQUEST_BATCH", "32"))
# Unset: derived as "<database file>.embeddings-profile.json". The profile is a declaration
# written by the external, verified rebuild workflow; this module only reads it.
EMBED_INDEX_PROFILE = os.environ.get("CHAT_SEARCH_EMBED_INDEX_PROFILE")

REBUILD_REQUIRED = "External vector rebuild required; stored embeddings do not match configured model/profile"

class EmbeddingAPIError(RuntimeError):
    """The embedding API failed or returned a response that cannot be trusted."""


def expected_index_profile() -> dict:
    """The profile an index must declare before the openai backend may search or extend it."""
    return {
        "version": 1,
        "backend": "openai",
        "base_url": EMBED_API_BASE_URL.rstrip("/"),
        "model": EMBED_API_MODEL,
        "dimension": EMBEDDING_DIM,
        "prompt": "none",
        "normalization": "l2-float32",
        "input_prefix_chars": 2000,
    }


def index_profile_path(conn: sqlite3.Connection | None) -> Path:
    """Profile sidecar path: the override, else next to the connection's main database file."""
    if EMBED_INDEX_PROFILE:
        return Path(EMBED_INDEX_PROFILE)
    if conn is None:
        import indexer
        return Path(str(indexer.DB_PATH) + ".embeddings-profile.json")
    db_file = next((row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"), "")
    if not db_file:
        raise EmbeddingAPIError(f"{REBUILD_REQUIRED}: database has no file path; set CHAT_SEARCH_EMBED_INDEX_PROFILE")
    return Path(db_file + ".embeddings-profile.json")


def verify_index_profile(conn: sqlite3.Connection | None) -> None:
    """Refuse unless the sidecar profile declares exactly the configured API model/profile.

    A declaration, not proof of how existing vectors were made: a same-dimension model
    change still needs a full re-embed before the profile is updated.
    """
    path = index_profile_path(conn)
    try:
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate profile key")
                result[key] = value
            return result
        stored = json.loads(path.read_text(), object_pairs_hook=unique_pairs)
    except (OSError, ValueError) as exc:
        raise EmbeddingAPIError(f"{REBUILD_REQUIRED}: cannot read profile {path}: {exc}") from exc
    expected = expected_index_profile()
    if isinstance(stored, dict) and 'input_prefix_chars' not in stored:
        stored['input_prefix_chars'] = 2000
    # JSON text comparison so 768.0 or true cannot pass for 768 or 1.
    if json.dumps(stored, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise EmbeddingAPIError(f"{REBUILD_REQUIRED}: profile {path} does not match configuration")


def index_backend(conn: sqlite3.Connection | None = None) -> str:
    verify_index_profile(conn)
    configured = os.environ.get("CHAT_SEARCH_EMBED_BACKEND")
    if configured not in (None, "openai") or EMBED_BACKEND not in ("local", "openai"):
        raise EmbeddingAPIError(f"{REBUILD_REQUIRED}: configured backend conflicts with stored profile")
    return "openai"


def _checked_vectors(matrix: np.ndarray, count: int, what: str) -> np.ndarray:
    """Reject wrong shape, non-finite, or zero-norm rows instead of ranking or storing them."""
    if matrix.shape != (count, EMBEDDING_DIM):
        raise EmbeddingAPIError(f"{what}: expected shape {(count, EMBEDDING_DIM)}, got {matrix.shape}")
    with np.errstate(all="ignore"):
        bad = ~np.isfinite(matrix).all(axis=1) | (np.linalg.norm(matrix, axis=1) == 0)
    if bad.any():
        raise EmbeddingAPIError(f"{what}: {int(bad.sum())} of {count} vectors are non-finite or zero-norm")
    return matrix


def _encode_api_batch(texts: list[str]) -> np.ndarray:
    """POST one batch to the OpenAI-compatible endpoint and validate the response."""
    request = urllib.request.Request(
        EMBED_API_BASE_URL.rstrip("/") + "/embeddings",
        data=json.dumps({"model": EMBED_API_MODEL, "input": texts}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=EMBED_API_TIMEOUT) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise EmbeddingAPIError(f"embedding request to {EMBED_API_BASE_URL} failed: {exc}") from exc

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or len(data) != len(texts):
        raise EmbeddingAPIError(f"expected {len(texts)} embeddings, got {len(data) if isinstance(data, list) else 'none'}")
    try:
        ordered = sorted(data, key=lambda item: item["index"])
        if [item["index"] for item in ordered] != list(range(len(texts))):
            raise EmbeddingAPIError("embedding indices do not match the inputs")
        matrix = np.array([item["embedding"] for item in ordered], dtype=np.float64)
    except (KeyError, TypeError, ValueError) as exc:
        raise EmbeddingAPIError(f"malformed embedding response: {exc}") from exc

    if matrix.shape != (len(texts), EMBEDDING_DIM):
        raise EmbeddingAPIError(f"expected shape {(len(texts), EMBEDDING_DIM)}, got {matrix.shape}")
    if not np.isfinite(matrix).all():
        raise EmbeddingAPIError("embedding contains non-finite values")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if (norms == 0).any():
        raise EmbeddingAPIError("embedding has zero norm")
    return (matrix / norms).astype(np.float32)


def encode(texts: list[str], backend: str | None = None, conn: sqlite3.Connection | None = None) -> np.ndarray:
    """Encode a list of texts into normalized embedding vectors.
    Returns numpy array of shape (len(texts), EMBEDDING_DIM)."""
    selected = index_backend(conn)
    if backend is not None and backend != selected:
        raise EmbeddingAPIError(f"{REBUILD_REQUIRED}: requested backend conflicts with stored profile")
    if not texts:
        return np.empty((0, EMBEDDING_DIM), dtype=np.float32)
    return np.concatenate([
        _encode_api_batch(texts[i:i + EMBED_API_BATCH_SIZE])
        for i in range(0, len(texts), EMBED_API_BATCH_SIZE)
    ])


def encode_single(text: str, backend: str | None = None, conn: sqlite3.Connection | None = None) -> np.ndarray:
    """Encode a single text. Returns 1D array of shape (EMBEDDING_DIM,)."""
    return encode([text], backend=backend, conn=conn)[0]


def _vec_to_blob(vec: np.ndarray) -> bytes:
    """Pack a float32 vector into raw bytes for SQLite BLOB storage."""
    return vec.astype(np.float32).tobytes()


def _blob_to_vec(blob: bytes) -> np.ndarray:
    """Unpack a BLOB back into a float32 numpy vector."""
    return np.frombuffer(blob, dtype=np.float32)


def ensure_embeddings_table(conn: sqlite3.Connection) -> None:
    """Create the embeddings table if it doesn't exist."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS embeddings (
            message_id INTEGER PRIMARY KEY,
            folder_id TEXT NOT NULL,
            embedding BLOB NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_folder ON embeddings(folder_id)")


def has_embeddings(conn: sqlite3.Connection) -> bool:
    """Check if any embeddings exist in the DB."""
    cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='embeddings'")
    if not cursor.fetchone():
        return False
    row = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()
    return row[0] > 0


def _index_generation(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute('SELECT generation, build_complete FROM index_state WHERE singleton = 1').fetchone()
    except sqlite3.Error as exc:
        raise EmbeddingAPIError('Index state missing; update index before embedding or searching') from exc
    if row is None or row[1] != 1:
        raise EmbeddingAPIError('Index incomplete; update index before embedding or searching')
    return row[0]


def build_embeddings(conn: sqlite3.Connection, progress_callback=None) -> int:
    """Compute and store embeddings for all user/assistant messages that lack them.

    Only embeds messages with role in ('user', 'assistant') -- skips tool output and system.
    Returns count of newly embedded messages.
    """
    backend = index_backend(conn)
    _index_generation(conn)
    ensure_embeddings_table(conn)
    conn.commit()
    conn.execute('BEGIN')
    try:
        generation = _index_generation(conn)
        rows = conn.execute("""
            SELECT m.id, m.folder_id, m.msg_index, m.role, m.say_type, m.timestamp, m.message_text
            FROM messages m
            LEFT JOIN embeddings e ON m.id = e.message_id
            WHERE m.role IN ('user', 'assistant')
            AND e.message_id IS NULL
            ORDER BY m.id
        """).fetchall()
    finally:
        conn.rollback()

    if not rows:
        return 0

    count = 0
    for i in range(0, len(rows), BATCH_SIZE):
        batch = rows[i:i + BATCH_SIZE]
        texts = [r[6][:2000] for r in batch]
        vecs = encode(texts, backend=backend, conn=conn)
        try:
            conn.execute('BEGIN IMMEDIATE')
            if _index_generation(conn) != generation:
                raise EmbeddingAPIError('Index changed during embedding; batch refused')
            for row in batch:
                current = conn.execute(
                    'SELECT id, folder_id, msg_index, role, say_type, timestamp, message_text FROM messages WHERE id = ?',
                    (row[0],),
                ).fetchone()
                if current != row:
                    raise EmbeddingAPIError('Message changed during embedding; batch refused')
            conn.executemany(
                'INSERT OR REPLACE INTO embeddings (message_id, folder_id, embedding) VALUES (?, ?, ?)',
                [(row[0], row[1], _vec_to_blob(vecs[j])) for j, row in enumerate(batch)],
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        count += len(batch)

        if progress_callback:
            progress_callback(count, len(rows))

    return count


def rebuild_embeddings(conn: sqlite3.Connection, progress_callback=None) -> int:
    """Drop and rebuild all embeddings from scratch."""
    own_transaction = not conn.in_transaction
    if own_transaction:
        conn.execute('BEGIN IMMEDIATE')
    try:
        _index_generation(conn)
        index_backend(conn)
        conn.execute("DROP TABLE IF EXISTS embeddings")
        ensure_embeddings_table(conn)
        return build_embeddings(conn, progress_callback)
    except BaseException:
        if own_transaction:
            conn.rollback()
        raise


def remove_folder_embeddings(conn: sqlite3.Connection, folder_id: str) -> None:
    """Remove embeddings for a specific conversation folder."""
    conn.execute("DELETE FROM embeddings WHERE folder_id = ?", (folder_id,))


def semantic_search(conn: sqlite3.Connection, query: str, max_results: int = 5, eligible_folders: set[str] | None = None) -> list[dict]:
    """Search by vector similarity. Returns conversations ranked by cosine similarity.

    Embeds the query, computes cosine similarity against all stored embeddings,
    groups by conversation, and returns the best match per conversation.
    """
    backend = index_backend(conn)
    own_transaction = not conn.in_transaction
    if own_transaction:
        conn.execute('BEGIN')
    try:
        _index_generation(conn)
        if not has_embeddings(conn):
            return []
        sql = 'SELECT message_id, folder_id, embedding FROM embeddings'
        cursor = conn.execute(sql)
        while rows := cursor.fetchmany(BATCH_SIZE):
            if any(not isinstance(r[2], bytes) or len(r[2]) != EMBEDDING_DIM * 4 for r in rows):
                raise EmbeddingAPIError(f'{REBUILD_REQUIRED}: stored vector has incorrect size')
            matrix = _checked_vectors(np.stack([_blob_to_vec(r[2]) for r in rows]), len(rows),
                                      f'{REBUILD_REQUIRED}: stored embeddings')
            if not np.allclose(np.linalg.norm(matrix, axis=1), 1.0, rtol=1e-5, atol=1e-5):
                raise EmbeddingAPIError(f'{REBUILD_REQUIRED}: stored vectors are not unit-normalized')

        query_vec = encode_single(query, backend=backend, conn=conn)
        folder_best: dict[str, tuple[float, int]] = {}
        cursor = conn.execute(sql)
        while rows := cursor.fetchmany(BATCH_SIZE):
            matrix = np.stack([_blob_to_vec(r[2]) for r in rows])
            for sim, (msg_id, folder_id, _) in zip(matrix @ query_vec, rows):
                if eligible_folders is not None and folder_id not in eligible_folders:
                    continue
                if folder_id not in folder_best or sim > folder_best[folder_id][0]:
                    folder_best[folder_id] = (float(sim), msg_id)
        ranked = sorted(folder_best.items(), key=lambda x: x[1][0], reverse=True)[:max_results]
        results = []
        for folder_id, (sim, best_msg_id) in ranked:
            conv_row = conn.execute(
                'SELECT first_user_message, message_count FROM conversations WHERE folder_id = ?', (folder_id,),
            ).fetchone()
            msg_row = conn.execute('SELECT message_text FROM messages WHERE id = ?', (best_msg_id,)).fetchone()
            if conv_row:
                results.append({
                    'folder_id': folder_id,
                    'topic': conv_row[0] or '',
                    'message_count': conv_row[1],
                    'excerpt': (msg_row[0] if msg_row else '')[:500],
                    'similarity': round(sim, 4),
                })
        return results
    finally:
        if own_transaction:
            conn.rollback()
