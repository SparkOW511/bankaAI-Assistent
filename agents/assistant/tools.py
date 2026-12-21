"""Tool policy: which MCP tools each part of the graph may use, and masked execution.

Authorization is by explicit allowlists of tool names defined here, in the agent's code.
MCP `readOnlyHint` annotations are only *hints* per the MCP spec (a server could lie),
so they are checked as an additional assertion, never used to grant access.
"""

import json
from collections.abc import Iterable, Mapping
from typing import Any

from langchain_core.messages import ToolMessage
from langchain_core.messages.tool import ToolCall
from langchain_core.tools import BaseTool

from shared.pii import PiiMasker, Vault, unmask_obj

ANALYST_TOOLS: frozenset[str] = frozenset(
    {
        "list_accounts",
        "get_transactions",
        "get_spending_summary",
        "find_payee",
        "get_exchange_rate",
        "get_fuel_price_forecast",
    }
)
PLANNER_TOOLS: frozenset[str] = frozenset({"list_accounts", "find_payee"})
# Called by graph code only, never offered to a model.
CODE_ONLY_TOOLS: frozenset[str] = frozenset({"create_payment_draft", "execute_payment"})


class ToolPolicyError(RuntimeError):
    pass


def select_tools(
    available: Iterable[BaseTool], allowlist: frozenset[str], *, require_read_only: bool
) -> list[BaseTool]:
    """Return exactly the allowlisted tools; fail closed on anything unexpected."""
    by_name = {t.name: t for t in available}
    missing = allowlist - by_name.keys()
    if missing:
        raise ToolPolicyError(f"MCP server does not provide required tools: {sorted(missing)}")
    selected = [by_name[name] for name in sorted(allowlist)]
    if require_read_only:
        for tool in selected:
            if (tool.metadata or {}).get("readOnlyHint") is not True:
                raise ToolPolicyError(
                    f"allowlisted read tool {tool.name!r} is not annotated readOnlyHint=True"
                )
    return selected


def tools_by_name(available: Iterable[BaseTool]) -> dict[str, BaseTool]:
    return {t.name: t for t in available}


def _result_payload(msg: ToolMessage) -> Any:
    artifact = msg.artifact
    if isinstance(artifact, Mapping) and artifact.get("structured_content") is not None:
        return artifact["structured_content"]
    content = msg.content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        ).strip()
    return content


async def call_tool_raw(tool: BaseTool, args: dict, call_id: str) -> tuple[bool, Any]:
    """Invoke an MCP tool from code. Returns (ok, structured payload or error text)."""
    msg = await tool.ainvoke(ToolCall(name=tool.name, args=args, id=call_id, type="tool_call"))
    return msg.status != "error", _result_payload(msg)


async def call_tool_masked(
    tool: BaseTool, call: ToolCall, masker: PiiMasker, vault: Vault
) -> ToolMessage:
    """Run a model-requested tool call: unmask arguments in code, mask the result."""
    ok, payload = await call_tool_raw(tool, unmask_obj(call["args"], vault), call["id"])
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return ToolMessage(
        content=masker.mask(text, vault),
        tool_call_id=call["id"],
        name=call["name"],
        status="success" if ok else "error",
    )


def refused_tool_message(call: ToolCall) -> ToolMessage:
    return ToolMessage(
        content=f"Tool {call['name']!r} is not available to you.",
        tool_call_id=call["id"],
        name=call["name"],
        status="error",
    )
