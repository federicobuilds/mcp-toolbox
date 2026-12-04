"""Merge a validated Codex-only index without marking DSH reads incomplete.

Run explicitly outside the MCP request loop. SQLite's transaction publishes
all source metadata and records together. Original DSH IDs/messages/vectors are
not rewritten, and a failed assertion rolls back every change.
"""
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import indexer


def promote(validation):
    validation = Path(validation).resolve()
    if validation == indexer.DB_PATH.resolve():
        raise ValueError('Validation database must be separate from live index')
    with closing(indexer._get_db()) as conn:
        conn.execute('ATTACH DATABASE ? AS candidate', (validation.as_uri() + '?mode=ro',))
        if conn.execute('SELECT build_complete FROM candidate.index_state WHERE singleton=1').fetchone() != (1,):
            raise ValueError('Candidate index is incomplete')
        sources = conn.execute("SELECT DISTINCT source FROM candidate.conversations").fetchall()
        if sources != [('codex',)]:
            raise ValueError('Candidate must contain only Codex records')
        conversations = conn.execute('SELECT folder_id,first_user_message,file_mtime,source,original_id,project,archived FROM candidate.conversations').fetchall()
        conn.execute('BEGIN IMMEDIATE')
        try:
            if conn.execute('SELECT build_complete FROM index_state WHERE singleton=1').fetchone() != (1,):
                raise ValueError('Live index must already be complete')
            before = conn.execute("SELECT count(*),sum(message_count) FROM conversations WHERE folder_id NOT LIKE 'codex:%'").fetchone()
            vectors = conn.execute("SELECT count(*) FROM embeddings WHERE folder_id NOT LIKE 'codex:%'").fetchone()[0]
            indexer._ensure_tables(conn)
            total = 0
            for sid, title, signature, source, original, project, archived in conversations:
                records = conn.execute('SELECT role,say_type,timestamp,message_text FROM candidate.messages WHERE folder_id=? ORDER BY msg_index', (sid,)).fetchall()
                messages = [dict(role=r[0], say_type=r[1], ts=r[2], text=r[3]) for r in records]
                total += indexer._store_messages(conn, sid, messages, title, signature,
                                                dict(source=source,original_id=original,project=project,archived=archived))
            after = conn.execute("SELECT count(*),sum(message_count) FROM conversations WHERE source='dsh'").fetchone()
            if before != after or vectors != conn.execute("SELECT count(*) FROM embeddings WHERE folder_id NOT LIKE 'codex:%'").fetchone()[0]:
                raise ValueError('DSH inventory or vector count changed; refusing merge')
            conn.commit()
            return dict(codex_chats=len(conversations),codex_messages=total,dsh_chats=after[0],dsh_messages=after[1],dsh_vectors=vectors)
        except BaseException:
            conn.rollback()
            raise


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python promote_codex.py VALIDATED_CODEX_INDEX')
    print(json.dumps(promote(sys.argv[1])))
