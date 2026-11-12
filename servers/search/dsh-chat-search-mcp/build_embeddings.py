#!/usr/bin/env python3
"""Build embeddings, incrementally on the live index or as a verified shadow regeneration.

No arguments (unchanged behavior): ensure the FTS5 index exists, then embed missing messages.
Run:  cd /path/to/chat-search-mcp && nohup uv run python build_embeddings.py > /tmp/embeddings-build.log 2>&1 &
Watch: tail -f /tmp/embeddings-build.log

Shadow regeneration, one explicit mode per run, in order:
  prepare     read-only backup copy of the live index to --shadow, plus <shadow>.manifest.json
  regenerate  clear the shadow's embeddings once, then embed missing messages (resumable)
  validate    check every shadow vector, its message linkage, and the untouched source tables
  promote     back up the live index and sidecar, then swap in the shadow embeddings only
  rollback    restore the live embeddings and sidecar to their exact pre-promotion state
  refresh     sync a validated shadow with live appends and reindexed rows, keeping vectors; validate again
"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

import indexer
import embedder

EMBEDDED_ROLES = ("user", "assistant")  # the role filter embedder.build_embeddings applies


def progress(done, total):
    if done % 500 == 0 or done == total:
        pct = done * 100 // total
        print(f"[{pct}%] {done}/{total} messages embedded", flush=True)


def build_live():
    print("Checking FTS5 index...")
    indexer.ensure_index()

    conn = indexer._get_db()

    try:
        print("Building embeddings...")
        t0 = time.time()
        count = embedder.build_embeddings(conn, progress_callback=progress)
        elapsed = time.time() - t0
        conn.commit()
    finally:
        conn.close()

    mins = elapsed / 60
    print(f"Done. {count} embeddings built in {mins:.1f} minutes.")


class ShadowError(RuntimeError):
    """A shadow regeneration step refused to run or found an unsafe state."""


def _uri(path: Path, mode: str = "") -> str:
    return "file:" + urllib.parse.quote(str(path)) + (f"?mode={mode}" if mode else "")


def _write_private(path: Path, data: bytes, mode: int = 0o600) -> None:
    tmp = Path(str(path) + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _create_private_db(path: Path) -> None:
    """Create an empty 0600 file, refusing to reuse any existing artifact."""
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_path(shadow: Path) -> Path:
    return Path(str(shadow) + ".manifest.json")


def _load_manifest(shadow: Path, *states: str) -> dict:
    path = manifest_path(shadow)
    try:
        manifest = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ShadowError(f"cannot read manifest {path}: {exc}") from exc
    if manifest.get("shadow") != str(shadow):
        raise ShadowError(f"manifest {path} belongs to shadow {manifest.get('shadow')!r}, not {str(shadow)!r}")
    if manifest.get("state") not in states:
        raise ShadowError(f"shadow is in state {manifest.get('state')!r}; this step needs one of {list(states)}")
    return manifest


def _save_manifest(shadow: Path, manifest: dict) -> None:
    _write_private(manifest_path(shadow), (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())


def source_fingerprint(conn: sqlite3.Connection, schema: str = "main") -> dict:
    """Digest of every table except embeddings: conversations (file_mtime holds session
    time_updated), messages, the FTS5 shadow tables, and their schema."""
    h = hashlib.sha256()
    entries = conn.execute(
        f"SELECT type, name, tbl_name, sql FROM {schema}.sqlite_master WHERE tbl_name NOT IN ('embeddings', 'index_state') ORDER BY type, name"
    ).fetchall()
    for entry in entries:
        h.update(repr(entry).encode())
    for kind, name, _, sql in entries:
        sql = (sql or "").upper()
        if kind != "table" or sql.startswith("CREATE VIRTUAL"):
            continue
        order = "" if "WITHOUT ROWID" in sql else " ORDER BY rowid"
        for row in conn.execute(f'SELECT * FROM {schema}."{name}"{order}'):
            h.update(repr(row).encode())
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {schema}.{t}").fetchone()[0] for t in ("conversations", "messages")}
    return {"sha256": h.hexdigest(), **counts}


def _require_complete(conn: sqlite3.Connection, schema: str = 'main') -> None:
    try:
        row = conn.execute(f'SELECT build_complete FROM {schema}.index_state WHERE singleton = 1').fetchone()
    except sqlite3.Error as exc:
        raise ShadowError(f'{schema} index state missing') from exc
    if row != (1,):
        raise ShadowError(f'{schema} index incomplete')


def _has_embeddings_table(conn: sqlite3.Connection, schema: str = "main") -> bool:
    return conn.execute(
        f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name='embeddings'"
    ).fetchone() is not None


def embeddings_digest(conn: sqlite3.Connection, schema: str = "main") -> str:
    h = hashlib.sha256()
    if _has_embeddings_table(conn, schema):
        for row in conn.execute(f"SELECT message_id, folder_id, embedding FROM {schema}.embeddings ORDER BY message_id"):
            h.update(repr(row).encode())
    return h.hexdigest()


def fetch_model_digest() -> str:
    """The configured model's digest from Ollama's /api/tags, fetched live each time."""
    base = embedder.EMBED_API_BASE_URL.rstrip("/")
    if not base.endswith("/v1"):
        raise ShadowError(f"cannot derive Ollama /api/tags from base URL {base!r}")
    url = base[:-len("/v1")] + "/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=embedder.EMBED_API_TIMEOUT) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ShadowError(f"model digest request to {url} failed: {exc}") from exc
    models = payload.get("models") if isinstance(payload, dict) else None
    for model in models if isinstance(models, list) else []:
        if (isinstance(model, dict) and embedder.EMBED_API_MODEL in (model.get("name"), model.get("model"))
                and isinstance(model.get("digest"), str) and model["digest"]):
            return model["digest"]
    raise ShadowError(f"model {embedder.EMBED_API_MODEL!r} with a digest not listed by {url}")


def generation_identity() -> dict:
    if embedder.EMBED_BACKEND != "openai":
        raise ShadowError(f"shadow regeneration needs CHAT_SEARCH_EMBED_BACKEND=openai, got {embedder.EMBED_BACKEND!r}")
    return {"profile": embedder.expected_index_profile(), "model_digest": fetch_model_digest()}


def _require_identity(manifest: dict, identity: dict) -> None:
    if _canonical(manifest.get("generation")) != _canonical(identity):
        raise ShadowError(f"shadow generated by {manifest.get('generation')!r}, configured {identity!r}")


def _profile_bytes() -> bytes:
    return json.dumps(embedder.expected_index_profile(), sort_keys=True).encode()


def _sidecar_state(path: Path) -> dict:
    if not path.exists():
        return {"path": str(path), "sha256": None, "mode": None}
    return {"path": str(path), "sha256": _sha256(path.read_bytes()), "mode": path.stat().st_mode & 0o777}


def prepare(shadow: Path, live: Path) -> dict:
    """Copy the live index read-only into a new shadow file; never writes the live index."""
    if shadow.resolve() == live.resolve():
        raise ShadowError("shadow and live paths are the same file")
    if manifest_path(shadow).exists():
        raise ShadowError(f"manifest {manifest_path(shadow)} already exists")
    if not live.is_file():
        raise ShadowError(f"live index {live} does not exist")
    source = sqlite3.connect(_uri(live, "ro"), uri=True)
    try:
        source.execute('BEGIN')
        _require_complete(source)
        _create_private_db(shadow)
        target = sqlite3.connect(shadow)
        try:
            source.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
            fingerprint = source_fingerprint(target)
        finally:
            target.close()
    finally:
        source.close()
    manifest = {"version": 1, "state": "prepared", "live": str(live), "shadow": str(shadow), "source": fingerprint}
    _save_manifest(shadow, manifest)
    return manifest


def regenerate(shadow: Path) -> dict:
    """Clear the shadow's old vectors exactly once, then embed every missing message."""
    manifest = _load_manifest(shadow, "prepared", "regenerating")
    identity = generation_identity()
    sidecar = Path(str(shadow) + ".embeddings-profile.json")
    saved_profile = embedder.EMBED_INDEX_PROFILE
    conn = sqlite3.connect(_uri(shadow, "rw"), uri=True)
    embedder.EMBED_INDEX_PROFILE = str(sidecar)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _require_complete(conn)
        if _canonical(source_fingerprint(conn)) != _canonical(manifest["source"]):
            raise ShadowError("source tables differ from the prepared copy")
        if manifest["state"] == "prepared":
            manifest.update(state="regenerating", generation=identity, cleared=False)
            _save_manifest(shadow, manifest)
        _require_identity(manifest, identity)
        if not manifest["cleared"]:
            conn.execute("DROP TABLE IF EXISTS embeddings")
            embedder.ensure_embeddings_table(conn)
            conn.commit()
            # 2026-10-29: The shadow now holds only vectors of this generation, so it may declare the profile.
            _write_private(sidecar, _profile_bytes())
            manifest["cleared"] = True
            _save_manifest(shadow, manifest)
        else:
            conn.commit()
        count = embedder.build_embeddings(conn, progress_callback=progress)
        conn.commit()
    finally:
        conn.close()
        embedder.EMBED_INDEX_PROFILE = saved_profile

    _require_identity(manifest, generation_identity())
    manifest.update(state="regenerated", embedded_last_run=count)
    _save_manifest(shadow, manifest)
    return manifest


