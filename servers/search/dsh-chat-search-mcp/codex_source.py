"""Read-only Codex adapter. Never reads system/developer or encrypted reasoning.

The local threads catalog supplies titles, project paths and archive state. Read
metadata and apply exclusions before opening any transcript. Transcript formats
are version-sensitive; malformed known records fail without replacing old rows.
"""
import json
import os
import re
import sqlite3
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(os.path.expanduser(os.environ.get('CODEX_CHAT_HOME', '~/.codex')))
STATE_DB = Path(os.environ.get('CODEX_CHAT_STATE_DB', str(HOME / 'state_5.sqlite')))
ZSTD_BIN = os.environ.get('ZSTD_BIN', 'zstd')
EXCLUSIONS = Path(os.path.expanduser(os.environ.get('CHAT_SEARCH_EXCLUSIONS', '~/.dsh/chat-search-exclusions.json')))
SOURCES_CONFIG = Path(os.path.expanduser(os.environ.get('CHAT_SEARCH_SOURCES_CONFIG', '~/.dsh/chat-search-sources.json')))


def enabled():
    override = os.environ.get('CHAT_SEARCH_CODEX_ENABLED')
    if override is not None:
        return override == '1'
    try:
        config = json.loads(SOURCES_CONFIG.read_text())
    except FileNotFoundError:
        return False
    if not isinstance(config, dict) or not isinstance(config.get('codex', False), bool):
        raise ValueError('Invalid chat sources configuration')
    return config.get('codex', False)


ENABLED = enabled()


def exclusions():
    try:
        value = json.loads(EXCLUSIONS.read_text())
    except FileNotFoundError:
        value = {}
    if not isinstance(value, dict) or set(value) - {'ids', 'projects', 'title_patterns'}:
        raise ValueError('Invalid chat exclusions configuration')
    for key in ('ids', 'projects', 'title_patterns'):
        if not isinstance(value.get(key, []), list) or not all(isinstance(x, str) for x in value.get(key, [])):
            raise ValueError('Exclusions must contain string lists')
    return value


def excluded(source, original_id, title='', project='', policy=None):
    policy = exclusions() if policy is None else policy
    if original_id in policy.get('ids', []) or f'{source}:{original_id}' in policy.get('ids', []):
        return True
    for prefix in policy.get('projects', []):
        root = Path(prefix).expanduser().resolve()
        if project and Path(project).expanduser().resolve().is_relative_to(root):
            return True
    # Preserve the owner's standing exclusion without opening a journal to classify it.
    patterns = [r'\bjournal\b', r'\bpersonal diary\b', *policy.get('title_patterns', [])]
    return any(re.search(pattern, title, re.I) for pattern in patterns)


