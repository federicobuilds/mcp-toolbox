"""Contract tests for the OpenAI-compatible embedding backend, against a local mock server.

Run: .venv/bin/python -m unittest test_embedder_api -v
No cloud, no Ollama, no real database (synthetic SQLite :memory: fixtures only).
"""

import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

import build_embeddings as be
import embedder
import indexer

DIM = 4


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, body))
        status, payload = self.server.respond(body)
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.server.requests.append((self.path, None))
        raw = json.dumps(getattr(self.server, "tags", {})).encode()
        self.send_response(200 if self.path == "/api/tags" else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def _vector(text: str) -> list[float]:
    # Deterministic, un-normalized vector so ordering and normalization are observable.
    return [float(len(text) + 1), 1.0, 2.0, 3.0]


def _ok(body):
    data = [{"object": "embedding", "index": i, "embedding": _vector(t)} for i, t in enumerate(body["input"])]
    # Reverse the list: clients must order by index, not by position.
    return 200, {"object": "list", "model": body["model"], "data": list(reversed(data))}


class _MockServerCase(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.requests = []
        self.server.respond = _ok
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.saved = {name: getattr(embedder, name) for name in (
            "EMBED_BACKEND", "EMBED_API_BASE_URL", "EMBED_API_MODEL", "EMBEDDING_DIM",
            "EMBED_API_BATCH_SIZE", "EMBED_API_TIMEOUT")}
        embedder.EMBED_BACKEND = "openai"
        embedder.EMBED_API_BASE_URL = f"http://127.0.0.1:{self.server.server_port}/v1"
        embedder.EMBED_API_MODEL = "test-model:1"
        embedder.EMBEDDING_DIM = DIM
        embedder.EMBED_API_BATCH_SIZE = 3
        embedder.EMBED_API_TIMEOUT = 5

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for name, value in self.saved.items():
            setattr(embedder, name, value)


class EmbedderAPITest(_MockServerCase):
    def test_batches_keep_input_order_and_normalize(self):
        texts = ["a", "bb", "ccc", "dddd", "eeeee", ""]
        out = embedder.encode(texts)
        self.assertEqual(out.shape, (6, DIM))
        self.assertEqual(out.dtype, np.float32)
        np.testing.assert_allclose(np.linalg.norm(out, axis=1), 1.0, rtol=1e-6)
        for row, text in zip(out, texts):
            expected = np.array(_vector(text)) / np.linalg.norm(_vector(text))
            np.testing.assert_allclose(row, expected, rtol=1e-6)
        self.assertEqual([len(body["input"]) for _, body in self.server.requests], [3, 3])
        self.assertEqual({path for path, _ in self.server.requests}, {"/v1/embeddings"})

    def test_model_override_is_sent(self):
        embedder.EMBED_API_MODEL = "other-model:2"
        embedder.encode_single("x")
        self.assertEqual(self.server.requests[0][1]["model"], "other-model:2")

    def test_blob_roundtrip_unchanged(self):
        vec = embedder.encode_single("hello")
        blob = embedder._vec_to_blob(vec)
        self.assertEqual(len(blob), DIM * 4)
        np.testing.assert_array_equal(embedder._blob_to_vec(blob), vec)

    def test_empty_input_makes_no_request(self):
        self.assertEqual(embedder.encode([]).shape, (0, DIM))
        self.assertEqual(self.server.requests, [])

    def _assert_rejected(self, respond):
        self.server.respond = respond
        with self.assertRaises(embedder.EmbeddingAPIError):
            embedder.encode(["a", "b"])

    def test_wrong_count_rejected(self):
        self._assert_rejected(lambda b: (200, {"data": [{"index": 0, "embedding": _vector("a")}]}))

    def test_wrong_dimension_rejected(self):
        self._assert_rejected(lambda b: (200, {"data": [
            {"index": i, "embedding": [1.0, 2.0]} for i in range(len(b["input"]))]}))

    def test_duplicate_index_rejected(self):
        self._assert_rejected(lambda b: (200, {"data": [
            {"index": 0, "embedding": _vector("a")} for _ in b["input"]]}))

    def test_non_finite_rejected(self):
        self._assert_rejected(lambda b: (200, {"data": [
            {"index": i, "embedding": [float("nan"), 1.0, 1.0, 1.0]} for i in range(len(b["input"]))]}))

    def test_zero_norm_rejected(self):
        self._assert_rejected(lambda b: (200, {"data": [
            {"index": i, "embedding": [0.0] * DIM} for i in range(len(b["input"]))]}))

    def test_http_error_rejected(self):
        self._assert_rejected(lambda b: (500, {"error": "boom"}))

    def test_connection_refused_rejected(self):
        port = self.server.server_port
        self.server.shutdown()
        self.server.server_close()
        embedder.EMBED_API_BASE_URL = f"http://127.0.0.1:{port}/v1"
        with self.assertRaises(embedder.EmbeddingAPIError):
            embedder.encode(["a"])
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def test_unknown_backend_rejected(self):
        embedder.EMBED_BACKEND = "typo"
        with self.assertRaises(embedder.EmbeddingAPIError):
            embedder.encode(["a"])


def _unit(text: str) -> np.ndarray:
    vec = np.array(_vector(text), dtype=np.float32)
    return vec / np.linalg.norm(vec)


class _FakeLocalModel:
    """Stands in for sentence-transformers; returns NaN rows when told to, like batched MPS."""

    def __init__(self, nan=False):
        self.nan = nan

    def encode(self, texts, **kwargs):
        out = np.stack([_unit(t) for t in texts])
        if self.nan:
            out[:] = np.nan
        return out


class IndexProfileGuardTest(_MockServerCase):
    """Profile and stored-vector guards on a synthetic in-memory index; no real DB is opened."""

    def setUp(self):
        super().setUp()
        self.saved.update({"EMBED_INDEX_PROFILE": embedder.EMBED_INDEX_PROFILE, "_model": embedder._model})
        self.tmp = tempfile.TemporaryDirectory()
        self.profile = Path(self.tmp.name) / "index.embeddings-profile.json"
        embedder.EMBED_INDEX_PROFILE = str(self.profile)
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript("""
            CREATE TABLE conversations (folder_id TEXT PRIMARY KEY, first_user_message TEXT, message_count INTEGER);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, folder_id TEXT, role TEXT, message_text TEXT);
        """)
        self.conn.executemany("INSERT INTO conversations VALUES (?, ?, ?)", [("f1", "one", 1), ("f2", "two", 1)])
        self.conn.executemany("INSERT INTO messages VALUES (?, ?, 'user', ?)", [(1, "f1", "a"), (2, "f2", "bbbbbb")])

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()
        super().tearDown()

    def _store(self, vectors):
        embedder.ensure_embeddings_table(self.conn)
        for msg_id, vec in vectors.items():
            self.conn.execute("INSERT INTO embeddings VALUES (?, ?, ?)",
                              (msg_id, f"f{msg_id}", embedder._vec_to_blob(np.asarray(vec, dtype=np.float32))))

    def _write_profile(self, **changes):
        self.profile.write_text(json.dumps({**embedder.expected_index_profile(), **changes}))

    def _assert_refused_without_request(self, call=None):
        with self.assertRaises(embedder.EmbeddingAPIError) as ctx:
            (call or (lambda: embedder.semantic_search(self.conn, "a")))()
        self.assertEqual(self.server.requests, [])
        return str(ctx.exception)

    def test_valid_profile_searches(self):
        self._store({1: _unit("a"), 2: _unit("bbbbbb")})
        self._write_profile()
        results = embedder.semantic_search(self.conn, "a")
        self.assertEqual([r["folder_id"] for r in results], ["f1", "f2"])
        self.assertAlmostEqual(results[0]["similarity"], 1.0, places=4)
        self.assertEqual(len(self.server.requests), 1)

    def test_trailing_slash_base_url_matches(self):
        self._store({1: _unit("a")})
        self._write_profile()
        embedder.EMBED_API_BASE_URL += "/"
        self.assertEqual(len(embedder.semantic_search(self.conn, "a")), 1)

    def test_missing_profile_refused(self):
        self._store({1: _unit("a")})
        message = self._assert_refused_without_request()
        self.assertIn(embedder.REBUILD_REQUIRED, message)

    def test_malformed_profile_refused(self):
        self._store({1: _unit("a")})
        self.profile.write_text("{not json")
        self.assertIn(embedder.REBUILD_REQUIRED, self._assert_refused_without_request())

    def test_mismatched_model_refused(self):
        self._store({1: _unit("a")})
        self._write_profile(model="old-model:0")
        self.assertIn(embedder.REBUILD_REQUIRED, self._assert_refused_without_request())

    def test_future_same_dimension_model_replacement_refused(self):
        self._store({1: _unit("a")})
        self._write_profile()
        embedder.EMBED_API_MODEL = "replacement-model:9"
        self._assert_refused_without_request()

    def test_mismatched_dimension_refused(self):
        self._store({1: _unit("a")})
        self._write_profile(dimension=DIM + 1)
        self._assert_refused_without_request()

    def test_float_dimension_refused(self):
        self._store({1: _unit("a")})
        self._write_profile(dimension=float(DIM))
        self._assert_refused_without_request()

    def test_mismatched_base_url_refused(self):
        self._store({1: _unit("a")})
        self._write_profile(base_url="http://127.0.0.1:1/v1")
        self._assert_refused_without_request()

    def test_extra_profile_field_refused(self):
        self._store({1: _unit("a")})
        self._write_profile(extra=1)
        self._assert_refused_without_request()

    def test_default_profile_path_from_database_list(self):
        embedder.EMBED_INDEX_PROFILE = None

        class _Conn:
            def execute(self, sql):
                assert sql == "PRAGMA database_list"
                return [(0, "main", "/x/chat-index.db")]

        self.assertEqual(embedder.index_profile_path(_Conn()), Path("/x/chat-index.db.embeddings-profile.json"))

    def test_memory_database_without_override_refused(self):
        embedder.EMBED_INDEX_PROFILE = None
        self._store({1: _unit("a")})
        self._assert_refused_without_request()

    def test_nan_stored_vector_refused_before_api(self):
        self._store({1: _unit("a"), 2: [np.nan, 1.0, 1.0, 1.0]})
        self._write_profile()
        self.assertIn("1 of 2 vectors", self._assert_refused_without_request())

    def test_zero_norm_stored_vector_refused(self):
        self._store({1: _unit("a"), 2: [0.0] * DIM})
        self._write_profile()
        self._assert_refused_without_request()

    def test_wrong_size_stored_vector_refused(self):
        self._store({1: _unit("a"), 2: [1.0, 1.0]})
        self._write_profile()
        self._assert_refused_without_request()

    def test_local_backend_needs_no_profile(self):
        embedder.EMBED_BACKEND = "local"
        embedder._model = _FakeLocalModel()
        self._store({1: _unit("a"), 2: _unit("bbbbbb")})
        self.assertEqual(embedder.semantic_search(self.conn, "a")[0]["folder_id"], "f1")
        self.assertFalse(self.profile.exists())

    def test_local_backend_nan_stored_vector_refused(self):
        embedder.EMBED_BACKEND = "local"
        embedder._model = _FakeLocalModel()
        self._store({1: _unit("a"), 2: [np.nan] * DIM})
        with self.assertRaises(embedder.EmbeddingAPIError):
            embedder.semantic_search(self.conn, "a")

    def test_local_encode_nan_output_refused(self):
        embedder.EMBED_BACKEND = "local"
        embedder._model = _FakeLocalModel(nan=True)
        with self.assertRaises(embedder.EmbeddingAPIError):
            embedder.encode(["a", "b"])

    def test_build_refuses_to_extend_unprofiled_index(self):
        self._store({1: _unit("a")})
        self._assert_refused_without_request(lambda: embedder.build_embeddings(self.conn))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0], 1)

    def test_build_extends_profiled_index(self):
        self._store({1: _unit("a")})
        self._write_profile()
        self.assertEqual(embedder.build_embeddings(self.conn), 1)

    def test_build_on_empty_index_writes_no_profile(self):
        self.assertEqual(embedder.build_embeddings(self.conn), 2)
        self.assertFalse(self.profile.exists())
        with self.assertRaises(embedder.EmbeddingAPIError):
            embedder.semantic_search(self.conn, "a")