_MESSAGE_COLUMNS = "id, folder_id, msg_index, role, say_type, timestamp, message_text"
_CONVERSATION_COLUMNS = "folder_id, first_user_message, message_count, last_updated, file_mtime"
# A renumbered message keeps its vector only when all of these are equal (None == None).
_REMAP_KEY = [_MESSAGE_COLUMNS.split(", ").index(c) for c in ("folder_id", "message_text", "role", "msg_index", "timestamp")]


def _embedding_rows(conn: sqlite3.Connection) -> dict:
    return {mid: (folder, _sha256(blob))
            for mid, folder, blob in conn.execute("SELECT message_id, folder_id, embedding FROM main.embeddings")}


def _sources_match(conn: sqlite3.Connection) -> tuple[bool, dict]:
    # 2026-10-29: FTS5 buffers pending terms until a savepoint; flush them so the
    # fingerprint reads the real FTS tables and COMMIT has nothing left to write.
    conn.execute("SAVEPOINT fts_flush")
    conn.execute("RELEASE fts_flush")
    source = source_fingerprint(conn, "main")
    return _canonical(source) == _canonical(source_fingerprint(conn, "live")), source


def refresh(shadow: Path) -> dict:
    """Bring a validated shadow up to the live index's current rows, keeping existing vectors.

    Same-id rows must be identical. A shadow row whose id is gone keeps its vector under the
    one new live row with identical content (the indexer deletes and reinserts a changed
    conversation), or is dropped with its vector when no live row has that content. New rows
    are copied verbatim. Any ambiguity, or a final source that is not exactly live, refuses
    with no shadow change kept.
    """
    manifest = _load_manifest(shadow, "validated")
    _require_identity(manifest, generation_identity())
    conn = sqlite3.connect(_uri(shadow), uri=True, isolation_level=None)
    try:
        conn.execute("ATTACH DATABASE ? AS live", (_uri(Path(manifest["live"]), "ro"),))
        # 2026-10-29: one transaction, so the delta and the live fingerprint read one live snapshot
        # and any refusal rolls back every shadow write.
        conn.execute("BEGIN")
        try:
            _require_complete(conn)
            _require_complete(conn, 'live')
            if embeddings_digest(conn) != manifest["validation"]["embeddings_sha256"]:
                raise ShadowError("shadow embeddings differ from the validation receipt; refresh refused")
            vectors = _embedding_rows(conn)

            def row(alias):
                return ", ".join(f"{alias}.{c}" for c in _MESSAGE_COLUMNS.split(", "))
            changed = conn.execute(f"""SELECT COUNT(*) FROM main.messages s JOIN live.messages l ON l.id = s.id
                WHERE ({row("s")}) IS NOT ({row("l")})""").fetchone()[0]
            if changed:
                raise ShadowError(f"{changed} messages changed under the same id in the live index; refresh refused")

            gone = conn.execute(f"SELECT {_MESSAGE_COLUMNS} FROM main.messages "
                                "WHERE id NOT IN (SELECT id FROM live.messages) ORDER BY id").fetchall()
            new = conn.execute(f"SELECT {_MESSAGE_COLUMNS} FROM live.messages "
                               "WHERE id NOT IN (SELECT id FROM main.messages) ORDER BY id").fetchall()
            candidates = {}
            for message in new:
                candidates.setdefault(tuple(message[k] for k in _REMAP_KEY), []).append(message[0])
            remap, deleted, claimed = {}, set(), set()
            for message in gone:
                matches = candidates.get(tuple(message[k] for k in _REMAP_KEY), [])
                if len(matches) > 1 or (matches and matches[0] in claimed):
                    raise ShadowError(f"message {message[0]} matches more than one new live row, "
                                      "or one already claimed; refresh refused")
                if matches:
                    remap[message[0]] = matches[0]
                    claimed.add(matches[0])
                else:
                    deleted.add(message[0])

            expected = {remap.get(mid, mid): v for mid, v in vectors.items() if mid not in deleted}
            for message in gone:
                conn.execute("DELETE FROM main.messages WHERE id = ?", (message[0],))
            for mid in deleted:
                conn.execute("DELETE FROM main.embeddings WHERE message_id = ?", (mid,))
            for old_id, new_id in remap.items():
                conn.execute("UPDATE main.embeddings SET message_id = ? WHERE message_id = ?", (new_id, old_id))
            # 2026-10-29: one INSERT per row mirrors the indexer's per-message inserts, so the
            # trigger-built FTS tables can come out identical to live.
            for message in new:
                conn.execute(f"INSERT INTO main.messages ({_MESSAGE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)", message)
            conn.execute("DELETE FROM main.conversations")
            conn.execute(f"INSERT INTO main.conversations (rowid, {_CONVERSATION_COLUMNS}) "
                         f"SELECT rowid, {_CONVERSATION_COLUMNS} FROM live.conversations ORDER BY rowid")

            if _embedding_rows(conn) != expected:
                raise ShadowError("embeddings after the update are not exactly the kept and remapped vectors; "
                                  "refresh refused")
            same, source = _sources_match(conn)
            if not same:
                # Rows already match; only the FTS segment layout can still differ. Copy it verbatim.
                fts_tables = [r[0] for r in conn.execute(
                    "SELECT name FROM main.sqlite_master WHERE type='table' AND name GLOB 'messages_fts_*'")]
                for table in fts_tables:
                    conn.execute(f'DELETE FROM main."{table}"')
                    conn.execute(f'INSERT INTO main."{table}" SELECT * FROM live."{table}"')
                same, source = _sources_match(conn)
            if not same:
                raise ShadowError("updated shadow does not match the live source exactly (schema, "
                                  "sequence, or rows); refresh refused")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    print(f"Refreshed from the live index: {len(remap)} renumbered (vectors kept), "
          f"{len(deleted)} deleted, {len(new) - len(remap)} new.", flush=True)
    # 2026-10-29: "regenerating" with cleared=true makes regenerate embed only the missing
    # rows, resumable, under the same identity check; it ends in state "regenerated".
    manifest.update(source=source, state="regenerating")
    _save_manifest(shadow, manifest)
    return regenerate(shadow)


