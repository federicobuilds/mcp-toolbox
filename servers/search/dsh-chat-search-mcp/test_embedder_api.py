import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

with patch.dict(os.environ, {'CHAT_SEARCH_CODEX_ENABLED': '0', 'CHAT_SEARCH_EMBED_INDEX_PROFILE': '/nonexistent/synthetic-profile.json', 'DSH_CHAT_INDEX_DB': '/nonexistent/synthetic-index.db',
                            'DSH_SESSIONS_DIR': '/nonexistent/synthetic-sessions',
                            'CHAT_SEARCH_EMBED_INDEX_PROFILE': '/nonexistent/synthetic-profile.json'}):
    import indexer
    import embedder
    import build_embeddings
    import server
    import_paths = (indexer.DB_PATH, indexer.SESSIONS_DIR, embedder.EMBED_INDEX_PROFILE)


class EmbeddingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / 'synthetic.db'
        self.profile = self.root / 'profile.json'
        self.patches = [patch.object(embedder, 'EMBED_INDEX_PROFILE', str(self.profile)),
                        patch.object(embedder, 'EMBEDDING_DIM', 4),
                        patch.object(embedder, 'EMBED_BACKEND', 'openai'),
                        patch.dict(os.environ, {'CHAT_SEARCH_EMBED_BACKEND': 'openai'})]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(self.tmp.cleanup)
        self.profile.write_text(json.dumps(embedder.expected_index_profile()))
        self.conn = sqlite3.connect(self.db)
        self.addCleanup(self.conn.close)
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.execute('BEGIN IMMEDIATE')
        indexer._ensure_tables(self.conn)
        self.conn.execute('UPDATE index_state SET build_complete=1')
        self.conn.commit()

    def add_message(self, mid, folder, text, vector=None):
        self.conn.execute('INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?)',
                          (mid, folder, mid, 'user', 'text', str(mid), text))
        self.conn.execute('INSERT OR IGNORE INTO conversations(folder_id,first_user_message,message_count,last_updated,file_mtime) VALUES (?, ?, ?, ?, ?)',
                          (folder, folder, 1, str(mid), 1.0))
        if vector is not None:
            embedder.ensure_embeddings_table(self.conn)
            self.conn.execute('INSERT INTO embeddings VALUES (?, ?, ?)',
                              (mid, folder, np.asarray(vector, dtype=np.float32).tobytes()))
        self.conn.commit()

    def test_import_uses_synthetic_paths(self):
        self.assertEqual(import_paths, (Path('/nonexistent/synthetic-index.db'),
                                        Path('/nonexistent/synthetic-sessions'), '/nonexistent/synthetic-profile.json'))

    def test_profile_compatibility_and_refusal(self):
        valid = embedder.expected_index_profile()
        old = {k: v for k, v in valid.items() if k != 'input_prefix_chars'}
        original = json.dumps(old)
        self.profile.write_text(original)
        embedder.verify_index_profile(self.conn)
        self.assertEqual(self.profile.read_text(), original)
        cases = [None, '{', '{"version":1,"version":1}',
                 json.dumps({**valid, 'input_prefix_chars': 1999}),
                 json.dumps({**valid, 'input_prefix_chars': True}),
                 json.dumps({**old, 'model': 'wrong'}), json.dumps({**valid, 'extra': 1})]
        for raw in cases:
            self.profile.unlink(missing_ok=True)
            if raw is not None:
                self.profile.write_text(raw)
            with patch.object(embedder, '_encode_api_batch', side_effect=AssertionError('API invoked')):
                with self.assertRaises(embedder.EmbeddingAPIError):
                    embedder.build_embeddings(self.conn)
                with self.assertRaises(embedder.EmbeddingAPIError):
                    embedder.semantic_search(self.conn, 'synthetic')

    def test_api_response_and_prefix(self):
        self.add_message(1, 'a', 'x' * 2001)
        captured = []
        def fake_urlopen(request, timeout):
            payload = json.loads(request.data)
            captured.append(payload)
            return io.BytesIO(json.dumps({'data': [{'index': 0, 'embedding': [3, 4, 0, 0]}]}).encode())
        with patch.object(embedder.urllib.request, 'urlopen', side_effect=fake_urlopen):
            self.assertEqual(embedder.build_embeddings(self.conn), 1)
        self.assertEqual(captured[0]['input'], ['x' * 2000])
        self.assertEqual(captured[0]['model'], embedder.EMBED_API_MODEL)
        blob = self.conn.execute('SELECT embedding FROM embeddings').fetchone()[0]
        np.testing.assert_allclose(np.frombuffer(blob, dtype=np.float32), [0.6, 0.8, 0, 0])

    def test_stale_batch_is_atomic_and_network_has_no_write_lock(self):
        cases = ('delete', 'reuse', 'text', 'role', 'identity_without_generation', 'incomplete')
        for case in cases:
            with self.subTest(case=case):
                self.conn.execute('DELETE FROM messages')
                self.conn.execute('DELETE FROM conversations')
                self.conn.execute('DROP TABLE IF EXISTS embeddings')
                self.conn.execute('UPDATE index_state SET build_complete=1')
                self.conn.commit()
                self.add_message(1, 'a', 'one')
                self.add_message(2, 'a', 'two')
                progress = []
                def encode(texts, backend, conn):
                    self.assertFalse(conn.in_transaction)
                    other = sqlite3.connect(self.db)
                    try:
                        other.execute('BEGIN IMMEDIATE')
                        generation = other.execute('SELECT generation FROM index_state').fetchone()[0]
                        if case == 'delete':
                            other.execute('DELETE FROM messages WHERE id=1')
                        elif case == 'reuse':
                            row = other.execute('SELECT * FROM messages WHERE id=1').fetchone()
                            other.execute('DELETE FROM messages WHERE id=1')
                            other.execute('INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?)', row)
                        elif case in ('text', 'identity_without_generation'):
                            other.execute("UPDATE messages SET message_text='changed' WHERE id=1")
                            if case == 'identity_without_generation':
                                other.execute('UPDATE index_state SET generation=?', (generation,))
                        elif case == 'role':
                            other.execute("UPDATE messages SET role='assistant' WHERE id=1")
                        else:
                            other.execute('UPDATE index_state SET build_complete=0')
                        other.commit()
                    finally:
                        other.close()
                    return np.array([[1, 0, 0, 0]] * len(texts), dtype=np.float32)
                with patch.object(embedder, 'encode', side_effect=encode):
                    with self.assertRaises(embedder.EmbeddingAPIError):
                        embedder.build_embeddings(self.conn, lambda *args: progress.append(args))
                self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM embeddings').fetchone()[0], 0)
                self.assertEqual(progress, [])

    def test_streamed_ranking_matches_legacy_ties_and_is_chunked(self):
        for mid, folder, vector in [(1, 'a', [1, 0, 0, 0]), (2, 'b', [1, 0, 0, 0]),
                                    (3, 'a', [1, 0, 0, 0]), (4, 'c', [0, 1, 0, 0]),
                                    (5, 'd', [-1, 0, 0, 0])]:
            self.add_message(mid, folder, f'message {mid}', vector)
        rows = self.conn.execute('SELECT message_id, folder_id, embedding FROM embeddings').fetchall()
        query = np.array([1, 0, 0, 0], dtype=np.float32)
        similarities = [embedder._blob_to_vec(row[2]) @ query for row in rows]
        legacy = {}
        for sim, (mid, folder, _) in zip(similarities, rows):
            if folder not in legacy or sim > legacy[folder][0]:
                legacy[folder] = (float(sim), mid)
        ranked = sorted(legacy.items(), key=lambda item: item[1][0], reverse=True)
        sizes = []
        fetches = []
        stack = np.stack
        def monitored_stack(vectors):
            sizes.append(len(vectors))
            return stack(vectors)
        class Cursor:
            def __init__(self, cursor):
                self.cursor = cursor
            def fetchmany(self, size):
                rows = self.cursor.fetchmany(size)
                fetches.append((size, len(rows)))
                return rows
            def fetchall(self):
                raise AssertionError('whole-corpus fetchall')
        class Connection:
            def __getattr__(self, name):
                return getattr(self_conn, name)
            def execute(self, sql, *args):
                cursor = self_conn.execute(sql, *args)
                return Cursor(cursor) if sql == 'SELECT message_id, folder_id, embedding FROM embeddings' else cursor
        self_conn = self.conn
        with patch.object(embedder, 'BATCH_SIZE', 2), patch.object(embedder.np, 'stack', side_effect=monitored_stack), \
             patch.object(embedder, 'encode_single', return_value=query):
            for top_k in (1, 2, 3, 5):
                result = embedder.semantic_search(Connection(), 'synthetic', max_results=top_k)
                self.assertEqual([(r['folder_id'], r['excerpt'], r['similarity']) for r in result],
                                 [(folder, f'message {mid}', round(sim, 4)) for folder, (sim, mid) in ranked[:top_k]])
        self.assertEqual(sizes, [2, 2, 1, 2, 2, 1] * 4)
        self.assertEqual(fetches, [(2, 2), (2, 2), (2, 1), (2, 0)] * 8)

    def test_source_selection_happens_before_top_k_ranking(self):
        self.add_message(1, 'dsh-a', 'dsh top match', [1, 0, 0, 0])
        self.add_message(2, 'codex:a', 'codex lower match', [0, 1, 0, 0])
        with patch.object(embedder, 'encode_single', return_value=np.array([1, 0, 0, 0], dtype=np.float32)):
            result = embedder.semantic_search(self.conn, 'synthetic', max_results=1, eligible_folders={'codex:a'})
        self.assertEqual([r['folder_id'] for r in result], ['codex:a'])

    def test_all_vectors_checked_before_query(self):
        self.add_message(1, 'a', 'valid', [1, 0, 0, 0])
        self.add_message(2, 'b', 'bad', [1, 0, 0, 0])
        corrupt = [b'bad', np.array([float('nan'), 0, 0, 0], dtype=np.float32).tobytes(),
                   np.array([float('inf'), 0, 0, 0], dtype=np.float32).tobytes(),
                   np.zeros(4, dtype=np.float32).tobytes(), np.array([2, 0, 0, 0], dtype=np.float32).tobytes()]
        for blob in corrupt:
            with self.subTest(blob=blob):
                self.conn.execute('UPDATE embeddings SET embedding=? WHERE message_id=2', (blob,))
                self.conn.commit()
                with patch.object(embedder, 'BATCH_SIZE', 1), patch.object(embedder, 'encode_single') as encode_query:
                    with self.assertRaises(embedder.EmbeddingAPIError):
                        embedder.semantic_search(self.conn, 'synthetic')
                    encode_query.assert_not_called()

    def test_missing_and_incomplete_state_refuse_even_empty_results(self):
        self.conn.execute('UPDATE index_state SET build_complete=0')
        self.conn.commit()
        for operation in (lambda: embedder.build_embeddings(self.conn),
                          lambda: embedder.semantic_search(self.conn, 'synthetic'),
                          lambda: build_embeddings._require_complete(self.conn)):
            with self.assertRaises((embedder.EmbeddingAPIError, build_embeddings.ShadowError)):
                operation()
        self.conn.execute('DROP TABLE index_state')
        self.conn.commit()
        with self.assertRaises(embedder.EmbeddingAPIError):
            embedder.build_embeddings(self.conn)

    def test_fingerprint_excludes_operational_state(self):
        before = build_embeddings.source_fingerprint(self.conn)
        self.conn.execute('UPDATE index_state SET generation=generation+1, build_complete=0')
        self.conn.commit()
        self.assertEqual(build_embeddings.source_fingerprint(self.conn), before)

    def test_shadow_prepare_rejects_incomplete_source_before_creating_copy(self):
        self.conn.execute('UPDATE index_state SET build_complete=0')
        self.conn.commit()
        shadow = self.root / 'shadow.db'
        with self.assertRaises(build_embeddings.ShadowError):
            build_embeddings.prepare(shadow, self.db)
        self.assertFalse(shadow.exists())

    def test_shadow_regenerate_refuses_incomplete_or_changed_source_without_mutation(self):
        self.add_message(1, 'a', 'synthetic', [1, 0, 0, 0])
        for problem in ('incomplete', 'missing', 'changed'):
            with self.subTest(problem=problem):
                shadow = self.root / f'regenerate-{problem}.db'
                build_embeddings.prepare(shadow, self.db)
                with closing(sqlite3.connect(shadow)) as conn, conn:
                    if problem == 'incomplete':
                        conn.execute('UPDATE index_state SET build_complete=0')
                    elif problem == 'missing':
                        conn.execute('DROP TABLE index_state')
                    else:
                        conn.execute("UPDATE messages SET message_text='changed' WHERE id=1")
                def snapshot():
                    with closing(sqlite3.connect(shadow)) as conn:
                        counts = tuple(conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                                       for table in ('conversations', 'messages', 'embeddings'))
                        return counts, build_embeddings.source_fingerprint(conn), build_embeddings.embeddings_digest(conn)
                before = snapshot()
                manifest = build_embeddings.manifest_path(shadow).read_bytes()
                sidecar = Path(str(shadow) + '.embeddings-profile.json')
                with patch.object(build_embeddings, 'generation_identity', return_value={'fixture': 'synthetic'}), \
                     patch.object(embedder, 'encode', side_effect=AssertionError('encoding must not run')) as encode:
                    with self.assertRaises((build_embeddings.ShadowError, embedder.EmbeddingAPIError, AssertionError)) as error:
                        build_embeddings.regenerate(shadow)
                self.assertEqual(snapshot(), before)
                self.assertEqual(build_embeddings.manifest_path(shadow).read_bytes(), manifest)
                self.assertFalse(sidecar.exists())
                self.assertIsInstance(error.exception, build_embeddings.ShadowError)
                self.assertRegex(str(error.exception), 'index (state missing|incomplete)|source tables differ')
                encode.assert_not_called()

    def test_shadow_validate_rejects_incomplete_and_accepts_complete(self):
        self.add_message(1, 'a', 'synthetic', [1, 0, 0, 0])
        shadow = self.root / 'validate.db'
        build_embeddings.prepare(shadow, self.db)
        identity = {'profile': embedder.expected_index_profile(), 'model_digest': 'synthetic'}
        with patch.object(build_embeddings, 'generation_identity', return_value=identity), \
             patch.object(embedder, 'encode', return_value=np.array([[1, 0, 0, 0]], dtype=np.float32)):
            self.assertEqual(build_embeddings.regenerate(shadow)['state'], 'regenerated')
        manifest_bytes = build_embeddings.manifest_path(shadow).read_bytes()
        with closing(sqlite3.connect(shadow)) as conn, conn:
            conn.execute('UPDATE index_state SET build_complete=0')
        with self.assertRaisesRegex(build_embeddings.ShadowError, 'index incomplete'):
            build_embeddings.validate(shadow)
        self.assertEqual(build_embeddings.manifest_path(shadow).read_bytes(), manifest_bytes)
        with closing(sqlite3.connect(shadow)) as conn, conn:
            conn.execute('UPDATE index_state SET build_complete=1')
        self.assertEqual(build_embeddings.validate(shadow)['state'], 'validated')

    def test_shadow_refresh_and_promotion_refuse_missing_or_incomplete_state(self):
        self.add_message(1, 'a', 'synthetic', [1, 0, 0, 0])
        for operation in (build_embeddings.refresh, build_embeddings.DANGEROUS_promote):
            for side in ('live', 'shadow'):
                for problem in ('missing', 'incomplete'):
                    with self.subTest(operation=operation.__name__, side=side, problem=problem):
                        prefix = f'{operation.__name__}-{side}-{problem}'
                        live = self.root / f'{prefix}-live.db'
                        shadow = self.root / f'{prefix}-shadow.db'
                        for path in (live, shadow):
                            with closing(sqlite3.connect(path)) as target:
                                self.conn.backup(target)
                        with closing(sqlite3.connect(shadow)) as conn:
                            source = build_embeddings.source_fingerprint(conn)
                            digest = build_embeddings.embeddings_digest(conn)
                        identity = {'fixture': 'synthetic'}
                        manifest = {'live': str(live), 'shadow': str(shadow), 'state': 'validated',
                                    'source': source, 'generation': identity,
                                    'validation': {'generation': identity, 'embeddings_sha256': digest}}
                        target = live if side == 'live' else shadow
                        with closing(sqlite3.connect(target)) as conn, conn:
                            if problem == 'missing':
                                conn.execute('DROP TABLE index_state')
                            else:
                                conn.execute('UPDATE index_state SET build_complete=0')
                        def snapshot(path):
                            with closing(sqlite3.connect(path)) as conn:
                                tables = [conn.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
                                          for table in ('messages', 'conversations', 'embeddings')]
                                state_exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name='index_state'").fetchone()
                                return tables + [conn.execute('SELECT * FROM index_state').fetchall() if state_exists else None]
                        before = [snapshot(live), snapshot(shadow)]
                        with patch.object(build_embeddings, '_load_manifest', return_value=manifest), \
                             patch.object(build_embeddings, 'generation_identity', return_value=identity):
                            with self.assertRaisesRegex(build_embeddings.ShadowError, 'index (state missing|incomplete)'):
                                operation(shadow)
                        self.assertEqual([snapshot(live), snapshot(shadow)], before)
                        self.assertFalse(Path(str(shadow) + '.pre-promotion.db').exists())

    def test_shadow_refresh_keeps_its_own_operational_state(self):
        self.add_message(1, 'a', 'first', [1, 0, 0, 0])
        shadow = self.root / 'shadow-refresh.db'
        manifest = build_embeddings.prepare(shadow, self.db)
        with closing(sqlite3.connect(shadow)) as conn, conn:
            conn.execute('UPDATE index_state SET generation=100')
            digest = build_embeddings.embeddings_digest(conn)
        identity = {'fixture': 'synthetic'}
        manifest.update(state='validated', generation=identity,
                        validation={'generation': identity, 'embeddings_sha256': digest})
        self.add_message(2, 'b', 'second')
        live_state = self.conn.execute('SELECT * FROM index_state').fetchone()
        with patch.object(build_embeddings, '_load_manifest', return_value=manifest), \
             patch.object(build_embeddings, 'generation_identity', return_value=identity), \
             patch.object(build_embeddings, '_save_manifest'), \
             patch.object(build_embeddings, 'regenerate', return_value={'fixture': 'refreshed'}):
            self.assertEqual(build_embeddings.refresh(shadow), {'fixture': 'refreshed'})
        with closing(sqlite3.connect(shadow)) as conn:
            self.assertEqual(conn.execute('SELECT * FROM index_state').fetchone(), (1, 101, 1))
            self.assertNotEqual(conn.execute('SELECT * FROM index_state').fetchone(), live_state)
            self.assertEqual(conn.execute('SELECT id FROM messages ORDER BY id').fetchall(), [(1,), (2,)])

    def test_shadow_promotion_keeps_live_operational_state(self):
        self.add_message(1, 'a', 'first', [1, 0, 0, 0])
        shadow = self.root / 'shadow-promotion.db'
        manifest = build_embeddings.prepare(shadow, self.db)
        with closing(sqlite3.connect(shadow)) as conn, conn:
            conn.execute('UPDATE index_state SET generation=100')
            conn.execute('UPDATE embeddings SET embedding=?', (np.array([0, 1, 0, 0], dtype=np.float32).tobytes(),))
            digest = build_embeddings.embeddings_digest(conn)
        identity = {'fixture': 'synthetic'}
        manifest.update(state='validated', generation=identity,
                        validation={'generation': identity, 'embeddings_sha256': digest})
        live_state = self.conn.execute('SELECT * FROM index_state').fetchone()
        with patch.object(build_embeddings, '_load_manifest', return_value=manifest), \
             patch.object(build_embeddings, 'generation_identity', return_value=identity):
            self.assertEqual(build_embeddings.DANGEROUS_promote(shadow)['state'], 'promoted')
        self.assertEqual(self.conn.execute('SELECT * FROM index_state').fetchone(), live_state)
        self.assertEqual(build_embeddings.embeddings_digest(self.conn), digest)

    def test_embedding_entrypoints_close_and_do_not_report_success_on_failure(self):
        for operation in (server.update_embeddings, build_embeddings.build_live):
            conn = Mock()
            output = io.StringIO()
            with patch.object(indexer, 'ensure_index'), patch.object(indexer, '_get_db', return_value=conn), \
                 patch.object(embedder, 'build_embeddings', side_effect=embedder.EmbeddingAPIError('refused')), \
                 redirect_stdout(output):
                with self.assertRaises(embedder.EmbeddingAPIError):
                    operation()
            conn.close.assert_called_once()
            self.assertNotIn('Done', output.getvalue())
            self.assertNotIn('up to date', output.getvalue())
        output = io.StringIO()
        with patch.object(indexer, 'ensure_index', side_effect=RuntimeError('incomplete')), redirect_stdout(output):
            with self.assertRaisesRegex(RuntimeError, 'incomplete'):
                build_embeddings.build_live()
        self.assertNotIn('up to date', output.getvalue())
        self.assertNotIn('Done', output.getvalue())


if __name__ == '__main__':
    unittest.main()