class BuildEmbeddingsCLITest(unittest.TestCase):
    """Mode dispatch only; the real index, embedder, and network are replaced by recorders."""

    def test_help_lists_modes_without_running_anything(self):
        out = io.StringIO()
        with mock.patch.object(indexer, "ensure_index", side_effect=AssertionError), \
                mock.patch.object(indexer, "_get_db", side_effect=AssertionError), \
                mock.patch.object(embedder, "build_embeddings", side_effect=AssertionError), \
                contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
            be.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        for mode in ("prepare", "regenerate", "validate", "promote", "rollback", "refresh"):
            self.assertIn(mode, out.getvalue())

    def test_no_arguments_keeps_ensure_index_then_incremental_build(self):
        calls = []
        conn = sqlite3.connect(":memory:")
        with mock.patch.object(indexer, "ensure_index", lambda: calls.append("ensure_index")), \
                mock.patch.object(indexer, "_get_db", lambda: calls.append("get_db") or conn), \
                mock.patch.object(embedder, "build_embeddings",
                                  lambda c, progress_callback=None: calls.append(("build", c is conn)) or 0), \
                contextlib.redirect_stdout(io.StringIO()):
            be.main([])
        self.assertEqual(calls, ["ensure_index", "get_db", ("build", True)])


def _file_sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


