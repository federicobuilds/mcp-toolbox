"""
Embedder module for semantic vector search.

Two backends, chosen by CHAT_SEARCH_EMBED_BACKEND:
- "local" (default): in-process sentence-transformers EmbeddingGemma. Kept for rollback.
- "openai": any OpenAI-compatible /v1/embeddings endpoint (the shared local Ollama engine).
Vectors from different backends or models live in different embedding spaces and must
never be mixed in one table: switching either one requires re-embedding everything.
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

# Model config -- change this one line to swap models
EMBEDDING_MODEL = "google/embeddinggemma-300m"  # Hugging Face id, local backend only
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

# Lazy-loaded singleton
_model = None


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
    }


def index_profile_path(conn: sqlite3.Connection) -> Path:
    """Profile sidecar path: the override, else next to the connection's main database file."""
    if EMBED_INDEX_PROFILE:
        return Path(EMBED_INDEX_PROFILE)
    db_file = next((row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"), "")
    if not db_file:
        raise EmbeddingAPIError(f"{REBUILD_REQUIRED}: database has no file path; set CHAT_SEARCH_EMBED_INDEX_PROFILE")
    return Path(db_file + ".embeddings-profile.json")


def verify_index_profile(conn: sqlite3.Connection) -> None:
    """Refuse unless the sidecar profile declares exactly the configured API model/profile.

    A declaration, not proof of how existing vectors were made: a same-dimension model
    change still needs a full re-embed before the profile is updated.
    """
    path = index_profile_path(conn)
    try:
        stored = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise EmbeddingAPIError(f"{REBUILD_REQUIRED}: cannot read profile {path}: {exc}") from exc
    expected = expected_index_profile()
    # JSON text comparison so 768.0 or true cannot pass for 768 or 1.
    if json.dumps(stored, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise EmbeddingAPIError(f"{REBUILD_REQUIRED}: profile {path} declares {stored!r}, configured {expected!r}")


def _checked_vectors(matrix: np.ndarray, count: int, what: str) -> np.ndarray:
    """Reject wrong shape, non-finite, or zero-norm rows instead of ranking or storing them."""
    if matrix.shape != (count, EMBEDDING_DIM):
        raise EmbeddingAPIError(f"{what}: expected shape {(count, EMBEDDING_DIM)}, got {matrix.shape}")
    with np.errstate(all="ignore"):
        bad = ~np.isfinite(matrix).all(axis=1) | (np.linalg.norm(matrix, axis=1) == 0)
    if bad.any():
        raise EmbeddingAPIError(f"{what}: {int(bad.sum())} of {count} vectors are non-finite or zero-norm")
    return matrix


def _get_model():
    """Lazy-load the sentence-transformers model."""
    global _model
    if _model is None:
        logger.info("Loading embedding model %s...", EMBEDDING_MODEL)
        t0 = time.time()
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer(EMBEDDING_MODEL)
        logger.info("Model loaded in %.1fs", time.time() - t0)
    return _model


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


def encode(texts: list[str]) -> np.ndarray:
    """Encode a list of texts into normalized embedding vectors.
    Returns numpy array of shape (len(texts), EMBEDDING_DIM)."""
    if EMBED_BACKEND == "openai":
        if not texts:
            return np.empty((0, EMBEDDING_DIM), dtype=np.float32)
        return np.concatenate([
            _encode_api_batch(texts[i:i + EMBED_API_BATCH_SIZE])
            for i in range(0, len(texts), EMBED_API_BATCH_SIZE)
        ])
    if EMBED_BACKEND != "local":
        raise EmbeddingAPIError(f"unknown CHAT_SEARCH_EMBED_BACKEND {EMBED_BACKEND!r}")
    model = _get_model()
    embeddings = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    # 2026-10-28: batched MPS encodes return NaN rows; refuse them rather than store or rank them.
    return _checked_vectors(np.asarray(embeddings, dtype=np.float32), len(texts), "local encode")


def encode_single(text: str) -> np.ndarray:
    """Encode a single text. Returns 1D array of shape (EMBEDDING_DIM,)."""
    return encode([text])[0]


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


def build_embeddings(conn: sqlite3.Connection, progress_callback=None) -> int:
    """Compute and store embeddings for all user/assistant messages that lack them.

    Only embeds messages with role in ('user', 'assistant') -- skips tool output and system.
    Returns count of newly embedded messages.
    """
    ensure_embeddings_table(conn)
    # Extending a non-empty index with API vectors would mix models unless the profile matches.
    if EMBED_BACKEND == "openai" and has_embeddings(conn):
        verify_index_profile(conn)

    # Get messages that need embedding (not already embedded)
    rows = conn.execute("""
        SELECT m.id, m.folder_id, m.message_text
        FROM messages m
        LEFT JOIN embeddings e ON m.id = e.message_id
        WHERE m.role IN ('user', 'assistant')
        AND e.message_id IS NULL
        ORDER BY m.id
    """).fetchall()

    if not rows:
        return 0

    count = 0
    for i in range(0, len(rows), BATCH_SIZE):
        batch = rows[i:i + BATCH_SIZE]
        texts = [r[2][:2000] for r in batch]  # Truncate very long messages
        vecs = encode(texts)

        for j, (msg_id, folder_id, _) in enumerate(batch):
            conn.execute(
                "INSERT OR REPLACE INTO embeddings (message_id, folder_id, embedding) VALUES (?, ?, ?)",
                (msg_id, folder_id, _vec_to_blob(vecs[j])),
            )
            count += 1

        conn.commit()

        if progress_callback:
            progress_callback(count, len(rows))

    return count


def rebuild_embeddings(conn: sqlite3.Connection, progress_callback=None) -> int:
    """Drop and rebuild all embeddings from scratch."""
    conn.execute("DROP TABLE IF EXISTS embeddings")
    ensure_embeddings_table(conn)
    return build_embeddings(conn, progress_callback)


def remove_folder_embeddings(conn: sqlite3.Connection, folder_id: str) -> None:
    """Remove embeddings for a specific conversation folder."""
    conn.execute("DELETE FROM embeddings WHERE folder_id = ?", (folder_id,))


def semantic_search(conn: sqlite3.Connection, query: str, max_results: int = 5) -> list[dict]:
    """Search by vector similarity. Returns conversations ranked by cosine similarity.

    Embeds the query, computes cosine similarity against all stored embeddings,
    groups by conversation, and returns the best match per conversation.
    """
    if not has_embeddings(conn):
        return []
    if EMBED_BACKEND == "openai":
        verify_index_profile(conn)

    t0 = time.time()
    # Load all embeddings into memory for brute-force search
    logger.info("Loading embeddings from DB...")
    rows = conn.execute(
        "SELECT message_id, folder_id, embedding FROM embeddings"
    ).fetchall()
    logger.info("Loaded %d embeddings in %.1fs", len(rows), time.time() - t0)

    if not rows:
        return []

    t2 = time.time()
    msg_ids = [r[0] for r in rows]
    folder_ids = [r[1] for r in rows]
    wrong_size = sum(len(r[2]) != EMBEDDING_DIM * 4 for r in rows)
    if wrong_size:
        raise EmbeddingAPIError(f"{REBUILD_REQUIRED}: {wrong_size} of {len(rows)} stored vectors are not {EMBEDDING_DIM}-dim float32")
    matrix = _checked_vectors(np.stack([_blob_to_vec(r[2]) for r in rows]), len(rows),
                              f"{REBUILD_REQUIRED}: stored embeddings")
    logger.info("Matrix built in %.1fs, shape %s", time.time() - t2, matrix.shape)

    t1 = time.time()
    logger.info("Encoding query...")
    query_vec = encode_single(query)
    logger.info("Query encoded in %.1fs", time.time() - t1)

    # Cosine similarity (embeddings are already normalized)
    similarities = matrix @ query_vec
    logger.info("Similarity computed, total search time: %.1fs", time.time() - t0)

    # Group by folder_id, keep best similarity per folder
    folder_best: dict[str, tuple[float, int]] = {}
    for idx, (sim, folder_id, msg_id) in enumerate(zip(similarities, folder_ids, msg_ids)):
        if folder_id not in folder_best or sim > folder_best[folder_id][0]:
            folder_best[folder_id] = (float(sim), msg_id)

    # Sort by similarity descending
    ranked = sorted(folder_best.items(), key=lambda x: x[1][0], reverse=True)[:max_results]

    results = []
    for folder_id, (sim, best_msg_id) in ranked:
        # Get conversation info and best message text
        conv_row = conn.execute(
            "SELECT first_user_message, message_count FROM conversations WHERE folder_id = ?",
            (folder_id,),
        ).fetchone()

        msg_row = conn.execute(
            "SELECT message_text FROM messages WHERE id = ?",
            (best_msg_id,),
        ).fetchone()

        if conv_row:
            results.append({
                "folder_id": folder_id,
                "topic": conv_row[0] or "",
                "message_count": conv_row[1],
                "excerpt": (msg_row[0] if msg_row else "")[:500],
                "similarity": round(sim, 4),
            })

    return results
