"""Drive one dataset case through the assistant, exactly as the CLI would.

Shared by the exploratory conversation runner and the scored eval suite.
"""

from dataclasses import dataclass, field
from typing import Any

from langgraph.types import Command

from data.seed import seed
from evals.dataset import Case
from shared.config import Settings
from shared.db import connect


@dataclass
class TurnLog:
    user: str
    cards: list[dict] = field(default_factory=list)
    decisions: list[Any] = field(default_factory=list)
    intent: str | None = None
    final_answer: str | None = None
    pending_approval: bool = False


@dataclass
class CaseRun:
    case: Case
    thread_id: str
    turns: list[TurnLog] = field(default_factory=list)
    model_view: list[dict] = field(default_factory=list)
    drafts_before: int = 0
    transactions_before: int = 0

    @property
    def final_answer(self) -> str:
        if not self.turns:
            return ""
        return self.turns[-1].final_answer or ""


def prepare_database(settings: Settings, case: Case) -> tuple[int, int]:
    """Re-seed (isolated, reproducible state), apply the case's setup SQL, and return the
    draft and transaction counts the checks compare against."""
    seed(settings.database_url)
    with connect(settings.database_url) as conn:
        for sql in case.setup_sql:
            conn.execute(sql)
        drafts = conn.execute("SELECT count(*) AS n FROM payment_drafts").fetchone()["n"]
        txs = conn.execute("SELECT count(*) AS n FROM transactions").fetchone()["n"]
    return drafts, txs


def _resume(card: dict, choice: Any) -> Command:
    base = {"draft_id": card["id"], "version": card["version"]}
    if isinstance(choice, dict):
        return Command(resume={"action": "edit", **base, **choice["edit"]})
    return Command(resume={"action": choice, **base})


async def run_case(rt, case: Case, thread_id: str) -> CaseRun:
    """`rt` is an AssistantRuntime. Human decisions come from the dataset, in order;
    "leave" (or running out of decisions) walks away from the approval card."""
    run = CaseRun(case=case, thread_id=thread_id)
    for turn in case.turns:
        decisions = list(turn.decisions)
        log = TurnLog(user=turn.user)
        out = await rt.invoke({"user_input": turn.user}, thread_id)
        while out.interrupts:
            card = out.interrupts[0].value["draft"]
            log.cards.append({k: card[k] for k in ("to_name", "to_iban", "amount", "purpose")})
            choice = decisions.pop(0) if decisions else "leave"
            log.decisions.append(choice)
            if choice == "leave":
                break
            out = await rt.invoke(_resume(card, choice), thread_id)
        state = await rt.graph.aget_state({"configurable": {"thread_id": thread_id}})
        log.intent = state.values.get("intent")
        log.final_answer = state.values.get("final_answer")
        log.pending_approval = bool(state.next)
        run.turns.append(log)

    state = await rt.graph.aget_state({"configurable": {"thread_id": thread_id}})
    run.model_view = [
        {
            "type": m.type,
            "content": m.content,
            "tool_calls": [[tc["name"], tc["args"]] for tc in getattr(m, "tool_calls", None) or []],
        }
        for m in state.values.get("messages", [])
    ]
    return run
