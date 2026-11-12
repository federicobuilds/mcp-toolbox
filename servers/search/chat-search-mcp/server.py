"""
MCP server that indexes and searches past Kilo conversations.
"""

import logging
import time
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

import embedder
import indexer

logger = logging.getLogger("chat-search")

mcp = FastMCP("chat-search")


@mcp.tool()
def conversation_search(
    query: Annotated[str, Field(description='Keywords to search for. Stemming is automatic. Example: "database migration"')],
    max_results: Annotated[int, Field(description="How many conversations to return (default 5, max ~20 useful)")] = 5,
    role: Annotated[str | None, Field(description='Filter by role: "user", "assistant", "tool", "tool_output", "system"')] = None,
    say_type: Annotated[str | None, Field(description='Filter by type: "text", "user_feedback", "reasoning", "tool", "command"')] = None,
    before: Annotated[str | None, Field(description='Only before this ISO datetime. Example: "2025-01-01T00:00:00"')] = None,
    after: Annotated[str | None, Field(description='Only after this ISO datetime. Example: "2024-06-01T00:00:00"')] = None,
) -> str:
    """
    Search past Kilo conversations by keyword (FTS5 with porter stemming).
    Returns one result per conversation. Tries AND matching first, falls back to OR.
    Output: XML <chat> elements with id (use with read_conversation), message count, topic, and excerpt.
    Workflow: conversation_search -> get folder_id -> read_conversation to see full messages.
    NOTE: First try conversation_search for exact terms. Use semantic_search only when you need meaning-based matching.
    NOTE: Takes ~30-60s on first call (model loading). Do NOT pipe output through | head. Do NOT run multiple calls concurrently.
    """
    results = indexer.search(query, max_results, role, say_type, before, after)

    if not results:
        return "No matching conversations found."

    parts = []
    for r in results:
        parts.append(
            f"<chat id='{r['folder_id']}' messages='{r['message_count']}' topic='{r['topic'][:200]}'>{r['excerpt']}</chat>"
        )
    return "\n".join(parts)


@mcp.tool()
def recent_chats(
    n: Annotated[int, Field(description="How many conversations to return (default 10)")] = 10,
    before: Annotated[str | None, Field(description='Only before this ISO datetime. Example: "2025-01-01T00:00:00"')] = None,
    after: Annotated[str | None, Field(description='Only after this ISO datetime. Example: "2024-06-01T00:00:00"')] = None,
) -> str:
    """
    List the most recent Kilo conversations, sorted newest first.
    Output: XML <chat> elements with id (use with read_conversation), updated_at, message count, and summary.
    """
    results = indexer.recent(n, before, after)

    if not results:
        return "No conversations found."

    parts = []
    for r in results:
        parts.append(
            f"<chat id='{r['folder_id']}' updated_at='{r['updated_at']}' messages='{r['message_count']}'>{r['summary']}</chat>"
        )
    return "\n".join(parts)


@mcp.tool()
def read_conversation(
    folder_id: Annotated[str, Field(description='Conversation ID from search/recent_chats results. Example: "019ae0e5-dc00-7083-ac6f-f5ff554cafb6"')],
    offset: Annotated[int, Field(description="Skip this many messages from the start (default 0). Use for pagination.")] = 0,
    limit: Annotated[int, Field(description="Max messages to return (default 20). Use 50-100 for full conversation.")] = 20,
    max_chars: Annotated[int, Field(description="Total character budget (default 2000). Use 5000-10000 for detailed reading.")] = 2000,
) -> str:
    """
    Read messages from a specific conversation. Use folder_id from search results.
    Use offset/limit to paginate. Use max_chars to control detail level.
    Output: header with total count, then XML <msg> elements with index, role, say_type, timestamp, text.
    """
    result = indexer.read_conversation(folder_id, offset, limit, max_chars)

    if "error" in result:
        return result["error"]

    header = f"[conversation: {result['folder_id']}, messages {result['showing']} of {result['total']}]\n"

    parts = [header]
    for msg in result["messages"]:
        parts.append(f"<msg index='{msg['index']}' role='{msg['role']}' say_type='{msg['say_type']}' ts='{msg['ts']}'>{msg['text']}</msg>")

    return "\n".join(parts)


@mcp.tool()
def rebuild_index() -> str:
    """
    Takes ~30 minutes; run in an external terminal only, never from an agent session.
    Full rebuild of the FTS5 keyword search index from scratch.
    Drops and recreates all tables. Does NOT rebuild vector embeddings.
    """
    count = indexer.rebuild_index()
    return f"Index rebuilt. {count} messages indexed."


@mcp.tool()
def update_index() -> str:
    """
    Incremental update of the keyword search index. Only re-indexes changed conversations. Takes seconds.
    Run this before searching if you want to include very recent conversations.
    """
    stats = indexer.update_index()
    return f"Index updated. Added: {stats['added']}, updated: {stats['updated']}, removed: {stats['removed']}, unchanged: {stats['unchanged']}."


@mcp.tool()
def semantic_search(
    query: Annotated[str, Field(description='Natural language description of what to find. Example: "how to set up CI/CD"')],
    max_results: Annotated[int, Field(description="How many conversations to return (default 5)")] = 5,
) -> str:
    """
    Search past conversations by meaning, not keywords. Finds conceptually related conversations
    even when exact words differ. Works across English and Spanish.
    Output: XML <chat> elements with id, message count, similarity score (0-1), topic, and excerpt.
    NOTE: Takes ~30-60s on first call (model loading). Do NOT pipe output through | head. Do NOT run multiple calls concurrently.
    NOTE: If no results, run update_embeddings first.
    """
    t0 = time.time()
    logger.info("semantic_search: ensuring index...")
    indexer.ensure_index()
    conn = indexer._get_db()
    logger.info("semantic_search: index ready in %.1fs, running vector search...", time.time() - t0)
    t1 = time.time()
    results = embedder.semantic_search(conn, query, max_results)
    logger.info("semantic_search: vector search done in %.1fs, %d results", time.time() - t1, len(results))
    conn.close()
    logger.info("semantic_search: total time %.1fs", time.time() - t0)

    if not results:
        return "No results. Embeddings may not be built yet -- run update_embeddings first."

    parts = []
    for r in results:
        parts.append(
            f"<chat id='{r['folder_id']}' messages='{r['message_count']}' "
            f"similarity='{r['similarity']}' topic='{r['topic'][:200]}'>{r['excerpt'][:500]}</chat>"
        )
    return "\n".join(parts)


@mcp.tool()
def update_embeddings() -> str:
    """
    Long-running on large backlogs; run in an external terminal only, never from an agent session.
    Add vector embeddings for new messages. Incremental, only embeds new messages.
    Fast for small batches. First run on empty DB takes ~2.5 hours for ~100k messages on M1.
    Run after update_index to keep semantic search current.
    """
    indexer.ensure_index()
    conn = indexer._get_db()
    count = embedder.build_embeddings(conn)
    conn.commit()
    conn.close()
    if count == 0:
        return "Embeddings up to date. No new messages to embed."
    return f"Embeddings updated. {count} new messages embedded."


if __name__ == "__main__":
    mcp.run()
