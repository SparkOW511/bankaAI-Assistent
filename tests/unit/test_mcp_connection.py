"""How the agent reaches the MCP server: stdio locally, HTTP + bearer token when deployed."""

import json

import pytest
from pydantic import SecretStr

from agents.assistant.runtime import mcp_server_connection
from shared.config import Settings

SECRETS = {
    "openai_api_key": SecretStr("sk-test-openai"),
    "langfuse_secret_key": SecretStr("sk-lf-test"),
    "approver_database_url": "postgresql://bank_approver:approver-secret@db/banka",
}


def test_http_mode_sends_the_token_and_nothing_else_secret():
    settings = Settings(
        mcp_server_url="http://banka-mcp/mcp", mcp_auth_token=SecretStr("tok"), **SECRETS
    )
    conn = mcp_server_connection(settings)
    assert conn == {
        "transport": "streamable_http",
        "url": "http://banka-mcp/mcp",
        "headers": {"Authorization": "Bearer tok"},
    }


def test_http_mode_requires_a_token():
    with pytest.raises(ValueError, match="MCP_AUTH_TOKEN"):
        mcp_server_connection(Settings(mcp_server_url="http://banka-mcp/mcp", mcp_auth_token=None))


def test_stdio_mode_passes_only_mcp_settings_to_the_child():
    conn = mcp_server_connection(Settings(mcp_server_url=None, **SECRETS))
    assert conn["transport"] == "stdio"
    dumped = json.dumps(conn)
    for leaked in ("sk-test-openai", "sk-lf-test", "approver-secret"):
        assert leaked not in dumped
