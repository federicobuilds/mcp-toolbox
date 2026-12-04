import json
import ast
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

with patch.dict(os.environ, {'CHAT_SEARCH_CODEX_ENABLED': '0', 'CHAT_SEARCH_EMBED_INDEX_PROFILE': '/nonexistent/synthetic-profile.json', 'DSH_CHAT_INDEX_DB': '/nonexistent/synthetic-index.db',
                            'DSH_SESSIONS_DIR': '/nonexistent/synthetic-sessions'}):
    import indexer
    import server
    import_paths = (indexer.DB_PATH, indexer.SESSIONS_DIR)


def frame(value):
    return subprocess.run([indexer.ZSTD_BIN, '-q', '-c'], input=json.dumps(value).encode() + b'\n', capture_output=True, check=True).stdout


def event(text, time):
    return {'type': 'user/message', 'time': time, 'data': {'source': {'kind': 'user'}, 'content': text}}


class RefreshTests(unittest.TestCase):
    def test_import_uses_synthetic_paths(self):
        self.assertEqual(import_paths, (Path('/nonexistent/synthetic-index.db'), Path('/nonexistent/synthetic-sessions')))

    def test_connections_closed_on_success_and_failure(self):
        class TrackedConnection(sqlite3.Connection):
            closed = False
            def close(self):
                self.closed = True
                super().close()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / 'sessions'
            log = sessions / 'project' / 'one' / 'session.v4.jsonl.zstd'
            log.parent.mkdir(parents=True)
            log.touch()
            connections = []
            connect = sqlite3.connect
            def tracked(*args, **kwargs):
                kwargs['factory'] = TrackedConnection
                conn = connect(*args, **kwargs)
                connections.append(conn)
                return conn
            with patch.object(indexer, 'DB_PATH', root / 'index.db'), patch.object(indexer, 'SESSIONS_DIR', sessions), \
                 patch.object(sqlite3, 'connect', side_effect=tracked), \
                 patch.object(indexer, '_read_session', return_value=({}, [event('synthetic', 1)])):
                indexer.update_index()
                indexer.rebuild_index()
                indexer.ensure_index()
                self.assertEqual(len(indexer.search('synthetic')), 1)
                with self.assertRaises(ValueError):
                    indexer.search('synthetic', before='')
                with self.assertRaises(ValueError):
                    indexer.recent(after='bad')
                with patch.object(indexer, '_iter_sessions', side_effect=RuntimeError('scan failed')):
                    with self.assertRaisesRegex(RuntimeError, 'scan failed'):
                        indexer.update_index()
                with patch.object(indexer, '_iter_sessions', return_value=({}, True, [{'session': None, 'reason': 'OSError'}])):
                    with self.assertRaisesRegex(RuntimeError, 'incomplete'):
                        indexer.ensure_index()
                indexer.update_index()
                with patch.object(server.embedder, 'semantic_search', side_effect=RuntimeError('search failed')):
                    with self.assertRaisesRegex(RuntimeError, 'search failed'):
                        server.semantic_search('synthetic')
                with patch.object(indexer, '_read_session', side_effect=ValueError('invalid')):
                    with self.assertRaises(ValueError):
                        indexer.rebuild_index()
                self.assertTrue(connections)
                self.assertTrue(all(conn.closed for conn in connections))

    def test_partial_inventory_updates_readable_without_purge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / 'sessions'
            logs = [sessions / 'project' / name / 'session.v4.jsonl.zstd' for name in ('one', 'two')]
            for log in logs:
                log.parent.mkdir(parents=True, exist_ok=True)
                log.touch()
            with patch.object(indexer, 'DB_PATH', root / 'index.db'), patch.object(indexer, 'SESSIONS_DIR', sessions), \
                 patch.object(indexer, '_read_session', return_value=({}, [event('original', 1)])):
                indexer.update_index()
                self.assertEqual(len(indexer.search('original')), 2)
                inventory = {'one': (logs[0], logs[0].stat().st_mtime + 1)}
                with patch.object(indexer, '_iter_sessions', return_value=(inventory, True, [{'session': None, 'reason': 'OSError'}])), \
                     patch.object(indexer, '_read_session', return_value=({}, [event('changed', 2)])):
                    stats = indexer.update_index()
                self.assertEqual((stats['updated'], stats['removed'], stats['coverage']), (1, 0, 'incomplete'))
                with closing(sqlite3.connect(root / 'index.db')) as conn:
                    self.assertEqual(conn.execute('SELECT folder_id FROM conversations ORDER BY folder_id').fetchall(), [('one',), ('two',)])
                    self.assertEqual(conn.execute("SELECT message_text FROM messages WHERE folder_id='one'").fetchone(), ('changed',))

    def test_rebuild_clears_existing_vectors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / 'sessions' / 'project' / 'session' / 'session.v4.jsonl.zstd'
            log.parent.mkdir(parents=True)
            log.touch()
            with patch.object(indexer, 'SESSIONS_DIR', root / 'sessions'), \
                 patch.object(indexer, 'DB_PATH', root / 'index.db'), \
                 patch.object(indexer, '_read_session', return_value=({}, [event('synthetic', 1)])):
                indexer.update_index()
                with closing(sqlite3.connect(root / 'index.db')) as conn, conn:
                    conn.execute('CREATE TABLE embeddings (message_id INTEGER PRIMARY KEY, folder_id TEXT, embedding BLOB)')
                    conn.execute("INSERT INTO embeddings VALUES (1, 'session', X'00')")
                indexer.rebuild_index()
                with closing(sqlite3.connect(root / 'index.db')) as conn:
                    self.assertEqual(conn.execute('SELECT COUNT(*) FROM embeddings').fetchone()[0], 0)

    def test_missing_store_with_index_reports_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / 'sessions' / 'project' / 'session' / 'session.v4.jsonl.zstd'
            log.parent.mkdir(parents=True)
            log.touch()
            with patch.object(indexer, 'SESSIONS_DIR', root / 'sessions'), \
                 patch.object(indexer, 'DB_PATH', root / 'index.db'), \
                 patch.object(indexer, '_read_session', return_value=({}, [event('synthetic', 1)])):
                indexer.update_index()
                with closing(sqlite3.connect(root / 'index.db')) as conn, conn:
                    conn.execute('CREATE TABLE embeddings (message_id INTEGER PRIMARY KEY, folder_id TEXT, embedding BLOB)')
                    conn.execute("INSERT INTO embeddings SELECT id, folder_id, X'00' FROM messages")
                    before = [conn.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
                              for table in ('messages', 'conversations', 'embeddings')]
                with patch.object(indexer, 'SESSIONS_DIR', root / 'missing'):
                    stats = indexer.update_index()
                self.assertEqual((stats['coverage'], stats['removed']), ('incomplete', 0))
                self.assertEqual(stats['failures'][0]['reason'], 'missing store')
                with closing(sqlite3.connect(root / 'index.db')) as conn:
                    after = [conn.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
                             for table in ('messages', 'conversations', 'embeddings')]
                    self.assertEqual(conn.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'synthetic'").fetchone()[0], 1)
                    self.assertEqual(conn.execute('SELECT build_complete FROM index_state').fetchone(), (0,))
                self.assertEqual(after, before)

    def test_unreadable_inventory_entry_preserves_indexed_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / 'sessions'
            logs = [sessions / 'project' / name / 'session.v4.jsonl.zstd' for name in ('one', 'two')]
            for log in logs:
                log.parent.mkdir(parents=True, exist_ok=True)
                log.touch()
            with patch.object(indexer, 'SESSIONS_DIR', sessions), patch.object(indexer, 'DB_PATH', root / 'index.db'), \
                 patch.object(indexer, '_read_session', return_value=({}, [event('synthetic', 1)])):
                self.assertEqual(indexer.update_index()['coverage'], 'current')
                stat = Path.stat
                def unreadable(path, *args, **kwargs):
                    if path == logs[1]:
                        raise OSError('fixture unreadable')
                    return stat(path, *args, **kwargs)
                with patch.object(Path, 'stat', autospec=True, side_effect=unreadable):
                    stats = indexer.update_index()
                self.assertEqual((stats['coverage'], stats['removed'], stats['failed']), ('incomplete', 0, 1))
                self.assertEqual(stats['failures'][0]['reason'], 'OSError')
                with closing(sqlite3.connect(root / 'index.db')) as conn:
                    self.assertEqual(conn.execute('SELECT folder_id FROM conversations ORDER BY folder_id').fetchall(), [('one',), ('two',)])
                    self.assertEqual(conn.execute('SELECT COUNT(*) FROM messages').fetchone(), (2,))
                    self.assertEqual(conn.execute('SELECT build_complete FROM index_state').fetchone(), (0,))

    def test_rebuild_write_failure_rolls_back_every_table_and_fts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = [root / 'sessions' / 'project' / name / 'session.v4.jsonl.zstd' for name in ('one', 'two')]
            for log in logs:
                log.parent.mkdir(parents=True, exist_ok=True)
                log.touch()
            inventory = {log.parent.name: (log, log.stat().st_mtime) for log in logs}
            with patch.object(indexer, 'SESSIONS_DIR', root / 'sessions'), patch.object(indexer, 'DB_PATH', root / 'index.db'), \
                 patch.object(indexer, '_iter_sessions', return_value=(inventory, True, [])), \
                 patch.object(indexer, '_read_session', return_value=({}, [event('original', 1)])):
                indexer.update_index()
                with closing(sqlite3.connect(root / 'index.db')) as conn, conn:
                    conn.execute('CREATE TABLE embeddings (message_id INTEGER PRIMARY KEY, folder_id TEXT, embedding BLOB)')
                    conn.execute("INSERT INTO embeddings SELECT id, folder_id, X'00' FROM messages")
                    conn.execute("CREATE TRIGGER fail_rebuild BEFORE INSERT ON messages WHEN new.folder_id='two' BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END")
                    before = [conn.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
                              for table in ('messages', 'conversations', 'embeddings', 'index_state')]
                with patch.object(indexer, '_read_session', return_value=({}, [event('changed', 2)])):
                    with self.assertRaisesRegex(sqlite3.IntegrityError, 'fixture write failure'):
                        indexer.rebuild_index()
                with closing(sqlite3.connect(root / 'index.db')) as conn:
                    after = [conn.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
                             for table in ('messages', 'conversations', 'embeddings', 'index_state')]
                    self.assertEqual(conn.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'original'").fetchone(), (2,))
                    self.assertEqual(conn.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'changed'").fetchone(), (0,))
                self.assertEqual(after, before)

    def test_rebuild_rolls_back_entire_index_on_later_parse_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = [root / 'sessions' / 'project' / name / 'session.v4.jsonl.zstd' for name in ('one', 'two')]
            for log in logs:
                log.parent.mkdir(parents=True, exist_ok=True)
                log.touch()
            with patch.object(indexer, 'SESSIONS_DIR', root / 'sessions'), \
                 patch.object(indexer, 'DB_PATH', root / 'index.db'), \
                 patch.object(indexer, '_read_session', return_value=({}, [event('synthetic', 1)])):
                indexer.update_index()
                with closing(sqlite3.connect(root / 'index.db')) as conn, conn:
                    conn.execute('CREATE TABLE embeddings (message_id INTEGER PRIMARY KEY, folder_id TEXT, embedding BLOB)')
                    conn.execute("INSERT INTO embeddings SELECT id, folder_id, X'00' FROM messages")
                    before = [conn.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
                              for table in ('messages', 'conversations', 'embeddings', 'index_state')]
                with patch.object(indexer, '_read_session', side_effect=[({}, [event('changed', 2)]), ValueError('invalid')]):
                    with self.assertRaises(ValueError):
                        indexer.rebuild_index()
                with closing(sqlite3.connect(root / 'index.db')) as conn:
                    after = [conn.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
                             for table in ('messages', 'conversations', 'embeddings', 'index_state')]
                self.assertEqual(after, before)

    def test_empty_partial_inventory_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / 'sessions'
            log = sessions / 'project' / 'one' / 'session.v4.jsonl.zstd'
            log.parent.mkdir(parents=True)
            log.touch()
            with patch.object(indexer, 'SESSIONS_DIR', sessions), patch.object(indexer, 'DB_PATH', root / 'index.db'), \
                 patch.object(indexer, '_read_session', return_value=({}, [event('synthetic', 1)])):
                self.assertEqual(indexer.update_index()['coverage'], 'current')
                with patch.object(indexer, '_iter_sessions', return_value=({}, True, [{'session': None, 'reason': 'OSError'}])):
                    stats = indexer.update_index()
                    self.assertEqual((stats['coverage'], stats['removed']), ('incomplete', 0))
                    with self.assertRaises(RuntimeError):
                        indexer._get_read_db()
                    with self.assertRaises(RuntimeError):
                        indexer.ensure_index()
                    with self.assertRaises(RuntimeError):
                        indexer.rebuild_index()
                log.unlink()
                stats = indexer.update_index()
                self.assertEqual((stats['coverage'], stats['removed'], stats['failed']), ('incomplete', 0, 1))
                self.assertIn('purge guard', stats['failures'][0]['reason'])
                with closing(sqlite3.connect(root / 'index.db')) as conn:
                    self.assertEqual(conn.execute('SELECT COUNT(*) FROM messages').fetchone()[0], 1)
                    self.assertEqual(conn.execute('SELECT build_complete FROM index_state').fetchone()[0], 0)
                self.assertEqual(indexer.rebuild_index(), 0)
                with closing(indexer._get_read_db()) as conn:
                    self.assertEqual(conn.execute('SELECT COUNT(*) FROM messages').fetchone()[0], 0)

    def test_empty_new_instance_and_bad_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(indexer, 'DB_PATH', root / 'index.db'), patch.object(indexer, 'SESSIONS_DIR', root / 'missing'):
                self.assertEqual(indexer.update_index()['coverage'], 'current')
                for bad in ('', 'not a date'):
                    for operation in (lambda: indexer.search('synthetic', before=bad),
                                      lambda: indexer.search('synthetic', after=bad),
                                      lambda: indexer.recent(before=bad), lambda: indexer.recent(after=bad)):
                        with self.assertRaises(ValueError):
                            operation()
                self.assertEqual(indexer._to_epoch_ms('123'), 123)
                self.assertEqual(indexer._to_epoch_ms('1970-01-01T00:00:01+00:00'), 1000)

    def test_reads_never_create_a_missing_or_incomplete_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'missing.db'
            with patch.object(indexer, 'DB_PATH', db), patch.object(indexer, 'rebuild_index', side_effect=AssertionError('automatic rebuild')):
                for operation in (lambda: indexer.search('fixture'), indexer.recent,
                                  lambda: indexer.read_conversation('fixture'),
                                  lambda: server.semantic_search('fixture')):
                    with self.assertRaisesRegex(RuntimeError, 'explicit'):
                        operation()
                    self.assertFalse(db.exists())
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute('CREATE TABLE conversations (folder_id TEXT)')
                for operation in (lambda: indexer.search('fixture'), indexer.recent,
                                  lambda: indexer.read_conversation('fixture'),
                                  lambda: server.semantic_search('fixture')):
                    with self.assertRaisesRegex(RuntimeError, 'explicit'):
                        operation()
                with closing(sqlite3.connect(db)) as conn:
                    names = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                self.assertEqual(names, [('conversations',)])

    def test_failed_parse_preserves_cache_and_append_preserves_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / 'sessions'
            log = sessions / 'project' / 'session' / 'session.v4.jsonl.zstd'
            log.parent.mkdir(parents=True)
            db = root / 'index.db'
            with patch.object(indexer, 'SESSIONS_DIR', sessions), patch.object(indexer, 'DB_PATH', db):
                initial = frame({'version': 4}) + frame(event('first message', 1))
                log.write_bytes(initial)
                self.assertEqual(indexer.update_index()['added'], 1)
                with closing(sqlite3.connect(db)) as conn, conn:
                    before = conn.execute('SELECT * FROM conversations').fetchall()
                    messages = conn.execute('SELECT * FROM messages').fetchall()
                    mid = messages[0][0]
                    conn.execute('CREATE TABLE embeddings (message_id INTEGER PRIMARY KEY, folder_id TEXT, embedding BLOB)')
                    conn.execute('INSERT INTO embeddings VALUES (?, ?, ?)', (mid, 'session', b'vector'))
                for invalid in (initial + b'\x28\xb5', initial + frame({'bad': 'event'}),
                                initial + frame({'type': 'user/message', 'data': {'source': None}})):
                    log.write_bytes(invalid)
                    failed = indexer.update_index()
                    self.assertEqual(failed['failed'], 1)
                    self.assertEqual(failed['coverage'], 'incomplete')
                    self.assertTrue(failed['failures'])
                    with closing(sqlite3.connect(db)) as conn:
                        self.assertEqual(conn.execute('SELECT * FROM conversations').fetchall(), before)
                        self.assertEqual(conn.execute('SELECT * FROM messages').fetchall(), messages)
                        self.assertEqual(conn.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'first'").fetchone()[0], 1)
                        self.assertEqual(conn.execute('SELECT embedding FROM embeddings WHERE message_id = ?', (mid,)).fetchone()[0], b'vector')
                log.write_bytes(initial + frame(event('second message', 2)))
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON messages BEGIN SELECT RAISE(ABORT, 'fixture'); END")
                self.assertEqual(indexer.update_index()['failed'], 1)
                with closing(sqlite3.connect(db)) as conn, conn:
                    self.assertEqual(conn.execute('SELECT * FROM conversations').fetchall(), before)
                    self.assertEqual(conn.execute('SELECT * FROM messages').fetchall(), messages)
                    self.assertEqual(conn.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'first'").fetchone()[0], 1)
                    conn.execute('DROP TRIGGER fail_insert')
                self.assertEqual(indexer.update_index()['updated'], 1)
                with closing(sqlite3.connect(db)) as conn:
                    self.assertEqual(conn.execute('SELECT id FROM messages WHERE msg_index = 0').fetchone()[0], mid)
                    self.assertEqual(conn.execute('SELECT count(*) FROM messages').fetchone()[0], 2)
                    self.assertEqual(conn.execute('SELECT embedding FROM embeddings WHERE message_id = ?', (mid,)).fetchone()[0], b'vector')

    def test_edited_and_deleted_messages_remove_only_their_embeddings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / 'sessions'
            log = sessions / 'project' / 'session' / 'session.v4.jsonl.zstd'
            log.parent.mkdir(parents=True)
            db = root / 'index.db'
            with patch.object(indexer, 'SESSIONS_DIR', sessions), patch.object(indexer, 'DB_PATH', db):
                header = frame({'version': 4})
                log.write_bytes(header + frame(event('first message', 1)) + frame(event('keep message', 2)))
                self.assertEqual(indexer.update_index()['added'], 1)
                with closing(sqlite3.connect(db)) as conn, conn:
                    ids = [row[0] for row in conn.execute('SELECT id FROM messages ORDER BY msg_index')]
                    conn.execute('CREATE TABLE embeddings (message_id INTEGER PRIMARY KEY, folder_id TEXT, embedding BLOB)')
                    conn.executemany('INSERT INTO embeddings VALUES (?, ?, ?)', [(mid, 'session', b'vector') for mid in ids])
                log.write_bytes(header + frame(event('edited message', 1)) + frame(event('keep message', 2)))
                self.assertEqual(indexer.update_index()['updated'], 1)
                with closing(sqlite3.connect(db)) as conn:
                    self.assertEqual(conn.execute('SELECT message_id FROM embeddings').fetchall(), [(ids[1],)])
                other = sessions / 'project' / 'other' / 'session.v4.jsonl.zstd'
                other.parent.mkdir(parents=True)
                other.write_bytes(header + frame(event('other message', 3)))
                indexer.update_index()
                log.unlink()
                self.assertEqual(indexer.update_index()['removed'], 1)
                with closing(sqlite3.connect(db)) as conn:
                    self.assertEqual(conn.execute('SELECT message_id FROM embeddings').fetchall(), [])

    def test_tool_descriptions_are_complete_and_maintenance_warns(self):
        tree = ast.parse(Path(__file__).with_name('server.py').read_text())
        tools = {node.name: ast.get_docstring(node) for node in tree.body if isinstance(node, ast.FunctionDef) and node.decorator_list}
        self.assertEqual(len(tools), 7)
        for name, description in tools.items():
            self.assertLessEqual(len(description), 70, name)
        for name in ('rebuild_index', 'update_index', 'update_embeddings'):
            for warning in ('Explicit request only', 'long write', 'external terminal only'):
                self.assertIn(warning, tools[name])
        self.assertIn('download', tools['semantic_search'])

    def test_update_output_and_cli_exit_status(self):
        base = {'added': 2, 'updated': 3, 'removed': 1, 'unchanged': 4, 'failures': []}
        cases = [
            ({**base, 'failed': 0, 'coverage': 'incomplete'}, 'Index update incomplete.', 1),
            ({**base, 'failed': 1, 'coverage': 'current'}, 'Index update incomplete.', 1),
            ({**base, 'failed': 1, 'coverage': 'incomplete'}, 'Index update incomplete.', 1),
            ({**base, 'failed': 0, 'coverage': 'current'}, 'Index updated.', 0),
        ]
        for stats, wording, status in cases:
            with self.subTest(stats=stats), patch.object(indexer, 'update_index', return_value=stats):
                if status:
                    with self.assertRaises(RuntimeError) as error:
                        server.update_index()
                    output = str(error.exception)
                else:
                    output = server.update_index()
                self.assertTrue(output.startswith(wording), output)
                self.assertIn(f"failed: {stats['failed']}, coverage: {stats['coverage']}", output)
                if status:
                    self.assertNotIn('Index updated.', output)
                script = ("import indexer, json, sys; "
                          f"indexer.update_index = lambda: json.loads({json.dumps(json.dumps(stats))}); "
                          "sys.argv = ['indexer.py', 'update-index']; sys.exit(indexer.main())")
                env = {**os.environ, 'CHAT_SEARCH_CODEX_ENABLED': '0', 'DSH_CHAT_INDEX_DB': '/nonexistent/synthetic-index.db',
                       'DSH_SESSIONS_DIR': '/nonexistent/synthetic-sessions', 'PYTHONDONTWRITEBYTECODE': '1'}
                result = subprocess.run([sys.executable, '-c', script], text=True, capture_output=True, env=env)
                self.assertEqual(result.returncode, status, result.stderr)
                lines = result.stdout.splitlines()
                self.assertTrue(lines[0].startswith(wording), result.stdout)
                self.assertIn(f"failed: {stats['failed']}, coverage: {stats['coverage']}", lines[0])
                self.assertEqual(json.loads(lines[1]), stats)
                if status:
                    self.assertNotIn('Index updated.', result.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / 'sessions' / 'project' / 'session' / 'session.v4.jsonl.zstd'
            log.parent.mkdir(parents=True)
            log.write_bytes(b'invalid synthetic frame')
            env = {**os.environ, 'CHAT_SEARCH_CODEX_ENABLED': '0', 'DSH_CHAT_INDEX_DB': str(root / 'index.db'),
                   'DSH_SESSIONS_DIR': str(root / 'sessions'), 'PYTHONDONTWRITEBYTECODE': '1'}
            result = subprocess.run([sys.executable, 'indexer.py', 'update-index'], text=True, capture_output=True, env=env)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertTrue(result.stdout.startswith('Index update incomplete.'), result.stdout)
            self.assertEqual(json.loads(result.stdout.splitlines()[1])['failed'], 1)
            env['DSH_SESSIONS_DIR'] = str(root / 'empty')
            env['DSH_CHAT_INDEX_DB'] = str(root / 'empty.db')
            result = subprocess.run([sys.executable, 'indexer.py', 'update-index'], text=True, capture_output=True, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(result.stdout.startswith('Index updated.'), result.stdout)
            self.assertEqual(json.loads(result.stdout.splitlines()[1])['coverage'], 'current')

    def test_rebuild_embeddings_preserves_vectors_when_index_incomplete(self):
        with closing(sqlite3.connect(':memory:')) as conn:
            conn.execute('CREATE TABLE embeddings (message_id INTEGER, folder_id TEXT, embedding BLOB)')
            conn.execute("INSERT INTO embeddings VALUES (1, 'synthetic', X'00')")
            conn.execute('CREATE TABLE index_state (singleton INTEGER, generation INTEGER, build_complete INTEGER)')
            conn.execute('INSERT INTO index_state VALUES (1, 1, 0)')
            conn.commit()
            with patch.object(server.embedder, 'index_backend', return_value='openai'):
                with self.assertRaisesRegex(server.embedder.EmbeddingAPIError, 'incomplete'):
                    server.embedder.rebuild_embeddings(conn)
            self.assertEqual(conn.execute('SELECT * FROM embeddings').fetchall(), [(1, 'synthetic', b'\x00')])


if __name__ == '__main__':
    unittest.main()