def inventory():
    """Inventory active and archived local chats, with no transcript-content reads."""
    if not STATE_DB.exists():
        return {}, False, []
    result, failures = {}, []
    policy = exclusions()
    conn = sqlite3.connect(STATE_DB.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        rows = conn.execute('SELECT id, rollout_path, title, cwd, archived, updated_at FROM threads').fetchall()
    finally:
        conn.close()
    roots = [(HOME / name).resolve() for name in ('sessions', 'archived_sessions')]
    lexical_roots = [HOME / name for name in ('sessions', 'archived_sessions')]
    for sid, location, title, project, archived, updated in rows:
        if excluded('codex', sid, title or '', project or '', policy):
            continue
        path = Path(location)
        # Remote/catalog-only entries are outside this local adapter's coverage.
        if not path.is_absolute() or not any(path.is_relative_to(root) for root in [*roots, *lexical_roots]):
            continue
        try:
            # Codex can compact a rollout while its catalog retains the .jsonl path.
            # Prefer the current plaintext file and only try its exact compressed sibling.
            if path.suffix == '.jsonl' and not path.exists() and not path.is_symlink():
                compressed = Path(str(path) + '.zst')
                if compressed.exists() or compressed.is_symlink():
                    path = compressed
            if path.is_symlink() or not any(path.resolve().is_relative_to(root) for root in roots):
                raise ValueError('Transcript path escapes session roots')
            stamp = path.stat()
            # Metadata edits, archive moves and source growth all invalidate the cache.
            signature = f'{stamp.st_mtime_ns}:{stamp.st_size}:{updated}:{int(archived)}:{title}:{project}'
            if path.name.endswith('.jsonl.zst'):
                signature += ':zstd'
            result['codex:' + sid] = (path, signature, {
                'source': 'codex', 'original_id': sid, 'project': project,
                'title': title, 'archived': int(archived),
            })
        except (OSError, ValueError) as exc:
            failures.append({'session': 'codex:' + sid, 'reason': type(exc).__name__})
    return result, True, failures


def timestamp(value):
    if isinstance(value, (int, float)):
        return str(int(value))
    if isinstance(value, str):
        if value.isdigit():
            return value
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return str(int(dt.timestamp() * 1000))
    return None


def text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise ValueError('Invalid Codex message content')
    return '\n'.join(b['text'] for b in content if isinstance(b, dict)
                     and b.get('type') in {'input_text', 'output_text', 'text'}
                     and isinstance(b.get('text'), str))


@contextmanager
def open_transcript(path):
    """Stream local plaintext or Zstandard without changing either source file."""
    if not path.name.endswith('.jsonl.zst'):
        with path.open(encoding='utf-8') as stream:
            yield stream
        return
    process = subprocess.Popen([ZSTD_BIN, '-d', '-q', '-c', '--', str(path)],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, encoding='utf-8')
    try:
        yield process.stdout
        if process.wait() != 0:
            raise ValueError('Compressed Codex transcript could not be decompressed')
    finally:
        process.stdout.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def read(path, expected_id):
    messages, fallback, header_id = [], [], None
    with open_transcript(path) as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get('type'), str):
                raise ValueError('Invalid Codex record')
            payload = row.get('payload', {})
            if not isinstance(payload, dict):
                raise ValueError('Invalid Codex payload')
            kind = row['type']
            if kind == 'session_meta':
                # Forks may append inherited session metadata later in the log.
                # The first header identifies this transcript, not its parent.
                if header_id is None:
                    header_id = payload.get('id') or payload.get('session_id')
            elif kind == 'response_item':
                subtype = payload.get('type')
                if subtype == 'message' and payload.get('role') in {'user', 'assistant'}:
                    body = text(payload.get('content'))
                    if body.strip():
                        messages.append({'text': body, 'ts': timestamp(row.get('timestamp')),
                                         'role': payload['role'], 'say_type': 'text'})
                elif subtype in {'function_call', 'custom_tool_call'}:
                    body = str(payload.get('name', '')) + ' ' + str(payload.get('arguments', payload.get('input', '')))
                    messages.append({'text': body[:20000], 'ts': timestamp(row.get('timestamp')),
                                     'role': 'assistant', 'say_type': 'tool'})
                elif subtype in {'function_call_output', 'custom_tool_call_output'}:
                    body = payload.get('output', '')
                    body = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
                    messages.append({'text': body[:20000], 'ts': timestamp(row.get('timestamp')),
                                     'role': 'tool', 'say_type': 'tool_output'})
            elif kind == 'event_msg' and payload.get('type') in {'user_message', 'agent_message'}:
                body = payload.get('message')
                if isinstance(body, str) and body.strip():
                    fallback.append({'text': body, 'ts': timestamp(row.get('timestamp')),
                                     'role': 'user' if payload['type'] == 'user_message' else 'assistant',
                                     'say_type': 'text'})
    if header_id != expected_id:
        raise ValueError('Codex header/catalog ID mismatch')
    # Event records often duplicate response_item messages. Use one representation.
    if not any(m['say_type'] == 'text' for m in messages):
        messages = fallback
    return messages
