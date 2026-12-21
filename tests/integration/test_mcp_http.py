"""The MCP server as a separate HTTP service (the cloud deployment's topology)."""

import socket
import threading
import time

import httpx
import pytest
import uvicorn
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from pydantic import SecretStr

from agents.assistant.runtime import MCP_SERVER_NAME, mcp_server_connection
from mcp_server.http import build_http_app
from mcp_server.server import READ_TOOLS, WRITE_TOOLS

TOKEN = "test-token-not-a-secret"
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server_settings(test_settings):
    return test_settings.model_copy(
        update={"mcp_auth_token": SecretStr(TOKEN), "mcp_allowed_hosts": "banka-mcp"}
    )


@pytest.fixture(scope="module")
def base_url(server_settings, seeded_db):
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            build_http_app(server_settings), host="127.0.0.1", port=port, log_level="warning"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            pytest.fail("MCP HTTP server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_health_is_open_and_says_nothing_else(base_url):
    r = httpx.get(f"{base_url}/healthz")
    assert r.status_code == 200 and r.text == "ok"


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}],
    ids=["missing", "wrong", "no-bearer-prefix"],
)
def test_mcp_requires_the_bearer_token(base_url, headers):
    r = httpx.post(f"{base_url}/mcp", json=INIT, headers=MCP_HEADERS | headers)
    assert r.status_code == 401
    assert "protocolVersion" not in r.text


def test_unknown_host_header_is_rejected(base_url):
    r = httpx.post(
        f"{base_url}/mcp",
        json=INIT,
        headers=MCP_HEADERS | {"Authorization": f"Bearer {TOKEN}", "Host": "evil.example"},
    )
    assert r.status_code in (400, 421)


def test_configured_host_header_is_accepted(base_url):
    r = httpx.post(
        f"{base_url}/mcp",
        json=INIT,
        headers=MCP_HEADERS | {"Authorization": f"Bearer {TOKEN}", "Host": "banka-mcp"},
    )
    assert r.status_code == 200 and "protocolVersion" in r.text


@pytest.mark.anyio
async def test_agent_uses_the_same_tools_over_http(base_url, server_settings):
    settings = server_settings.model_copy(update={"mcp_server_url": f"{base_url}/mcp"})
    client = MultiServerMCPClient({MCP_SERVER_NAME: mcp_server_connection(settings)})
    async with client.session(MCP_SERVER_NAME) as session:
        tools = await load_mcp_tools(session, server_name=MCP_SERVER_NAME)
        assert {t.name for t in tools} == READ_TOOLS | WRITE_TOOLS
        # Stateless server: several calls on one client session, each its own request.
        for _ in range(2):
            result = await session.call_tool("list_accounts", {})
            assert not result.isError
            assert "acc_main" in result.content[0].text


@pytest.mark.anyio
@pytest.mark.usefixtures("fresh_db")
async def test_execute_is_still_refused_without_approval_over_http(base_url, server_settings):
    settings = server_settings.model_copy(update={"mcp_server_url": f"{base_url}/mcp"})
    client = MultiServerMCPClient({MCP_SERVER_NAME: mcp_server_connection(settings)})
    async with client.session(MCP_SERVER_NAME) as session:
        draft = await session.call_tool(
            "create_payment_draft",
            {
                "from_account": "acc_main",
                "to_iban": "SI56263300012039086",
                "amount": "10.00",
                "purpose": "http test",
            },
        )
        assert not draft.isError
        draft_id = draft.structuredContent["id"]
        result = await session.call_tool("execute_payment", {"draft_id": draft_id})
        assert result.isError


def test_http_server_refuses_to_start_without_a_token(test_settings):
    with pytest.raises(SystemExit):
        build_http_app(test_settings.model_copy(update={"mcp_auth_token": None}))
