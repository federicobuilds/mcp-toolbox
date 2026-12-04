# Codex MCP configuration

These are ordinary stdio MCP servers and can be registered in Codex alongside
DSH. They do not require a second plugin that duplicates existing registrations.
The example uses Codex `config.toml` MCP tables. Replace `/absolute/path/to`
placeholders and merge only the servers you want into your existing settings.

Install each server's dependencies first using its README. `uv` and `node` must
be available to the desktop process; use absolute executable paths if needed.
Resumake additionally needs its documented LaTeX tooling and external classes.
Reddit Research needs a compatible Chromium executable. No credentials, OAuth
grants, user indexes or runtime directories are distributed by this repository.

See [the template](../examples/codex-mcp.toml). It does not enable Codex history
ingestion by default. Explicitly configure your source paths, writable index
locations and privacy exclusions before maintenance. Search needs an existing
complete index. Semantic indexing and model downloads are separate actions.
Registering a server is not evidence that every tool has been tested live.

After changing a registration, reconnect its MCP server in Codex and verify its
tool catalog, then a scoped read. Keep server processes and tool outputs on
stdio: logging belongs on stderr. Do not run both the original registration and
a duplicate plugin entry for the same server.

FastMCP servers require MCP Python SDK 1.x (`mcp[cli]>=1.9.1,<2`).
The upper bound preserves the `mcp.server.fastmcp` API used by this source.
The lockfiles retain their existing resolved SDK versions.
