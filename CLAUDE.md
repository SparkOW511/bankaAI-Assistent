# banka-agents: rules for AI coding assistants

- Never overwrite, truncate, move or delete `.env` without the owner's explicit permission
  in the current conversation. To add new settings, append them to `.env.example` and tell
  the owner which keys to copy over.
- Never commit secrets. `.env` is git-ignored; keep it that way.
- Python 3.12, uv, pytest, ruff. Code, comments and docs in English.
- `mcp` is pinned to `<2` because `langchain-mcp-adapters` does not support mcp 2.x yet.
- Before using LangGraph, langchain-mcp-adapters, the MCP Python SDK or Langfuse APIs,
  check their current documentation; do not rely on memory.
