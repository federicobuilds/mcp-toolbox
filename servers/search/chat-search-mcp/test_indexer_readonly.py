import builtins
import os
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

import indexer


class ReadOnlyIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="chat-search-test-")
        self.addCleanup(self.temp_dir.cleanup)
        self.directory = Path(self.temp_dir.name)
        self.db_path = self.directory / "fixture #?.db"
        conn = sqlite3.connect(self.db_path)
        try:
            conn.executescript("""
                CREATE TABLE conversations (
                    folder_id TEXT PRIMARY KEY, first_user_message TEXT,
                    message_count INTEGER, last_updated TEXT, file_mtime REAL
                );
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY, folder_id TEXT, msg_index INTEGER,
                    role TEXT, say_type TEXT, timestamp TEXT, message_text TEXT
                );
                CREATE VIRTUAL TABLE messages_fts USING fts5(
                    message_text, content='messages', content_rowid='id',
                    tokenize='porter unicode61'
                );
                INSERT INTO conversations VALUES ('fixture', 'Synthetic topic', 1, '1234', 1);
                INSERT INTO messages VALUES (1, 'fixture', 0, 'user', 'text', '1234', 'Synthetic searchable message');
                INSERT INTO messages_fts(rowid, message_text)
                    SELECT id, message_text FROM messages;
            """)
        finally:
            conn.close()

    @contextmanager
    def read_guard(self, path):
        original_connect = sqlite3.connect
        denied = []

        def connect(database, *args, **kwargs):
            self.assertEqual(database, path.resolve().as_uri() + "?mode=ro")
            self.assertEqual(args, ())
            self.assertEqual(kwargs, {"uri": True})
            conn = original_connect(database, *args, **kwargs)
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                conn.execute("CREATE TABLE prohibited (id INTEGER)")

            def authorize(action, arg1, arg2, database_name, trigger):
                if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
                              sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_PRAGMA and arg1 == "table_info" and arg2 == "messages":
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_PRAGMA and arg1 == "data_version" and arg2 is None:
                    return sqlite3.SQLITE_OK
                denied.append((action, arg1, arg2))
                return sqlite3.SQLITE_DENY

            conn.set_authorizer(authorize)
            return conn

        with ExitStack() as stack:
            stack.enter_context(patch.object(indexer, "DB_PATH", path))
            stack.enter_context(patch.object(indexer, "ensure_index", side_effect=AssertionError("maintenance called")))
            stack.enter_context(patch.object(indexer, "_get_db", side_effect=AssertionError("writer called")))
            stack.enter_context(patch.object(indexer, "_kilo_db_conn", side_effect=AssertionError("production source called")))
            stack.enter_context(patch.object(sqlite3, "connect", side_effect=connect))
            stack.enter_context(patch.object(Path, "mkdir", side_effect=AssertionError("directory creation called")))
            stack.enter_context(patch.object(Path, "open", side_effect=AssertionError("file open called")))
            stack.enter_context(patch.object(os, "mkdir", side_effect=AssertionError("directory creation called")))
            stack.enter_context(patch.object(os, "open", side_effect=AssertionError("file open called")))
            stack.enter_context(patch.object(builtins, "open", side_effect=AssertionError("file open called")))
            try:
                yield
            finally:
                self.assertEqual(denied, [])

    def check_unchanged(self, operation):
        before = self.db_path.read_bytes()
        names = sorted(path.name for path in self.directory.iterdir())
        with self.read_guard(self.db_path):
            result = operation()
        self.assertEqual(self.db_path.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.directory.iterdir()), names)
        return result

    def test_search_denies_writes_and_only_reads_fixture(self):
        result = self.check_unchanged(lambda: indexer.search("synthetic"))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["folder_id"], "fixture")
        self.assertIn("Synthetic", result[0]["excerpt"])

    def test_recent_denies_writes_and_only_reads_fixture(self):
        result = self.check_unchanged(indexer.recent)
        self.assertEqual(result, [{"folder_id": "fixture", "summary": "Synthetic topic",
                                   "message_count": 1, "updated_at": "1234"}])

    def test_read_conversation_denies_writes_and_only_reads_fixture(self):
        result = self.check_unchanged(lambda: indexer.read_conversation("fixture"))
        self.assertEqual(result["folder_id"], "fixture")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["messages"][0]["text"], "Synthetic searchable message")

    def test_missing_database_is_not_created(self):
        missing = self.directory / "missing" / "index.db"
        for operation in (lambda: indexer.search("synthetic"), indexer.recent,
                          lambda: indexer.read_conversation("fixture")):
            with self.subTest(operation=operation), self.read_guard(missing):
                with self.assertRaises(sqlite3.OperationalError):
                    operation()
            self.assertFalse(missing.parent.exists())

    def test_missing_or_old_schema_is_not_rebuilt(self):
        for name, schema in (
            ("missing-table.db", "CREATE TABLE messages (say_type TEXT)"),
            ("old-schema.db", "CREATE TABLE conversations (folder_id TEXT); CREATE TABLE messages (id INTEGER)"),
        ):
            path = self.directory / name
            conn = sqlite3.connect(path)
            try:
                conn.executescript(schema)
            finally:
                conn.close()
            before = path.read_bytes()
            for operation in (lambda: indexer.search("synthetic"), indexer.recent,
                              lambda: indexer.read_conversation("fixture")):
                with self.subTest(schema=name, operation=operation), self.read_guard(path):
                    with self.assertRaisesRegex(RuntimeError, "missing or outdated"):
                        operation()
                self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