def _validation_failures(conn: sqlite3.Connection) -> list[str]:
    roles = ",".join(f"'{r}'" for r in EMBEDDED_ROLES)
    failures = []
    checks = {
        "embeddings without a matching user/assistant message": f"""
            SELECT COUNT(*) FROM embeddings e LEFT JOIN messages m ON m.id = e.message_id
            WHERE m.id IS NULL OR m.folder_id != e.folder_id OR m.role NOT IN ({roles})""",
        "user/assistant messages without an embedding": f"""
            SELECT COUNT(*) FROM messages m LEFT JOIN embeddings e ON e.message_id = m.id
            WHERE m.role IN ({roles}) AND e.message_id IS NULL""",
        "embeddings whose conversation is missing": """
            SELECT COUNT(*) FROM embeddings e LEFT JOIN conversations c ON c.folder_id = e.folder_id
            WHERE c.folder_id IS NULL""",
    }
    for what, sql in checks.items():
        n = conn.execute(sql).fetchone()[0]
        if n:
            failures.append(f"{n} {what}")

    size = embedder.EMBEDDING_DIM * 4
    bad = 0
    cursor = conn.execute("SELECT embedding FROM embeddings ORDER BY message_id")
    while rows := cursor.fetchmany(4096):
        blobs = [r[0] for r in rows]
        sized = [b for b in blobs if isinstance(b, bytes) and len(b) == size]
        bad += len(blobs) - len(sized)
        if sized:
            matrix = np.frombuffer(b"".join(sized), dtype=np.float32).reshape(len(sized), embedder.EMBEDDING_DIM)
            with np.errstate(all="ignore"):
                norms = np.linalg.norm(matrix.astype(np.float64), axis=1)
                ok = np.isfinite(matrix).all(axis=1) & (np.abs(norms - 1.0) <= 1e-3)
            bad += int((~ok).sum())
    if bad:
        failures.append(f"{bad} vectors are not finite, {embedder.EMBEDDING_DIM}-dim float32, unit-norm")
    return failures


