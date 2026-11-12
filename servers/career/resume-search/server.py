"""
MCP server that indexes and searches past resumes and career knowledgebase documents.
"""

import logging
import time
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

import embedder
import indexer

logger = logging.getLogger("resume-search")

mcp = FastMCP("resume-search")


@mcp.tool()
def search_resumes(
    query: Annotated[str, Field(description='Keywords to search for. Stemming is automatic. Example: "creative technologist"')],
    max_results: Annotated[int, Field(description="How many documents to return (default 5)")] = 5,
    file_type: Annotated[str | None, Field(description='Filter by file extension: "pdf", "docx", "md", "json"')] = None,
) -> str:
    """
    Search past resumes and cover letters by keyword (FTS5 with porter stemming).
    Searches ONLY in the 'previous resumes' directory.
    Returns XML <document> elements with id, file name, type, and excerpt.
    """
    results = indexer.search(query, "resumes", max_results, file_type)

    if not results:
        return "No matching documents found in previous resumes."

    parts = []
    for r in results:
        parts.append(
            f"<document id='{r['document_id']}' file='{r['file_name']}' type='{r['file_type']}' chars='{r['char_count']}'>{r['excerpt']}</document>"
        )
    return "\n".join(parts)


@mcp.tool()
def search_knowledgebase(
    query: Annotated[str, Field(description='Keywords to search for. Stemming is automatic. Example: "cover letter best practices"')],
    max_results: Annotated[int, Field(description="How many documents to return (default 5)")] = 5,
    file_type: Annotated[str | None, Field(description='Filter by file extension: "pdf", "docx", "xlsx", "md"')] = None,
) -> str:
    """
    Search career knowledgebase documents by keyword (FTS5 with porter stemming).
    Searches ONLY in the 'Knowledgebase' directory.
    Returns XML <document> elements with id, file name, type, and excerpt.
    """
    results = indexer.search(query, "knowledgebase", max_results, file_type)

    if not results:
        return "No matching documents found in Knowledgebase."

    parts = []
    for r in results:
        parts.append(
            f"<document id='{r['document_id']}' file='{r['file_name']}' type='{r['file_type']}' chars='{r['char_count']}'>{r['excerpt']}</document>"
        )
    return "\n".join(parts)


@mcp.tool()
def semantic_search_resumes(
    query: Annotated[str, Field(description='Natural language description of what to find. Example: "AI engineer with ComfyUI experience"')],
    max_results: Annotated[int, Field(description="How many documents to return (default 5)")] = 5,
) -> str:
    """
    Search past resumes by meaning, not keywords. Finds conceptually related documents.
    Requires embeddings to be built first.
    NOTE: Takes ~30-60s on first call (model loading).
    """
    t0 = time.time()
    logger.info("semantic_search_resumes: ensuring index...")
    indexer.ensure_index()
    conn = indexer._get_db()
    logger.info("semantic_search_resumes: index ready in %.1fs, running vector search...", time.time() - t0)
    t1 = time.time()
    results = embedder.semantic_search(conn, query, max_results, scope="resumes")
    logger.info("semantic_search_resumes: vector search done in %.1fs, %d results", time.time() - t1, len(results))
    conn.close()
    logger.info("semantic_search_resumes: total time %.1fs", time.time() - t0)

    if not results:
        return "No results. Embeddings may not be built yet -- run update_embeddings first."

    parts = []
    for r in results:
        parts.append(
            f"<document id='{r['document_id']}' file='{r['file_name']}' type='{r['file_type']}' "
            f"similarity='{r['similarity']}' chars='{r['char_count']}'>{r['excerpt'][:500]}</document>"
        )
    return "\n".join(parts)


@mcp.tool()
def semantic_search_knowledgebase(
    query: Annotated[str, Field(description='Natural language description of what to find. Example: "how to write a cover letter"')],
    max_results: Annotated[int, Field(description="How many documents to return (default 5)")] = 5,
) -> str:
    """
    Search knowledgebase by meaning, not keywords. Finds conceptually related documents.
    Requires embeddings to be built first.
    NOTE: Takes ~30-60s on first call (model loading).
    """
    t0 = time.time()
    logger.info("semantic_search_knowledgebase: ensuring index...")
    indexer.ensure_index()
    conn = indexer._get_db()
    logger.info("semantic_search_knowledgebase: index ready in %.1fs, running vector search...", time.time() - t0)
    t1 = time.time()
    results = embedder.semantic_search(conn, query, max_results, scope="knowledgebase")
    logger.info("semantic_search_knowledgebase: vector search done in %.1fs, %d results", time.time() - t1, len(results))
    conn.close()
    logger.info("semantic_search_knowledgebase: total time %.1fs", time.time() - t0)

    if not results:
        return "No results. Embeddings may not be built yet -- run update_embeddings first."

    parts = []
    for r in results:
        parts.append(
            f"<document id='{r['document_id']}' file='{r['file_name']}' type='{r['file_type']}' "
            f"similarity='{r['similarity']}' chars='{r['char_count']}'>{r['excerpt'][:500]}</document>"
        )
    return "\n".join(parts)


