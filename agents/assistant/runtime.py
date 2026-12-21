"""Wire the assistant together: MCP session, database roles, checkpointer, LLM.

Process boundaries by design:
  * the agent process holds only `bank_approver` (drafts: read/approve/reject/edit) and
    `bank_agent` (its own checkpoint schema). It cannot book a transaction.
  * the MCP server process holds `bank_mcp_reader` and `bank_mcp_writer`. It cannot approve.
"""

import os
import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from mcp import ClientSession
from psycopg import AsyncConnection
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from agents.assistant.graph import AssistantDeps, build_graph
from shared.config import Settings, get_settings
from shared.db import connect_async
from shared.llm import get_chat_model
from shared.pii import PiiMasker, load_person_names

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MCP_SERVER_NAME = "banka"
# Only what the MCP server needs; LLM and observability secrets stay in this process.
_SERVER_ENV_KEYS = ("PATH", "HOME", "LANG", "SYSTEMROOT")


def mcp_server_connection(settings: Settings) -> dict:
    env = {k: os.environ[k] for k in _SERVER_ENV_KEYS if k in os.environ}
    env.update(
        MCP_READER_DATABASE_URL=settings.mcp_reader_database_url,
        MCP_WRITER_DATABASE_URL=settings.mcp_writer_database_url,
        REFERENCE_DATE=str(settings.reference_date or ""),
        MAX_PAYMENT_AMOUNT=str(settings.max_payment_amount),
        FUEL_FORECASTER=settings.fuel_forecaster,
    )
    return {
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-m", "mcp_server.server"],
        "env": env,
        "cwd": str(PROJECT_ROOT),
    }


async def open_checkpointer(settings: Settings, stack: AsyncExitStack) -> AsyncPostgresSaver:
    conn = await AsyncConnection.connect(
        make_conninfo(settings.agent_state_database_url, options="-c search_path=agent"),
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
    )
    stack.push_async_callback(conn.close)
    saver = AsyncPostgresSaver(conn)
    await saver.setup()
    return saver


@dataclass
class AssistantRuntime:
    graph: CompiledStateGraph
    deps: AssistantDeps


@asynccontextmanager
async def assistant_runtime(
    settings: Settings | None = None,
    *,
    llm: BaseChatModel | None = None,
    mcp_session: ClientSession | None = None,
    checkpointer=None,
) -> AsyncIterator[AssistantRuntime]:
    """Build a ready-to-use assistant. Tests inject `llm`, `mcp_session` and `checkpointer`."""
    settings = settings or get_settings()
    async with AsyncExitStack() as stack:
        if mcp_session is None:
            client = MultiServerMCPClient({MCP_SERVER_NAME: mcp_server_connection(settings)})
            mcp_session = await stack.enter_async_context(client.session(MCP_SERVER_NAME))
        tools = await load_mcp_tools(mcp_session, server_name=MCP_SERVER_NAME)

        approver = await connect_async(settings.approver_database_url, autocommit=True)
        stack.push_async_callback(approver.close)
        masker = PiiMasker(await load_person_names(approver))

        if checkpointer is None:
            checkpointer = await open_checkpointer(settings, stack)

        deps = AssistantDeps(
            llm=llm or get_chat_model(settings),
            tools=tools,
            masker=masker,
            approver=approver,
            settings=settings,
        )
        graph = build_graph(deps).compile(checkpointer=checkpointer)
        yield AssistantRuntime(graph=graph, deps=deps)
