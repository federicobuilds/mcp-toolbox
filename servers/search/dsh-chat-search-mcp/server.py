"""
MCP server that indexes and searches past DSH conversations.
"""

from html import escape
import logging
import time
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

import embedder
import indexer

logger = logging.getLogger("chat-search")

mcp = FastMCP("dsh-chat-search")


def attributes(row):
    values = {**row, 'id': row['folder_id']}
    return ' '.join(f"{key}='{escape(str(values.get(key) or ''), quote=True)}'" for key in
                    ('id', 'source', 'original_id', 'project', 'archived'))


@mcp.tool()
def conversation_search(
    query: Annotated[str, Field(description='Keywords to search for. Stemming is automatic. Example: "database migration"')],
    max_results: Annotated[int, Field(description="How many conversations to return (default 5, max ~20 useful)")] = 5,
    role: Annotated[str | None, Field(description='Filter by role: "user", "assistant", "tool", "tool_output", "system"')] = None,
    say_type: Annotated[str | None, Field(description='Filter by type: "text", "user_feedback", "reasoning", "tool", "command"')] = None,
    before: Annotated[str | None, Field(description='Only before this ISO datetime. Example: "2025-01-01T00:00:00"')] = None,
    after: Annotated[str | None, Field(description='Only after this ISO datetime. Example: "2024-06-01T00:00:00"')] = None,
    source: Annotated[str | None, Field(description="Source filter: dsh or codex; omit for both.")] = None,
) -> str:
    """Search keywords; missing index requires explicit maintenance."""
    results = indexer.search(query, max_results, role, say_type, before, after, source)

    if not results:
        return "No matching conversations found."

    parts = []
    for r in results:
        parts.append(
            f"<chat {attributes(r)} messages='{r['message_count']}' topic='{escape(r['topic'][:200], quote=True)}'>{escape(r['excerpt'])}</chat>"
        )
    return "\n".join(parts)


@mcp.tool()
def recent_chats(
    n: Annotated[int, Field(description="How many conversations to return (default 10)")] = 10,
    before: Annotated[str | None, Field(description='Only before this ISO datetime. Example: "2025-01-01T00:00:00"')] = None,
    after: Annotated[str | None, Field(description='Only after this ISO datetime. Example: "2024-06-01T00:00:00"')] = None,
    source: Annotated[str | None, Field(description="Source filter: dsh or codex; omit for both.")] = None,
) -> str:
    """List recent chats; missing index requires explicit maintenance."""
    results = indexer.recent(n, before, after, source)

    if not results:
        return "No conversations found."

    parts = []
    for r in results:
        parts.append(
            f"<chat {attributes(r)} updated_at='{r['updated_at']}' messages='{r['message_count']}'>{escape(r['summary'])}</chat>"
        )
    return "\n".join(parts)


@mcp.tool()
def read_conversation(
    folder_id: Annotated[str, Field(description='Conversation ID from search/recent_chats results. Example: "019ae0e5-dc00-7083-ac6f-f5ff554cafb6"')],
    offset: Annotated[int, Field(description="Skip this many messages from the start (default 0). Use for pagination.")] = 0,
    limit: Annotated[int, Field(description="Max messages to return (default 20). Use 50-100 for full conversation.")] = 20,
    max_chars: Annotated[int, Field(description="Total character budget (default 2000). Use 5000-10000 for detailed reading.")] = 2000,
) -> str:
    """Read a chat by ID; missing index requires explicit maintenance."""
    result = indexer.read_conversation(folder_id, offset, limit, max_chars)

    if "error" in result:
        return result["error"]

    header = f"[conversation: {result['folder_id']}, source: {result['source']}, original_id: {result['original_id']}, project: {result['project']}, messages {result['showing']} of {result['total']}]\n"

    parts = [header]
    for msg in result["messages"]:
        parts.append(f"<msg index='{msg['index']}' role='{msg['role']}' say_type='{msg['say_type']}' ts='{msg['ts']}'>{escape(msg['text'])}</msg>")

    return "\n".join(parts)


@mcp.tool()
def rebuild_index() -> str:
    """Explicit request only: rebuild; long write; external terminal only."""
    count = indexer.rebuild_index()
    return f"Index rebuilt. {count} messages indexed. Embeddings cleared; run update_embeddings explicitly."


@mcp.tool()
def update_index() -> str:
    """Explicit request only: refresh; long write; external terminal only."""
    stats = indexer.update_index()
    output = indexer.format_update_stats(stats)
    if stats['failed'] or stats['coverage'] != 'current':
        raise RuntimeError(output)
    return output


@mcp.tool()
def semantic_search(
    query: Annotated[str, Field(description='Natural language description of what to find. Example: "how to set up CI/CD"')],
    max_results: Annotated[int, Field(description="How many conversations to return (default 5)")] = 5,
    source: Annotated[str | None, Field(description="Source filter: dsh or codex; omit for both.")] = None,
) -> str:
    """Semantic search; profile required, no local model download."""
    t0 = time.time()
    conn = indexer._get_read_db()
    logger.info("semantic_search: index ready in %.1fs, running vector search...", time.time() - t0)
    t1 = time.time()
    try:
        if source is not None and source not in {'dsh', 'codex'}:
            raise ValueError('source must be dsh or codex')
        rows = conn.execute("SELECT folder_id,source,original_id,project,archived FROM conversations WHERE chat_visible(folder_id,first_user_message,project)=1").fetchall()
        metadata = {r[0]: dict(source=r[1],original_id=r[2],project=r[3],archived=bool(r[4])) for r in rows if source is None or r[1] == source}
        results = embedder.semantic_search(conn, query, max_results, eligible_folders=set(metadata))
        for result in results:
            result.update(metadata[result['folder_id']])
    finally:
        conn.close()
    logger.info("semantic_search: vector search done in %.1fs, %d results", time.time() - t1, len(results))
    logger.info("semantic_search: total time %.1fs", time.time() - t0)

    if not results:
        return "No results. Embeddings may not be built yet -- run update_embeddings first."

    parts = []
    for r in results:
        parts.append(
            f"<chat {attributes(r)} messages='{r['message_count']}' "
            f"similarity='{r['similarity']}' topic='{escape(r['topic'][:200], quote=True)}'>{escape(r['excerpt'][:500])}</chat>"
        )
    return "\n".join(parts)


@mcp.tool()
def update_embeddings() -> str:
    """Explicit request only: embed; long write; external terminal only."""
    indexer.ensure_index()
    conn = indexer._get_db()
    try:
        count = embedder.build_embeddings(conn)
        conn.commit()
    finally:
        conn.close()
    if count == 0:
        return "Embeddings up to date. No new messages to embed."
    return f"Embeddings updated. {count} new messages embedded."


if __name__ == "__main__":
    mcp.run()