@mcp.tool()
def search_portfolio(
    query: Annotated[str, Field(description='Keywords to search for. Stemming is automatic. Example: "AI video platform"')],
    max_results: Annotated[int, Field(description="How many documents to return (default 5)")] = 5,
    file_type: Annotated[str | None, Field(description='Filter by file extension: "html"')] = None,
) -> str:
    """
    Search portfolio case study pages by keyword (FTS5 with porter stemming).
    Searches ONLY in the portfolio projects directory (HTML case studies).
    Returns XML <document> elements with id, file name, type, and excerpt.
    """
    results = indexer.search(query, "portfolio", max_results, file_type)

    if not results:
        return "No matching documents found in portfolio."

    parts = []
    for r in results:
        parts.append(
            f"<document id='{r['document_id']}' file='{r['file_name']}' type='{r['file_type']}' chars='{r['char_count']}'>{r['excerpt']}</document>"
        )
    return "\n".join(parts)


@mcp.tool()
def semantic_search_portfolio(
    query: Annotated[str, Field(description='Natural language description of what to find. Example: "generative AI video production workflow"')],
    max_results: Annotated[int, Field(description="How many documents to return (default 5)")] = 5,
) -> str:
    """
    Search portfolio case studies by meaning, not keywords. Finds conceptually related projects.
    Requires embeddings to be built first.
    NOTE: Takes ~30-60s on first call (model loading).
    """
    t0 = time.time()
    indexer.ensure_index()
    conn = indexer._get_db()
    results = embedder.semantic_search(conn, query, max_results, scope="portfolio")
    conn.close()
    logger.info("semantic_search_portfolio: %.1fs, %d results", time.time() - t0, len(results))

    if not results:
        return "No results. Embeddings may not be built yet -- run update_embeddings first."

    parts = []
    for r in results:
        parts.append(
            f"<document id='{r['document_id']}' file='{r['file_name']}' type='{r['file_type']}' "
            f"similarity='{r['similarity']}' chars='{r['char_count']}'>{r['excerpt'][:500]}</document>"
        )
    return "\n".join(parts)


@mcp.tool()
def read_document(
    document_id: Annotated[int, Field(description='Document ID from search results. Example: 42')],
    max_chars: Annotated[int, Field(description="Character budget (default 3000). Use 5000-10000 for detailed reading.")] = 3000,
) -> str:
    """
    Read the full extracted text of a document. Use document_id from search results.
    Output: header with file info, then full text up to max_chars.
    """
    result = indexer.read_document(document_id, max_chars)

    if "error" in result:
        return result["error"]

    header = f"[document: {result['file_name']} ({result['file_type']}), showing {result['showing_chars']} of {result['total_chars']} chars]\n"
    return header + result["text"]


@mcp.tool()
def rebuild_index() -> str:
    """
    Full rebuild of the FTS5 keyword search index from scratch.
    Drops and recreates all tables. Does NOT rebuild vector embeddings.
    """
    count = indexer.rebuild_index()
    return f"Index rebuilt. {count} chunks indexed."


@mcp.tool()
def update_index() -> str:
    """
    Incremental update of the keyword search index. Only re-indexes changed files.
    Run this before searching if you want to include recently added files.
    """
    stats = indexer.update_index()
    return f"Index updated. Added: {stats['added']}, updated: {stats['updated']}, removed: {stats['removed']}, unchanged: {stats['unchanged']}."


@mcp.tool()
def update_embeddings() -> str:
    """
    Add vector embeddings for new document chunks. Incremental, only embeds new chunks.
    Run after update_index to keep semantic search current.
    """
    indexer.ensure_index()
    conn = indexer._get_db()
    count = embedder.build_embeddings(conn)
    conn.commit()
    conn.close()
    if count == 0:
        return "Embeddings up to date. No new chunks to embed."
    return f"Embeddings updated. {count} new chunks embedded."


if __name__ == "__main__":
    mcp.run()
