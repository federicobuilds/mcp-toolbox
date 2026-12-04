import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

with patch.dict(os.environ, {'DSH_CHAT_INDEX_DB': '/nonexistent/synthetic-index.db',
                            'DSH_SESSIONS_DIR': '/nonexistent/synthetic-sessions',
                            'CHAT_SEARCH_CODEX_ENABLED': '0',
                            'CHAT_SEARCH_EMBED_INDEX_PROFILE': '/nonexistent/synthetic-profile.json'}):
    import codex_source
    import indexer
    import server


class UnifiedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'codex'
        self.home.mkdir()
        self.catalog = self.home / 'state.sqlite'
        with closing(sqlite3.connect(self.catalog)) as conn, conn:
            conn.execute('CREATE TABLE threads(id TEXT, rollout_path TEXT, title TEXT, cwd TEXT, archived INTEGER, updated_at INTEGER)')
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for module, key, value in [
            (codex_source, 'HOME', self.home), (codex_source, 'STATE_DB', self.catalog),
            (codex_source, 'EXCLUSIONS', self.root / 'exclusions.json'), (codex_source, 'ENABLED', True),
            (indexer, 'DB_PATH', self.root / 'index.sqlite'),
            (indexer, '_iter_sessions', lambda: ({}, True, [])),
        ]:
            self.stack.enter_context(patch.object(module, key, value))

    def chat(self, sid='one', title='Development', archived=False, records=None):
        path = self.home / ('archived_sessions' if archived else 'sessions') / '2026' / (sid + '.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [{'type': 'session_meta', 'payload': {'id': sid, 'cwd': '/work/project'}}]
        rows += records if records is not None else [self.message('user', 'synthetic keyword ' + sid), self.message('assistant', 'reply ' + sid)]
        path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        with closing(sqlite3.connect(self.catalog)) as conn, conn:
            conn.execute('INSERT INTO threads VALUES(?,?,?,?,?,?)', (sid, str(path), title, '/work/project', int(archived), 1))
        return path

    @staticmethod
    def message(role, text):
        return {'type': 'response_item', 'timestamp': '2026-11-18T00:00:00Z',
                'payload': {'type': 'message', 'role': role, 'content': [{'type': 'input_text', 'text': text}]}}

    def test_mixed_sources_filter_and_id_collision(self):
        self.chat(sid='same')
        self.stack.enter_context(patch.object(indexer, '_iter_sessions', return_value=({'same': (self.root / 'dsh', 1)}, True, [])))
        self.stack.enter_context(patch.object(indexer, '_read_session', return_value=({'cwd': '/work/dsh'}, [
            {'type': 'user/message', 'time': 1700000000000, 'data': {'source': {'kind': 'user'}, 'content': 'synthetic keyword dsh'}}])))
        self.assertEqual(indexer.update_index()['added'], 2)
        self.assertEqual({r['source'] for r in indexer.search('synthetic')}, {'dsh', 'codex'})
        self.assertEqual([r['folder_id'] for r in indexer.search('synthetic', source='codex')], ['codex:same'])
        self.assertEqual([r['folder_id'] for r in indexer.recent(source='dsh')], ['same'])
        result = indexer.read_conversation('codex:same')
        self.assertEqual((result['original_id'], result['project']), ('same', '/work/project'))
        self.assertIn("source='codex'", server.conversation_search('synthetic', source='codex'))
        self.assertIn('source: codex', server.read_conversation('codex:same'))

    def test_archive_and_metadata_changes_preserve_message_ids(self):
        path = self.chat()
        indexer.update_index()
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn, conn:
            before = conn.execute('SELECT id FROM messages').fetchall()
        dest = self.home / 'archived_sessions' / 'one.jsonl'
        dest.parent.mkdir(exist_ok=True)
        path.rename(dest)
        with closing(sqlite3.connect(self.catalog)) as conn, conn:
            conn.execute('UPDATE threads SET rollout_path=?,archived=1,title=?', (str(dest), 'Renamed'))
        self.assertEqual(indexer.update_index()['updated'], 1)
        self.assertTrue(indexer.recent()[0]['archived'])
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn, conn:
            self.assertEqual(conn.execute('SELECT id FROM messages').fetchall(), before)

    def test_private_excluded_before_open_and_hidden_after_policy_change(self):
        private = self.chat('private', title='Private Journal')
        self.chat('public')
        original = Path.open
        def guarded(path, *args, **kwargs):
            if path == private:
                raise AssertionError('private transcript opened')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'open', guarded):
            self.assertEqual(indexer.update_index()['added'], 1)
        codex_source.EXCLUSIONS.write_text(json.dumps({'ids': ['codex:public']}))
        self.assertEqual(indexer.search('keyword'), [])
        self.assertIn('error', indexer.read_conversation('codex:public'))

    def test_project_exclusion_and_symlink_escape(self):
        path = self.chat()
        codex_source.EXCLUSIONS.write_text(json.dumps({'projects': ['/work']}))
        self.assertEqual(codex_source.inventory()[0], {})
        codex_source.EXCLUSIONS.write_text('{}')
        path.unlink()
        outside = self.root / 'outside.jsonl'
        outside.write_text('private')
        path.symlink_to(outside)
        self.assertEqual(len(codex_source.inventory()[2]), 1)

    def test_parser_ignores_system_reasoning_and_duplicate_events(self):
        path = self.chat(records=[self.message('system', 'hidden system'), self.message('developer', 'hidden developer'),
                                 self.message('user', 'actual question'), self.message('assistant', 'actual answer'),
                                 {'type': 'response_item', 'payload': {'type': 'reasoning', 'summary': 'hidden reasoning'}},
                                 {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'duplicate question'}}])
        messages = codex_source.read(path, 'one')
        self.assertEqual([m['text'] for m in messages], ['actual question', 'actual answer'])
        self.assertEqual(messages[0]['ts'], '1794960000000')

    def test_inherited_metadata_cannot_change_fork_identity(self):
        path = self.chat(records=[self.message('user', 'fork question'),
                                 {'type': 'session_meta', 'payload': {'id': 'parent'}}])
        self.assertEqual(codex_source.read(path, 'one')[0]['text'], 'fork question')

    def test_partial_write_and_bad_header_preserve_old_cache(self):
        path = self.chat()
        indexer.update_index()
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn, conn:
            before = conn.execute('SELECT * FROM messages').fetchall()
        path.write_text(path.read_text() + '{"type":')
        stats = indexer.update_index()
        self.assertEqual((stats['coverage'], stats['failed'], stats['removed']), ('incomplete', 1, 0))
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn, conn:
            self.assertEqual(conn.execute('SELECT * FROM messages').fetchall(), before)
        path.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': 'other'}}))
        self.assertEqual(indexer.update_index()['failed'], 1)

    def test_source_specific_refresh_and_disabled_source_keep_other_rows(self):
        self.chat()
        indexer.update_index()
        # A DSH-only refresh must not purge even when its own inventory is empty.
        indexer.update_index('dsh')
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn, conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM conversations WHERE source='codex'").fetchone()[0], 1)
        with patch.object(codex_source, 'ENABLED', False):
            indexer.update_index()
            indexer.rebuild_index()
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn, conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM conversations WHERE source='codex'").fetchone()[0], 1)

    def test_missing_catalog_cannot_purge_codex(self):
        self.chat()
        indexer.update_index()
        with patch.object(codex_source, 'STATE_DB', self.root / 'missing'):
            stats = indexer.update_index()
        self.assertEqual((stats['coverage'], stats['removed']), ('incomplete', 0))

    def test_fts_markup_is_escaped(self):
        self.chat(title="Don't <execute>", records=[self.message('user', 'keyword <script>')])
        indexer.update_index()
        output = server.conversation_search('keyword')
        self.assertIn('&lt;execute&gt;', output)
        self.assertIn('&lt;script&gt;', output)

    def test_atomic_promotion_preserves_dsh_and_rolls_back_failure(self):
        import promote_codex
        self.chat()
        indexer.update_index()
        candidate = self.root / 'candidate.sqlite'
        with closing(sqlite3.connect(indexer.DB_PATH)) as source, closing(sqlite3.connect(candidate)) as target:
            source.backup(target)
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn, conn:
            conn.execute('DELETE FROM messages')
            conn.execute('DELETE FROM conversations')
            indexer._store_messages(conn, 'dsh-original', [dict(role='user',say_type='text',ts='1',text='original message')], 'DSH title', 1, {})
            conn.execute('CREATE TABLE embeddings(message_id INTEGER,folder_id TEXT,embedding BLOB)')
            conn.execute("INSERT INTO embeddings SELECT id,folder_id,X'00' FROM messages")
        summary = promote_codex.promote(candidate)
        self.assertEqual((summary['codex_chats'], summary['dsh_messages'], summary['dsh_vectors']), (1, 1, 1))
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn, conn:
            before = conn.execute('SELECT * FROM messages ORDER BY id').fetchall()
            conn.execute("CREATE TRIGGER fail_merge BEFORE UPDATE ON conversations WHEN NEW.source='codex' BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            promote_codex.promote(candidate)
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn:
            self.assertEqual(conn.execute('SELECT * FROM messages ORDER BY id').fetchall(), before)
            self.assertEqual(conn.execute('SELECT build_complete FROM index_state').fetchone(), (1,))


    def compress_fixture(self, path, keep_raw=False):
        compressed = Path(str(path) + '.zst')
        compressed.write_bytes(subprocess.run([indexer.ZSTD_BIN, '-q', '-c'], input=path.read_bytes(), capture_output=True, check=True).stdout)
        if not keep_raw:
            path.unlink()
        return compressed

    def test_compressed_rollout_sibling_restores_search_without_changing_ids_or_vectors(self):
        path = self.chat()
        indexer.update_index()
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn, conn:
            conn.execute('CREATE TABLE embeddings(message_id INTEGER,folder_id TEXT,embedding BLOB)')
            conn.execute("INSERT INTO embeddings SELECT id,folder_id,X'00' FROM messages")
            before_messages = conn.execute('SELECT * FROM messages ORDER BY id').fetchall()
            before_vectors = conn.execute('SELECT * FROM embeddings ORDER BY message_id').fetchall()
        compressed = self.compress_fixture(path)
        inventory, present, failures = codex_source.inventory()
        self.assertEqual(failures, [])
        self.assertEqual(inventory['codex:one'][0], compressed)
        stats = indexer.update_index()
        self.assertEqual((stats['coverage'], stats['failed'], stats['updated']), ('current', 0, 1))
        self.assertEqual(indexer.search('synthetic', source='codex')[0]['folder_id'], 'codex:one')
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn:
            self.assertEqual(conn.execute('SELECT * FROM messages ORDER BY id').fetchall(), before_messages)
            self.assertEqual(conn.execute('SELECT * FROM embeddings ORDER BY message_id').fetchall(), before_vectors)

    def test_catalog_can_point_directly_to_compressed_rollout(self):
        compressed = self.compress_fixture(self.chat())
        with closing(sqlite3.connect(self.catalog)) as conn, conn:
            conn.execute('UPDATE threads SET rollout_path=?', (str(compressed),))
        self.assertEqual(indexer.update_index()['coverage'], 'current')
        self.assertEqual(indexer.read_conversation('codex:one')['total'], 2)

    def test_corrupt_compressed_rollout_preserves_old_rows_and_incomplete_state(self):
        path = self.chat()
        indexer.update_index()
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn:
            before = conn.execute('SELECT * FROM messages ORDER BY id').fetchall()
        compressed = self.compress_fixture(path)
        compressed.write_bytes(b'not a zstd frame')
        stats = indexer.update_index()
        self.assertEqual((stats['coverage'], stats['failed'], stats['removed']), ('incomplete', 1, 0))
        with closing(sqlite3.connect(indexer.DB_PATH)) as conn:
            self.assertEqual(conn.execute('SELECT * FROM messages ORDER BY id').fetchall(), before)
            self.assertEqual(conn.execute('SELECT build_complete FROM index_state').fetchone(), (0,))

    def test_private_compressed_rollout_is_excluded_before_decompression(self):
        private = self.compress_fixture(self.chat('private', title='Private Journal'))
        self.chat('public')
        original = subprocess.Popen
        def guarded(args, *positional, **kwargs):
            if str(private) in [str(arg) for arg in args]:
                raise AssertionError('private compressed transcript opened')
            return original(args, *positional, **kwargs)
        with patch.object(subprocess, 'Popen', guarded):
            self.assertEqual(indexer.update_index()['added'], 1)

    def test_compressed_fallback_rejects_symlink_escape(self):
        path = self.chat()
        path.unlink()
        outside = self.root / 'outside.jsonl.zst'
        outside.write_bytes(b'private outside content')
        Path(str(path) + '.zst').symlink_to(outside)
        self.assertEqual(len(codex_source.inventory()[2]), 1)

    def test_current_plaintext_precedes_a_stale_compressed_sibling(self):
        path = self.chat()
        self.compress_fixture(path, keep_raw=True)
        with path.open('a') as stream:
            stream.write(json.dumps(self.message('user', 'newest plaintext evidence')) + '\n')
        self.assertEqual(indexer.update_index()['coverage'], 'current')
        self.assertEqual(len(indexer.search('newest plaintext', source='codex')), 1)


if __name__ == '__main__':
    unittest.main()