def validate(shadow: Path) -> dict:
    """Offline checks; writes a receipt binding the generation to the exact shadow vectors."""
    manifest = _load_manifest(shadow, "regenerated", "validated")
    if _canonical(manifest["generation"]["profile"]) != _canonical(embedder.expected_index_profile()):
        raise ShadowError(f"shadow profile {manifest['generation']['profile']!r} is not the configured profile")
    conn = sqlite3.connect(_uri(shadow, "ro"), uri=True)
    try:
        conn.execute("BEGIN")
        _require_complete(conn)
        failures = []
        if _canonical(source_fingerprint(conn)) != _canonical(manifest["source"]):
            failures.append("source tables differ from the prepared copy")
        failures += _validation_failures(conn)
        if failures:
            raise ShadowError("validation failed: " + "; ".join(failures))
        count = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
        digest = embeddings_digest(conn)
    finally:
        conn.close()
    manifest.update(state="validated", validation={
        "generation": manifest["generation"], "source": manifest["source"],
        "embeddings": count, "embeddings_sha256": digest,
    })
    _save_manifest(shadow, manifest)
    return manifest


def DANGEROUS_promote(shadow: Path) -> dict:
    """Replace the live embeddings with the validated shadow's, under one write lock."""
    manifest = _load_manifest(shadow, "validated")
    receipt = manifest["validation"]
    if _canonical(receipt["generation"]) != _canonical(manifest["generation"]):
        raise ShadowError("validation receipt is for a different generation")
    _require_identity(manifest, generation_identity())

    live = Path(manifest["live"])
    pre_db = Path(str(shadow) + ".pre-promotion.db")
    pre_sidecar = Path(str(shadow) + ".pre-promotion-profile.json")
    conn = sqlite3.connect(_uri(live), uri=True, isolation_level=None)
    try:
        sidecar = embedder.index_profile_path(conn)
        conn.execute("ATTACH DATABASE ? AS shadow", (_uri(shadow, "ro"),))
        conn.execute("BEGIN IMMEDIATE")
        try:
            _require_complete(conn)
            _require_complete(conn, 'shadow')
            if _canonical(source_fingerprint(conn)) != _canonical(manifest["source"]):
                raise ShadowError("live source changed since prepare; promotion aborted")
            _create_private_db(pre_db)
            # 2026-10-29: A connection with an open write transaction cannot be a backup source, so a
            # separate reader copies it; our held write lock keeps that state current.
            reader = sqlite3.connect(_uri(live, "ro"), uri=True)
            backup = sqlite3.connect(pre_db)
            try:
                reader.backup(backup)
                backup.execute("PRAGMA journal_mode=DELETE")
            finally:
                backup.close()
                reader.close()
            pre_state = _sidecar_state(sidecar)
            if pre_state["sha256"] is not None:
                _write_private(pre_sidecar, sidecar.read_bytes())
            had_table = _has_embeddings_table(conn)
            manifest.update(state="promoting", promotion={
                "pre_db": str(pre_db), "pre_sidecar": str(pre_sidecar), "sidecar": pre_state,
                "had_table": had_table, "pre_embeddings_sha256": embeddings_digest(conn),
                "new_sidecar_sha256": _sha256(_profile_bytes()),
                "new_embeddings_sha256": receipt["embeddings_sha256"], "source": manifest["source"],
            })
            _save_manifest(shadow, manifest)

            if had_table:
                conn.execute("DELETE FROM main.embeddings")
            else:
                embedder.ensure_embeddings_table(conn)
            conn.execute("INSERT INTO main.embeddings (message_id, folder_id, embedding) "
                         "SELECT message_id, folder_id, embedding FROM shadow.embeddings")
            if embeddings_digest(conn) != receipt["embeddings_sha256"]:
                raise ShadowError("shadow embeddings changed after validation; promotion aborted")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    # 2026-10-29: Sidecar after commit: a failure here leaves new vectors with the old declaration,
    # which the server refuses (fail closed) instead of searching mismatched vectors.
    _write_private(sidecar, _profile_bytes())
    manifest["state"] = "promoted"
    _save_manifest(shadow, manifest)
    return manifest


