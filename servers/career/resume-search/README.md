# resume-search

Index and search resumes, career knowledge-base documents, and portfolio projects. The server supports SQLite FTS5 keyword search and optional vector similarity search across PDF, DOCX, XLSX, ODT, Markdown, HTML, and JSON documents.

## Requirements and setup

- Python 3.12 or newer and uv.
- The dependencies in `pyproject.toml`: MCP, document readers, NumPy, `sentence-transformers`, and `torch`.
- Readable document directories and a writable location for the SQLite index.

```bash
cd /absolute/path/to/resume-search
uv sync
uv run python server.py
```

## Paths and environment

| Variable | Default | Indexed scope |
| --- | --- | --- |
| `RESUME_SEARCH_RESUMES_DIR` | `~/Documents/RESUMES/previous resumes` | `resumes` |
| `RESUME_SEARCH_KNOWLEDGEBASE_DIR` | `~/Documents/RESUMES/Knowledgebase` | `knowledgebase` |
| `RESUME_SEARCH_PORTFOLIO_DIR` | `~/Documents/Portfolio/projects` | `portfolio` |
| `RESUME_SEARCH_DB` | `~/.kilocode/resume-search.db` | SQLite index path |

Set document directories to absolute paths that exist on the host. Missing document directories are skipped. Keep the index outside the document directories.

## MCP configuration

```json
{
  "mcpServers": {
    "resume-search": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/resume-search", "run", "python", "server.py"],
      "env": {
        "RESUME_SEARCH_RESUMES_DIR": "/absolute/path/to/Documents/RESUMES/previous resumes",
        "RESUME_SEARCH_KNOWLEDGEBASE_DIR": "/absolute/path/to/Documents/RESUMES/Knowledgebase",
        "RESUME_SEARCH_PORTFOLIO_DIR": "/absolute/path/to/Documents/Portfolio/projects",
        "RESUME_SEARCH_DB": "/absolute/path/to/indexes/resume-search.db"
      }
    }
  }
}
```

## Indexing and embeddings

Use `update_index` for incremental indexing or `rebuild_index` for a full rebuild. Search by scope and optional file type, then use `read_document` with a returned `document_id` to retrieve content.

Semantic search uses `google/embeddinggemma-300m` locally through `sentence-transformers` and `torch`. Model download and any required Hugging Face authentication are separate setup steps. Build embeddings explicitly before semantic search:

```bash
cd /absolute/path/to/resume-search
uv run python -u build_embeddings.py
```

This server does not use Ollama or the `CHAT_SEARCH_EMBED_*` configuration.
