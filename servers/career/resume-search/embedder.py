"""
Embedder module for semantic vector search.

Uses sentence-transformers with EmbeddingGemma (308M params, 768 dims, 100+ languages).
Model is lazy-loaded on first use. Vectors stored as BLOBs in SQLite, searched via numpy.
"""

import logging
import sqlite3
import time

import numpy as np

logger = logging.getLogger("resume-search.embedder")

EMBEDDING_MODEL = "google/embeddinggemma-300m"
EMBEDDING_DIM = 768
BATCH_SIZE = 256

_model = None


def _get_model():
    global _model
    if _model is None:
        logger.info("Loading embedding model %s...", EMBEDDING_MODEL)
        t0 = time.time()
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer(EMBEDDING_MODEL)
        logger.info("Model loaded in %.1fs", time.time() - t0)
    return _model


def encode(texts: list[str]) -> np.ndarray:
    model = _get_model()
    embeddings = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    return np.asarray(embeddings, dtype=np.float32)


def encode_single(text: str) -> np.ndarray:
    return encode([text])[0]


def _vec_to_blob(vec: np.ndarray) -> bytes:
    return vec.astype(np.float32).tobytes()


def _blob_to_vec(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)


def ensure_embeddings_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS embeddings (
            chunk_id INTEGER PRIMARY KEY,
            document_id INTEGER NOT NULL,
            embedding BLOB NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_doc ON embeddings(document_id)")


def has_embeddings(conn: sqlite3.Connection) -> bool:
    cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='embeddings'")
    if not cursor.fetchone():
        return False
    row = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()
    return row[0] > 0


def build_embeddings(conn: sqlite3.Connection, progress_callback=None) -> int:
    ensure_embeddings_table(conn)

    rows = conn.execute("""
        SELECT c.id, c.document_id, c.chunk_text
        FROM document_chunks c
        LEFT JOIN embeddings e ON c.id = e.chunk_id
        WHERE e.chunk_id IS NULL
        ORDER BY c.id
    """).fetchall()

    if not rows:
        return 0

    count = 0
    for i in range(0, len(rows), BATCH_SIZE):
        batch = rows[i:i + BATCH_SIZE]
        texts = [r[2][:2000] for r in batch]
        vecs = encode(texts)

        for j, (chunk_id, document_id, _) in enumerate(batch):
            conn.execute(
                "INSERT OR REPLACE INTO embeddings (chunk_id, document_id, embedding) VALUES (?, ?, ?)",
                (chunk_id, document_id, _vec_to_blob(vecs[j])),
            )
            count += 1

        conn.commit()

        if progress_callback:
            progress_callback(count, len(rows))

    return count


def semantic_search(conn: sqlite3.Connection, query: str, max_results: int = 5, scope: str | None = None) -> list[dict]:
    if not has_embeddings(conn):
        return []

    t0 = time.time()
    query_vec = encode_single(query)

    if scope:
        rows = conn.execute(
            "SELECT e.chunk_id, e.document_id, e.embedding FROM embeddings e JOIN documents d ON e.document_id = d.id WHERE d.scope = ?",
            (scope,),
        ).fetchall()
    else:
        rows = conn.execute("SELECT chunk_id, document_id, embedding FROM embeddings").fetchall()

    if not rows:
        return []

    doc_ids = [r[1] for r in rows]
    matrix = np.stack([_blob_to_vec(r[2]) for r in rows])

    similarities = matrix @ query_vec

    doc_best: dict[int, tuple[float, int]] = {}
    for idx, (sim, doc_id) in enumerate(zip(similarities, doc_ids)):
        sim_f = float(sim)
        if np.isnan(sim_f):
            continue
        if doc_id not in doc_best or sim_f > doc_best[doc_id][0]:
            doc_best[doc_id] = (sim_f, rows[idx][0])

    ranked = sorted(doc_best.items(), key=lambda x: x[1][0], reverse=True)[:max_results]

    results = []
    for doc_id, (sim, best_chunk_id) in ranked:
        doc_row = conn.execute(
            "SELECT file_path, file_name, file_ext, char_count FROM documents WHERE id = ?",
            (doc_id,),
        ).fetchone()

        chunk_row = conn.execute(
            "SELECT chunk_text FROM document_chunks WHERE id = ?",
            (best_chunk_id,),
        ).fetchone()

        if doc_row:
            results.append({
                "document_id": doc_id,
                "file_path": doc_row[0],
                "file_name": doc_row[1],
                "file_type": doc_row[2],
                "char_count": doc_row[3],
                "excerpt": (chunk_row[0] if chunk_row else "")[:500],
                "similarity": round(sim, 4),
            })

    logger.info("semantic_search: %.1fs, %d results", time.time() - t0, len(results))
    return results