OLD = embedder._vec_to_blob(np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32))


class _ShadowCase(_MockServerCase):
    """Full shadow lifecycle on a temporary WAL index file; the real chat index is never opened."""

    def setUp(self):
        super().setUp()
        self.saved.update({"EMBED_INDEX_PROFILE": embedder.EMBED_INDEX_PROFILE, "BATCH_SIZE": embedder.BATCH_SIZE})
        embedder.EMBED_INDEX_PROFILE = None
        self.server.tags = {"models": [{"name": "test-model:1", "model": "test-model:1", "digest": "sha256:aaa"}]}
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.live = root / "live.db"
        self.shadow = root / "shadow.db"
        self.sidecar = Path(str(self.live) + ".embeddings-profile.json")
        conn = sqlite3.connect(self.live)
        conn.execute("PRAGMA journal_mode=WAL")
        indexer._ensure_tables(conn)
        conn.executemany("INSERT INTO conversations VALUES (?, ?, ?, ?, ?)",
                         [("f1", "one", 2, "1", 100.0), ("ses_2", "two", 3, "2", 200.0)])
        conn.executemany("INSERT INTO messages (folder_id, msg_index, role, say_type, timestamp, message_text) "
                         "VALUES (?, ?, ?, 'text', NULL, ?)",
                         [("f1", 0, "user", "a"), ("f1", 1, "assistant", "bbbbbb"), ("ses_2", 0, "tool", "tool out"),
                          ("ses_2", 1, "user", "ccc"), ("ses_2", 2, "assistant", "dddddddd")])
        embedder.ensure_embeddings_table(conn)
        conn.executemany("INSERT INTO embeddings VALUES (?, ?, ?)",
                         [(1, "f1", OLD), (2, "f1", OLD), (4, "ses_2", OLD), (5, "ses_2", OLD)])
        conn.commit()
        conn.close()
        self.sidecar.write_text(json.dumps({**embedder.expected_index_profile(), "model": "old-model:0"}))
        self.sidecar.chmod(0o644)
        self.original = self._live_state()

    def tearDown(self):
        self.tmp.cleanup()
        super().tearDown()

    def _live_state(self):
        conn = sqlite3.connect(be._uri(self.live, "ro"), uri=True)
        try:
            return be.source_fingerprint(conn), be.embeddings_digest(conn), _file_sha(self.sidecar)
        finally:
            conn.close()

    def _shadow_rows(self):
        conn = sqlite3.connect(self.shadow)
        try:
            return dict(conn.execute("SELECT message_id, embedding FROM embeddings").fetchall())
        finally:
            conn.close()

    def _shadow_sql(self, sql, params=()):
        conn = sqlite3.connect(self.shadow)
        conn.execute(sql, params)
        conn.commit()
        conn.close()

    def _posted_inputs(self):
        return [t for path, body in self.server.requests if body for t in body["input"]]

    def _validated(self):
        be.prepare(self.shadow, self.live)
        be.regenerate(self.shadow)
        return be.validate(self.shadow)


