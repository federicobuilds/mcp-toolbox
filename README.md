# MCP Toolbox

Seven local MCP servers for search, career documents, research, and visualization. Each server runs from its own directory with its own dependencies.

- **Search** contains [Kilo Chat Search](servers/search/chat-search-mcp/) and [DSH Chat Search](servers/search/dsh-chat-search-mcp/)
- **Career** contains [Resume Search](servers/career/resume-search/), [ATS MCP](servers/career/ats-mcp/), and [Resumake MCP](servers/career/resumake-mcp/)
- **Research** contains [Reddit Research](servers/research/reddit-research/)
- **Visualization** contains [Visualize MCP](servers/visualization/visualize-mcp/)

For the Python servers, use the README or usage guide in the server directory. Reddit Research requires Node.js, `npm ci`, and a compatible Chromium installation. Set `REDDIT_BROWSER_EXECUTABLE` to select an existing browser.

MCP Toolbox source is AGPL-3.0-only. See [LICENSE](LICENSE) and [NOTICE](NOTICE) for third-party attribution and external dependencies.

## Codex and source maintenance

[Codex setup](docs/CODEX.md) includes a portable stdio configuration template.
[Source synchronization](docs/SOURCE-SYNC.md) records reviewed local source
hashes, checks drift and restores only approved allowlisted files. CI verifies
the repository snapshot; local checks against the maintained source are separate.
