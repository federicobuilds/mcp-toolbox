# dsh-chat-search-mcp

Index and search DSH conversations stored as compressed session logs. This server reads only the DSH session store and provides FTS5 keyword search plus optional vector similarity search.

## Requirements and setup

- Python 3.12 or newer and uv.
- `zstd` on `PATH`; set `ZSTD_BIN` if the executable has another name or location.
- The dependencies in `pyproject.toml`, including `sentence-transformers` and `torch` for local embeddings.

```bash
cd /absolute/path/to/dsh-chat-search-mcp
uv sync
uv run python server.py
```

## Required paths and environment

| Variable | Default | Purpose |
| --- | --- | --- |
| `DSH_SESSIONS_DIR` | `~/.dsh/sessions` | DSH session store root. |
| `DSH_CHAT_INDEX_DB` | `~/.dsh/chat-index.db` | Writable SQLite index path. |
| `ZSTD_BIN` | `zstd` | Zstandard executable resolved through `PATH`. |

The session store must contain project directories with session subdirectories and `session.v4.jsonl.zstd` logs. Use absolute paths in MCP configuration. Do not point the index at the source session store.

## MCP configuration

```json
{
  "mcpServers": {
    "dsh-chat-search": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/dsh-chat-search-mcp", "run", "python", "server.py"],
      "env": {
        "DSH_SESSIONS_DIR": "/absolute/path/to/dsh/sessions",
        "DSH_CHAT_INDEX_DB": "/absolute/path/to/indexes/dsh-chat-index.db",
        "ZSTD_BIN": "zstd",
        "CHAT_SEARCH_EMBED_BACKEND": "local"
      }
    }
  }
}
```

## Indexing and search

Use `update_index` for incremental maintenance or `rebuild_index` for a full rebuild. Search tools require a complete index. `conversation_search` returns matching conversations, `recent_chats` lists recent sessions, and `read_conversation` retrieves messages by `folder_id`.

The default local embedding backend uses `google/embeddinggemma-300m` through `sentence-transformers` and `torch`. Model download and any required authentication are separate setup steps. Build embeddings explicitly before `semantic_search`.

To use Ollama or another OpenAI-compatible embedding service, set `CHAT_SEARCH_EMBED_BACKEND=openai`, then configure `CHAT_SEARCH_EMBED_BASE_URL`, `CHAT_SEARCH_EMBED_API_MODEL`, and `CHAT_SEARCH_EMBED_DIM`. Typical Ollama values are `http://127.0.0.1:11434/v1`, `embeddinggemma:300m`, and `768`. `CHAT_SEARCH_EMBED_INDEX_PROFILE` optionally overrides the profile sidecar path. External vector search requires a matching profile produced by a validated rebuild; changing backends or models requires new compatible vectors.
