#!/usr/bin/env python3
"""Standalone script to build embeddings in the background.

Run:  cd /path/to/resume-search && nohup uv run python build_embeddings.py > /tmp/resume-embeddings-build.log 2>&1 &
Watch: tail -f /tmp/resume-embeddings-build.log
"""

import logging
import time
import indexer
import embedder

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")


def progress(done, total):
    if done % 50 == 0 or done == total:
        pct = done * 100 // total
        print(f"[{pct}%] {done}/{total} chunks embedded", flush=True)


def main():
    print("Ensuring FTS5 index is up to date...")
    indexer.ensure_index()

    conn = indexer._get_db()

    print("Building embeddings (this will download the model on first run)...")
    t0 = time.time()
    count = embedder.build_embeddings(conn, progress_callback=progress)
    elapsed = time.time() - t0

    conn.commit()
    conn.close()

    mins = elapsed / 60
    print(f"Done. {count} embeddings built in {mins:.1f} minutes.")


if __name__ == "__main__":
    main()
