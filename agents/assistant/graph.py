"""The assistant graph.

    mask_pii -> router -+-> analyst ---------------------------------------+-> respond
                        +-> payment_planner -> human_approval -> execute --+
                        +-> out_of_scope ----------------------------------+

Security properties (each covered by tests):
  * The LLM never receives real IBANs, e-mails, phone numbers or known person names.
  * No model is ever bound to create_payment_draft or execute_payment. The planner only
    *proposes* a payment (SubmitPaymentPlan); graph code creates the draft.
  * Approval comes exclusively from a validated `Command(resume=ApprovalDecision)`
    supplied by the CLI/UI, bound to the exact draft id and version that was shown.
  * The approval card and the payment confirmation are built from the database, never
    from model text.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg import AsyncConnection
from pydantic import ValidationError

from agents.assistant import prompts
from agents.assistant.state import (
    ApprovalDecision,
    AskCustomer,
    AssistantState,
    RouteDecision,
    SubmitPaymentPlan,
)
from agents.assistant.tools import (
    ANALYST_TOOLS,
    PLANNER_TOOLS,
    call_tool_masked,
    call_tool_raw,
    refused_tool_message,
    select_tools,
    tools_by_name,
)
from shared.config import Settings
from shared.errors import BankError
from shared.iban import format_iban
from shared.payments import approve_draft, edit_draft, get_draft, reject_draft
from shared.pii import PiiMasker, Vault, contains_placeholder, unmask, unmask_obj


@dataclass
class AssistantDeps:
    llm: BaseChatModel
    tools: list[BaseTool]
    masker: PiiMasker
    approver: AsyncConnection  # bank_approver role: read drafts, approve/reject/edit
    settings: Settings

    def today(self) -> str:
        return str(self.settings.reference_date or date.today())


def _jsonable(row: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in row.items():
        if isinstance(v, Decimal | UUID):
            out[k] = str(v)
        elif isinstance(v, datetime):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


def draft_card(row: dict[str, Any]) -> dict[str, Any]:
    """What the customer sees and approves. Built only from the database row."""
    d = _jsonable(row)
    d["version"] = d.pop("updated_at")
    return d


class _Nodes:
    def __init__(self, deps: AssistantDeps) -> None:
        self.d = deps
        self.tools = tools_by_name(deps.tools)
        self.analyst_tools = select_tools(deps.tools, ANALYST_TOOLS, require_read_only=True)
        self.planner_tools = select_tools(deps.tools, PLANNER_TOOLS, require_read_only=True)

    # ------------------------------------------------------------------ helpers
    async def _tool_loop(
        self,
        system: str,
        state: AssistantState,
        allowed: list[BaseTool],
        extra_schemas: tuple[type, ...] = (),
    ) -> tuple[list, Vault, AIMessage | None]:
        """Minimal ReAct loop over an explicit tool allowlist, with masking.

        Returns new messages, the updated vault, and the final AI message that called one
        of `extra_schemas` (if any).
        """
        allowed_by_name = {t.name: t for t in allowed}
        extra_names = {s.__name__ for s in extra_schemas}
        model = self.d.llm.bind_tools([*allowed, *extra_schemas])
        vault: Vault = dict(state.get("masked_entities") or {})
        history = [SystemMessage(system), *state["messages"]]
        new: list = []

        for _ in range(self.d.settings.agent_max_tool_steps):
            ai = await model.ainvoke(history + new)
            new.append(ai)
            if not ai.tool_calls:
                return new, vault, None
            terminal = next((c for c in ai.tool_calls if c["name"] in extra_names), None)
            for call in ai.tool_calls:
                if call["name"] in extra_names:
                    new.append(ToolMessage("Received.", tool_call_id=call["id"], name=call["name"]))
                elif call["name"] in allowed_by_name:
                    tool = allowed_by_name[call["name"]]
                    new.append(await call_tool_masked(tool, call, self.d.masker, vault))
                else:  # e.g. the model tries execute_payment: never executed
                    new.append(refused_tool_message(call))
            if terminal is not None:
                return new, vault, ai

        new.append(AIMessage("Sorry, I could not complete that request. Please rephrase it."))
        return new, vault, None

    # -------------------------------------------------------------------- nodes
    async def mask_pii(self, state: AssistantState) -> dict:
        vault: Vault = dict(state.get("masked_entities") or {})
        masked = self.d.masker.mask(state.get("user_input") or "", vault)
        return {
            "messages": [HumanMessage(masked)],
            "masked_entities": vault,
            "user_input": None,
            # reset per-turn fields
            "intent": None,
            "language": None,
            "payment_draft": None,
            "approval_status": None,
            "approval_note": None,
            "execution": None,
            "error": None,
            "final_answer": None,
        }

    async def router(self, state: AssistantState) -> dict:
        model = self.d.llm.bind_tools([RouteDecision], tool_choice="RouteDecision")
        ai = await model.ainvoke([SystemMessage(prompts.ROUTER), *state["messages"]])
        try:
            decision = RouteDecision.model_validate(ai.tool_calls[0]["args"])
        except (IndexError, ValidationError):
            # Safest fallback: the analyst can only read.
            decision = RouteDecision(intent="question")
        return {"intent": decision.intent, "language": decision.language}

    async def analyst(self, state: AssistantState) -> dict:
        new, vault, _ = await self._tool_loop(
            prompts.analyst(self.d.today()), state, self.analyst_tools
        )
        return {"messages": new, "masked_entities": vault}

    async def payment_planner(
        self, state: AssistantState
    ) -> Command[Literal["human_approval", "respond"]]:
        new, vault, final = await self._tool_loop(
            prompts.payment_planner(self.d.today()),
            state,
            self.planner_tools,
            extra_schemas=(SubmitPaymentPlan, AskCustomer),
        )
        update: dict[str, Any] = {"messages": new, "masked_entities": vault}
        call = next(
            (c for c in (final.tool_calls if final else []) if c["name"] == "SubmitPaymentPlan"),
            None,
        )
        if call is None:
            ask = next(
                (c for c in (final.tool_calls if final else []) if c["name"] == "AskCustomer"),
                None,
            )
            if ask is not None:
                update["messages"] = [*new, AIMessage(str(ask["args"].get("question", "")))]
            return Command(goto="respond", update=update)

        try:
            plan = SubmitPaymentPlan.model_validate(call["args"])
        except ValidationError as exc:
            return Command(goto="respond", update={**update, "error": f"invalid plan: {exc}"})

        to_iban = unmask(plan.to_iban, vault)
        if contains_placeholder(to_iban):
            return Command(goto="respond", update={**update, "error": "unknown recipient"})

        ok, result = await call_tool_raw(
            self.tools["create_payment_draft"],
            {
                "from_account": plan.from_account,
                "to_iban": to_iban,
                "amount": str(plan.amount),
                "purpose": unmask_obj(plan.purpose, vault),
            },
            call_id=f"code-{uuid.uuid4()}",
        )
        if not ok:
            return Command(goto="respond", update={**update, "error": str(result)})

        row = await get_draft(self.d.approver, UUID(result["id"]))
        update.update(payment_draft=draft_card(row), approval_status="pending")
        return Command(goto="human_approval", update=update)

    async def human_approval(
        self, state: AssistantState
    ) -> Command[Literal["execute", "respond", "human_approval"]]:
        # Re-read on every (re-)execution: the card always reflects the database.
        card = draft_card(await get_draft(self.d.approver, UUID(state["payment_draft"]["id"])))
        if card["status"] != "draft":
            return Command(
                goto="respond",
                update={"payment_draft": card, "error": f"draft is already {card['status']}"},
            )

        decision: ApprovalDecision = interrupt(
            {"type": "payment_approval", "draft": card, "note": state.get("approval_note")},
            response_schema=ApprovalDecision,
        )

        if decision.draft_id != card["id"] or decision.version != card["version"]:
            return Command(
                goto="human_approval",
                update={
                    "approval_status": "stale",
                    "approval_note": "The draft changed since it was shown; please review again.",
                },
            )

        draft_id = UUID(card["id"])
        if decision.action == "approve":
            await approve_draft(self.d.approver, draft_id, decided_by=decision.decided_by)
            return Command(
                goto="execute", update={"approval_status": "approved", "payment_draft": card}
            )
        if decision.action == "reject":
            await reject_draft(self.d.approver, draft_id, decided_by=decision.decided_by)
            return Command(goto="respond", update={"approval_status": "rejected"})

        try:
            await edit_draft(
                self.d.approver, draft_id, decision.decided_by, self.d.settings.max_payment_amount,
                to_iban=decision.to_iban, amount=decision.amount, purpose=decision.purpose,
            )  # fmt: skip
        except BankError as exc:
            return Command(
                goto="human_approval",
                update={"approval_status": "invalid_edit", "approval_note": str(exc)},
            )
        return Command(
            goto="human_approval",
            update={"approval_status": "edited", "approval_note": "Draft updated."},
        )

    async def execute(self, state: AssistantState) -> dict:
        ok, result = await call_tool_raw(
            self.tools["execute_payment"],
            {"draft_id": state["payment_draft"]["id"]},
            call_id=f"code-{uuid.uuid4()}",
        )
        if not ok:
            return {"error": str(result)}
        return {"execution": result}

    async def respond(self, state: AssistantState) -> dict:
        vault: Vault = dict(state.get("masked_entities") or {})
        intent = state.get("intent")
        draft = state.get("payment_draft")

        lang = state.get("language") or "en"
        texts = prompts.PAYMENT_TEXT[lang]

        if intent == "out_of_scope":
            text = prompts.OUT_OF_SCOPE_ANSWERS[lang]
        elif state.get("error"):
            text = texts["failed"].format(error=state["error"])
        elif state.get("approval_status") == "rejected":
            text = texts["rejected"]
        elif state.get("execution") and draft:
            # Amount, recipient and balance come from the server and database, not the model.
            ex = state["execution"]
            text = texts["sent"].format(
                amount=prompts.format_amount(ex["amount"], lang),
                currency=draft["currency"],
                payee=draft["to_name"] or texts["unknown_payee"],
                iban=format_iban(ex["to_iban"]),
                account=draft["from_account_name"],
                balance=prompts.format_amount(ex["new_balance"], lang),
            )
        else:
            last_ai = next(
                (m for m in reversed(state["messages"]) if isinstance(m, AIMessage)), None
            )
            content = last_ai.content if last_ai else ""
            text = content if isinstance(content, str) else json.dumps(content)
            return {"final_answer": unmask(text, vault)}

        # Templated answers: store a masked copy for the model's conversation history.
        return {
            "final_answer": text,
            "messages": [AIMessage(self.d.masker.mask(text, vault))],
            "masked_entities": vault,
        }


def _route(state: AssistantState) -> str:
    return {"question": "analyst", "payment": "payment_planner"}.get(
        state.get("intent") or "", "respond"
    )


def build_graph(deps: AssistantDeps) -> StateGraph:
    nodes = _Nodes(deps)
    g = StateGraph(AssistantState)
    g.add_node("mask_pii", nodes.mask_pii)
    g.add_node("router", nodes.router)
    g.add_node("analyst", nodes.analyst)
    g.add_node("payment_planner", nodes.payment_planner)
    g.add_node("human_approval", nodes.human_approval)
    g.add_node("execute", nodes.execute)
    g.add_node("respond", nodes.respond)

    g.add_edge(START, "mask_pii")
    g.add_edge("mask_pii", "router")
    g.add_conditional_edges(
        "router", _route, {"analyst": "analyst", "payment_planner": "payment_planner",
                           "respond": "respond"}
    )  # fmt: skip
    g.add_edge("analyst", "respond")
    g.add_edge("execute", "respond")
    g.add_edge("respond", END)
    return g
