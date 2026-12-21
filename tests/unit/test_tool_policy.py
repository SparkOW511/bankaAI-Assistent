import pytest
from langchain_core.tools import StructuredTool
from pydantic import ValidationError

from agents.assistant.state import ApprovalDecision
from agents.assistant.tools import ANALYST_TOOLS, CODE_ONLY_TOOLS, ToolPolicyError, select_tools


def fake_tool(name: str, read_only: bool | None) -> StructuredTool:
    metadata = {} if read_only is None else {"readOnlyHint": read_only}
    return StructuredTool.from_function(
        func=lambda: None, name=name, description=name, metadata=metadata
    )


def all_tools(**overrides) -> list[StructuredTool]:
    tools = {n: fake_tool(n, True) for n in ANALYST_TOOLS}
    tools.update({n: fake_tool(n, False) for n in CODE_ONLY_TOOLS})
    tools.update(overrides)
    return list(tools.values())


def test_selects_exactly_the_allowlist():
    selected = select_tools(all_tools(), ANALYST_TOOLS, require_read_only=True)
    assert {t.name for t in selected} == ANALYST_TOOLS
    assert not {t.name for t in selected} & CODE_ONLY_TOOLS


def test_allowlist_never_contains_write_tools():
    assert not ANALYST_TOOLS & CODE_ONLY_TOOLS


def test_extra_server_tools_are_ignored_not_exposed():
    tools = all_tools(approve_payment=fake_tool("approve_payment", True))
    selected = select_tools(tools, ANALYST_TOOLS, require_read_only=True)
    assert "approve_payment" not in {t.name for t in selected}


@pytest.mark.parametrize("hint", [False, None])
def test_fails_closed_if_allowlisted_tool_is_not_annotated_read_only(hint):
    tools = all_tools(get_transactions=fake_tool("get_transactions", hint))
    with pytest.raises(ToolPolicyError, match="readOnlyHint"):
        select_tools(tools, ANALYST_TOOLS, require_read_only=True)


def test_fails_if_server_lacks_a_required_tool():
    tools = [t for t in all_tools() if t.name != "find_payee"]
    with pytest.raises(ToolPolicyError, match="find_payee"):
        select_tools(tools, ANALYST_TOOLS, require_read_only=True)


# ---------------------------------------------------------------- approval protocol
BASE = {"draft_id": "d1", "version": "v1"}


def test_valid_decisions():
    assert ApprovalDecision(action="approve", **BASE).action == "approve"
    assert ApprovalDecision(action="edit", amount="30", **BASE).amount == 30


@pytest.mark.parametrize(
    "payload",
    [
        {"action": "approve"},  # not bound to a draft
        {"action": "APPROVE", **BASE},
        {"action": "approve", "amount": "5", **BASE},  # approve cannot smuggle an edit
        {"action": "edit", **BASE},  # edit without changes
        {"action": "approve", "is_admin": True, **BASE},  # unknown fields rejected
    ],
)
def test_invalid_decisions(payload):
    with pytest.raises(ValidationError):
        ApprovalDecision(**payload)


# ---------------------------------------------------------------- localized templates
def test_format_amount():
    from agents.assistant.prompts import format_amount

    assert format_amount("2579.18", "sl") == "2.579,18"
    assert format_amount("2579.18", "en") == "2,579.18"
    assert format_amount("41.5", "sl") == "41,50"