def DANGEROUS_rollback(shadow: Path) -> dict:
    """Restore the live embeddings and sidecar recorded at promotion; refuses after later changes."""
    manifest = _load_manifest(shadow, "promoting", "promoted")
    promotion = manifest["promotion"]
    pre = promotion["sidecar"]
    sidecar = Path(pre["path"])
    # 2026-10-29: an absent sidecar is accepted because it is the fail-closed state an
    # interrupted rollback leaves behind; the server refuses to search without one.
    if _sidecar_state(sidecar)["sha256"] not in (pre["sha256"], promotion["new_sidecar_sha256"], None):
        raise ShadowError(f"live sidecar {sidecar} changed since promotion; rollback refused")
    # 2026-10-29: verify the backup sidecar before any database write, so a corrupt copy can
    # never leave old vectors committed under the new profile.
    data = None
    if pre["sha256"] is not None:
        try:
            data = Path(promotion["pre_sidecar"]).read_bytes()
        except OSError as exc:
            raise ShadowError(f"cannot read pre-promotion sidecar copy: {exc}; rollback refused") from exc
        if _sha256(data) != pre["sha256"] or not isinstance(pre["mode"], int):
            raise ShadowError("pre-promotion sidecar copy or its recorded mode is corrupt; rollback refused")

    conn = sqlite3.connect(_uri(Path(manifest["live"])), uri=True, isolation_level=None)
    try:
        conn.execute("ATTACH DATABASE ? AS pre", (_uri(Path(promotion["pre_db"]), "ro"),))
        conn.execute("BEGIN IMMEDIATE")
        try:
            if _canonical(source_fingerprint(conn)) != _canonical(promotion["source"]):
                raise ShadowError("live source changed since promotion; rollback refused")
            if embeddings_digest(conn) not in (promotion["pre_embeddings_sha256"], promotion["new_embeddings_sha256"]):
                raise ShadowError("live embeddings changed since promotion; rollback refused")
            if promotion["had_table"]:
                conn.execute("DELETE FROM main.embeddings")
                conn.execute("INSERT INTO main.embeddings (message_id, folder_id, embedding) "
                             "SELECT message_id, folder_id, embedding FROM pre.embeddings")
            else:
                conn.execute("DROP TABLE IF EXISTS main.embeddings")
            if embeddings_digest(conn) != promotion["pre_embeddings_sha256"]:
                raise ShadowError("pre-promotion backup does not reproduce the recorded embeddings; rollback aborted")
            # 2026-10-29: drop the new profile before COMMIT; whatever fails from here on
            # leaves no sidecar, which the server refuses (fail closed).
            sidecar.unlink(missing_ok=True)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    if data is not None:
        try:
            _write_private(sidecar, data, pre["mode"])
        except OSError as exc:
            raise ShadowError(f"embeddings restored but sidecar {sidecar} not written ({exc}); "
                              "search stays refused until rollback is rerun") from exc
    manifest["state"] = "rolled_back"
    _save_manifest(shadow, manifest)
    return manifest


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="With no mode: ensure the FTS5 index, then embed missing messages in the live index.",
        epilog="Shadow modes run in order: prepare, regenerate, validate, promote; rollback undoes promote; "
               "refresh catches a validated shadow up with the live index before validate again.",
    )
    modes = parser.add_subparsers(dest="mode", metavar="{prepare,regenerate,validate,promote,rollback,refresh}")
    helps = {
        "prepare": "read-only backup copy of the live index to SHADOW and its manifest",
        "regenerate": "clear SHADOW embeddings once, then embed missing messages; reruns resume",
        "validate": "check SHADOW vectors, linkage, and untouched source; writes the receipt",
        "promote": "back up live index and sidecar, then replace live embeddings with SHADOW's",
        "rollback": "restore live embeddings and sidecar to their pre-promotion state",
        "refresh": "sync a validated SHADOW with live appends and reindexed (renumbered) rows; embed only new ones",
    }
    for name, text in helps.items():
        sub = modes.add_parser(name, help=text, description=text)
        sub.add_argument("--shadow", required=True, type=Path, help="shadow index file")
        if name == "prepare":
            sub.add_argument("--live", type=Path, default=indexer.DB_PATH, help=f"live index (default {indexer.DB_PATH})")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    if args.mode is None:
        build_live()
        return
    shadow = args.shadow.expanduser().absolute()
    steps = {"regenerate": regenerate, "validate": validate, "promote": DANGEROUS_promote, "rollback": DANGEROUS_rollback,
             "refresh": refresh}
    try:
        if args.mode == "prepare":
            manifest = prepare(shadow, args.live.expanduser().absolute())
        else:
            manifest = steps[args.mode](shadow)
    except (ShadowError, embedder.EmbeddingAPIError, sqlite3.Error, OSError) as exc:
        print(f"{args.mode} refused: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"{args.mode} done: state {manifest['state']}, manifest {manifest_path(shadow)}")


if __name__ == "__main__":
    main()