class ShadowRegenerationTest(_ShadowCase):
    def test_full_cycle_promotes_embeddings_only_and_rolls_back_exactly(self):
        live_file = _file_sha(self.live)
        manifest = be.prepare(self.shadow, self.live)
        self.assertEqual(manifest["source"]["messages"], 5)
        self.assertEqual(_file_sha(self.live), live_file)  # prepare never writes the live index
        self.assertEqual(self.shadow.stat().st_mode & 0o777, 0o600)
        self.assertEqual(be.manifest_path(self.shadow).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.server.requests, [])

        manifest = be.regenerate(self.shadow)
        self.assertEqual(manifest["generation"], {"profile": embedder.expected_index_profile(), "model_digest": "sha256:aaa"})
        self.assertEqual(sorted(self._posted_inputs()), ["a", "bbbbbb", "ccc", "dddddddd"])
        self.assertEqual([p for p, body in self.server.requests if body is None], ["/api/tags", "/api/tags"])
        self.assertNotIn(OLD, self._shadow_rows().values())
        self.assertEqual(_file_sha(self.live), live_file)

        receipt = be.validate(self.shadow)["validation"]
        self.assertEqual(receipt["embeddings"], 4)

        be.DANGEROUS_promote(self.shadow)
        source, digest, sidecar = self._live_state()
        self.assertEqual(source, self.original[0])  # messages, conversations, FTS untouched
        self.assertEqual(digest, receipt["embeddings_sha256"])
        self.assertEqual(json.loads(self.sidecar.read_text()), embedder.expected_index_profile())
        conn = sqlite3.connect(self.live)
        self.assertEqual(embedder.semantic_search(conn, "ccc")[0]["folder_id"], "ses_2")
        self.assertEqual(conn.execute("SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'ccc'").fetchall(), [(4,)])
        conn.close()
        self.assertTrue(Path(str(self.shadow) + ".pre-promotion.db").exists())

        self.assertEqual(be.DANGEROUS_rollback(self.shadow)["state"], "rolled_back")
        self.assertEqual(self._live_state(), self.original)
        self.assertEqual(self.sidecar.stat().st_mode & 0o777, 0o644)

    def test_rollback_without_prior_embeddings_table_drops_it(self):
        conn = sqlite3.connect(self.live)
        conn.execute("DROP TABLE embeddings")
        conn.commit()
        conn.close()
        self.sidecar.unlink()
        original = self._live_state()
        self._validated()
        be.DANGEROUS_promote(self.shadow)
        self.assertTrue(self.sidecar.exists())
        be.DANGEROUS_rollback(self.shadow)
        self.assertEqual(self._live_state(), original)
        self.assertFalse(self.sidecar.exists())
        conn = sqlite3.connect(self.live)
        self.assertFalse(be._has_embeddings_table(conn))
        conn.close()

    def test_interrupted_regenerate_clears_once_and_resumes_missing_only(self):
        embedder.BATCH_SIZE = 1
        be.prepare(self.shadow, self.live)
        self.server.respond = lambda body: _ok(body) if len(self._posted_inputs()) <= 1 else (500, {"error": "down"})
        with self.assertRaises(embedder.EmbeddingAPIError):
            be.regenerate(self.shadow)
        first = self._shadow_rows()
        self.assertEqual(list(first), [1])  # old vectors cleared, only this generation's one
        self.assertTrue(json.loads(be.manifest_path(self.shadow).read_text())["cleared"])

        self.server.respond = _ok
        self.server.requests.clear()
        be.regenerate(self.shadow)
        self.assertEqual(self._posted_inputs(), ["bbbbbb", "ccc", "dddddddd"])
        rows = self._shadow_rows()
        self.assertEqual(sorted(rows), [1, 2, 4, 5])
        self.assertEqual(rows[1], first[1])

    def test_resume_refuses_changed_digest_or_model(self):
        embedder.BATCH_SIZE = 1
        be.prepare(self.shadow, self.live)
        self.server.respond = lambda body: _ok(body) if len(self._posted_inputs()) <= 1 else (500, {"error": "down"})
        with self.assertRaises(embedder.EmbeddingAPIError):
            be.regenerate(self.shadow)
        self.server.respond = _ok
        self.server.tags["models"][0]["digest"] = "sha256:bbb"
        self.server.requests.clear()
        with self.assertRaises(be.ShadowError):
            be.regenerate(self.shadow)
        self.server.tags["models"][0]["digest"] = "sha256:aaa"
        embedder.EMBED_API_MODEL = "test-model:2"
        self.server.tags["models"].append({"name": "test-model:2", "digest": "sha256:aaa"})
        with self.assertRaises(be.ShadowError):
            be.regenerate(self.shadow)
        self.assertEqual(self._posted_inputs(), [])
        self.assertEqual(list(self._shadow_rows()), [1])

    def test_digest_changed_during_regenerate_is_not_completed(self):
        be.prepare(self.shadow, self.live)

        def respond(body):
            self.server.tags["models"][0]["digest"] = "sha256:bbb"
            return _ok(body)
        self.server.respond = respond
        with self.assertRaises(be.ShadowError):
            be.regenerate(self.shadow)
        self.assertEqual(json.loads(be.manifest_path(self.shadow).read_text())["state"], "regenerating")

    def test_regenerate_refuses_missing_digest_and_local_backend(self):
        be.prepare(self.shadow, self.live)
        self.server.tags = {"models": [{"name": "other:1", "digest": "sha256:aaa"}]}
        with self.assertRaises(be.ShadowError):
            be.regenerate(self.shadow)
        embedder.EMBED_BACKEND = "local"
        with self.assertRaises(be.ShadowError):
            be.regenerate(self.shadow)
        self.assertEqual(self._posted_inputs(), [])

    def test_validate_rejects_bad_vectors_and_linkage(self):
        be.prepare(self.shadow, self.live)
        be.regenerate(self.shadow)
        good = self._shadow_rows()
        tampers = [
            ("UPDATE embeddings SET embedding = ? WHERE message_id = 1",
             (embedder._vec_to_blob(np.array([np.nan, 1, 1, 1], dtype=np.float32)),)),
            ("UPDATE embeddings SET embedding = ? WHERE message_id = 1",
             (embedder._vec_to_blob(np.array([2, 0, 0, 0], dtype=np.float32)),)),
            ("UPDATE embeddings SET embedding = ? WHERE message_id = 1", (b"\0" * 8,)),
            ("INSERT INTO embeddings VALUES (3, 'ses_2', ?)", (good[1],)),
            ("INSERT INTO embeddings VALUES (99, 'f1', ?)", (good[1],)),
            ("UPDATE embeddings SET folder_id = 'ses_2' WHERE message_id = 1", ()),
            ("DELETE FROM embeddings WHERE message_id = 5", ()),
            ("UPDATE messages SET message_text = 'changed' WHERE id = 3", ()),
            ("UPDATE conversations SET file_mtime = 1.0 WHERE folder_id = 'f1'", ()),
        ]
        for sql, params in tampers:
            with self.subTest(sql=sql):
                backup = self.shadow.read_bytes()
                self._shadow_sql(sql, params)
                with self.assertRaises(be.ShadowError):
                    be.validate(self.shadow)
                self.shadow.write_bytes(backup)
        self.assertEqual(be.validate(self.shadow)["state"], "validated")

    def test_out_of_sequence_steps_refused(self):
        with self.assertRaises(be.ShadowError):
            be.regenerate(self.shadow)
        be.prepare(self.shadow, self.live)
        with self.assertRaises(be.ShadowError):
            be.prepare(self.shadow, self.live)
        for step in (be.validate, be.DANGEROUS_promote, be.DANGEROUS_rollback):
            with self.assertRaises(be.ShadowError):
                step(self.shadow)
        self.assertEqual(self._live_state(), self.original)

    def test_prepare_refuses_live_as_shadow(self):
        with self.assertRaises(be.ShadowError):
            be.prepare(self.live, self.live)
        self.assertEqual(self._live_state(), self.original)

    def _assert_promotion_refused(self):
        with self.assertRaises(be.ShadowError):
            be.DANGEROUS_promote(self.shadow)

    def test_promote_refuses_live_source_drift(self):
        self._validated()
        conn = sqlite3.connect(self.live)
        conn.execute("UPDATE conversations SET file_mtime = 201.0 WHERE folder_id = 'ses_2'")
        conn.commit()
        conn.close()
        drifted = self._live_state()
        self._assert_promotion_refused()
        self.assertEqual(self._live_state(), drifted)

    def test_promote_refuses_changed_model_digest(self):
        self._validated()
        self.server.tags["models"][0]["digest"] = "sha256:bbb"
        self._assert_promotion_refused()
        self.assertEqual(self._live_state(), self.original)

    def test_promote_refuses_shadow_changed_after_validation(self):
        self._validated()
        self._shadow_sql("UPDATE embeddings SET embedding = ? WHERE message_id = 1",
                         (embedder._vec_to_blob(_unit("zzzz")),))
        self._assert_promotion_refused()
        self.assertEqual(self._live_state(), self.original)
        be.DANGEROUS_rollback(self.shadow)  # the aborted attempt rolls back to the same state
        self.assertEqual(self._live_state(), self.original)

    def test_rollback_refuses_after_later_live_changes(self):
        self._validated()
        be.DANGEROUS_promote(self.shadow)
        conn = sqlite3.connect(self.live)
        conn.execute("DELETE FROM embeddings WHERE message_id = 5")
        conn.commit()
        conn.close()
        changed = self._live_state()
        with self.assertRaises(be.ShadowError):
            be.DANGEROUS_rollback(self.shadow)
        self.assertEqual(self._live_state(), changed)

    def test_rollback_refuses_corrupt_backup_sidecar_before_any_commit(self):
        self._validated()
        be.DANGEROUS_promote(self.shadow)
        promoted = self._live_state()
        Path(str(self.shadow) + ".pre-promotion-profile.json").write_text('{"corrupt": true}')
        with self.assertRaises(be.ShadowError):
            be.DANGEROUS_rollback(self.shadow)
        self.assertEqual(self._live_state(), promoted)  # new vectors and new sidecar kept together
        conn = sqlite3.connect(self.live)
        self.assertNotIn(OLD, [r[0] for r in conn.execute("SELECT embedding FROM embeddings")])
        conn.close()
        self.assertEqual(json.loads(be.manifest_path(self.shadow).read_text())["state"], "promoted")

    def test_rollback_refuses_corrupt_recorded_sidecar_mode(self):
        self._validated()
        be.DANGEROUS_promote(self.shadow)
        promoted = self._live_state()
        manifest = json.loads(be.manifest_path(self.shadow).read_text())
        manifest["promotion"]["sidecar"]["mode"] = "rw"
        be._save_manifest(self.shadow, manifest)
        with self.assertRaises(be.ShadowError):
            be.DANGEROUS_rollback(self.shadow)
        self.assertEqual(self._live_state(), promoted)

    def test_rollback_sidecar_write_failure_fails_closed_then_reruns(self):
        self._validated()
        be.DANGEROUS_promote(self.shadow)
        with mock.patch.object(be, "_write_private", side_effect=OSError("disk full")), \
                self.assertRaises(be.ShadowError):
            be.DANGEROUS_rollback(self.shadow)
        self.assertEqual(self._live_state()[1], self.original[1])  # old vectors restored
        self.assertFalse(self.sidecar.exists())  # ...but no profile declares them
        self.server.requests.clear()
        conn = sqlite3.connect(self.live)
        with self.assertRaises(embedder.EmbeddingAPIError):
            embedder.semantic_search(conn, "a")
        conn.close()
        self.assertEqual(self.server.requests, [])
        be.DANGEROUS_rollback(self.shadow)
        self.assertEqual(self._live_state(), self.original)

    def test_cli_reports_refusal_with_exit_1(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            be.main(["validate", "--shadow", str(self.shadow)])
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("validate refused", err.getvalue())


class _RefreshCase(_ShadowCase):
    """refresh on temporary files only; the live fixture is changed the way the indexer changes it."""

    def _live_sql(self, *statements):
        conn = sqlite3.connect(self.live)
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
        conn.close()

    def _append_live(self):
        self._live_sql(
            ("INSERT INTO conversations VALUES ('ses_3', 'three', 3, '3', 300.0)", ()),
            *[("INSERT INTO messages (folder_id, msg_index, role, say_type, timestamp, message_text) "
               "VALUES ('ses_3', ?, ?, 'text', NULL, ?)", params)
              for params in [(0, "user", "eeeee"), (1, "tool", "tool two"), (2, "assistant", "ffff")]])

    def _refresh_guarded(self):
        with mock.patch.object(be, "DANGEROUS_promote", side_effect=AssertionError), \
                mock.patch.object(indexer, "ensure_index", side_effect=AssertionError), \
                mock.patch.object(indexer, "rebuild_index", side_effect=AssertionError), \
                mock.patch.object(indexer, "update_index", side_effect=AssertionError):
            return be.refresh(self.shadow)

    def _assert_matches_live(self, manifest, live_file):
        self.assertEqual(manifest["state"], "regenerated")
        self.assertEqual(_file_sha(self.live), live_file)  # no live writes
        live_source = self._live_state()[0]
        conn = sqlite3.connect(be._uri(self.shadow, "ro"), uri=True)
        self.assertEqual(be.source_fingerprint(conn), live_source)  # rows, FTS tables, schema, sequence
        conn.close()
        self.assertEqual(manifest["source"], live_source)

    def _assert_refused_unchanged(self, mutate):
        self._validated()
        mutate()
        manifest = be.manifest_path(self.shadow).read_bytes()
        shadow = self.shadow.read_bytes()
        live_file = _file_sha(self.live)
        self.server.requests.clear()
        with self.assertRaises(be.ShadowError):
            self._refresh_guarded()
        self.assertEqual(be.manifest_path(self.shadow).read_bytes(), manifest)
        self.assertEqual(self.shadow.read_bytes(), shadow)
        self.assertEqual(_file_sha(self.live), live_file)
        self.assertEqual(self._posted_inputs(), [])


class RefreshShadowTest(_RefreshCase):
    def test_refresh_appends_new_rows_and_embeds_only_new_eligible(self):
        before = self._validated()
        old_rows = self._shadow_rows()
        self._append_live()
        live_file = _file_sha(self.live)
        self.server.requests.clear()

        manifest = self._refresh_guarded()

        self.assertEqual(manifest["state"], "regenerated")
        self.assertEqual(manifest["embedded_last_run"], 2)
        self.assertEqual(sorted(self._posted_inputs()), ["eeeee", "ffff"])
        rows = self._shadow_rows()
        self.assertEqual(sorted(rows), [1, 2, 4, 5, 6, 8])
        self.assertEqual({k: rows[k] for k in old_rows}, old_rows)  # pre-existing vectors byte-identical
        self.assertEqual(_file_sha(self.live), live_file)  # no live writes
        live_source = self._live_state()[0]
        conn = sqlite3.connect(be._uri(self.shadow, "ro"), uri=True)
        self.assertEqual(be.source_fingerprint(conn), live_source)
        self.assertEqual(conn.execute("SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'eeeee'").fetchall(), [(6,)])
        conn.close()
        self.assertEqual(manifest["source"], live_source)
        self.assertEqual(manifest["source"]["messages"], 8)
        unchanged = {"version", "live", "shadow", "generation", "cleared", "validation"}
        self.assertEqual({k: manifest[k] for k in unchanged}, {k: before[k] for k in unchanged})

        receipt = be.validate(self.shadow)["validation"]
        self.assertEqual(receipt["embeddings"], 6)
        be.DANGEROUS_promote(self.shadow)
        self.assertEqual(self._live_state()[1], receipt["embeddings_sha256"])

    def test_changed_message_text_refused(self):
        self._assert_refused_unchanged(lambda: (self._append_live(), self._live_sql(
            ("UPDATE messages SET message_text = 'edited' WHERE id = 2", ()))))

    def test_changed_message_folder_refused(self):
        self._assert_refused_unchanged(lambda: self._live_sql(
            ("UPDATE messages SET folder_id = 'ses_2' WHERE id = 1", ())))

    def test_changed_profile_refused(self):
        def mutate():
            self._append_live()
            embedder.EMBED_API_MODEL = "test-model:2"
            self.server.tags["models"].append({"name": "test-model:2", "digest": "sha256:aaa"})
        self._assert_refused_unchanged(mutate)

    def test_changed_digest_refused(self):
        def mutate():
            self._append_live()
            self.server.tags["models"][0]["digest"] = "sha256:bbb"
        self._assert_refused_unchanged(mutate)

    def test_sequence_divergence_refused_with_no_shadow_change(self):
        self._assert_refused_unchanged(lambda: (self._append_live(), self._live_sql(
            ("UPDATE sqlite_sequence SET seq = 100 WHERE name = 'messages'", ()))))

    def test_fts_layout_divergence_copied_verbatim(self):
        self._validated()
        self._append_live()
        self._live_sql(("INSERT INTO messages_fts(messages_fts) VALUES ('optimize')", ()))
        live_file = _file_sha(self.live)
        manifest = self._refresh_guarded()
        self._assert_matches_live(manifest, live_file)
        conn = sqlite3.connect(self.shadow)
        self.assertEqual(conn.execute("SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'ffff'").fetchall(), [(8,)])
        conn.execute("INSERT INTO messages_fts(messages_fts) VALUES ('integrity-check')")
        conn.close()
        self.assertEqual(be.validate(self.shadow)["state"], "validated")

    def test_shadow_embeddings_changed_since_validation_refused(self):
        self._assert_refused_unchanged(lambda: (self._append_live(), self._shadow_sql(
            "UPDATE embeddings SET embedding = ? WHERE message_id = 1", (embedder._vec_to_blob(_unit("zzzz")),))))

    def test_refresh_requires_validated_state(self):
        be.prepare(self.shadow, self.live)
        with self.assertRaises(be.ShadowError):
            be.refresh(self.shadow)


class RefreshReindexTest(_RefreshCase):
    """The indexer reindexes a changed conversation by deleting and reinserting its rows under new ids."""

    SES_2 = [(0, "tool", "tool out"), (1, "user", "ccc"), (2, "assistant", "dddddddd")]

    def _reindex_live(self, folder, messages, mtime):
        self._live_sql(
            ("DELETE FROM messages WHERE folder_id = ?", (folder,)),
            ("DELETE FROM conversations WHERE folder_id = ?", (folder,)),
            *[("INSERT INTO messages (folder_id, msg_index, role, say_type, timestamp, message_text) "
               "VALUES (?, ?, ?, 'text', NULL, ?)", (folder, *m)) for m in messages],
            ("INSERT OR REPLACE INTO conversations VALUES (?, 'two', ?, '9', ?)", (folder, len(messages), mtime)))

    def _embeddings_rootpage(self):
        conn = sqlite3.connect(self.shadow)
        try:
            return conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 'embeddings'").fetchone()[0]
        finally:
            conn.close()

    def _refresh_after(self, mutate):
        self._validated()
        old = self._shadow_rows()
        rootpage = self._embeddings_rootpage()
        mutate()
        live_file = _file_sha(self.live)
        self.server.requests.clear()
        manifest = self._refresh_guarded()
        self._assert_matches_live(manifest, live_file)
        self.assertEqual(self._embeddings_rootpage(), rootpage)  # table kept, never dropped/recreated
        return old, manifest

    def test_renumbered_identical_rows_keep_vectors_byte_identical(self):
        old, manifest = self._refresh_after(lambda: self._reindex_live("ses_2", self.SES_2, 250.0))
        self.assertEqual(self._posted_inputs(), [])  # no re-embedding at all
        self.assertEqual(manifest["embedded_last_run"], 0)
        self.assertEqual(self._shadow_rows(), {1: old[1], 2: old[2], 7: old[4], 8: old[5]})
        conn = sqlite3.connect(self.shadow)
        self.assertEqual(conn.execute("SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'ccc'").fetchall(), [(7,)])
        self.assertEqual(conn.execute("SELECT folder_id FROM embeddings WHERE message_id = 7").fetchone()[0], "ses_2")
        conn.close()
        self.assertEqual(be.validate(self.shadow)["state"], "validated")

    def test_reindexed_and_appended_rows_embed_only_new_content(self):
        def mutate():
            self._reindex_live("ses_2", self.SES_2 + [(3, "user", "gggg")], 250.0)
            self._append_live()
        old, manifest = self._refresh_after(mutate)
        self.assertEqual(sorted(self._posted_inputs()), ["eeeee", "ffff", "gggg"])
        self.assertEqual(manifest["embedded_last_run"], 3)
        rows = self._shadow_rows()
        self.assertEqual(sorted(rows), [1, 2, 7, 8, 9, 10, 12])
        self.assertEqual((rows[1], rows[2], rows[7], rows[8]), (old[1], old[2], old[4], old[5]))
        receipt = be.validate(self.shadow)["validation"]
        be.DANGEROUS_promote(self.shadow)
        self.assertEqual(self._live_state()[1], receipt["embeddings_sha256"])

    def test_deleted_content_dropped_with_its_vector(self):
        old, _ = self._refresh_after(lambda: self._reindex_live("ses_2", self.SES_2[:2], 250.0))
        self.assertEqual(self._shadow_rows(), {1: old[1], 2: old[2], 7: old[4]})
        self.assertEqual(self._posted_inputs(), [])
        self.assertEqual(be.validate(self.shadow)["state"], "validated")

    def test_deleted_conversation_dropped(self):
        old, _ = self._refresh_after(lambda: self._live_sql(
            ("DELETE FROM messages WHERE folder_id = 'f1'", ()), ("DELETE FROM conversations WHERE folder_id = 'f1'", ())))
        self.assertEqual(self._shadow_rows(), {4: old[4], 5: old[5]})
        self.assertEqual(be.validate(self.shadow)["state"], "validated")

    def test_conversation_metadata_synced(self):
        old, _ = self._refresh_after(lambda: self._live_sql(
            ("UPDATE conversations SET last_updated = '9', file_mtime = 201.0 WHERE folder_id = 'ses_2'", ())))
        self.assertEqual(self._shadow_rows(), old)
        self.assertEqual(self._posted_inputs(), [])
        conn = sqlite3.connect(self.shadow)
        self.assertEqual(conn.execute("SELECT last_updated, file_mtime FROM conversations WHERE folder_id = 'ses_2'")
                         .fetchone(), ("9", 201.0))
        conn.close()

    def test_ambiguous_duplicate_refused_atomically(self):
        self._assert_refused_unchanged(lambda: self._reindex_live(
            "ses_2", [self.SES_2[0], self.SES_2[1], self.SES_2[1], self.SES_2[2]], 250.0))

    def test_same_id_change_refused_even_with_reindex(self):
        self._assert_refused_unchanged(lambda: (self._reindex_live("ses_2", self.SES_2, 250.0), self._live_sql(
            ("UPDATE messages SET message_text = 'edited' WHERE id = 1", ()))))


if __name__ == "__main__":
    unittest.main()
