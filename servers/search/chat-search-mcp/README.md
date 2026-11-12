# chat-search-mcp

Search past Kilo Code conversations with SQLite FTS5 keyword search and optional vector similarity search. The indexer reads legacy Kilo task folders and the Kilo CLI `kilo.db` database.

## Requirements and setup

- Python 3.12 or newer and uv.
- The dependencies in `pyproject.toml`, including `sentence-transformers` and `torch` for local embeddings.
- Access to the Kilo task directory, the Kilo CLI database, or both.

```bash
cd /absolute/path/to/chat-search-mcp
uv sync
uv run python server.py
```

## Paths

| Environment variable | Default |
| --- | --- |
| `CHAT_SEARCH_TASKS_DIR` | `~/Library/Application Support/VSCodium/User/globalStorage/kilocode.kilo-code/tasks` |
| `KILO_DB_PATH` | `~/.local/share/kilo/kilo.db` |
| `CHAT_SEARCH_DB_PATH` | `~/.kilocode/chat-index.db` |

Set each variable to an absolute path when the source or index lives elsewhere. A missing source is skipped; index maintenance is explicit.

## MCP configuration

```json
{
  "mcpServers": {
    "chat-search": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/chat-search-mcp", "run", "python", "server.py"],
      "env": {
        "CHAT_SEARCH_TASKS_DIR": "/absolute/path/to/kilocode.kilo-code/tasks",
        "KILO_DB_PATH": "/absolute/path/to/kilo/kilo.db",
        "CHAT_SEARCH_DB_PATH": "/absolute/path/to/indexes/chat-index.db",
        "CHAT_SEARCH_EMBED_BACKEND": "local"
      }
    }
  }
}
```

## Tools

- `conversation_search`: FTS5 keyword search with optional role, message type, and date filters.
- `semantic_search`: vector similarity search over previously built embeddings.
- `recent_chats`: list indexed conversations by update time.
- `read_conversation`: read one conversation with pagination and a character budget.
- `update_index`: incrementally index changed conversations.
- `rebuild_index`: rebuild the keyword index from the configured sources.
- `update_embeddings`: add embeddings for messages that do not have them.

Use keyword or semantic search to obtain a `folder_id`, then pass it to `read_conversation`.

## Embedding backends

The default `CHAT_SEARCH_EMBED_BACKEND=local` loads `google/embeddinggemma-300m` with `sentence-transformers`. The first model download and any required Hugging Face authentication are separate setup steps. Build embeddings explicitly before using semantic search:

```bash
cd /absolute/path/to/chat-search-mcp
uv run python -u build_embeddings.py
```

For Ollama or another OpenAI-compatible endpoint, set `CHAT_SEARCH_EMBED_BACKEND=openai` and configure:

| Variable | Typical value |
| --- | --- |
| `CHAT_SEARCH_EMBED_BASE_URL` | `http://127.0.0.1:11434/v1` |
| `CHAT_SEARCH_EMBED_API_MODEL` | `embeddinggemma:300m` |
| `CHAT_SEARCH_EMBED_DIM` | `768` |
| `CHAT_SEARCH_EMBED_TIMEOUT` | `120` |
| `CHAT_SEARCH_EMBED_REQUEST_BATCH` | `32` |

The OpenAI-compatible backend checks response counts, order, dimensions, finite values, and vector norms. It does not fall back to the local model.

`CHAT_SEARCH_EMBED_INDEX_PROFILE` optionally overrides the index profile sidecar path. Before searching a non-empty external embedding index, the profile must match the configured base URL, model, dimension, prompt, and normalization. Create or update it only as part of a validated full vector rebuild. Changing models or backends requires compatible vectors even when the dimension is unchanged.
